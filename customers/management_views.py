"""Server-rendered Admin Area/Table/Booking pages using the existing Admin shell."""
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from .rbac import capability_required, has_capability
from .models import Area, RestaurantTable, Booking
from .forms import AreaForm, RestaurantTableForm
from .booking_service import save_area, save_table, transition_booking, TRANSITIONS


def page_context(request, queryset):
    return Paginator(queryset, 30).get_page(request.GET.get('page'))


@capability_required('customers.view_area')
def areas(request):
    query = request.GET.get('q', '').strip()
    rows = Area.objects.filter(name__icontains=query)
    return render(request, 'admin/restaurant/areas.html', {
        'pagination': page_context(request, rows), 'query': query, 'admin_page': 'areas',
        'can_add': has_capability(request.user, 'customers.add_area'),
        'can_change': has_capability(request.user, 'customers.change_area'),
    })


@capability_required('customers.view_restauranttable')
def tables(request):
    query = request.GET.get('q', '').strip()
    rows = RestaurantTable.objects.select_related('area').filter(code__icontains=query)
    return render(request, 'admin/restaurant/tables.html', {
        'pagination': page_context(request, rows), 'query': query, 'admin_page': 'tables',
        'can_add': has_capability(request.user, 'customers.add_restauranttable'),
        'can_change': has_capability(request.user, 'customers.change_restauranttable'),
        'can_manage_table_qr': has_capability(request.user, 'customers.change_restauranttable'),
    })


def edit_resource(request, *, model, form_class, save, pk, permission, page, title, destination):
    if not has_capability(request.user, permission):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied('Bạn chưa có quyền thay đổi dữ liệu này.')
    obj = get_object_or_404(model, pk=pk) if pk is not None else None
    form = form_class(request.POST if request.method == 'POST' else None, instance=obj)
    if request.method == 'POST' and form.is_valid():
        try:
            save(form)
        except ValidationError as exc:
            form.add_error(None, exc)
        except IntegrityError:
            form.add_error(None, 'Tên hoặc mã đã tồn tại. Vui lòng kiểm tra lại.')
        else:
            messages.success(request, 'Đã lưu thay đổi.')
            return redirect(destination)
    return render(request, 'admin/restaurant/resource-form.html', {
        'form': form, 'object': obj, 'title': title, 'admin_page': page, 'back_url_name': destination,
    })


@capability_required('customers.add_area')
def area_add(request):
    return edit_resource(request, model=Area, form_class=AreaForm, save=save_area, pk=None,
                         permission='customers.add_area', page='areas', title='Thêm khu vực', destination='admin_areas')


@capability_required('customers.change_area')
def area_edit(request, pk):
    return edit_resource(request, model=Area, form_class=AreaForm, save=save_area, pk=pk,
                         permission='customers.change_area', page='areas', title='Sửa khu vực', destination='admin_areas')


@capability_required('customers.add_restauranttable')
def table_add(request):
    return edit_resource(request, model=RestaurantTable, form_class=RestaurantTableForm, save=save_table, pk=None,
                         permission='customers.add_restauranttable', page='tables', title='Thêm bàn', destination='admin_tables')


@capability_required('customers.change_restauranttable')
def table_edit(request, pk):
    return edit_resource(request, model=RestaurantTable, form_class=RestaurantTableForm, save=save_table, pk=pk,
                         permission='customers.change_restauranttable', page='tables', title='Sửa bàn', destination='admin_tables')


