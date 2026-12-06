"""Allocate existing table assignments using roster and attendance records."""
from collections import Counter
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from .booking_service import lock_areas
from .business_service import lock_request
from .employee_identity import operational_employees
from .models import Attendance, Booking, BookingVisit, Order, RestaurantTable, TableServiceAssignment, WorkSchedule
from .order_service import ACTIVE_ORDER_STATUSES
from .rbac import get_role, has_capability


def enabled():
    return settings.TABLE_SERVICE_AUTO_DISPATCH


def roster(at, *, checked_in=False):
    rows = WorkSchedule.objects.filter(
        employee__in=operational_employees(), employee__position__name__in=settings.TABLE_SERVICE_POSITIONS,
        status='APPROVED', shift__is_active=True, start_at__lte=at, end_at__gt=at,
    ).select_related('employee__user', 'shift').order_by('pk')
    attendance = Attendance.objects.filter(work_schedule_id=OuterRef('pk'), employee_id=OuterRef('employee_id'))
    rows = rows.exclude(Exists(attendance.filter(status__in=['ABSENT', 'LEAVE'])))
    if checked_in:
        rows = rows.filter(Exists(attendance.filter(check_in_time__lte=at, check_out_time__isnull=True,
                                                    status__in=['PRESENT', 'LATE'])))
    return [row for row in rows if get_role(row.employee.user) == 'STAFF'
            and has_capability(row.employee.user, 'customers.change_order')]


def live_assignments(at=None):
    at = at or timezone.now()
    from .table_assignment_service import active_assignments

    attendance = Attendance.objects.filter(work_schedule_id=OuterRef('work_schedule_id'),
        check_in_time__lte=at, check_out_time__isnull=True, status__in=['PRESENT', 'LATE'])
    return active_assignments(at).filter(Exists(attendance), order__status__in=ACTIVE_ORDER_STATUSES,
                                         order__table_id=F('table_id'))


def pick_schedule(candidates, table, assignments, start, end, *, planned=False):
    if not candidates:
        return None
    tables = Counter()
    guests = Counter()
    last = {}
    employee_ids = [row.employee_id for row in candidates]
    for row in assignments.select_related('work_schedule', 'order__booking', 'booking'):
        employee = row.work_schedule.employee_id
        tables[employee] += 1
        booking = row.booking if planned else row.order.booking
        guests[employee] += booking.guests if booking else 0
    history = TableServiceAssignment.objects.filter(work_schedule__employee_id__in=employee_ids)
    if planned:
        history = history.filter(booking__isnull=False, start_at__lt=end, end_at__gt=start)
    for employee, timestamp in history.order_by('created_at').values_list('work_schedule__employee_id', 'created_at'):
        last[employee] = timestamp
    manual = set(TableServiceAssignment.objects.filter(
        order__isnull=True, booking__isnull=True, revoked_at__isnull=True,
        table=table, start_at__lte=start, end_at__gt=start,
    ).values_list('work_schedule_id', flat=True))
    return min(candidates, key=lambda row: (row.pk not in manual, tables[row.employee_id],
                guests[row.employee_id], last[row.employee_id].timestamp() if row.employee_id in last else 0,
                row.employee_id, row.pk))


def _persist(*, table, schedule, start, end, old=None, actor=None, order=None, booking=None):
    from .audit_service import record

    if old:
        old.revoked_at = timezone.now()
        old.save(update_fields=['revoked_at'])
    assignment = TableServiceAssignment.objects.create(
        table=table, work_schedule=schedule, start_at=start, end_at=end, assigned_by=actor, order=order, booking=booking)
    record(actor=actor, action='SERVICE_HANDOVER' if old and order else 'SERVICE_ASSIGNED', entity=assignment,
           before={'assignment_id': old.pk, 'employee_id': old.work_schedule.employee_id} if old else {},
           after={'employee_id': schedule.employee_id, 'order_id': assignment.order_id, 'booking_id': assignment.booking_id})
    return assignment


