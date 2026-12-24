"""Booking intervals and table mutations share PostgreSQL row locks.

Lock order: Area rows (pk), table rows, then Booking rows. Area locks serialize
allocation/configuration within this restaurant; no external locks or fake tables.
"""
from .audit_service import with_actor
from datetime import datetime, timedelta
import re
from django.conf import settings
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from .models import Area, RestaurantTable, Booking, BookingItem, MenuItem
from .menu_service import validated_cart_quantities
from decimal import Decimal

BLOCKING_STATUSES = (Booking.Status.PENDING, Booking.Status.CONFIRMED,Booking.Status.PENDING_DEPOSIT)
TRANSITIONS = {
    Booking.Status.PENDING_DEPOSIT:(Booking.Status.CANCELLED,),
    Booking.Status.PENDING: (Booking.Status.CONFIRMED, Booking.Status.CANCELLED),
    Booking.Status.CONFIRMED: (Booking.Status.COMPLETED, Booking.Status.CANCELLED),
    Booking.Status.CANCELLED: (), Booking.Status.COMPLETED: (),
}
NO_TABLE_MESSAGE = 'Không còn bàn phù hợp trong khung giờ đã chọn.'


def booking_window(date, time, *, require_future=True, duration=None):
    start = timezone.make_aware(datetime.combine(date, time), timezone.get_default_timezone())
    if duration is not None and duration not in (60, 90, 120, 150, 180, 210, 240):
        raise ValidationError('Vui lòng chọn thời lượng đặt bàn hợp lệ.')
    duration = settings.DEFAULT_BOOKING_DURATION_MINUTES if duration is None else duration
    if not isinstance(duration, int) or duration <= 0:
        raise ValidationError('Thời lượng đặt bàn phải lớn hơn 0.')
    end = start + timedelta(minutes=duration)
    if require_future and start <= timezone.now():
        raise ValidationError('Vui lòng chọn thời gian đặt bàn trong tương lai.')
    if require_future:
        from .models import RestaurantInfo
        hours = RestaurantInfo.objects.filter(is_active=True).values_list('opening_time', 'closing_time').first()
        if hours and hours[0] != hours[1]:
            opening, closing = hours
            service_date = date - timedelta(days=1) if closing < opening and time < closing else date
            opens = datetime.combine(service_date, opening, start.tzinfo)
            closes = datetime.combine(service_date, closing, start.tzinfo)
            if closing < opening:
                closes += timedelta(days=1)
            if start < opens or end > closes:
                raise ValidationError(f'Vui lòng chọn giờ đặt bàn trong khung {opening:%H:%M}–{closing:%H:%M}, kể cả thời lượng giữ bàn.')
    return start, end


def validate_window(start, end):
    if not start or not end or timezone.is_naive(start) or timezone.is_naive(end) or end <= start:
        raise ValidationError('Khoảng thời gian đặt bàn không hợp lệ.')


def overlapping_bookings(start, end):
    validate_window(start, end)
    return Booking.objects.filter(start_time__lt=end,end_time__gt=start).filter(
        Q(status__in=['PENDING','CONFIRMED'])|Q(status='PENDING_DEPOSIT',deposit__expires_at__gt=timezone.now(),deposit__status__in=['PENDING','FAILED']))


def overlaps(table_id, start, end, exclude_booking=None):
    bookings = bookings_for_table(overlapping_bookings(start, end), table_id)
    if exclude_booking:
        bookings = bookings.exclude(pk=exclude_booking)
    return bookings.exists()


def bookings_for_table(queryset, table_id):
    links = Booking.additional_tables.through.objects.filter(
        booking_id=OuterRef('pk'), restauranttable_id=table_id,
    )
    return queryset.filter(Q(table_id=table_id) | Exists(links))


def held_table_ids(queryset):
    return set(queryset.values_list('table_id', flat=True)) | set(
        Booking.additional_tables.through.objects.filter(booking_id__in=queryset.values('pk'))
        .values_list('restauranttable_id', flat=True)
    )


def lock_booking_tables(booking):
    return {table.pk: table for table in RestaurantTable.objects.select_for_update(of=('self',))
            .select_related('area').filter(pk__in=booking.table_ids()).order_by('pk')}


