"""Route each local workspace to independently named Django cookies."""
from urllib.parse import urlsplit
from importlib import import_module

from channels.db import database_sync_to_async
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseNotFound, HttpResponseRedirect
from django.http.cookie import parse_cookie
from django.urls import get_script_prefix, set_script_prefix

from .rbac import get_role

WORKSPACES = {
    'admin-area': ('admin', ('ADMIN', 'MANAGER'), 'Admin / Quản lý'),
    'staff-area': ('staff', ('STAFF',), 'Nhân viên'),
    'customer-area': ('customer', ('CUSTOMER',), 'Khách hàng'),
}
LOOPBACK_HOSTS = ('localhost', '127.0.0.1', '::1')
STAFF_MANAGEMENT_ROUTES = frozenset({
    'admin_home', 'admin_logout', 'admin_menu_list', 'admin_orders', 'admin_order_detail',
    'admin_order_add', 'admin_order_bookings', 'admin_order_item_add', 'admin_order_item_quantity',
    'admin_order_item_remove', 'admin_order_status', 'admin_order_send_kitchen', 'admin_kitchen_item_status',
    'order_combo', 'admin_order_request_cashier', 'admin_invoice_issue', 'admin_invoices',
    'admin_invoice_detail', 'admin_payment_receipt', 'admin_payment_add', 'admin_payment_confirm',
    'booking_monitor', 'admin_booking_detail', 'booking_operations', 'admin_booking_open_order',
    'table_service_queue', 'table_service_decide',
    'order_transfer', 'table_history', 'waitlist_management', 'payroll_list', 'admin_menu_toggle',
})


def workspace_enabled(host):
    return bool(host and (host == settings.TUNNEL_HOST or (not settings.ON_RENDER and host in LOOPBACK_HOSTS)))


def request_roles(request):
    host = urlsplit('//' + request.get_host()).hostname
    if not workspace_enabled(host):
        return None
    if host == settings.TUNNEL_HOST:
        return ('CUSTOMER',)
    workspace = WORKSPACES.get(request.META.get('SCRIPT_NAME', '').strip('/'))
    if workspace:
        return workspace[1]
    path = (request.path_info or '/').strip('/')
    if path.startswith('management/') or path == 'management' or path.startswith('django-admin/'):
        return ('ADMIN', 'MANAGER')
    if path.startswith('work/') or path == 'work' or path.startswith('staff/') or path == 'staff':
        return ('STAFF',)
    if path.startswith('table-menu/') or path in ('', 'logout', 'register'):
        return ('CUSTOMER',)
    return None


def request_workspace(request):
    prefix = request.META.get('SCRIPT_NAME', '').strip('/')
    if prefix in WORKSPACES:
        return WORKSPACES[prefix][0]
    if settings.TUNNEL_HOST and urlsplit('//' + request.get_host()).hostname == settings.TUNNEL_HOST:
        return 'customer'
    path = (request.path_info or '/').strip('/')
    if path.startswith('management/') or path == 'management' or path.startswith('django-admin/'):
        return 'admin'
    if path.startswith('work/') or path == 'work' or path.startswith('staff/'):
        return 'staff'
    return 'customer'


def select_login_workspace(request, role):
    """Choose the destination after authentication, before Django cycles the key."""
    if request.workspace_prefix or role == 'CUSTOMER':
        return request.workspace_prefix
    namespace = 'staff' if role == 'STAFF' else 'admin'
    local = not settings.ON_RENDER and urlsplit('//' + request.get_host()).hostname in LOOPBACK_HOSTS
    prefix = f'/{namespace}-area' if local else ''
    if local:
        request.session = import_module(settings.SESSION_ENGINE).SessionStore()
        request.login_cookie_workspace = namespace, prefix
    return prefix


def cookie_names(namespace):
    return {
        settings.SESSION_COOKIE_NAME: f'{namespace}_sessionid',
        settings.CSRF_COOKIE_NAME: f'{namespace}_csrftoken',
        'messages': f'{namespace}_messages',
    }


