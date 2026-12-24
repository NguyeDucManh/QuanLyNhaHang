"""Account changes are role-gated and protect superusers and the last administrator."""
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from .rbac import is_admin, assign_role, get_assigned_role
from .audit_service import record
from .account_identity import validate_identifiers, normalize_phone
from .models import AccountContact


@transaction.atomic
def update_account(actor, target_id, role, is_active, *, details=None):
    # Serialize active-account changes so concurrent demotions cannot remove all admins.
    list(User.objects.select_for_update().filter(is_active=True).order_by('pk'))
    actor = User.objects.get(pk=actor.pk)
    if not is_admin(actor):
        raise PermissionDenied('Chỉ quản trị viên được quản lý tài khoản.')
    target = User.objects.select_for_update().get(pk=target_id)
    if target.is_superuser and not actor.is_superuser:
        raise PermissionDenied('Chỉ quản trị viên cấp cao được quản lý tài khoản này.')
    if target.pk == actor.pk and (not is_active or role != 'ADMIN'):
        raise ValidationError('Không được tự khóa hoặc hạ vai trò quản trị của chính mình.')
    if target.is_superuser and role != 'ADMIN':
        raise ValidationError('Quản trị viên cấp cao phải giữ vai trò quản trị viên.')
    if is_admin(target) and (not is_active or role != 'ADMIN'):
        others = User.objects.filter(is_active=True).exclude(pk=target.pk)
        if not any(get_assigned_role(user) == 'ADMIN' for user in others.prefetch_related('groups')):
            raise ValidationError('Phải giữ ít nhất một quản trị viên đang hoạt động.')
    before = {'role': get_assigned_role(target), 'is_active': target.is_active}
    if details is not None:
        apply_details(target, details)
    assign_role(target, role)
    target.is_active = is_active
    target.save(update_fields=['is_active'])
    record(action='ACCOUNT_UPDATED', entity=target, actor=actor, before=before,
           after={'role': role, 'is_active': is_active, 'contact_updated': details is not None})
    return target


def apply_details(target, details):
    phone = normalize_phone(details.get('phone'))
    email = details['email'].strip().lower()
    validate_identifiers(details['username'], email, phone, exclude=target.pk)
    parts = details['full_name'].strip().split(' ', 1)
    target.first_name = parts[0]
    target.last_name = parts[1] if len(parts) > 1 else ''
    target.username, target.email = details['username'], email
    target.full_clean(exclude=['password'])
    if target._state.adding:
        target.save()
    else:
        target.save(update_fields=['first_name', 'last_name', 'username', 'email'])
    AccountContact.objects.update_or_create(user=target, defaults={'phone': phone})
    employee = getattr(target, 'employee', None)
    if employee:
        employee.full_name = details['full_name']
        employee.phone = phone or ''
        employee.save(update_fields=['full_name', 'phone'])


def require_account_actor(actor, target=None):
    list(User.objects.select_for_update().order_by('pk'))
    actor = User.objects.get(pk=actor.pk)
    if not is_admin(actor):
        raise PermissionDenied('Chỉ quản trị viên được quản lý tài khoản.')
    if target is not None and target.is_superuser and not actor.is_superuser:
        raise PermissionDenied('Chỉ quản trị viên cấp cao được quản lý tài khoản này.')
    return actor


@transaction.atomic
def create_account(actor, data):
    actor = require_account_actor(actor)
    from django.contrib.auth.password_validation import validate_password
    target = User(username=data['username'], email=data['email'])
    validate_password(data['password1'], target)
    target.set_password(data['password1'])
    target.is_active = data['is_active']
    apply_details(target, data)
    assign_role(target, data['role'])
    record(action='ACCOUNT_CREATED', entity=target, actor=actor,
           after={'role': data['role'], 'is_active': target.is_active})
    return target


@transaction.atomic
def reset_account_password(actor, target_id, password):
    actor = require_account_actor(actor)
    target = User.objects.select_for_update().get(pk=target_id)
    require_account_actor(actor, target)
    from django.contrib.auth.password_validation import validate_password
    validate_password(password, target)
    target.set_password(password)
    target.save(update_fields=['password'])
    record(action='ACCOUNT_PASSWORD_RESET', entity=target, actor=actor)
    return target


@transaction.atomic
def activate_account(actor, target_id, data):
    actor = require_account_actor(actor)
    target = User.objects.select_for_update().get(pk=target_id)
    require_account_actor(actor, target)
    if target.has_usable_password():
        raise ValidationError('Tài khoản đã được kích hoạt. Sử dụng chức năng đặt lại mật khẩu nếu cần.')
    if not data.get('is_active') or not data.get('password1') or data['password1'] != data.get('password2'):
        raise ValidationError('Cần mật khẩu được xác nhận và trạng thái hoạt động để kích hoạt.')
    from django.contrib.auth.password_validation import validate_password
    validate_password(data['password1'], User(username=data['username'], email=data['email']))
    target = update_account(actor, target.pk, data['role'], True, details=data)
    target.set_password(data['password1'])
    target.save(update_fields=['password'])
    record(action='ACCOUNT_ACTIVATED', entity=target, actor=actor,
           after={'role': data['role'], 'existing_user_id': target.pk})
    return target


def has_business_history(target):
    for relation in User._meta.related_objects:
        model = relation.related_model
        if model._meta.app_label == 'customers' and model is not AccountContact:
            if model._default_manager.filter(**{relation.field.attname: target.pk}).exists():
                return True
    return False


@transaction.atomic
def delete_account(actor, target_id):
    actor = require_account_actor(actor)
    target = User.objects.select_for_update().get(pk=target_id)
    require_account_actor(actor, target)
    if actor.pk == target.pk:
        raise ValidationError('Không được tự xóa tài khoản đang đăng nhập.')
    role = get_assigned_role(target)
    # Reuse last-admin and superuser protection even for hard deletion.
    update_account(actor, target.pk, role, False)
    if has_business_history(target):
        record(action='ACCOUNT_DEACTIVATED', entity=target, actor=actor)
        return False
    from django.db.models.deletion import ProtectedError, RestrictedError
    try:
        with transaction.atomic():
            record(action='ACCOUNT_DELETED', entity=target, actor=actor)
            target.delete()
    except (ProtectedError, RestrictedError):
        record(action='ACCOUNT_DEACTIVATED', entity=target, actor=actor)
        return False
    return True


@transaction.atomic
def save_personal_contact(user, *, first_name, last_name, email, phone=None):
    list(User.objects.select_for_update().order_by('pk'))
    target = User.objects.get(pk=user.pk)
    customer = get_assigned_role(target) == 'CUSTOMER'
    existing = getattr(target, 'account_contact', None)
    normalized = normalize_phone(phone) if customer else existing.phone if existing else None
    email = email.strip().lower()
    validate_identifiers(target.username, email, normalized, exclude=target.pk)
    target.first_name, target.last_name, target.email = first_name, last_name, email
    target.save(update_fields=['first_name', 'last_name', 'email'])
    if customer:
        AccountContact.objects.update_or_create(user=target, defaults={'phone': normalized})
    user.first_name, user.last_name, user.email = first_name, last_name, email
    return target
