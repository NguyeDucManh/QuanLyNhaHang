from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import render, redirect
from django.db.models import Prefetch
from django.utils import timezone
from .models import Booking, Order, RestaurantTable, WorkSchedule, TableServiceAssignment
from .order_service import ACTIVE_ORDER_STATUSES
from . import service_dispatch
from .table_assignment_service import enabled, can_assign, active_assignments, assign_table
from .employee_identity import operational_employees


class AssignmentForm(forms.Form):
    table=forms.ModelChoiceField(queryset=RestaurantTable.objects.none(),label='Bàn')
    schedule=forms.ModelChoiceField(queryset=WorkSchedule.objects.none(),label='Nhân viên · Ca đã duyệt')
    start_at=forms.DateTimeField(required=False,label='Bắt đầu (bỏ trống: bây giờ/đầu ca)',widget=forms.DateTimeInput(attrs={'type':'datetime-local'}))
    end_at=forms.DateTimeField(required=False,label='Kết thúc (bỏ trống: cuối ca)',widget=forms.DateTimeInput(attrs={'type':'datetime-local'}))
    replace=forms.BooleanField(required=False,label='Thay thế phân công trùng từ thời điểm bắt đầu mới; không tự khôi phục phân công cũ')

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['table'].queryset=RestaurantTable.objects.select_related('area').filter(is_active=True,area__is_active=True).exclude(status='MAINTENANCE').order_by('area__name','code')
        self.fields['schedule'].queryset=WorkSchedule.objects.select_related('employee','shift').filter(status='APPROVED',shift__is_active=True,end_at__gt=timezone.now(),employee__in=operational_employees()).order_by('start_at','employee__full_name')
        self.fields['schedule'].label_from_instance=lambda s:f'{s.employee.full_name} · {s.shift.name} · {timezone.localtime(s.start_at):%d/%m/%Y %H:%M}–{timezone.localtime(s.end_at):%H:%M}'