@capability_required('customers.view_booking')
def bookings(request):
    from .booking_workspace import ManagerBookingForm,booking_panel
    from .booking_service import create_booking
    from django.utils import timezone
    from django.core.exceptions import PermissionDenied
    can_add=has_capability(request.user,'customers.add_booking')
    form=ManagerBookingForm(request.POST if request.method=='POST' else None)
    if request.method=='POST':
        if not can_add:raise PermissionDenied
        if form.is_valid():
            data=form.cleaned_data.copy();customer=data.pop('customer') or request.user
            try:create_booking(user=customer,**data)
            except ValidationError as error:form.add_error(None,error)
            else:
                messages.success(request,'Đã tạo đặt bàn và tự gán bàn phù hợp.')
                return redirect('admin_bookings')
    panel=booking_panel(request,Booking.objects.all())
    upcoming=Booking.objects.select_related('user','table__area','service_order').filter(date__gt=timezone.localdate(),status__in=['PENDING','CONFIRMED','PENDING_DEPOSIT']).order_by('date','time')[:5]
    return render(request,'admin/restaurant/bookings.html',{
        **panel,'form':form,'can_add':can_add,'workspace_future':[{'booking':b,'transitions':[]} for b in upcoming],
        'rows':panel['workspace_rows'],'pagination':panel['booking_pagination'],'statuses':Booking.Status.choices,
        'status':request.GET.get('status',''),'admin_page':'bookings','can_change':has_capability(request.user,'customers.change_booking'),
        'can_open_order':has_capability(request.user,'customers.add_order') and has_capability(request.user,'customers.add_orderitem'),
        'can_view_order':has_capability(request.user,'customers.view_order')})


