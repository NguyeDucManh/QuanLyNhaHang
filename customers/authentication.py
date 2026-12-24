"""Customer login aliases; authentication and workspace cookies remain Django's."""
from hashlib import sha256
from uuid import uuid4

from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models.functions import Lower, Trim

from .rbac import get_assigned_role
from .account_identity import normalize_phone


LOGIN_ERROR = 'Thông tin đăng nhập hoặc mật khẩu không chính xác.'
FAILURE_WINDOW = 15 * 60
IDENTITY_FAILURE_LIMIT = 5
ADDRESS_FAILURE_LIMIT = 30


class CustomerAuthenticationForm(AuthenticationForm):
    error_messages = {**AuthenticationForm.error_messages,
                      'invalid_login': LOGIN_ERROR, 'inactive': LOGIN_ERROR}

    def __init__(self, request=None, *args, **kwargs):
        super().__init__(request, *args, **kwargs)
        self.fields['username'].label = 'Tên đăng nhập, email hoặc số điện thoại'
        self.fields['username'].max_length = 254
        self.fields['username'].widget.attrs.update({
            'maxlength': 254, 'autocomplete': 'username', 'autocapitalize': 'none',
            'spellcheck': 'false',
        })

    def candidates(self, identifier):
        users = get_user_model()._default_manager
        matches = {user.pk: user for user in users.filter(username=identifier)}
        if '@' in identifier:
            matches.update({user.pk: user for user in users.filter(username__iexact=identifier)})
            aliases = list(users.annotate(login_email=Lower(Trim('email'))).filter(
                login_email=identifier.lower(),
            ))
            # A duplicate alias is ambiguous even if its other owner is staff/inactive.
            if len(aliases) > 1:
                return {}
            for user in aliases:
                if get_assigned_role(user) == 'CUSTOMER':
                    matches[user.pk] = user
        else:
            try:
                phone = normalize_phone(identifier)
            except ValidationError:
                phone = None
            if phone:
                # Include numeric usernames under the same phone normalization.
                for user in users.filter(username__regex=r'^[+0-9 () .-]+$'):
                    try:
                        if normalize_phone(user.username) == phone:
                            matches[user.pk] = user
                    except ValidationError:
                        pass
                for user in users.filter(account_contact__phone=phone):
                    if get_assigned_role(user) == 'CUSTOMER':
                        matches[user.pk] = user
        return matches

    def clean(self):
        identifier = self.cleaned_data.get('username', '').strip()
        password = self.cleaned_data.get('password')
        if not identifier or not password:
            return self.cleaned_data
        matches = self.candidates(identifier)
        user = next(iter(matches.values())) if len(matches) == 1 else None
        if user is not None and get_assigned_role(user) != 'CUSTOMER':
            # The shared login page still accepts staff/admin usernames exactly
            # as before; aliases and customer throttling do not apply to them.
            return super().clean()
        identity = f'user:{user.pk}' if user else identifier.lower()
        address = self.request.META.get('REMOTE_ADDR', '') if self.request else ''
        identity_key = 'customer-login:identity:' + sha256((address + ':' + identity).encode()).hexdigest()
        address_key = 'customer-login:address:' + sha256(address.encode()).hexdigest()
        if (cache.get(identity_key, 0) >= IDENTITY_FAILURE_LIMIT
                or cache.get(address_key, 0) >= ADDRESS_FAILURE_LIMIT):
            raise ValidationError(LOGIN_ERROR, code='invalid_login')
        # Use the standard backend, password policy and failed-login signal. A random
        # absent username keeps Django's dummy password work for unknown/ambiguous aliases.
        self.user_cache = authenticate(
            self.request, username=user.get_username() if user else uuid4().hex,
            password=password,
        )
        if self.user_cache is None or user is None or self.user_cache.pk != user.pk:
            for key in (identity_key, address_key):
                if not cache.add(key, 1, FAILURE_WINDOW):
                    try:
                        cache.incr(key)
                    except ValueError:
                        cache.add(key, 1, FAILURE_WINDOW)
            raise ValidationError(LOGIN_ERROR, code='invalid_login')
        self.confirm_login_allowed(self.user_cache)
        cache.delete(identity_key)
        return self.cleaned_data