def table_has_checked_in_group(table_id):
    from .models import Order

    return Order.objects.filter(
        booking__additional_tables__pk=table_id, booking__visit__state='CHECKED_IN',
        status__in=('PENDING', 'CONFIRMED', 'PREPARING', 'COMPLETED'),
    ).exclude(invoice__status='PAID').exists()


def lock_areas():
    # Allocation and every Area/Table editor take these same locks before tables.
    return {area.pk: area for area in Area.objects.select_for_update().order_by('pk')}


def table_eligible(table, area, guests):
    return area.is_active and table.is_active and table.status != RestaurantTable.Status.MAINTENANCE and table.capacity >= guests


def find_available_table(start, end, guests, areas, *, exclude_booking=None, area_id=None, walk_in=False):
    # OCCUPIED describes now, not future reservation availability.
    candidates = RestaurantTable.objects.filter(is_active=True, capacity__gte=guests).exclude(
        status=RestaurantTable.Status.MAINTENANCE).order_by('capacity', 'pk')
    if area_id is not None:candidates=candidates.filter(area_id=area_id)
    for table in candidates.select_for_update():
        area = areas.get(table.area_id)
        if walk_in:
            from .models import Order

            if table.status == RestaurantTable.Status.OCCUPIED or table_has_checked_in_group(table.pk) or Order.objects.filter(
                table=table, status__in=('PENDING', 'CONFIRMED', 'PREPARING'),
            ).exists():
                continue
        if area and table_eligible(table, area, guests) and not overlaps(table.pk, start, end, exclude_booking):
            return table
    raise ValidationError(NO_TABLE_MESSAGE)