@transaction.atomic
def dispatch_order(order_id, *, actor=None, schedule_id=None):
    if not enabled():
        return None
    if actor is not None:
        from .table_assignment_service import can_assign
        if not can_assign(actor):
            raise PermissionDenied
    lock_areas()
    snapshot = Order.objects.filter(pk=order_id).values('table_id').first()
    if not snapshot or not snapshot['table_id']:
        return None
    table = RestaurantTable.objects.select_for_update(of=('self',)).select_related('area').get(pk=snapshot['table_id'])
    order = Order.objects.select_for_update(of=('self',)).select_related('booking').get(pk=order_id)
    if (order.table_id != table.pk or order.status not in (Order.Status.CONFIRMED, Order.Status.PREPARING) or not table.is_active
            or not table.area.is_active or table.status == RestaurantTable.Status.MAINTENANCE):
        return None
    if order.booking_id and not BookingVisit.objects.filter(booking=order.booking, state='CHECKED_IN').exists():
        return None
    now = timezone.now()
    old = order.service_assignments.filter(revoked_at__isnull=True).select_related('work_schedule').first()
    if old and actor is None:
        return old  # Keep an open table with its current owner until confirmed handover.
    if live_assignments(now).filter(table=table).exclude(order=order).exists():
        if actor:
            raise ValidationError('Bàn đã có nhân viên phụ trách một phiên khác.')
        return None
    candidates = roster(now, checked_in=True)
    if schedule_id is not None:
        candidates = [row for row in candidates if row.pk == schedule_id]
    planned = (order.booking.service_assignments.filter(revoked_at__isnull=True).first()
               if order.booking_id else None)
    preferred = next((row for row in candidates if planned and row.pk == planned.work_schedule_id), None)
    chosen = preferred or pick_schedule(candidates, table, live_assignments(now).exclude(order=order), now, now)
    if not chosen:
        if actor:
            raise ValidationError('Chưa có nhân viên phục vụ đủ điều kiện trong ca.')
        return None
    if old and chosen.pk == old.work_schedule_id:
        return old
    result = _persist(table=table, order=order, schedule=chosen, start=now, end=chosen.end_at, old=old, actor=actor)
    from .realtime import notify_order_changed
    notify_order_changed(order.pk)
    return result


@transaction.atomic
def plan_booking(booking_id, *, actor=None, schedule_id=None):
    if not enabled():
        return
    if actor is not None:
        from .table_assignment_service import can_assign
        if not can_assign(actor):
            raise PermissionDenied
    lock_areas()
    booking = Booking.objects.select_for_update(of=('self',)).select_related('table__area', 'deposit').filter(pk=booking_id).first()
    if not booking:
        return
    now = timezone.now()
    old = booking.service_assignments.filter(revoked_at__isnull=True).select_related('work_schedule').first()
    arriving = BookingVisit.objects.filter(booking=booking, state='CHECKED_IN').exists()
    deposit = getattr(booking, 'deposit', None)
    valid = (booking.status == Booking.Status.CONFIRMED and booking.table_id and booking.start_time
             and booking.end_time and booking.end_time > now and booking.table.is_active and booking.table.area.is_active
             and booking.table.status != RestaurantTable.Status.MAINTENANCE
             and (deposit is None or (deposit.status == 'SUCCEEDED' and not deposit.reconciliation_required)))
    if actor and (not valid or arriving or booking.start_time <= now):
        raise ValidationError('Chỉ điều chỉnh phân công dự kiến của đặt bàn chưa đến.')
    if valid and arriving:
        service_order = Order.objects.filter(booking=booking, status__in=ACTIVE_ORDER_STATUSES).first()
        if service_order:
            return dispatch_order(service_order.pk)
    candidates = roster(now if arriving else booking.start_time, checked_in=arriving) if valid else []
    if actor:
        candidates = [row for row in candidates if row.pk == schedule_id]
        if not candidates:
            raise ValidationError('Nhân viên này chưa đủ điều kiện trong ca khách đến.')
    if old and old.table_id == booking.table_id and any(row.pk == old.work_schedule_id for row in candidates):
        return old
    if valid and not arriving and old and old.assigned_by_id and not actor:
        return old  # A manager can explicitly replace an invalid manual forecast.
    if old and not candidates:
        old.revoked_at = now
        old.save(update_fields=['revoked_at'])
        from .booking_advanced_service import notify_floor_changed
        notify_floor_changed()
    if not candidates:
        return
    start = now if arriving else booking.start_time
    overlaps = TableServiceAssignment.objects.filter(booking__status=Booking.Status.CONFIRMED,
        booking__start_time__lt=booking.end_time, booking__end_time__gt=booking.start_time,
        revoked_at__isnull=True).exclude(booking=booking)
    chosen = pick_schedule(candidates, booking.table, live_assignments(now) if arriving else overlaps,
                           start, booking.end_time, planned=not arriving)
    assignment = _persist(table=booking.table, booking=booking, schedule=chosen, start=start,
                          end=min(chosen.end_at, booking.end_time), old=old, actor=actor)
    from .booking_advanced_service import notify_floor_changed
    notify_floor_changed()
    return assignment


