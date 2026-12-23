from django.contrib.auth import get_user_model
from channels.testing import WebsocketCommunicator
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .rbac import assign_role
from .login_workspace import WorkspacePaths, WebsocketLoginWorkspace


class LoginWorkspaceSocketTests(SimpleTestCase):
    async def test_websocket_uses_only_workspace_cookie_and_exact_origin(self):
        async def endpoint(scope, receive, send):
            headers = dict(scope['headers'])
            assert headers[b'cookie'] == b'sessionid=staffkey'
            assert scope['root_path'] == '/staff-area'
            await send({'type': 'websocket.accept'})
            await receive()

        app = WorkspacePaths(WebsocketLoginWorkspace(endpoint))
        headers = [(b'host', b'127.0.0.1:8000'),
                   (b'cookie', b'sessionid=old; admin_sessionid=adminkey; staff_sessionid=staffkey')]
        good = WebsocketCommunicator(app, '/staff-area/ws/management/orders/',
                                     headers=headers + [(b'origin', b'http://127.0.0.1:8000')])
        self.assertTrue((await good.connect())[0])
        await good.disconnect()
        wrong = WebsocketCommunicator(app, '/staff-area/ws/management/orders/',
                                      headers=headers + [(b'origin', b'http://localhost:8000')])
        self.assertEqual(await wrong.connect(), (False, 4403))
        await wrong.disconnect()


class LoginWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.accounts = {}
        for role in ('ADMIN', 'STAFF', 'CUSTOMER'):
            user = get_user_model().objects.create_user(
                username=f'workspace-{role.lower()}', password='Isolated-test-account-924',
            )
            assign_role(user, role)
            cls.accounts[role] = user

    def test_shared_login_routes_attendance_by_role_and_keeps_csrf_isolated(self):
        browser = Client(HTTP_HOST='127.0.0.1', enforce_csrf_checks=True)
        login_url = '/login/?next=/management/module07/attendance/'
        destinations = {
            'CUSTOMER': '/',
            'STAFF': '/staff-area/work/?tab=attendance',
            'ADMIN': '/admin-area/management/module07/attendance/',
        }
        for role, destination in destinations.items():
            page = browser.get(login_url)
            self.assertEqual(page.status_code, 200)
            response = browser.post(login_url, {
                'username': self.accounts[role].username, 'password': 'Isolated-test-account-924',
                'csrfmiddlewaretoken': browser.cookies['customer_csrftoken'].value,
            })
            self.assertRedirects(response, destination, fetch_redirect_response=False)
            self.assertIn(f'{role.lower()}_sessionid', response.cookies)

        profiles = {'ADMIN': '/admin-area/account/', 'STAFF': '/staff-area/account/', 'CUSTOMER': '/account/'}
        for _ in range(10):
            for role, path in profiles.items():
                self.assertEqual(browser.get(path).wsgi_request.user, self.accounts[role])
        self.assertEqual(browser.post('/staff-area/staff/logout/', {
            'csrfmiddlewaretoken': browser.cookies['customer_csrftoken'].value,
        }).status_code, 403)
        self.assertEqual(browser.post('/staff-area/staff/logout/', {
            'csrfmiddlewaretoken': browser.cookies['staff_csrftoken'].value,
        }).status_code, 302)
        self.assertTrue(browser.get(profiles['STAFF']).wsgi_request.user.is_anonymous)
        for role in ('ADMIN', 'CUSTOMER'):
            self.assertEqual(browser.get(profiles[role]).wsgi_request.user, self.accounts[role])

    def test_legacy_local_entry_points_redirect_before_cookie_selection(self):
        browser = Client(HTTP_HOST='127.0.0.1')
        for path, destination in (
            ('/management/?tab=orders', '/admin-area/management/?tab=orders'),
            ('/staff/', '/staff-area/staff/'),
            ('/work/?tab=attendance', '/staff-area/work/?tab=attendance'),
        ):
            response = browser.get(path)
            self.assertEqual(response.status_code, 307)
            self.assertEqual(response.url, destination)
        response = browser.post('/management/logout/')
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.url, '/admin-area/management/logout/')

    @override_settings(TUNNEL_HOST='qr.example.test', ALLOWED_HOSTS=['qr.example.test'])
    def test_public_login_rejects_staff_and_preserves_customer_access(self):
        client = Client(HTTP_HOST='qr.example.test')
        for role in ('ADMIN', 'STAFF'):
            response = client.post(reverse('login'), {
                'username': self.accounts[role].username, 'password': 'Isolated-test-account-924',
            }, secure=True)
            self.assertContains(response, 'Tài khoản không thuộc khu vực đăng nhập này.')
            self.assertNotIn('_auth_user_id', client.session)
        self.assertEqual(client.post(reverse('login'), {
            'username': self.accounts['CUSTOMER'].username, 'password': 'Isolated-test-account-924',
        }, secure=True).status_code, 302)

    def test_each_workspace_rejects_other_roles_and_keeps_distinct_sessions(self):
        browser = Client(HTTP_HOST='127.0.0.1')
        profiles = {}
        host_roles = {'admin-area': 'ADMIN', 'staff-area': 'STAFF', 'customer-area': 'CUSTOMER'}
        for host, role in host_roles.items():
            url = f'/{host}' + reverse('login')
            other = next(user for name, user in self.accounts.items() if name != role)
            rejected = browser.post(url, {
                'username': other.username, 'password': 'Isolated-test-account-924',
            })
            self.assertContains(rejected, 'Tài khoản không thuộc khu vực đăng nhập này.')
            response = browser.post(url, {
                'username': self.accounts[role].username, 'password': 'Isolated-test-account-924',
            })
            self.assertEqual(response.status_code, 302)
            cookie = response.cookies[f'{role.lower()}_sessionid']
            self.assertEqual(cookie['domain'], '')
            self.assertEqual(cookie['path'], f'/{host}/')
            profiles[role] = f'/{host}/account/'
        self.assertEqual(len({browser.cookies[f'{role.lower()}_sessionid'].value for role in profiles}), 3)
        response = browser.post('/staff-area/logout/')
        self.assertRedirects(response, '/staff-area/login/', fetch_redirect_response=False)
        for role in ('ADMIN', 'CUSTOMER'):
            self.assertEqual(browser.get(profiles[role]).wsgi_request.user, self.accounts[role])
        self.assertEqual(browser.get(profiles['STAFF']).status_code, 302)
        response = browser.post('/admin-area/management/logout/')
        self.assertRedirects(response, '/admin-area/login/', fetch_redirect_response=False)
        for role in ('ADMIN', 'STAFF'):
            self.assertTrue(browser.get(profiles[role]).wsgi_request.user.is_anonymous)
        self.assertEqual(browser.get(profiles['CUSTOMER']).wsgi_request.user, self.accounts['CUSTOMER'])