@with_actor
@transaction.atomic
def create_booking(*, user, name, phone, date, time, guests, note='', food_cart=None, topping_cart=None, combo_cart=None, promotion_code='', online=False, area=None, preferred_area=None, selected_table=None, selected_tables=(), duration=None, online_request_key=None, desk_actor=None):
    walk_in = user is None
    if walk_in:
        from .rbac import has_capability

        if desk_actor is None or not has_capability(desk_actor, 'customers.convert_bookingwaitlist'):
            raise PermissionDenied
        if online or online_request_key or selected_table or selected_tables:
            raise ValidationError('Khách vãng lai cần được xếp bàn tại quầy.')
    elif not user.is_authenticated or not user.is_active:
        raise ValidationError('Vui lòng đăng nhập tài khoản đang hoạt động.')
    if online_request_key:
        from .business_service import lock_request
        online_request_key = lock_request('online-booking', online_request_key)
        existing = Booking.objects.filter(online_request_key=online_request_key).first()
        if existing:
            if existing.user_id != user.pk:
                raise ValidationError('Mã yêu cầu đã được sử dụng.')
            return existing
    if isinstance(guests, bool) or not isinstance(guests, int) or guests < 1 or guests > (32767 if selected_tables else 20):
        raise ValidationError('Số khách không hợp lệ.')
    if not re.fullmatch(r'\+?[0-9\s().-]{9,20}', phone.strip()):
        raise ValidationError('Vui lòng nhập số điện thoại hợp lệ.')
    start, end = booking_window(date, time, duration=duration)
    areas = lock_areas()
    # Recheck clock after waiting for another request's lock.
    if start <= timezone.now():
        raise ValidationError('Vui lòng chọn thời gian đặt bàn trong tương lai.')
    area=preferred_area if preferred_area is not None else area
    area_id=getattr(area,'pk',None)
    if area is not None and (area_id not in areas or not areas[area_id].is_active):
        raise ValidationError('Khu vực không còn phục vụ.')
    extra_tables = []
    if selected_tables:
        ids = {row.pk for row in selected_tables}
        tables = list(RestaurantTable.objects.select_for_update().filter(pk__in=ids).order_by('pk'))
        unavailable = [row.code for row in tables if row.area_id not in areas
                       or (area_id and row.area_id != area_id)
                       or not table_eligible(row, areas[row.area_id], 1)
                       or overlaps(row.pk, start, end)]
        if unavailable:
            if len(ids) == 1:
                raise ValidationError('Bàn đã chọn không còn phù hợp: %(tables)s.', params={'tables': unavailable[0]})
            raise ValidationError('Bàn không còn khả dụng: %(tables)s.', params={'tables': ', '.join(unavailable)})
        if len(tables) != len(ids) or sum(row.capacity for row in tables) < guests:
            raise ValidationError('Các bàn đã chọn không còn đủ chỗ. Vui lòng kiểm tra lại sơ đồ.')
        table, *extra_tables = tables
    elif selected_table is None:
        table = find_available_table(start, end, guests, areas, area_id=area_id, walk_in=walk_in)
    else:
        table = RestaurantTable.objects.select_for_update().filter(pk=selected_table.pk).first()
        if (not table or table.area_id not in areas or (area_id and table.area_id != area_id)
                or not table_eligible(table, areas[table.area_id], guests)
                or overlaps(table.pk, start, end)):
            raise ValidationError('Bàn đã chọn không còn phù hợp. Vui lòng kiểm tra sơ đồ và chọn lại.')
    needs_deposit=online and settings.BOOKING_DEPOSIT_REQUIRED
    booking = Booking(user=user, name=name, phone=phone.strip(), date=date, time=time, guests=guests, online_request_key=online_request_key,
                      note=note, table=table, status='PENDING_DEPOSIT' if needs_deposit else Booking.Status.CONFIRMED, start_time=start, end_time=end)
    booking.full_clean()
    booking.save()
    if extra_tables:
        booking.additional_tables.add(*extra_tables)
    quantities = validated_cart_quantities({} if food_cart is None else food_cart)
    menus = {item.pk: item for item in MenuItem.objects.select_for_update(of=('self',)).select_related('category').filter(pk__in=quantities).order_by('pk')}
    if len(menus) != len(quantities):
        raise ValidationError('Có món không còn tồn tại. Vui lòng kiểm tra giỏ món.')
    subtotal = Decimal('0')
    for pk, quantity in quantities.items():
        item = menus[pk]
        if not item.is_available or not item.category.is_active:
            raise ValidationError(f'{item.name} đang ngừng phục vụ; vui lòng bỏ món khỏi giỏ.')
        if item.price is None:
            raise ValidationError(f'{item.name} chưa niêm yết giá; vui lòng bỏ món hoặc liên hệ nhà hàng trước khi đặt món.')
        line = BookingItem(booking=booking, menu_item=item, item_name=item.name, quantity=quantity,
                           unit_price=item.price, line_total=item.price * quantity)
        line.full_clean()
        line.save()
        subtotal += line.line_total
    booking.food_subtotal = subtotal
    booking.full_clean()
    booking.save(update_fields=['food_subtotal'])
    if topping_cart or combo_cart:
        from .commerce_service import snapshot_booking_extras
        snapshot_booking_extras(booking,topping_cart or {},combo_cart or {})
    from collections import defaultdict
    from .menu_service import validate_stock_quantities
    preorder_quantities = defaultdict(int)
    for menu_item_id, quantity in booking.preorder_items.values_list('menu_item_id', 'quantity'):
        preorder_quantities[menu_item_id] += quantity
    validate_stock_quantities(preorder_quantities)
    if needs_deposit:
        from .deposit_service import create_deposit
        create_deposit(booking, table_count=1 + len(extra_tables))
    return booking


