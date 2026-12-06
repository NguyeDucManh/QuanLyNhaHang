from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from asgiref.testing import ApplicationCommunicator
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.core.asgi import get_asgi_application
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from unittest.mock import patch

from restaurant_system.local_tunnel import LocalTunnel


class LocalTunnelTests(SimpleTestCase):
    hostname = 'assigned-name.ngrok-free.dev'

    async def test_service_socket_only_receives_its_own_account_updates(self):
        from customers.table_service_requests import ServiceUpdates

        socket = WebsocketCommunicator(ServiceUpdates.as_asgi(), '/ws/customer/table-service/')
        socket.scope.update(user=SimpleNamespace(is_authenticated=True, is_active=True, pk=77),
                            session={'table_qr': 'fixture'})
        self.assertTrue((await socket.connect())[0])
        layer = get_channel_layer()
        await layer.group_send('qr.service.78', {'type': 'service.changed'})
        self.assertTrue(await socket.receive_nothing(timeout=.1))
        await layer.group_send('qr.service.77', {'type': 'service.changed'})
        self.assertEqual(await socket.receive_json_from(), {'changed': True})
        await socket.disconnect()

    async def test_collected_public_assets_keep_mime_types_with_debug_off(self):
        assets = {
            'customer/css/style.css': b'text/css',
            'customer/js/main.js': b'text/javascript',
            'Image/supbaonguhaisam.jpg': b'image/jpeg',
        }
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in assets:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                copyfile(settings.BASE_DIR / 'static' / name, root / name)
            with override_settings(DEBUG=False, STATIC_ROOT=root, ALLOWED_HOSTS=[self.hostname]):
                application = LocalTunnel(get_asgi_application(), self.hostname, ())
                for path, expected_status, mime in [
                    *((f'/static/{name}', 200, mime) for name, mime in assets.items()),
                    ('/media/private/face.jpg', 404, None),
                    ('/static/../media/private/face.jpg', 404, None),
                ]:
                    request = ApplicationCommunicator(application, {
                        'type': 'http', 'http_version': '1.1', 'method': 'GET', 'scheme': 'http',
                        'path': path, 'query_string': b'', 'client': ('127.0.0.1', 8200),
                        'server': ('127.0.0.1', 8001),
                        'headers': [(b'host', self.hostname.encode()), (b'x-forwarded-proto', b'https')],
                    })
                    await request.send_input({'type': 'http.request'})
                    response = await request.receive_output()
                    self.assertEqual(response['status'], expected_status, path)
                    if mime:
                        self.assertEqual(dict(response['headers'])[b'Content-Type'].split(b';')[0], mime)
                    while (await request.receive_output()).get('more_body'):
                        pass
                    await request.wait()

    @override_settings(TUNNEL_HOST='unworldly-kabob-violin.ngrok-free.dev', TABLE_QR_PUBLIC_FLOOR=True,
                       ALLOWED_HOSTS=['unworldly-kabob-violin.ngrok-free.dev', 'testserver'])
    def test_floor_reports_tunnel_outage_without_redirecting(self):
        url = reverse('table_qr_floor_connection')
        key = 'table-qr-tunnel:unworldly-kabob-violin.ngrok-free.dev'
        cache.delete(key)
        self.addCleanup(cache.delete, key)
        with patch('customers.table_qr.public_qr_connected', return_value=False) as probe:
            answer = self.client.get(url)
            self.assertEqual(answer.json(), {'connected': False})
            self.assertEqual(answer['Cache-Control'], 'no-store')
            answer = self.client.get(url, secure=True, HTTP_HOST='unworldly-kabob-violin.ngrok-free.dev')
            self.assertEqual(answer.json(), {'connected': True})
        probe.assert_called_once_with('unworldly-kabob-violin.ngrok-free.dev')

    async def request(self, *, host=None, port=8001, peer='127.0.0.1', path='/menu/', proto=b'http,https'):
        async def origin(scope, receive, send):
            headers = [(b'set-cookie', b'sessionid=value; Path=/; Secure; HttpOnly')]
            if any(name.startswith(b'x-forwarded') for name, _ in scope['headers']):
                raise AssertionError('Proxy header reached the app')
            await send({'type': 'http.response.start', 'status': 200, 'headers': headers})
            await send({'type': 'http.response.body', 'body': scope['scheme'].encode()})

        app = LocalTunnel(origin, self.hostname, ('sessionid', 'csrftoken'))
        headers = [(b'host', (host or self.hostname).encode()), (b'x-forwarded-proto', proto)]
        request = ApplicationCommunicator(app, {'type': 'http', 'scheme': 'http', 'path': path,
                                                'client': (peer, 1234), 'server': ('127.0.0.1', port), 'headers': headers})
        start = await request.receive_output()
        body = await request.receive_output()
        await request.wait()
        return start, body

    async def test_public_scheme_and_cookie_private_http_stays_usable(self):
        start, body = await self.request()
        self.assertEqual(body['body'], b'https')
        self.assertIn(b'; Secure', start['headers'][0][1])
        start, body = await self.request(host='localhost', port=8000)
        self.assertEqual(body['body'], b'http')
        self.assertNotIn(b'; Secure', start['headers'][0][1])

    async def test_proxy_cannot_be_spoofed_and_admin_and_face_routes_are_private(self):
        for options in ({'peer': '192.168.1.20'}, {'port': 8000}, {'host': 'localhost'}, {'proto': b'https,http'}):
            start, _ = await self.request(**options)
            self.assertEqual(start['status'], 400)
        for path in ('/management/', '/work/faceid/', '/django-admin/', '/media/private/'):
            start, _ = await self.request(path=path)
            self.assertEqual(start['status'], 404)

    async def test_websocket_public_origin_and_routes_are_restricted(self):
        async def origin(scope, receive, send):
            self.assertEqual(scope['scheme'], 'wss')
            await send({'type': 'websocket.accept'})

        app = LocalTunnel(origin, self.hostname, ())
        for path, origin_header, response in (
            ('/ws/customer/invoices/1/', 'https://' + self.hostname, 'websocket.accept'),
            ('/ws/customer/invoices/1/', 'https://other.invalid', 'websocket.close'),
            ('/ws/management/kitchen/', 'https://' + self.hostname, 'websocket.close'),
        ):
            request = ApplicationCommunicator(app, {
                'type': 'websocket', 'scheme': 'ws', 'path': path,
                'client': ('127.0.0.1', 9000), 'server': ('127.0.0.1', 8001),
                'headers': [(b'host', self.hostname.encode()), (b'x-forwarded-proto', b'https'),
                            (b'origin', origin_header.encode())],
            })
            self.assertEqual((await request.receive_output())['type'], response)
            await request.wait()
