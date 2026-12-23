from hashlib import sha256
import logging
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.forms import PasswordResetForm, SetPasswordForm
from django.contrib.auth.views import PasswordResetConfirmView, PasswordResetDoneView, PasswordResetView
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache


logger = logging.getLogger(__name__)


class PasswordResetEmail(EmailMultiAlternatives):
    def message(self, *args, **kwargs):
        message = super().message(*args, **kwargs)
        html = message.get_body(preferencelist=('html',))
        if html is not None:
            logo = (settings.BASE_DIR / 'static/ui/email-logo.png').read_bytes()
            html.add_related(logo, maintype='image', subtype='png', cid='<smart-restaurant-logo>',
                             disposition='inline', filename='smart-restaurant.png')
        return message


class RestaurantPasswordResetForm(PasswordResetForm):
    workspace_roles = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['email'].label = 'Email đã đăng ký'

    def get_users(self, email):
        from .rbac import get_role

        for user in super().get_users(email):
            if not self.workspace_roles or get_role(user) in self.workspace_roles:
                yield user

    def send_mail(self, subject_template_name, email_template_name, context,
                  from_email, to_email, html_email_template_name=None):
        if settings.EMAIL_BACKEND == 'django.core.mail.backends.console.EmailBackend':
            logger.info('Password reset email skipped because SMTP is not configured.')
            return

        subject = ''.join(render_to_string(subject_template_name, context).splitlines())
        message = PasswordResetEmail(
            subject, render_to_string(email_template_name, context), from_email, [to_email],
        )
        if html_email_template_name:
            context = {**context, 'logo_url': 'cid:smart-restaurant-logo'}
            message.attach_alternative(render_to_string(html_email_template_name, context), 'text/html')
        try:
            message.send()
        except OSError:
            logger.warning('Password reset email delivery failed.')


class RateLimitedPasswordResetView(PasswordResetView):
    form_class = RestaurantPasswordResetForm
    template_name = 'customer/auth/forgot-password.html'
    email_template_name = 'registration/password_reset_email.txt'
    html_email_template_name = 'registration/password_reset_email.html'

    def form_valid(self, form):
        from .login_workspace import request_roles

        email = form.cleaned_data['email'].strip().casefold()
        key = 'password-reset:' + sha256(email.encode()).hexdigest()
        if not cache.add(key, 1, timeout=60):
            return redirect(self.get_success_url())
        origin = urlsplit(settings.PASSWORD_RESET_ORIGIN)
        if getattr(self.request, 'workspace_prefix', ''):
            origin = urlsplit(self.request.build_absolute_uri('/'))
        form.workspace_roles = request_roles(self.request)
        form.save(
            domain_override=origin.netloc, use_https=origin.scheme == 'https',
            token_generator=self.token_generator, from_email=self.from_email,
            subject_template_name=self.subject_template_name,
            email_template_name=self.email_template_name,
            html_email_template_name=self.html_email_template_name,
            extra_email_context={'timeout_minutes': settings.PASSWORD_RESET_TIMEOUT // 60},
        )
        return redirect(self.get_success_url())


class RestaurantSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['new_password1'].label = 'Mật khẩu mới'
        self.fields['new_password2'].label = 'Xác nhận mật khẩu mới'


@method_decorator(never_cache, name='dispatch')
class RestaurantPasswordResetDoneView(PasswordResetDoneView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        host = urlsplit('//' + self.request.get_host()).hostname
        url = settings.MAILTRAP_SANDBOX_URL
        if (
            settings.MAILTRAP_DEMO_LINK_ENABLED and not settings.ON_RENDER
            and host in ('localhost', '127.0.0.1', '::1')
            and self.request.META.get('REMOTE_ADDR') in ('127.0.0.1', '::1')
            and re.fullmatch(r'https://mailtrap\.io/sandboxes/[0-9]+/settings', url)
        ):
            context['mailtrap_demo_url'] = url
        return context


class RestaurantPasswordResetConfirmView(PasswordResetConfirmView):
    form_class = RestaurantSetPasswordForm

    def dispatch(self, *args, **kwargs):
        response = super().dispatch(*args, **kwargs)
        # Only the session-backed form needs to preserve Origin on its POST.
        response['Referrer-Policy'] = (
            'same-origin' if kwargs.get('token') == self.reset_url_token else 'no-referrer'
        )
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response
