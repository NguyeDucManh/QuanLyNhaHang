"""Read-only staff presentation queries, always scoped to the signed-in user."""
from datetime import date,timedelta
from calendar import monthrange
from decimal import Decimal
from django.db.models import Exists,OuterRef,Q,Count,Sum,F,DurationField
from django.utils import timezone
from django.urls import reverse
from .models import Employee,FaceEmbedding,WorkSchedule,Attendance,Payroll,Message,ConversationParticipant,Order,OrderItem
from .rbac import get_role,has_capability,scope_service_orders

def identity(request):
    if not hasattr(request,'_portal_employee'):
        request._portal_employee=Employee.objects.filter(user=request.user).select_related('position','user','face_profile').annotate(has_face=Exists(FaceEmbedding.objects.filter(profile__employee_id=OuterRef('pk')))).first()
    return request._portal_employee

def unread_counts(user):
    participation=ConversationParticipant.objects.filter(user=user,conversation_id=OuterRef('conversation_id')).filter(Q(last_read_at__isnull=True)|Q(last_read_at__lt=OuterRef('created_at')))
    return dict(Message.objects.exclude(sender=user).filter(Exists(participation)).values('conversation_id').annotate(n=Count('pk')).values_list('conversation_id','n'))

def staff_context(request):
    role=get_role(request.user)
    if role not in ('STAFF','ADMIN','MANAGER'):return {'management_base':'index.html','personal_base':'customer/base.html'}
    staff=role=='STAFF';employee=identity(request)
    name=request.user.get_full_name() or (employee.full_name if employee and not employee.employee_code.upper().startswith('DEMO-') else request.user.username)
    nav=[{'title':title,'url':reverse(route)+suffix,'icon':icon} for title,route,suffix,icon in [('Tổng quan','staff_home','','home'),('Lịch làm','my_work','?tab=schedule','calendar'),('Chấm công','face_attendance','','clock'),('Lương của tôi','my_work','?tab=payroll','money'),('Tin nhắn','chat','','chat')]]
    if employee and employee.is_active and employee.employment_status == 'ACTIVE' and employee.position.is_active:
        nav.insert(2, {'title': 'Đăng ký ca', 'url': reverse('shift_registration'), 'icon': 'calendar',
                       'current': request.resolver_match and request.resolver_match.url_name == 'shift_registration'})
    for title,route,permission,icon in [('Thực đơn','admin_menu_list','view_menuitem','food'),('Bếp','admin_kitchen','view_orderitem','fire'),('Đơn hàng','admin_orders','view_order','order')]:
        if has_capability(request.user,'customers.'+permission) and (route!='admin_kitchen' or has_capability(request.user,'customers.view_order')):nav.append({'title':title,'url':reverse(route),'icon':icon})
    if has_capability(request.user, 'customers.view_restauranttable') or has_capability(request.user, 'customers.view_order'):
        nav.insert(1, {'title': 'Bán hàng / POS', 'url': reverse('staff_home') + '?view=pos', 'icon': 'order'})
    if all(has_capability(request.user, 'customers.' + permission) for permission in ('view_invoice', 'view_payment')):
        nav.append({'title': 'Thanh toán', 'url': reverse('admin_invoices'), 'icon': 'money', 'operational': True})
    can_open_pos = any(item['url'].endswith('?view=pos') for item in nav)
    for item in nav:
        item.setdefault('operational', item['icon'] in ('home', 'food', 'fire', 'order'))
    nav.append({'title':'Tài khoản','url':reverse('customer_profile'),'icon':'user'})
    return {'management_base':'staff/management.html' if staff else 'index.html','personal_base':'staff/base.html' if staff else 'customer/base.html','portal_identity_confirmed':bool(employee and not employee.employee_code.upper().startswith('DEMO-') and not employee.user.username.startswith('demo_m07_')),'portal_employee':employee,'portal_name':name,'portal_initial':name[:1].upper(),'portal_position':employee.position.name if employee else 'Chưa liên kết hồ sơ','staff_nav':nav,'portal_can_open_pos':can_open_pos,'portal_unread':sum(unread_counts(request.user).values()),'portal_today':timezone.localdate()}

def schedule_rows(query):
    now=timezone.now();rows=list(query.select_related('shift','attendance').order_by('start_at'))
    for row in rows:
        row.window_label='Sắp bắt đầu' if now<row.start_at else 'Đã kết thúc' if now>row.end_at else 'Đang trong ca'
        row.window_tone='waiting' if now<row.start_at else 'muted' if now>row.end_at else 'live'
    return rows