@login_required
def assignments(request):
    if not can_assign(request.user):raise PermissionDenied
    now = timezone.now()
    dispatch = service_dispatch.enabled()
    candidates = service_dispatch.roster(now, checked_in=True) if dispatch else []
    if dispatch and request.method == 'POST' and request.POST.get('intent') == 'plan':
        try:
            booking_id = int(request.POST['booking'])
            schedule_id = int(request.POST['schedule'])
            if not service_dispatch.plan_booking(booking_id, actor=request.user, schedule_id=schedule_id):
                raise ValidationError('Không tìm thấy đặt bàn cần phân công.')
        except (ValueError, KeyError):
            messages.error(request, 'Thông tin phân công dự kiến chưa hợp lệ.')
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            messages.success(request, 'Đã lưu nhân viên phục vụ dự kiến.')
        return redirect('table_assignments')
    if dispatch and request.method == 'POST' and request.POST.get('intent') == 'dispatch':
        try:
            order_id = int(request.POST['order'])
            schedule_id = int(request.POST['schedule']) if request.POST.get('schedule') else None
            if not service_dispatch.dispatch_order(order_id, actor=request.user, schedule_id=schedule_id):
                raise ValidationError('Phiên phục vụ đã đổi hoặc đã kết thúc.')
        except (ValueError, KeyError):
            messages.error(request, 'Thông tin phân công chưa hợp lệ.')
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            messages.success(request, 'Đã lưu phân công phục vụ.')
        return redirect('table_assignments')
    form=AssignmentForm(request.POST if request.method=='POST' else None) if enabled() else None
    if request.method=='POST' and form and form.is_valid():
        data=form.cleaned_data
        try:assign_table(actor=request.user,table_id=data['table'].pk,schedule_id=data['schedule'].pk,start_at=data['start_at'],end_at=data['end_at'],replace=data['replace'])
        except ValidationError as error:form.add_error(None,error)
        else:
            if dispatch:
                service_dispatch.reconcile_schedule(data['schedule'].pk)
            messages.success(request,'Đã lưu phân công và nhật ký.');return redirect('table_assignments')
    current={a.table_id:a for a in active_assignments().select_related('work_schedule__employee','work_schedule__shift')} if enabled() else {}
    tables=list(RestaurantTable.objects.select_related('area').order_by('area__name','code'))
    for table in tables:table.service_assignment=current.get(table.pk)
    history=list(TableServiceAssignment.objects.select_related('table__area','work_schedule__employee','work_schedule__shift','assigned_by').order_by('-created_at','-pk')[:100]) if enabled() or dispatch else []
    dispatch_data = {}
    if dispatch:
        current_rows = TableServiceAssignment.objects.filter(revoked_at__isnull=True).select_related('work_schedule__employee', 'work_schedule__shift')
        related = Prefetch('service_assignments', queryset=current_rows, to_attr='dispatch_rows')
        orders = list(Order.objects.filter(table__isnull=False, status__in=ACTIVE_ORDER_STATUSES)
                      .select_related('table__area', 'customer', 'booking').prefetch_related(related).order_by('created_at'))
        eligible = {row.pk for row in candidates}
        for order in orders:
            order.dispatch_owner = next(iter(order.dispatch_rows), None)
            order.dispatch_handover = bool(order.dispatch_owner and (
                order.dispatch_owner.work_schedule_id not in eligible or order.dispatch_owner.table_id != order.table_id))
        bookings = Booking.objects.filter(status=Booking.Status.CONFIRMED, start_time__gt=now).select_related(
            'table__area').prefetch_related(related).order_by('start_time')
        date_filter = forms.DateField(required=False)
        try:
            day = date_filter.clean(request.GET.get('day'))
        except ValidationError:
            day = None
        if day:
            bookings = bookings.filter(start_time__date=day)
        if request.GET.get('area', '').isdigit():
            bookings = bookings.filter(table__area_id=int(request.GET['area']))
        if request.GET.get('employee', '').isdigit():
            bookings = bookings.filter(service_assignments__in=current_rows.filter(work_schedule__employee_id=int(request.GET['employee'])))
        if request.GET.get('shift', '').isdigit():
            bookings = bookings.filter(service_assignments__in=current_rows.filter(work_schedule__shift_id=int(request.GET['shift'])))
        if request.GET.get('state') == 'waiting':
            bookings = bookings.exclude(service_assignments__in=current_rows)
        elif request.GET.get('state') == 'assigned':
            bookings = bookings.filter(service_assignments__in=current_rows)
        for row in candidates:
            row.dispatch_tables = [order.table.code for order in orders if not order.dispatch_handover and order.dispatch_owner
                                   and order.dispatch_owner.work_schedule.employee_id == row.employee_id]
            row.dispatch_guests = sum(order.booking.guests for order in orders if order.booking_id and order.table.code in row.dispatch_tables)
        future = list(bookings.distinct()[:100])
        roster_by_time = {}
        for booking in future:
            if booking.start_time not in roster_by_time:
                roster_by_time[booking.start_time] = service_dispatch.roster(booking.start_time)
            booking.dispatch_choices = roster_by_time[booking.start_time]
            booking.dispatch_invalid = bool(booking.dispatch_rows and not any(
                row.pk == booking.dispatch_rows[0].work_schedule_id for row in booking.dispatch_choices))
        dispatch_data = {'dispatch_orders': orders, 'dispatch_bookings': future, 'dispatch_candidates': candidates,
                         'dispatch_roster': service_dispatch.roster(now),
                         'dispatch_waiting': sum(order.dispatch_owner is None for order in orders),
                         'dispatch_handover': sum(order.dispatch_handover for order in orders)}
    template = 'admin/restaurant/_service_dispatch.html' if dispatch and request.headers.get('X-Realtime-Partial') == '1' else 'admin/restaurant/table_assignments.html'
    response = render(request, template, {'form':form,'assignment_tables':tables,'assignment_history':history,
                      'service_dispatch_enabled':dispatch,'assignments_enabled':enabled(),'admin_page':'tables', **dispatch_data},
                      status=400 if request.method=='POST' else 200)
    response['Cache-Control'] = 'no-store'
    return response
