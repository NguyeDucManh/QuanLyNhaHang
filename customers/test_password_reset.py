from datetime import timedelta
import smtplib
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PASSWORD_RESET_ORIGIN='https://restaurant-qa.trycloudflare.com',
    PASSWORD_RESET_TIMEOUT=900,
    ALLOWED_HOSTS=['testserver', 'alternative.example.test'],
)
class PasswordResetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'initial-fixture-password'
        cls.user = get_user_model().objects.create_user(
            'reset-fixture', email='reset-fixture@example.test', password=cls.password, is_staff=True,
        )
        cls.group, _ = Group.objects.get_or_create(name='STAFF')
        cls.user.groups.add(cls.group)

    def setUp(self):
        cache.clear()

    def request_reset(self, email=None, **kwargs):
        return self.client.post(reverse('password_reset'), {'email': email or self.user.email},
                                secure=True, **kwargs)

    def token_path(self, token):
        return reverse('password_reset_confirm', args=[urlsafe_base64_encode(force_bytes(self.user.pk)), token])

    def test_reset_response_does_not_disclose_accounts_or_resend_repeatedly(self):
        for email in ('unknown-fixture@example.test', self.user.email, self.user.email.upper()):
            self.assertRedirects(self.request_reset(email), reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)

    def test_multipart_email_uses_configured_origin_and_inline_logo(self):
        self.request_reset(HTTP_HOST='alternative.example.test', HTTP_X_FORWARDED_HOST='third.example.test')
        message, = mail.outbox
        reset_link = next(line for line in message.body.splitlines() if line.startswith('https://'))
        self.assertEqual(urlsplit(reset_link).netloc, 'restaurant-qa.trycloudflare.com')
        html = message.alternatives[0]
        self.assertEqual(html.mimetype, 'text/html')
        self.assertIn(reset_link, html.content)
        self.assertIn('15', html.content)
        self.assertIn('cid:smart-restaurant-logo', html.content)
        inline_logo, = (part for part in message.message().walk() if part.get_content_type() == 'image/png')
        self.assertEqual(inline_logo['Content-ID'], '<smart-restaurant-logo>')

    def test_token_expires_after_fifteen_minutes(self):
        now = default_token_generator._now()
        token = default_token_generator.make_token(self.user)
        with patch.object(default_token_generator, '_now', return_value=now + timedelta(seconds=900)):
            self.assertEqual(self.client.get(self.token_path(token)).status_code, 302)
        with patch.object(default_token_generator, '_now', return_value=now + timedelta(seconds=901)):
            result = self.client.get(self.token_path(token))
        self.assertFalse(result.context['validlink'])

    def test_password_validation_one_time_use_login_and_permissions(self):
        self.request_reset()
        link = next(line for line in mail.outbox[0].body.splitlines() if line.startswith('https://'))
        path = urlsplit(link).path
        redirect = self.client.get(path, secure=True)
        self.assertEqual(redirect['Referrer-Policy'], 'no-referrer')
        form_path = redirect.url
        scenarios = (('new-fixture-password-A', 'new-fixture-password-B'), ('123', '123'))
        for first, second in scenarios:
            result = self.client.post(form_path, {'new_password1': first, 'new_password2': second}, secure=True)
            self.assertTrue(result.context['form'].errors)
        password = 'New-fixture-password-741'
        result = self.client.post(form_path, {'new_password1': password, 'new_password2': password}, secure=True)
        self.assertRedirects(result, reverse('password_reset_complete'))
        self.assertFalse(self.client.get(path, secure=True).context['validlink'])
        self.assertFalse(self.client.login(username=self.user.username, password=self.password))
        self.assertTrue(self.client.login(username=self.user.username, password=password))
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_staff)
        self.assertEqual(list(self.user.groups.all()), [self.group])

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend')
    def test_smtp_authentication_and_connection_failures_are_generic(self):
        failures = (smtplib.SMTPAuthenticationError(535, b'sensitive server details'), TimeoutError())
        for failure in failures:
            cache.clear()
            with patch('django.core.mail.backends.smtp.EmailBackend.open', side_effect=failure):
                with self.assertLogs('customers.password_reset', level='WARNING') as logs:
                    response = self.request_reset()
            self.assertRedirects(response, reverse('password_reset_done'))
            self.assertEqual(logs.output, ['WARNING:customers.password_reset:Password reset email delivery failed.'])

    def test_reset_posts_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(reverse('password_reset'), {'email': self.user.email}).status_code, 403)

    @override_settings(SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'),
                       CSRF_COOKIE_SECURE=True, SESSION_COOKIE_SECURE=True)
    def test_customer_reset_form_with_csrf_and_proxy(self):
        user = get_user_model().objects.create_user('reset-customer', password=self.password)
        user.groups.add(Group.objects.get_or_create(name='CUSTOMER')[0])
        link = reverse('password_reset_confirm', args=[
            urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user),
        ])
        client = Client(enforce_csrf_checks=True)
        headers = {'HTTP_HOST': 'testserver', 'HTTP_X_FORWARDED_PROTO': 'https'}
        redirect = client.get(link, **headers)
        form = client.get(redirect.url, **headers)
        self.assertEqual(form['Referrer-Policy'], 'same-origin')
        self.assertTrue(client.cookies['sessionid']['secure'])
        self.assertTrue(client.cookies['csrftoken']['secure'])
        password = 'New-customer-fixture-741!'
        data = {'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
                'new_password1': password, 'new_password2': password}
        self.assertEqual(client.post(redirect.url, data, HTTP_ORIGIN='null', **headers).status_code, 403)
        self.assertEqual(client.post(redirect.url, data, HTTP_ORIGIN='https://testserver', **headers).status_code, 302)
        self.assertFalse(client.get(link, **headers).context['validlink'])
        self.assertFalse(client.login(username=user.username, password=self.password))
        self.assertTrue(client.login(username=user.username, password=password))

    @override_settings(MAILTRAP_DEMO_LINK_ENABLED=True, ON_RENDER=False,
                       MAILTRAP_SANDBOX_URL='https://mailtrap.io/sandboxes/4109778/settings',
                       ALLOWED_HOSTS=['127.0.0.1', 'restaurant-qa.trycloudflare.com'])
    def test_mailtrap_link_is_private_and_independent_of_email_existence(self):
        path = reverse('password_reset_done')
        for email in (self.user.email, 'unknown-fixture@example.test'):
            response = self.request_reset(email, HTTP_HOST='127.0.0.1:8000', follow=True)
            self.assertContains(response, 'href="https://mailtrap.io/sandboxes/4109778/settings"')
            self.assertContains(response, 'target="_blank" rel="noopener noreferrer"')
            self.assertIn('no-store', response['Cache-Control'])
        for host, remote in (('restaurant-qa.trycloudflare.com', '127.0.0.1'), ('127.0.0.1', '192.0.2.12')):
            response = self.client.get(path, HTTP_HOST=host, REMOTE_ADDR=remote, secure=True)
            self.assertNotContains(response, 'mailtrap.io/sandboxes/')
        with self.settings(MAILTRAP_DEMO_LINK_ENABLED=False):
            self.assertNotContains(self.client.get(path, HTTP_HOST='127.0.0.1'), 'mailtrap.io/sandboxes/')