class WorkspaceCookies:
    """Alias names for Django's built-in session and CSRF middleware per request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.workspace_prefix = ''
        if not workspace_enabled(urlsplit('//' + request.get_host()).hostname):
            return self.get_response(request)
        namespace = request_workspace(request)
        prefix = request.META.get('SCRIPT_NAME', '').strip('/')
        request.workspace_prefix = '/' + prefix if prefix else ''
        names = cookie_names(namespace)
        for original, isolated in names.items():
            request.COOKIES.pop(original, None)
            if isolated in request.COOKIES:
                request.COOKIES[original] = request.COOKIES[isolated]
        response = self.get_response(request)
        destination = getattr(request, 'login_cookie_workspace', None)
        if destination:
            namespace, prefix = destination
            names = cookie_names(namespace)
        else:
            prefix = request.workspace_prefix
        for original, isolated in names.items():
            if original in response.cookies:
                cookie = response.cookies.pop(original)
                response.cookies[isolated] = cookie.value
                response.cookies[isolated].update(cookie)
                response.cookies[isolated]['domain'] = ''
                response.cookies[isolated]['path'] = prefix + '/'
        return response


class WorkspaceHttpPaths:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        first = request.path_info.lstrip('/').split('/', 1)[0]
        host = urlsplit('//' + request.get_host()).hostname
        if not settings.ON_RENDER and host in LOOPBACK_HOSTS and first in ('management', 'django-admin', 'staff', 'work'):
            prefix = '/admin-area' if first in ('management', 'django-admin') else '/staff-area'
            return HttpResponseRedirect(prefix + request.get_full_path(), preserve_request=True)
        if first not in WORKSPACES:
            return self.get_response(request)
        if settings.ON_RENDER or urlsplit('//' + request.get_host()).hostname not in LOOPBACK_HOSTS:
            return HttpResponseNotFound()
        prefix = '/' + first
        request.path_info = request.path_info[len(prefix):] or '/'
        request.META['PATH_INFO'] = request.path_info
        request.META['SCRIPT_NAME'] = prefix
        old_prefix = get_script_prefix()
        set_script_prefix(prefix)
        try:
            return self.get_response(request)
        finally:
            set_script_prefix(old_prefix)


class LoginWorkspaceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        roles = request_roles(request)
        if (roles and request.user.is_authenticated and get_role(request.user) not in roles
                and request.path_info not in ('/login/', '/logout/')):
            raise PermissionDenied('Phiên đăng nhập không thuộc khu vực này.')
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        path = request.path_info
        if path.startswith(('/management/', '/django-admin/')) and get_role(request.user) == 'STAFF':
            if request.resolver_match.url_name not in STAFF_MANAGEMENT_ROUTES:
                raise PermissionDenied('Chức năng này không thuộc khu vực nhân viên.')


class WorkspacePaths:
    """Mount the existing URLConf under local-only prefixes within one origin."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'websocket':
            return await self.app(scope, receive, send)
        first = scope['path'].lstrip('/').split('/', 1)[0]
        workspace = WORKSPACES.get(first)
        headers = dict(scope.get('headers', ()))
        authority = headers.get(b'host', b'').decode('ascii', errors='ignore')
        try:
            host = urlsplit('//' + authority).hostname
        except ValueError:
            host = None
        if workspace and (settings.ON_RENDER or host not in LOOPBACK_HOSTS):
            await send({'type': 'websocket.close', 'code': 4403})
            return
        if not workspace and not workspace_enabled(host):
            return await self.app(scope, receive, send)
        if workspace:
            namespace, roles, _ = workspace
            scope = {**scope, 'root_path': '/' + first, 'workspace_roles': roles}
        else:
            namespace = 'admin' if scope['path'].startswith('/ws/management/') else 'customer'
            scope = {**scope}
        name = cookie_names(namespace)[settings.SESSION_COOKIE_NAME]
        cookies = parse_cookie(headers.get(b'cookie', b'').decode('latin1'))
        key = cookies.get(name, '')
        scope['headers'] = [(k, v) for k, v in scope['headers'] if k != b'cookie']
        if key.isascii() and key.isalnum():
            scope['headers'].append((b'cookie', f'{settings.SESSION_COOKIE_NAME}={key}'.encode()))
        await self.app(scope, receive, send)


class WebsocketLoginWorkspace:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        roles = scope.get('workspace_roles')
        if roles:
            headers = dict(scope.get('headers', ()))
            authority = headers.get(b'host', b'')
            scheme = b'https' if scope.get('scheme') == 'wss' else b'http'
            user = scope.get('user')
            if (headers.get(b'origin') != scheme + b'://' + authority or
                    (user and user.is_authenticated and await database_sync_to_async(get_role)(user) not in roles)):
                await send({'type': 'websocket.close', 'code': 4403})
                return
        await self.app(scope, receive, send)
