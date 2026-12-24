"""Canonical account identifiers, independent of booking contact snapshots."""
import re
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models.functions import Lower, Trim
from .models import AccountContact, Employee


ROLE_LABELS = {'ADMIN': 'Quản trị viên', 'MANAGER': 'Quản lý', 'STAFF': 'Nhân viên', 'CUSTOMER': 'Khách hàng'}


def customer_accounts(*, active_only=True):
    users = get_user_model().objects.filter(is_superuser=False).exclude(
        groups__name__in=('ADMIN', 'MANAGER', 'STAFF'),
    )
    return users.filter(is_active=True) if active_only else users


def profile_full_name(user):
    employee = getattr(user, 'employee', None)
    return user.get_full_name().strip() or (employee.full_name if employee else '')


def account_name(user):
    return profile_full_name(user) or user.username


def account_state(user):
    if not user.has_usable_password():
        return 'pending'
    return 'active' if user.is_active else 'inactive'


def customer_choice_label(user):
    return f'{account_name(user)} · {user.username} (#{user.pk})'


def normalize_phone(value):
    value = (value or '').strip()
    if not value:
        return None
    if not re.fullmatch(r'\+?[0-9\s().-]+', value):
        raise ValidationError('Số điện thoại không hợp lệ.')
    digits = re.sub(r'[^0-9]', '', value)
    if digits.startswith('0084'):
        digits = '0' + digits[4:]
    elif digits.startswith('84') and len(digits) in (11, 12):
        digits = '0' + digits[2:]
    if not re.fullmatch(r'0[1-9][0-9]{8,9}', digits):
        raise ValidationError('Nhập số điện thoại Việt Nam hợp lệ, bắt đầu bằng 0 hoặc +84.')
    return digits


def phone_for(user):
    contact = getattr(user, 'account_contact', None)
    if contact and contact.phone:
        return contact.phone
    employee = getattr(user, 'employee', None)
    return employee.phone if employee else ''


def validate_identifiers(username, email, phone, *, exclude=None):
    users = get_user_model().objects.exclude(pk=exclude)
    contacts = AccountContact.objects.exclude(user_id=exclude)
    if users.filter(username__iexact=username).exists():
        raise ValidationError({'username': 'Tên đăng nhập đã được sử dụng.'})
    if email and users.annotate(identity_email=Lower(Trim('email'))).filter(identity_email=email.lower()).exists():
        raise ValidationError({'email': 'Email đã được sử dụng bởi tài khoản khác.'})
    if phone and contacts.filter(phone=phone).exists():
        raise ValidationError({'phone': 'Số điện thoại đã được sử dụng bởi tài khoản khác.'})
    if phone:
        for employee in Employee.objects.exclude(user_id=exclude).exclude(phone='').only('phone'):
            try:
                existing_phone = normalize_phone(employee.phone)
            except ValidationError:
                continue
            if existing_phone == phone:
                raise ValidationError({'phone': 'Số điện thoại đã được sử dụng trong hồ sơ nhân viên khác.'})
    # Prevent an alias being somebody else's username in any supported spelling.
    if email and users.filter(username__iexact=email).exists():
        raise ValidationError({'email': 'Email trùng tên đăng nhập của tài khoản khác.'})
    if users.annotate(identity_email=Lower(Trim('email'))).filter(identity_email=username.lower()).exists():
        raise ValidationError({'username': 'Tên đăng nhập trùng email của tài khoản khác.'})
    try:
        username_phone = normalize_phone(username)
    except ValidationError:
        username_phone = None
    if username_phone and contacts.filter(phone=username_phone).exists():
        raise ValidationError({'username': 'Tên đăng nhập trùng số điện thoại của tài khoản khác.'})
    if phone:
        for other in users.only('username'):
            try:
                if normalize_phone(other.username) == phone:
                    raise ValidationError({'phone': 'Số điện thoại trùng tên đăng nhập của tài khoản khác.'})
            except ValidationError as exc:
                if hasattr(exc, 'error_dict'):
                    raise
