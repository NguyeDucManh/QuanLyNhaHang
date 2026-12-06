"""Keep the public customer origin and the private POS on one ASGI process."""
from collections import defaultdict


class LocalTunnel:
    customer_paths = frozenset({
        '', 'menu', 'login', 'register', 'logout', 'account', 'invoices', 'payments',
        'cart', 'booking', 'table-menu', 'membership', 'purchases', 'offers',
        'recommendations', 'about', 'combos', 'reviews', 'chat', 'static',
        'favicon.ico', 'healthz', 'robots.txt',
    })

    def __init__(self, application, hostname, cookie_names):
        self.application = application
        self.hostname = hostname.encode('ascii')
        self.cookie_names = {name.encode('ascii') for name in cookie_names}

    async def __call__(self, scope, receive, send):
        if scope['type'] not in ('http', 'websocket'):
            return await self.application(scope, receive, send)
        headers = defaultdict(list)
        for name, value in scope.get('headers', ()):
            headers[name.lower()].append(value)
        host = headers[b'host']
        public = any(value.lower().split(b':')[0] == self.hostname for value in host)
        clean_headers = [(name, value) for name, value in scope.get('headers', ())
                         if name.lower() != b'forwarded' and not name.lower().startswith(b'x-forwarded-')]
        scope = {**scope, 'headers': clean_headers}
        server = scope.get('server')
        tunnel_socket = bool(server and server[1] == 8001)
        if tunnel_socket or public:
            peer = scope.get('client')
            proto = b','.join(headers[b'x-forwarded-proto']).split(b',')[-1].strip()
            if not tunnel_socket or not public or len(host) != 1 or not peer or peer[0] not in ('127.0.0.1', '::1') or proto != b'https':
                return await self.reject(scope, send, 400)
            path = scope['path'].strip('/')
            if scope['type'] == 'websocket':
                if (not path.startswith(('ws/customer/', 'ws/chat/'))
                        or headers[b'origin'] != [b'https://' + self.hostname]):
                    return await self.reject(scope, send, 404)
                scope['scheme'] = 'wss'
            else:
                stripe_webhook = path == 'stripe/webhook' and not self.hostname.endswith(b'.trycloudflare.com')
                if (path.split('/')[0] not in self.customer_paths
                        and not path.startswith('ai/chat/') and not stripe_webhook):
                    return await self.reject(scope, send, 404)
                scope['scheme'] = 'https'
            return await self.application(scope, receive, send)

        async def local_response(message):
            if message['type'] == 'http.response.start' and scope.get('scheme') == 'http':
                updated = []
                for name, value in message.get('headers', ()):
                    if name.lower() == b'set-cookie' and value.split(b'=', 1)[0] in self.cookie_names:
                        value = b';'.join(part for part in value.split(b';') if part.strip().lower() != b'secure')
                    updated.append((name, value))
                message = {**message, 'headers': updated}
            await send(message)

        return await self.application(scope, receive, local_response)

    @staticmethod
    async def reject(scope, send, status):
        if scope['type'] == 'websocket':
            await send({'type': 'websocket.close', 'code': 4403})
        else:
            await send({'type': 'http.response.start', 'status': status,
                        'headers': [(b'content-type', b'text/plain; charset=utf-8')]})
            await send({'type': 'http.response.body', 'body': b'Not available on this endpoint.'})
