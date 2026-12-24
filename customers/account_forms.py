from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.password_validation import validate_password

from .account_identity import ROLE_LABELS, normalize_phone, phone_for, validate_identifiers, profile_full_name
from .rbac import get_assigned_role


class AccountManagementForm(forms.Form):
    full_name = forms.CharField(label='Họ và tên', max_length=150)
    username = forms.CharField(label='Tên đăng nhập', max_length=150)
    email = forms.EmailField(label='Email', max_length=254, required=False)
    phone = forms.CharField(label='Số điện thoại', max_length=30, required=False)
    password1 = forms.CharField(label='Mật khẩu ban đầu', strip=False, widget=forms.PasswordInput, required=False)
    password2 = forms.CharField(label='Xác nhận mật khẩu', strip=False, widget=forms.PasswordInput, required=False)
    role = forms.ChoiceField(label='Vai trò', choices=list(ROLE_LABELS.items()), initial='CUSTOMER')
    is_active = forms.BooleanField(label='Tài khoản đang hoạt động', required=False, initial=True)

    def __init__(self, data=None, *, target=None, activate=False):
        self.target = target
        self.activate = activate
        self.legacy_role_only = False
        initial = {}
        if target:
            initial = {'full_name': profile_full_name(target), 'username': target.username,
                       'email': target.email, 'phone': phone_for(target),
                       'role': get_assigned_role(target), 'is_active': True if activate else target.is_active}
            # Preserve the existing role/status-only callers without clearing contact data.
            if not activate and data is not None and not {'full_name', 'username', 'email', 'phone'}.intersection(data):
                self.legacy_role_only = True
                data = data.copy()
                for name in ('full_name', 'username', 'email', 'phone'):
                    data[name] = initial[name]
                data['full_name'] = data['full_name'] or target.username
        super().__init__(data=data, initial=initial)
        if target and not activate:
            self.fields.pop('password1')
            self.fields.pop('password2')
        else:
            self.fields['password1'].required = self.fields['password2'].required = True
        self.fields['username'].validators.extend(get_user_model()._meta.get_field('username').validators)
        self.fields['phone'].widget.attrs.update({'autocomplete': 'tel', 'inputmode': 'tel'})

    def clean_phone(self):
        return normalize_phone(self.cleaned_data['phone'])

    def clean_email(self):
        return self.cleaned_data['email'].strip().lower()

    def clean_full_name(self):
        return ' '.join(self.cleaned_data['full_name'].split())

    def clean(self):
        data = super().clean()
        if {'username', 'email', 'phone'} <= data.keys():
            try:
                validate_identifiers(data['username'], data['email'], data['phone'],
                                     exclude=self.target.pk if self.target else None)
            except forms.ValidationError as error:
                for field, errors in error.message_dict.items():
                    self.add_error(field, errors)
        if self.activate and not data.get('is_active'):
            self.add_error('is_active', 'Đánh dấu hoạt động để kích hoạt tài khoản.')
        if (not self.target or self.activate) and data.get('password1'):
            if data.get('password1') != data.get('password2'):
                self.add_error('password2', 'Hai mật khẩu không khớp.')
            candidate = get_user_model()(username=data.get('username', ''), email=data.get('email', ''))
            try:
                validate_password(data['password1'], candidate)
            except forms.ValidationError as error:
                self.add_error('password1', error)
        return data


class AccountPasswordForm(SetPasswordForm):
    def __init__(self, user, data=None):
        super().__init__(user, data=data)
        self.fields['new_password1'].label = 'Mật khẩu mới'
        self.fields['new_password2'].label = 'Xác nhận mật khẩu mới'
