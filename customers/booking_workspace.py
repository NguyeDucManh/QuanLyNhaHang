"""Bounded presentation queries; reservation allocation stays in booking_service."""
from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET
from .forms import BookingForm
from .models import Booking, BookingVisit, Order, RestaurantTable
from .booking_service import booking_window, overlapping_bookings


def current_floor():
    from .order_service import ACTIVE_ORDER_STATUSES

    now = timezone.now()
    reserved = set(overlapping_bookings(now, now + timezone.timedelta(microseconds=1))
                   .values_list('table_id', flat=True))
    serving = set(Order.objects.filter(table_id__isnull=False, status__in=ACTIVE_ORDER_STATUSES)
                  .filter(Q(booking__isnull=True) | Q(booking__start_time__lte=now, booking__end_time__gt=now))
                  .values_list('table_id', flat=True))
    serving.update(BookingVisit.objects.filter(state='CHECKED_IN', booking__status='CONFIRMED',
                                               booking__end_time__gt=now).values_list('booking__table_id', flat=True))
    return serving, reserved


def table_state(table, serving, reserved=()):
    if not table.is_active or not table.area.is_active or table.status == RestaurantTable.Status.MAINTENANCE:
        return 'maintenance'
    if table.pk in serving or table.status == RestaurantTable.Status.OCCUPIED:
        return 'serving'
    return 'reserved' if table.pk in reserved else 'available'


def dine_in_floor():
    from django.conf import settings
    from django.urls import reverse
    from .table_qr import qr_origin

    labels = {'available': 'Còn trống', 'reserved': 'Đã đặt', 'serving': 'Đang phục vụ',
              'maintenance': 'Tạm ngừng'}
    counts = dict.fromkeys(labels, 0)
    groups = {}
    serving, reserved = current_floor()
    origin = qr_origin()
    show_qr = settings.TABLE_QR_PUBLIC_FLOOR and bool(origin)
    for table in RestaurantTable.objects.select_related('area').order_by('area_id', 'code'):
        state = table_state(table, serving, reserved)
        counts[state] += 1
        area = groups.setdefault(table.area_id, {'id': table.area_id, 'name': table.area.name, 'tables': []})
        area['tables'].append({'code': table.code, 'capacity': table.capacity,
                               'chairs': range(table.capacity), 'state': state, 'label': labels[state],
                               'qr_image': reverse('table_qr_floor_png', args=[table.pk])
                               if show_qr and table.qr_token and state != 'maintenance' else ''})
    return {'floor_areas': groups.values(), 'floor_counts': [(key, label, counts[key]) for key, label in labels.items()],
            'floor_total': sum(counts.values()), 'qr_origin': origin, 'public_qr_enabled': settings.TABLE_QR_PUBLIC_FLOOR,
            'verify_qr_tunnel': show_qr and bool(settings.TUNNEL_HOST)}

class ManagerBookingForm(BookingForm):
    customer=forms.ModelChoiceField(queryset=get_user_model().objects.none(),required=False,label='Tài khoản khách (tùy chọn)')
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['customer'].queryset=get_user_model().objects.filter(is_active=True,groups__name='CUSTOMER').distinct().order_by('username')
        self.fields['customer'].empty_label='Khách đến trực tiếp'

def booking_panel(request,queryset,*,customer=False):
    tab=request.GET.get('tab','today' if not customer else 'upcoming')
    valid={'today','upcoming','history','cancelled','completed'}
    if tab not in valid:tab='today' if not customer else 'upcoming'
    today=timezone.localdate()
    queryset=queryset.select_related('user','table__area','service_order__invoice','deposit').prefetch_related('preorder_items', 'service_order__invoice__payments')
    if tab=='today':queryset=queryset.filter(date=today)
    elif tab=='upcoming':queryset=queryset.filter(date__gte=today,status__in=['PENDING','CONFIRMED','PENDING_DEPOSIT'])
    elif tab=='cancelled':queryset=queryset.filter(status='CANCELLED')
    elif tab=='completed':queryset=queryset.filter(status='COMPLETED')
    elif not customer:queryset=queryset.filter(Q(end_time__lte=timezone.now())|Q(status__in=['CANCELLED','COMPLETED']))
    status=request.GET.get('status','');query=request.GET.get('q','').strip()[:100]
    if status in Booking.Status.values:queryset=queryset.filter(status=status)
    if query:queryset=queryset.filter(Q(name__icontains=query)|Q(phone__icontains=query))
    for key,lookup in [('from','date__gte'),('to','date__lte')]:
        try:
            value=forms.DateField().clean(request.GET.get(key))
            if value:queryset=queryset.filter(**{lookup:value})
        except ValidationError:pass
    pagination=Paginator(queryset.order_by('date','time','pk') if tab in {'today','upcoming'} else queryset.order_by('-date','-time','-pk'),15).get_page(request.GET.get('page'))
    from .booking_service import TRANSITIONS
    rows=[{'booking':b,'transitions':[(s,Booking.Status(s).label) for s in TRANSITIONS.get(b.status,())]} for b in pagination]
    tabs=[('upcoming','Sắp tới'),('completed','Đã hoàn thành'),('cancelled','Đã hủy'),('history','Lịch sử')] if customer else [('today','Hôm nay'),('upcoming','Sắp tới'),('history','Lịch sử'),('cancelled','Đã hủy')]
    return {'booking_tab':tab,'booking_tabs':tabs,'workspace_rows':rows,'booking_pagination':pagination,'booking_query':query,'booking_status':status,'booking_statuses':Booking.Status.choices}

@require_GET
def availability(request):
    try:
        fields=BookingForm().fields
        has_slot = all(request.GET.get(field) for field in ('date', 'time', 'guests'))
        guests = None
        reserved = set()
        if has_slot:
            date = fields['date'].clean(request.GET['date'])
            time = fields['time'].clean(request.GET['time'])
            guests = fields['guests'].clean(request.GET['guests'])
            if not 1 <= guests <= 20:
                raise ValidationError('Chọn từ 1 đến 20 khách.')
            start, end = booking_window(date, time)
            reserved = set(overlapping_bookings(start, end).values_list('table_id', flat=True))
        area=fields['preferred_area'].clean(request.GET.get('preferred_area'))
        serving, _ = current_floor()
        tables = RestaurantTable.objects.select_related('area').order_by('area__name', 'code')
        if area:
            tables = tables.filter(area=area)
        rows = []
        for table in tables:
            disabled = not table.is_active or not table.area.is_active or table.status == RestaurantTable.Status.MAINTENANCE
            slot = 'maintenance' if disabled else 'reserved' if table.pk in reserved else 'available'
            current = table_state(table, serving)
            rows.append({'id': table.pk, 'area': table.area.name, 'code': table.code,
                         'capacity': table.capacity, 'slot': slot if has_slot else current, 'current': current,
                         'selectable': has_slot and slot == 'available' and table.capacity >= guests})
        available = any(row['selectable'] for row in rows)
        response = JsonResponse({'available': available, 'tables': rows, 'message':
            'Chọn ngày, giờ và số khách để đặt bàn.' if not has_slot else
            'Chọn một bàn còn trống trong khung giờ này.' if available else 'Không còn bàn phù hợp trong khung giờ đã chọn.'})
        response['Cache-Control'] = 'no-store'
        return response
    except ValidationError as error:return JsonResponse({'available':False,'message':' '.join(error.messages)},status=400)