@with_actor
@transaction.atomic
def transition_booking(booking_id, new_status, *, owner=None, accept_forfeit=False):
    areas = lock_areas()
    snapshot = Booking.objects.get(pk=booking_id)
    tables = lock_booking_tables(snapshot)
    table = tables.get(snapshot.table_id)
    booking = Booking.objects.select_for_update().get(pk=booking_id)
    if owner is not None:
        if not owner.is_authenticated or not owner.is_active or booking.user_id != owner.pk or new_status != Booking.Status.CANCELLED:
            raise PermissionDenied('Bạn chỉ được hủy đặt bàn của mình.')
        if booking.status == Booking.Status.CANCELLED:
            return booking  # A repeated cancellation does not alter the table or history.
    if new_status not in TRANSITIONS.get(booking.status, ()):
        raise ValidationError('Không được chuyển trạng thái Booking như yêu cầu.')
    if new_status == Booking.Status.CANCELLED:
        from .models import BookingVisit, Order
        service_order = Order.objects.select_for_update().filter(booking=booking).first()
        if service_order and (owner is not None or service_order.status != Order.Status.CANCELLED):
            raise ValidationError('Booking đã mở đơn hàng; không thể tự hủy. Vui lòng liên hệ nhà hàng.')
        if owner is not None and BookingVisit.objects.filter(booking=booking, state='CHECKED_IN').exists():
            raise ValidationError('Bạn đã nhận bàn. Vui lòng liên hệ nhà hàng nếu cần thay đổi.')
    if new_status == Booking.Status.CONFIRMED:
        if getattr(booking,'deposit',None) is not None and booking.deposit.status!='SUCCEEDED':
            raise ValidationError('Chưa thể xác nhận booking khi tiền cọc bắt buộc chưa thành công.')
        if booking.start_time is None or booking.end_time is None:
            booking.start_time, booking.end_time = booking_window(booking.date, booking.time)
        validate_window(booking.start_time, booking.end_time)
        if table is None:  # Legacy request: assign safely when administrator confirms it.
            if booking.start_time <= timezone.now():
                raise ValidationError('Yêu cầu cũ đã qua thời gian bắt đầu; hãy hủy yêu cầu.')
            table = find_available_table(booking.start_time, booking.end_time, booking.guests, areas, exclude_booking=booking.pk)
            booking.table = table
            tables = {table.pk: table}
        if sum(row.capacity for row in tables.values()) < booking.guests or any(
            not table_eligible(row, areas[row.area_id], 1) for row in tables.values()
        ):
            raise ValidationError('Bàn hoặc khu vực không phù hợp để xác nhận Booking.')
        if any(overlaps(pk, booking.start_time, booking.end_time, booking.pk) for pk in tables):
            raise ValidationError('Bàn đã có Booking giao nhau trong khung giờ này.')
    booking.status = new_status
    booking.full_clean()
    booking.save(update_fields=['status', 'table', 'start_time', 'end_time'])
    if new_status=='CANCELLED':
        from .models import BookingDeposit
        deposit=BookingDeposit.objects.select_for_update().filter(booking=booking,status__in=['PENDING','FAILED']).first()
        if deposit:
            deposit.status='CANCELLED';deposit.save(update_fields=['status','updated_at'])
            from .audit_service import record
            record(action='DEPOSIT_CANCELLED',entity=deposit,actor=owner,after={'booking_id':booking.pk})
        # Keep the verified payment intact; forfeiture never creates a charge/refund.
        paid=BookingDeposit.objects.select_for_update().filter(booking=booking,status='SUCCEEDED',reconciliation_required=False).first()
        if paid:
            if owner is not None and not accept_forfeit:
                raise ValidationError('Hủy đặt bàn sẽ mất tiền cọc. Cần xác nhận điều kiện hủy.')
            from .audit_service import record
            record(action='DEPOSIT_FORFEITED',entity=paid,actor=owner,after={'booking_id':booking.pk,'amount':str(paid.amount),'reason':'BOOKING_CANCELLED_NO_REFUND'})
        from .booking_advanced_service import notify_floor_changed
        notify_floor_changed()
    if new_status in ('COMPLETED','CANCELLED') and table:
        from .models import BookingVisit, Order
        if BookingVisit.objects.filter(booking=booking,state='CHECKED_IN').exists():
            other_bookings = Booking.objects.filter(
                status='CONFIRMED', end_time__gt=timezone.now(), visit__state='CHECKED_IN',
            ).exclude(pk=booking.pk)
            for candidate in tables.values():
                if (candidate.status == 'OCCUPIED'
                    and not bookings_for_table(other_bookings, candidate.pk).exists()
                    and not Order.objects.filter(table=candidate, status__in=['PENDING','CONFIRMED','PREPARING']).exists()):
                    candidate.status = 'AVAILABLE'
                    candidate.save(update_fields=['status', 'updated_at'])
            from .booking_advanced_service import notify_floor_changed
            notify_floor_changed()
    return booking


@with_actor
@transaction.atomic
def save_area(form):
    lock_areas()
    if form.instance.pk:
        Area.objects.select_for_update().get(pk=form.instance.pk)
    return form.save()