def operations_summary(request):
    if not has_capability(request.user, 'customers.view_order'):
        return {}
    from .order_service import ACTIVE_ORDER_STATUSES
    from .service_dispatch import enabled, live_assignments

    orders = scope_service_orders(Order.objects.filter(status__in=ACTIVE_ORDER_STATUSES), request.user)
    assignments = []
    if enabled():
        assignments = list(live_assignments().filter(
            work_schedule__employee__user=request.user, order__in=orders,
        ).select_related('table', 'order').order_by('table__code'))
    summary = {'active_orders': orders.count(), 'assigned_tables': assignments}
    if has_capability(request.user, 'customers.view_orderitem'):
        summary['kitchen'] = OrderItem.objects.filter(order__in=orders).aggregate(
            queued=Count('pk', filter=Q(kitchen_status='QUEUED')),
            preparing=Count('pk', filter=Q(kitchen_status='PREPARING')),
            ready=Count('pk', filter=Q(kitchen_status='READY')),
        )
    return summary

def dashboard(request):
    today=timezone.localdate();employee=identity(request)
    schedules=schedule_rows(WorkSchedule.objects.filter(employee__user=request.user,work_date=today).exclude(status='CANCELLED'))
    duration=Attendance.objects.filter(employee__user=request.user,work_date__gte=today.replace(day=1),work_date__lte=today,confirmed_at__isnull=False,check_in_time__isnull=False,check_out_time__isnull=False).aggregate(total=Sum(F('check_out_time')-F('check_in_time'),output_field=DurationField()))['total']
    hours=(Decimal(str(duration.total_seconds()))/Decimal(3600)).quantize(Decimal('.1')) if duration else Decimal(0)
    payroll=Payroll.objects.filter(employee__user=request.user,status__in=['APPROVED','PAID'],period__start_date__lte=today,period__end_date__gte=today).select_related('period').order_by('-period__start_date','-pk').first()
    current=next((row for row in schedules if row.start_at<=timezone.now()<=row.end_at and row.status=='APPROVED'),next((row for row in schedules if row.status=='APPROVED'),None))
    today_duration=sum(((a.check_out_time-a.check_in_time).total_seconds() for row in schedules if (a:=getattr(row,'attendance',None)) and a.confirmed_at and a.check_in_time and a.check_out_time),0)
    today_hours=(Decimal(str(today_duration))/Decimal(3600)).quantize(Decimal('.1'))
    return {'today_hours':today_hours,'today_schedules':schedules,'current_shift':current,'month_hours':hours,'current_payroll':payroll,'staff_page':'overview'}

def week_context(request):
    today=timezone.localdate()
    try:
        selected=date.fromisoformat(request.GET.get('week',''))
        if not 2000<=selected.year<=2100:raise ValueError
    except (ValueError,TypeError):selected=today
    start=selected-timedelta(days=selected.weekday());end=start+timedelta(days=6)
    rows=schedule_rows(WorkSchedule.objects.filter(employee__user=request.user,work_date__range=(start,end)))
    return {'week_start':start,'week_end':end,'current_week':(today-timedelta(days=today.weekday())).isoformat(),'previous_week':(start-timedelta(days=7)).isoformat(),'next_week':(start+timedelta(days=7)).isoformat(),'week_days':[{'date':start+timedelta(days=index),'rows':[row for row in rows if row.work_date==start+timedelta(days=index)]} for index in range(7)]}


def month_context(request):
    try:
        start = date.fromisoformat(request.GET.get('month', '') + '-01')
        if not 2000 <= start.year <= 2100:
            raise ValueError
    except ValueError:
        start = timezone.localdate().replace(day=1)
    end = start.replace(day=monthrange(start.year, start.month)[1])
    rows = schedule_rows(WorkSchedule.objects.filter(employee__user=request.user, work_date__range=(start, end)))
    by_date = {}
    for row in rows:
        by_date.setdefault(row.work_date, []).append(row)
    dates = [start + timedelta(days=index) for index in range(end.day)]
    return {
        'calendar_month': start,
        'calendar_days': [None] * start.weekday() + [{'date': day, 'rows': by_date.get(day, [])} for day in dates],
        'previous_month': (start - timedelta(days=1)).strftime('%Y-%m'),
        'next_month': (end + timedelta(days=1)).strftime('%Y-%m'),
        'calendar_shifts': len(rows),
    }
