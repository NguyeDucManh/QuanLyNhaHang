from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from .authentication import IDENTITY_FAILURE_LIMIT, LOGIN_ERROR
from .models import Area, RestaurantTable
from .rbac import assign_role


class CustomerAuthenticationTests(TestCase):
    password = 'Customer-auth-test-924!'

    @classmethod
    def setUpTestData(cls):
        cls.customer = get_user_model().objects.create_user(
            username='customer-login', email='Customer.Login@gmail.com', password=cls.password,
        )
        assign_role(cls.customer, 'CUSTOMER')
        cls.accounts = {'CUSTOMER': cls.customer}
        for role in ('ADMIN', 'STAFF'):
            user = get_user_model().objects.create_user(
                username='auth-' + role.lower(), email=role.lower() + '@example.test', password=cls.password,
            )
            assign_role(user, role)
            cls.accounts[role] = user

    def setUp(self):
        cache.clear()
        self.browser = Client(HTTP_HOST='127.0.0.1')

    def sign_in(self, identifier, password=None, path='/login/'):
        return self.browser.post(path, {'username': identifier, 'password': password or self.password})

    def test_username_and_email_are_the_same_existing_account(self):
        count = get_user_model().objects.count()
        for identifier in ('customer-login', 'Customer.Login@gmail.com', '  CUSTOMER.LOGIN@GMAIL.COM  '):
            with self.subTest(identifier=identifier):
                self.assertEqual(self.sign_in(identifier).status_code, 302)
                self.assertEqual(self.browser.get('/account/').wsgi_request.user.pk, self.customer.pk)
                self.browser.post('/logout/')
        self.assertEqual(get_user_model().objects.count(), count)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.email, 'Customer.Login@gmail.com')

    def test_duplicate_email_rejected_even_if_only_one_password_matches(self):
        duplicate = get_user_model().objects.create_user(
            username='duplicate', email=' customer.login@GMAIL.com ', password='Different-secret-924!',
        )
        assign_role(duplicate, 'CUSTOMER')
        self.assertContains(self.sign_in(self.customer.email), LOGIN_ERROR)
        self.assertTrue(self.browser.get('/account/').wsgi_request.user.is_anonymous)

    def test_username_email_collision_does_not_choose_a_user(self):
        duplicate = get_user_model().objects.create_user(
            username='customer.login@gmail.com', email='another@example.test', password=self.password,
        )
        assign_role(duplicate, 'CUSTOMER')
        self.assertContains(self.sign_in('customer.login@gmail.com'), LOGIN_ERROR)
        self.assertContains(self.sign_in('CUSTOMER.LOGIN@GMAIL.COM'), LOGIN_ERROR)

    def test_wrong_unknown_inactive_and_duplicate_use_same_error(self):
        errors = []
        for identifier in ('customer-login', 'customer.login@gmail.com', 'unknown@example.test'):
            result = self.sign_in(identifier, 'wrong-password')
            errors.append(list(result.context['form'].non_field_errors()))
        self.customer.is_active = False
        self.customer.save(update_fields=['is_active'])
        errors.append(list(self.sign_in(self.customer.email).context['form'].non_field_errors()))
        self.assertEqual(errors, [[LOGIN_ERROR]] * 4)

    def test_customer_alias_does_not_enable_staff_email_login(self):
        self.assertContains(self.sign_in('staff@example.test'), LOGIN_ERROR)
        self.assertEqual(self.sign_in('auth-staff').status_code, 302)
        self.assertEqual(self.browser.get('/staff-area/account/').wsgi_request.user.pk,
                         self.accounts['STAFF'].pk)

    def test_admin_and_staff_workspaces_keep_username_only(self):
        for role, prefix in [('ADMIN', 'admin-area'), ('STAFF', 'staff-area')]:
            user = self.accounts[role]
            path = f'/{prefix}/login/'
            self.assertEqual(self.sign_in(user.email, path=path).status_code, 200)
            self.assertEqual(self.sign_in(user.username, path=path).status_code, 302)

    def test_failures_are_limited_across_username_and_email_alias(self):
        for index in range(IDENTITY_FAILURE_LIMIT):
            self.sign_in(self.customer.username if index % 2 else self.customer.email, 'wrong-password')
        self.assertContains(self.sign_in(self.customer.email), LOGIN_ERROR)
        self.assertTrue(self.browser.get('/account/').wsgi_request.user.is_anonymous)

    def test_success_resets_identity_failures(self):
        for _ in range(IDENTITY_FAILURE_LIMIT - 1):
            self.sign_in(self.customer.email, 'wrong-password')
        self.assertEqual(self.sign_in(self.customer.username).status_code, 302)
        self.browser.post('/logout/')
        self.sign_in(self.customer.email, 'wrong-password')
        self.assertEqual(self.sign_in(self.customer.email).status_code, 302)

    def test_three_cookie_sessions_survive_email_login_refresh_and_logout(self):
        for role, prefix in [('ADMIN', 'admin-area'), ('STAFF', 'staff-area')]:
            self.assertEqual(self.sign_in(self.accounts[role].username, path=f'/{prefix}/login/').status_code, 302)
        self.assertEqual(self.sign_in(self.customer.email).status_code, 302)
        profiles = {'ADMIN': '/admin-area/account/', 'STAFF': '/staff-area/account/', 'CUSTOMER': '/account/'}
        for _ in range(10):
            for role, path in profiles.items():
                self.assertEqual(self.browser.get(path).wsgi_request.user.pk, self.accounts[role].pk)
        self.browser.post('/logout/')
        for role in ('ADMIN', 'STAFF'):
            self.assertEqual(self.browser.get(profiles[role]).wsgi_request.user.pk, self.accounts[role].pk)
        self.assertTrue(self.browser.get('/account/').wsgi_request.user.is_anonymous)

    @override_settings(TUNNEL_HOST='qr.example.test', ALLOWED_HOSTS=['qr.example.test'])
    def test_qr_table_and_cart_survive_email_login_and_csrf(self):
        table = RestaurantTable.objects.create(
            area=Area.objects.create(name='QR test'), code='AUTH-B02', capacity=4,
        )
        browser = Client(HTTP_HOST='qr.example.test', enforce_csrf_checks=True)
        from django.urls import reverse
        browser.get(reverse('table_qr_scan', args=[table.qr_token]), secure=True)
        from importlib import import_module
        from django.conf import settings
        session = import_module(settings.SESSION_ENGINE).SessionStore(
            session_key=browser.cookies['customer_sessionid'].value,
        )
        session['cart'] = {'123': 2}
        session.save()
        browser.get('/login/?next=/cart/', secure=True)
        self.assertEqual(browser.post('/login/?next=/cart/', {
            'username': self.customer.email, 'password': self.password,
        }, secure=True).status_code, 403)
        response = browser.post('/login/?next=/cart/', {
            'username': self.customer.email, 'password': self.password,
            'csrfmiddlewaretoken': browser.cookies['customer_csrftoken'].value,
        }, secure=True, HTTP_ORIGIN='https://qr.example.test')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/cart/')
        from django.contrib.sessions.models import Session
        data = Session.objects.get(session_key=browser.cookies['customer_sessionid'].value).get_decoded()
        self.assertEqual(data['_auth_user_id'], str(self.customer.pk))
        self.assertEqual(data['table_qr'], str(table.qr_token))
        self.assertEqual(data['cart'], {'123': 2})

    def test_login_label_and_forgot_password_link(self):
        response = self.browser.get('/login/')
        self.assertContains(response, 'Tên đăng nhập, email hoặc số điện thoại')
        self.assertContains(response, '/account/password-reset/')