def reconcile_schedule(schedule_id, *, attendance=False):
    schedule = WorkSchedule.objects.get(pk=schedule_id)
    bookings = Booking.objects.filter(status=Booking.Status.CONFIRMED,
        start_time__gte=schedule.start_at, start_time__lt=schedule.end_at, end_time__gt=timezone.now())
    for pk in bookings.order_by('start_time', 'pk').values_list('pk', flat=True):
        plan_booking(pk)
    if attendance:
        from .realtime import notify_order_changed
        for pk in Order.objects.filter(table__isnull=False, status__in=[Order.Status.CONFIRMED, Order.Status.PREPARING],
                                        service_assignments__isnull=True).order_by('created_at', 'pk').values_list('pk', flat=True):
            dispatch_order(pk)
        for pk in Order.objects.filter(status__in=ACTIVE_ORDER_STATUSES, service_assignments__work_schedule=schedule,
                                       service_assignments__revoked_at__isnull=True).values_list('pk', flat=True):
            notify_order_changed(pk)


def current_assignee(order):
    if not enabled():
        return None
    assignment = live_assignments().filter(order=order).select_related('work_schedule__employee').first()
    if assignment and any(row.pk == assignment.work_schedule_id for row in roster(timezone.now(), checked_in=True)):
        return assignment.work_schedule.employee
    return None


def booking_assignee(booking):
    if not enabled() or booking.status != Booking.Status.CONFIRMED:
        return None
    order = getattr(booking, 'service_order', None)
    if order:
        return current_assignee(order)
    row = booking.service_assignments.filter(revoked_at__isnull=True, table_id=booking.table_id).select_related(
        'work_schedule__employee').first()
    if row and booking.start_time and any(candidate.pk == row.work_schedule_id for candidate in roster(booking.start_time)):
        return row.work_schedule.employee
    return None


@transaction.atomic
def send_support_request(order_id, *, customer, payment=False):
    from .chat_service import create_conversation, send_message
    from .models import Message

    if not enabled() or get_role(customer) != 'CUSTOMER':
        raise PermissionDenied
    lock_areas()
    order = Order.objects.select_for_update(of=('self',)).select_related('table').filter(
        pk=order_id, customer=customer, table__isnull=False, status__in=ACTIVE_ORDER_STATUSES).first()
    if not order or not order.table_qr_submissions.exists():
        raise PermissionDenied
    subject = 'Yêu cầu thanh toán' if payment else 'Gọi nhân viên hỗ trợ'
    content = f'{subject} · Bàn {order.table.code} · Đơn {order.order_number}'
    key = uuid.uuid5(uuid.NAMESPACE_URL, f'restaurant-support:{order.pk}:{int(payment)}')
    lock_request('order-support', key)
    if Message.objects.filter(sender=customer, content=content,
                              created_at__gte=timezone.now() - timezone.timedelta(minutes=2)).exists():
        return
    employee = current_assignee(order)
    recipient = employee.user_id if employee else next((user.pk for user in get_user_model().objects.filter(
        is_active=True).filter(Q(is_superuser=True) | Q(groups__name__in=['MANAGER', 'ADMIN'])).distinct().order_by('pk')
        if get_role(user) in ('MANAGER', 'ADMIN')), None)
    if recipient is None:
        raise ValidationError('Chưa có nhân viên trực nhận yêu cầu. Vui lòng liên hệ tại quầy.')
    conversation = create_conversation(actor=customer, recipient_id=recipient)
    send_message(actor=customer, conversation_id=conversation.pk, content=content, request_key=uuid.uuid4())
    from .realtime import notify_order_changed
    notify_order_changed(order.pk)