@with_actor
@transaction.atomic
def save_table(form):
    lock_areas()
    if not form.instance.pk and form.cleaned_data['status'] == RestaurantTable.Status.OCCUPIED:
        raise ValidationError('Bàn mới chưa có phiên phục vụ. Hãy chọn Trống hoặc Bảo trì.')
    if form.instance.pk:
        locked_table = RestaurantTable.objects.select_for_update().get(pk=form.instance.pk)
        form.instance.qr_token = locked_table.qr_token
        if (form.cleaned_data['status'] == RestaurantTable.Status.OCCUPIED
                and locked_table.status != RestaurantTable.Status.OCCUPIED):
            raise ValidationError('Trạng thái Đang sử dụng được cập nhật khi mở phiên phục vụ.')
        if not form.cleaned_data['is_active'] or form.cleaned_data['status'] == RestaurantTable.Status.MAINTENANCE:
            ensure_table_can_retire(locked_table)
        elif (form.cleaned_data['area'].pk != locked_table.area_id
              or form.cleaned_data['capacity'] < locked_table.capacity
              or form.cleaned_data['status'] != locked_table.status):
            ensure_table_can_retire(locked_table, action='thay đổi cấu hình')
        # Future bookings cannot become impossible due to reduced capacity/reassigned area.
        future = bookings_for_table(Booking.objects.filter(status__in=BLOCKING_STATUSES, end_time__gt=timezone.now()), form.instance.pk)
        for booking in future.select_related('table').prefetch_related('additional_tables'):
            tables = [booking.table, *booking.additional_tables.all()]
            capacity = sum(
                form.cleaned_data['capacity'] if row.pk == locked_table.pk else row.capacity
                for row in tables
            )
            if capacity < booking.guests:
                raise ValidationError('Sức chứa mới không đủ cho lượt đặt đang giữ chỗ.')
    return form.save()


def ensure_table_can_retire(table, *, action='ngừng sử dụng'):
    from .models import Order, TableServiceRequest

    bookings = bookings_for_table(Booking.objects.all(), table.pk)
    booking = bookings.filter(status__in=BLOCKING_STATUSES).order_by(
        '-date', '-time', '-pk',
    ).first()
    prefix = f'Không thể {action} bàn {table.code} vì'
    if booking:
        raise ValidationError(f'{prefix} bàn đang có đơn đặt bàn #{booking.pk} '
                              f'({booking.get_status_display()}) chưa hoàn tất.')
    order = Order.objects.filter(
        Q(table=table) | Q(booking_id__in=bookings.values('pk')),
    ).exclude(status=Order.Status.CANCELLED).filter(
        Q(status__in=('PENDING', 'CONFIRMED', 'PREPARING')) | ~Q(invoice__status='PAID'),
    ).order_by('pk').first()
    if order:
        raise ValidationError(f'{prefix} đơn hàng #{order.pk} chưa kết thúc hoặc chưa thanh toán.')
    if TableServiceRequest.objects.filter(table=table, status='PENDING').exists():
        raise ValidationError(f'{prefix} bàn có yêu cầu mở phục vụ chưa xử lý.')


@with_actor
@transaction.atomic
def retire_table(pk):
    lock_areas()
    table = RestaurantTable.objects.select_for_update().get(pk=pk)
    ensure_table_can_retire(table)
    table.is_active = False
    table.save(update_fields=['is_active', 'updated_at'])


@with_actor
@transaction.atomic
def delete_table(pk):
    from django.db.models.deletion import ProtectedError, RestrictedError

    lock_areas()
    table = RestaurantTable.objects.select_for_update().get(pk=pk)
    ensure_table_can_retire(table, action='xóa')
    # The many-to-many join can cascade even when other relations are protected.
    has_references = bookings_for_table(Booking.objects.all(), pk).exists() or any(
        relation.related_model._base_manager.filter(**{relation.field.attname: pk}).exists()
        for relation in RestaurantTable._meta.related_objects
        if relation.one_to_many or relation.one_to_one
    )
    if not has_references:
        try:
            with transaction.atomic():
                table.delete()
        except (ProtectedError, RestrictedError):
            pass
        else:
            return True
    retire_table(pk)
    return False


@with_actor
@transaction.atomic
def restore_table(pk):
    areas = lock_areas()
    table = RestaurantTable.objects.select_for_update().get(pk=pk)
    if not areas[table.area_id].is_active:
        raise ValidationError('Hãy kích hoạt khu vực trước khi khôi phục bàn.')
    table.is_active = True
    table.save(update_fields=['is_active', 'updated_at'])