@capability_required('customers.view_booking')
def booking_monitor(request):
    from collections import defaultdict
    from datetime import datetime, time, timedelta
    from django.utils import timezone
    from django.utils.dateparse import parse_date, parse_time
    from .models import Order, TableServiceAssignment

    today = timezone.localdate()
    try:
        day = parse_date(request.GET.get('date', '')) or today
    except ValueError:
        day = today
    try:
        start = timezone.make_aware(datetime.combine(day, time.min))
        end = start + timedelta(days=1)
    except OverflowError:
        start = timezone.make_aware(datetime.combine(today, time.min))
        end = start + timedelta(days=1)
        day = today
    selected_area = request.GET.get('area', '')
    area_rows = Area.objects.filter(is_active=True).order_by('name')
    filters = {'table__area_id': int(selected_area)} if selected_area.isascii() and selected_area.isdecimal() and len(selected_area) <= 18 else {}
    rows = list(Booking.objects.filter(start_time__lt=end, end_time__gt=start, **filters).select_related(
        'table', 'deposit', 'user', 'service_order', 'visit',
    ).prefetch_related('service_assignments__work_schedule__employee').order_by('start_time', 'pk'))
    by_table = defaultdict(list)
    now = timezone.now()
    try:
        selected_time = parse_time(request.GET.get('time', '')) or (timezone.localtime().time() if day == today else time(18))
    except ValueError:
        selected_time = time(18)
    at = timezone.make_aware(datetime.combine(day, selected_time))
    show_orders = has_capability(request.user, 'customers.view_order')
    show_items = show_orders and has_capability(request.user, 'customers.view_orderitem')
    show_invoices = show_orders and has_capability(request.user, 'customers.view_invoice')
    orders_by_table = defaultdict(list)
    if day == today and show_orders:
        orders = Order.objects.filter(
            order_type=Order.Type.DINE_IN,
            status__in=[Order.Status.PENDING, Order.Status.CONFIRMED, Order.Status.PREPARING],
            **filters,
        ).select_related('customer', 'booking__visit')
        if show_invoices:
            orders = orders.select_related('invoice')
        if show_items:
            orders = orders.prefetch_related('items')
        orders = list(orders)
        assignments = TableServiceAssignment.objects.filter(
            table_id__in={order.table_id for order in orders},
            revoked_at__isnull=True, start_at__lte=now, end_at__gt=now,
        ).select_related('work_schedule__employee').order_by('-start_at', '-pk')
        by_context = {}
        for assignment in assignments:
            by_context.setdefault((assignment.table_id, assignment.order_id, assignment.booking_id),
                                  assignment.work_schedule.employee)
        for order in orders:
            order.monitor_assignee = (
                by_context.get((order.table_id, order.pk, None))
                or by_context.get((order.table_id, None, order.booking_id))
                or by_context.get((order.table_id, None, None))
            )
            visit = getattr(order.booking, 'visit', None)
            order.monitor_started = visit.occurred_at if visit and visit.state == 'CHECKED_IN' else order.created_at
            orders_by_table[order.table_id].append(order)
    for booking in rows:
        booking.monitor_assignment = next((row for row in booking.service_assignments.all() if row.revoked_at is None), None)
        booking.monitor_assignee = booking.monitor_assignment.work_schedule.employee if booking.monitor_assignment else None
        deposit = getattr(booking, 'deposit', None)
        booking.monitor_expired = bool(booking.status == 'PENDING_DEPOSIT' and deposit and deposit.expires_at <= now)
        by_table[booking.table_id].append(booking)
    areas = defaultdict(list)
    tables = RestaurantTable.objects.filter(is_active=True, area__is_active=True).select_related('area')
    if filters:
        tables = tables.filter(area_id=filters['table__area_id'])
    state_counts = defaultdict(int)
    for table in tables.order_by('area__name', 'code'):
        reservations = by_table[table.pk]
        slot = [row for row in reservations if row.start_time <= at < row.end_time and
                (row.status in ('PENDING','CONFIRMED') or
                 (row.status == 'PENDING_DEPOSIT' and not row.monitor_expired and getattr(row, 'deposit', None)))]
        state, label = 'open', 'Trống'
        if table.status == 'MAINTENANCE':
            state, label = 'maintenance', 'Bảo trì'
        elif len(slot) > 1:
            state, label = 'conflict', 'Xung đột'
        elif orders_by_table[table.pk] or (day == today and table.status == 'OCCUPIED'):
            state, label = 'occupied', 'Đang phục vụ'
        elif slot:
            state, label = ('held', 'Chờ cọc') if slot[0].status == 'PENDING_DEPOSIT' else ('reserved', 'Có đặt bàn')
        state_counts[state] += 1
        areas[table.area.name].append((table, reservations, state, label, orders_by_table[table.pk]))
    template = ('admin/restaurant/_booking_monitor_content.html' if request.headers.get('X-Realtime-Partial') == '1'
                else 'admin/restaurant/booking_monitor.html')
    response = render(request, template, {
        'admin_page': 'booking-monitor', 'day': day, 'today': today, 'tomorrow': today + timedelta(days=1),
        'areas': dict(areas), 'timeline': rows,
        'area_rows': area_rows, 'selected_area': selected_area, 'selected_time': selected_time,
        'table_total': sum(state_counts.values()), 'table_booked': sum(bool(item[1]) for group in areas.values() for item in group),
        'table_free': state_counts['open'], 'table_occupied': state_counts['occupied'],
        'table_held': state_counts['held'] + state_counts['reserved'],
        'show_deposit': has_capability(request.user, 'customers.view_bookingdeposit'),
        'show_orders': show_orders, 'show_items': show_items, 'show_invoices': show_invoices,
        'show_history': has_capability(request.user, 'customers.view_restauranttable'),
        'unassigned': sum(row.status == 'CONFIRMED' and not row.monitor_assignment for row in rows),
        'confirmed': sum(row.status == 'CONFIRMED' for row in rows),
        'awaiting_deposit': sum(row.status == 'PENDING_DEPOSIT' and not row.monitor_expired for row in rows),
        'expired_deposits': sum(row.monitor_expired for row in rows),
    })
    response['Cache-Control'] = 'private, no-store'
    response['Vary'] = 'Cookie, X-Realtime-Partial'
    return response


@capability_required('customers.view_booking')
def booking_detail(request, pk):
    booking = get_object_or_404(Booking.objects.select_related('user','table__area','service_order').prefetch_related('preorder_items'), pk=pk)
    return render(request, 'admin/restaurant/booking-detail.html', {'booking':booking,'admin_page':'bookings',
        'can_open_order':has_capability(request.user,'customers.add_order') and has_capability(request.user,'customers.add_orderitem'),
        'can_view_order':has_capability(request.user,'customers.view_order')})


@capability_required('customers.change_booking')
@require_POST
def booking_status(request, pk):
    get_object_or_404(Booking, pk=pk)
    try:
        transition_booking(pk, request.POST.get('status', ''))
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
    else:
        messages.success(request, 'Đã cập nhật trạng thái đặt bàn.')
    return redirect('admin_bookings')
