import uuid
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction, IntegrityError
from django.db.models import Q,Avg
from django.shortcuts import render,redirect,get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.http import JsonResponse
from django.core.paginator import Paginator
from .models import (Topping,Combo,ComboItem,Review,RestaurantInfo,Position,Employee,Shift,WorkSchedule,Attendance,PayrollPeriod,Payroll,Order,OrderItem,Conversation,ConversationParticipant,MenuItem)
from .module07_forms import (ToppingForm,ComboForm,ComboItemForm,RestaurantInfoForm,PositionForm,EmployeeForm,ShiftForm,ScheduleForm,AttendanceForm,PeriodForm,PayrollForm,ReviewForm,ChatForm)
from .rbac import has_capability,get_role,role_required,capability_required
from .business_views import list_page
from .business_service import save_validated
from . import personnel_service as hr

RESOURCES={
 'topping':(Topping,ToppingForm,'toppings','Topping',['name','price','is_available']),
 'combo':(Combo,ComboForm,'combos','Combo',['name','price','is_active']),
 'comboitem':(ComboItem,ComboItemForm,'combo-items','Thành phần combo',['combo','menu_item','quantity']),
 'restaurantinfo':(RestaurantInfo,RestaurantInfoForm,'restaurant-info','Thông tin nhà hàng',['name','address','phone','email','is_active']),
 'position':(Position,PositionForm,'positions','Chức vụ',['name','description','is_active']),
 'employee':(Employee,EmployeeForm,'employees','Danh sách nhân viên',['employee_code','full_name','position','base_salary','employment_status','is_active']),
 'shift':(Shift,ShiftForm,'shifts','Ca làm việc',['name','start_time','end_time','required_staff','is_active']),
 'workschedule':(WorkSchedule,ScheduleForm,'schedules','Lịch làm việc',['employee','shift','work_date','start_at','end_at','status']),
 'attendance':(Attendance,AttendanceForm,'attendance','Chấm công',['employee','work_date','check_in_time','check_out_time','status','working_hours','confirmed_at']),
 'payrollperiod':(PayrollPeriod,PeriodForm,'periods','Kỳ lương',['name','start_date','end_date','standard_hours','overtime_multiplier']),
}

def require(user,perm):
    if not has_capability(user,'customers.'+perm): raise PermissionDenied

def nav_action(label,url,data=None): return {'label':label,'url':url,'post':data is not None,'data':data or {}}

@capability_required('customers.view_workschedule')
def schedule_calendar(request):
    from collections import Counter, defaultdict
    from datetime import timedelta
    from django.utils.dateparse import parse_date
    from django.utils import timezone

    try:
        selected = parse_date(request.GET.get('date', '')) or timezone.localdate()
    except ValueError:
        selected = timezone.localdate()
    monthly = request.GET.get('view') == 'month'
    if selected.year < 2 or selected.year > 9998:
        selected = timezone.localdate()
    start = selected.replace(day=1) if monthly else selected - timedelta(days=selected.weekday())
    after = (start.replace(day=28) + timedelta(days=4)).replace(day=1) if monthly else start + timedelta(days=7)
    shifts = list(Shift.objects.filter(is_active=True).order_by('start_time'))
    scheduled = WorkSchedule.objects.filter(work_date__gte=start, work_date__lt=after).exclude(status='CANCELLED')
    approved = list(scheduled.filter(status='APPROVED').values_list('work_date', 'shift_id', 'employee_id', 'start_at', 'end_at'))
    coverage = Counter((day, shift) for day, shift, *_ in approved)
    days = [start + timedelta(days=i) for i in range((after-start).days)]
    required = len(days) * len(shifts)
    covered = sum(coverage[day, shift.pk] >= shift.required_staff for day in days for shift in shifts)
    filtered = scheduled.select_related('employee__position', 'shift').order_by('start_at', 'employee__full_name')
    for field, lookup in (('employee', 'employee_id'), ('role', 'employee__position_id'), ('shift', 'shift_id')):
        value = request.GET.get(field, '')
        if value.isascii() and value.isdecimal() and len(value) <= 18:
            filtered = filtered.filter(**{lookup: int(value)})
    grouped = defaultdict(list)
    for row in filtered:
        grouped[row.work_date].append(row)
    employees = list(Employee.objects.filter(is_active=True, user__is_active=True).select_related(
        'position', 'user',
    ).order_by('full_name'))
    cards = [employee for employee in employees if get_role(employee.user) in ('MANAGER', 'STAFF')]
    employee_cards = []
    for employee in cards:
        query = request.GET.copy()
        query['employee'] = employee.pk
        query['date'] = selected.isoformat()
        employee_cards.append((employee, query.urlencode()))
    return render(request, 'admin/module07/schedule_calendar.html', {
        'admin_page': 'schedules', 'start': start, 'after': after, 'monthly': monthly,
        'days': [(day, grouped[day]) for day in days], 'employees': employees, 'employee_cards': employee_cards,
        'roles': Position.objects.filter(is_active=True), 'shifts': shifts,
        'kpis': [('Ca cần phủ', required), ('Ca đủ người', covered), ('Ca thiếu', required-covered),
                 ('Tỷ lệ phủ', f'{covered / required:.1%}' if required else '0%'),
                 ('Giờ đã duyệt', round(sum((end-begin).total_seconds()/3600 for _, _, _, begin, end in approved), 1)),
                 ('Nhân viên có ca', len({employee for _, _, employee, *_ in approved}))],
    })


@login_required
def resource_list(request,resource):
    if resource not in RESOURCES: raise PermissionDenied
    model,_,page,title,columns=RESOURCES[resource]; require(request.user,'view_'+resource)
    qs=model.objects.all().order_by('pk'); q=request.GET.get('q','').strip()
    if q:
        stringfields=[f.name for f in model._meta.fields if f.get_internal_type() in ('CharField','TextField')]
        query=Q()
        for field in stringfields: query|=Q(**{field+'__icontains':q})
        if stringfields: qs=qs.filter(query)
    def actions(obj):
        out=[]
        if has_capability(request.user,'customers.change_'+resource):
            out.append(nav_action('Sửa',reverse('module07_edit',args=[resource,obj.pk])))
            if resource=='workschedule':
                if obj.status=='DRAFT': out.append(nav_action('Phê duyệt',reverse('module07_state',args=[resource,obj.pk]),{'state':'APPROVED'}))
                if obj.status!='CANCELLED': out.append(nav_action('Hủy lịch',reverse('module07_state',args=[resource,obj.pk]),{'state':'CANCELLED'}))
            if resource=='attendance' and not obj.confirmed_at: out.append(nav_action('Xác nhận',reverse('module07_state',args=[resource,obj.pk]),{}))
        if resource=='combo': out.append(nav_action('Thành phần',reverse('module07_list',args=['comboitem'])+'?combo='+str(obj.pk)))
        if resource=='comboitem' and has_capability(request.user,'customers.delete_comboitem'): out.append(nav_action('Xóa thành phần',reverse('module07_state',args=[resource,obj.pk]),{}))
        return out
    if resource=='comboitem' and request.GET.get('combo','').isdigit(): qs=qs.filter(combo_id=request.GET['combo'])
    tools=[nav_action('Thêm',reverse('module07_add',args=[resource]))] if has_capability(request.user,'customers.add_'+resource) else []
    if resource == 'workschedule':
        tools.append(nav_action('Lịch tuần / tháng', reverse('schedule_calendar')))
    return list_page(request,page=page,title=title,headers=columns,queryset=qs,cells=lambda obj:[getattr(obj,key) for key in columns],actions=actions,tools=tools)

@transaction.atomic
def save_resource(form,resource,actor):
    model=RESOURCES[resource][0]
    if resource=='workschedule': return hr.save_schedule(form,actor=actor)
    if resource=='attendance': return hr.save_attendance(form,actor=actor)
    if resource=='comboitem':
        combo_id=form.cleaned_data['combo'].pk
        Combo.objects.select_for_update().get(pk=combo_id)
        if form.instance.pk and ComboItem.objects.get(pk=form.instance.pk).combo_id!=combo_id: raise ValidationError('Không đổi combo của dòng; xóa/thêm dòng phù hợp.')
    if form.instance.pk:
        old=model.objects.select_for_update().get(pk=form.instance.pk)
        if resource=='employee' and old.user_id!=form.cleaned_data['user'].pk: raise ValidationError('Không đổi tài khoản của Employee đã liên kết.')
        if resource=='shift' and old.workschedule_set.exclude(status='CANCELLED').exists() and (old.start_time!=form.cleaned_data['start_time'] or old.end_time!=form.cleaned_data['end_time']): raise ValidationError('Ca đã dùng trong lịch; tạo ca mới để đổi giờ.')
        if resource=='payrollperiod' and old.payroll_set.exists(): raise ValidationError('Kỳ đã có bảng lương, không đổi chính sách/ngày.')
    obj=form.save(commit=False)
    if resource=='employee':
        if get_role(obj.user) not in ('STAFF','MANAGER','ADMIN') or not obj.position.is_active: raise ValidationError('Chọn tài khoản quản trị/nhân viên và chức vụ đang hoạt động; không đổi Group tự động.')
    obj.full_clean(); obj.save(); form.save_m2m()
    return obj

@login_required
def resource_edit(request,resource,pk=None):
    if resource not in RESOURCES: raise PermissionDenied
    model,Form,page,title,_=RESOURCES[resource]
    require(request.user,('change_' if pk else 'add_')+resource)
    obj=get_object_or_404(model,pk=pk) if pk else None
    form=Form(request.POST if request.method=='POST' else None,instance=obj)
    if request.method=='POST' and form.is_valid():
        try: save_resource(form,resource,request.user)
        except (ValidationError,IntegrityError) as exc: form.add_error(None,' '.join(exc.messages) if isinstance(exc,ValidationError) else 'Dữ liệu trùng hoặc vi phạm ràng buộc.')
        else:
            messages.success(request,'Đã lưu.'); return redirect('module07_list',resource=resource)
    return render(request,'admin/module07/form.html',{'admin_page':page,'title':title,'form':form,'back':reverse('module07_list',args=[resource])})

@login_required
@require_POST
def resource_state(request,resource,pk):
    try:
        if resource=='workschedule': hr.schedule_state(pk,request.POST.get('state'),actor=request.user)
        elif resource=='attendance': hr.confirm_attendance(pk,actor=request.user)
        elif resource=='comboitem':
            require(request.user,'delete_comboitem')
            with transaction.atomic():
                obj=get_object_or_404(ComboItem,pk=pk); Combo.objects.select_for_update().get(pk=obj.combo_id); obj.delete()
        else: raise PermissionDenied
    except ValidationError as exc: messages.error(request,' '.join(exc.messages))
    else: messages.success(request,'Đã cập nhật.')
    return redirect('module07_list',resource=resource)

@role_required('STAFF','MANAGER','ADMIN')
def shift_registration(request):
    from datetime import timedelta
    from django.http import HttpResponseBadRequest
    from django.utils.dateparse import parse_date
    from collections import Counter
    from .ga_service import Seat, eligibility_issue, load_problem, shift_window
    from .models import ShiftRegistration

    def availability(day):
        problem = load_problem(day, day, strict_roster=True, registered_only=True, limit_seats=False)
        vacancies = Counter((seat.shift_id, seat.position_id) for seat in problem.seats)
        return {
            shift_id: (problem.shifts[shift_id], requirements[position], vacancies[shift_id, position],
                       eligibility_issue(problem, Seat(day, shift_id, 0, *window, position),
                                         employee.pk, {}, require_registration=False))
            for (_, shift_id), window in problem.windows.items()
            if (requirements := problem.requirements(day, shift_id))
            and (position := employee.position_id if employee.position_id in requirements else None) in requirements
        }

    employee = get_object_or_404(Employee, user=request.user, is_active=True,
                                 employment_status='ACTIVE', position__is_active=True)
    today = timezone.localdate()
    try:
        day = parse_date((request.POST if request.method == 'POST' else request.GET).get('date', ''))
    except ValueError:
        day = None
    if request.method == 'POST':
        action = request.POST.get('action')
        shift_id = request.POST.get('shift', '')
        if (not day or not today <= day <= today + timedelta(days=90) or action not in ('join', 'withdraw')
                or not shift_id.isascii() or not shift_id.isdecimal() or len(shift_id) > 18):
            return HttpResponseBadRequest('Đăng ký ca không hợp lệ.')
        with transaction.atomic():
            employee = get_object_or_404(Employee.objects.select_for_update(), pk=employee.pk, is_active=True,
                                         employment_status='ACTIVE', position__is_active=True)
            shift = get_object_or_404(Shift.objects.select_for_update(), pk=int(shift_id), is_active=True)
            start, _ = shift_window(day, shift)
            if start <= timezone.now():
                return HttpResponseBadRequest('Ca đã bắt đầu.')
            fields = {'employee': employee, 'shift': shift, 'work_date': day}
            if action == 'join':
                slot = availability(day).get(shift.pk)
                if slot is None:
                    return HttpResponseBadRequest('Ca này không mở đăng ký cho chức vụ của bạn.')
                if not slot[2]:
                    messages.info(request, 'Ca đã đủ người theo lịch đã duyệt.')
                elif slot[3]:
                    messages.error(request, slot[3])
                else:
                    ShiftRegistration.objects.get_or_create(**fields)
                    messages.success(request, 'Đã gửi đăng ký ca. Xem lịch của tôi sau khi quản lý công bố.')
            else:
                ShiftRegistration.objects.filter(**fields).delete()
                messages.success(request, 'Đã rút đăng ký ca.')
        return redirect(f"{reverse('shift_registration')}?date={day.isoformat()}")
    day = day if day and today <= day <= today + timedelta(days=90) else today + timedelta(days=1)
    registered = set(ShiftRegistration.objects.filter(employee=employee, work_date=day).values_list('shift_id', flat=True))
    slots = availability(day)
    for shift in Shift.objects.filter(pk__in=registered - slots.keys(), is_active=True):
        slots[shift.pk] = (shift, None, 0, None)
    rows = [(shift, shift.pk in registered, required, missing, issue)
            for shift, required, missing, issue in sorted(slots.values(), key=lambda slot: slot[0].start_time)
            if shift_window(day, shift)[0] > timezone.now()]
    return render(request, 'staff/shift_registration.html', {'staff_page': 'work', 'day': day, 'rows': rows})


@role_required('STAFF','MANAGER','ADMIN')
def my_work(request):
    from .staff_portal import month_context, week_context
    schedules=WorkSchedule.objects.filter(employee__user=request.user).select_related('shift','employee').order_by('-work_date')[:100]
    attendance=Attendance.objects.filter(employee__user=request.user).select_related('employee','work_schedule').order_by('-work_date')[:100]
    payroll=Payroll.objects.filter(employee__user=request.user).select_related('period','employee').order_by('-period__start_date')[:100]
    calendar = month_context(request) if request.GET.get('calendar') == 'month' else week_context(request)
    response=render(request,'staff/work.html',{'employee':Employee.objects.filter(user=request.user).first(),'schedules':schedules,'attendance':attendance,'payrolls':payroll,'staff_page':'work',**calendar})
    response['Cache-Control']='no-store, private'
    return response

@login_required
@require_POST
def punch(request,pk):
    get_object_or_404(WorkSchedule,pk=pk,employee__user=request.user)
    messages.info(request,'Vui lòng dùng trang chấm công để xác thực khuôn mặt FaceID.')
    return redirect('face_attendance')

@capability_required('customers.view_payroll')
def payroll_list(request):
    qs=Payroll.objects.select_related('employee','period').order_by('-pk')
    staff=get_role(request.user)=='STAFF'
    if staff:qs=qs.filter(employee__user=request.user)
    from django.db.models import Count, Sum
    period = request.GET.get('period', '')
    if period.isascii() and period.isdecimal() and len(period) <= 18:
        qs = qs.filter(period_id=int(period))
    status = request.GET.get('status')
    if status in ('DRAFT', 'APPROVED', 'PAID'):
        qs = qs.filter(status=status)
    def actions(x):
        out=[nav_action('Chi tiết',reverse('payroll_detail',args=[x.pk]))]
        if not staff and has_capability(request.user,'customers.change_payroll'):
            if x.status=='DRAFT' and x.base_salary == x.employee.base_salary:
                out.append(nav_action('Duyệt',reverse('payroll_state',args=[x.pk]),{'state':'APPROVED'}))
            if x.status=='APPROVED': out.append(nav_action('Ghi nhận đã trả (thủ công)',reverse('payroll_state',args=[x.pk]),{'state':'PAID'}))
        return out
    tools=[]
    if not staff and has_capability(request.user,'customers.add_payroll'): tools.append(nav_action('Tính / tính lại',reverse('payroll_calculate')))
    if not staff and has_capability(request.user,'customers.view_payrollperiod'): tools.append(nav_action('Kỳ lương',reverse('module07_list',args=['payrollperiod'])))
    indicators = qs.aggregate(net=Sum('net_salary'), employees=Count('employee', distinct=True),
                              approved=Count('pk', filter=Q(status__in=['APPROVED','PAID'])),
                              drafts=Count('pk', filter=Q(status='DRAFT')))
    page = Paginator(qs, 20).get_page(request.GET.get('page'))
    can_batch = not staff and get_role(request.user) in ('ADMIN', 'MANAGER') and all(
        has_capability(request.user, f'customers.{action}_payroll') for action in ('add', 'change')
    )
    query = request.GET.copy()
    query.pop('page', None)
    return render(request, 'admin/module07/payroll_dashboard.html', {
        'admin_page': 'payroll', 'pagination': page, 'querystring': query.urlencode(),
        'rows': [(row, actions(row)) for row in page], 'tools': tools, 'indicators': indicators,
        'periods': PayrollPeriod.objects.filter(payroll__in=qs).distinct().order_by('-start_date'),
        'batch_periods': PayrollPeriod.objects.order_by('-start_date') if can_batch else [],
    })

@capability_required('customers.add_payroll')
@role_required('ADMIN','MANAGER')
@require_POST
def payroll_calculate_batch(request):
    require(request.user, 'change_payroll')
    period_id = request.POST.get('period', '')
    if not period_id.isascii() or not period_id.isdecimal() or len(period_id) > 18:
        messages.error(request, 'Chọn kỳ lương hợp lệ.')
        return redirect('payroll_list')
    period = get_object_or_404(PayrollPeriod, pk=int(period_id))
    try:
        with transaction.atomic():
            employee_ids = Attendance.objects.filter(
                work_date__range=(period.start_date, period.end_date),
                confirmed_at__isnull=False, check_in_time__isnull=False, check_out_time__isnull=False,
            ).exclude(status__in=['ABSENT', 'LEAVE']).values('employee_id')
            employees = list(Employee.objects.select_for_update().filter(pk__in=employee_ids).order_by('pk'))
            existing = {row.employee_id: row for row in Payroll.objects.filter(
                period=period, employee__in=employees,
            )}
            count = 0
            for employee in employees:
                row = existing.get(employee.pk)
                if row and row.status != 'DRAFT':
                    continue
                adjustments = {key: getattr(row, key) for key in ('allowance', 'bonus', 'deduction')} if row else {}
                hr.calculate_payroll(employee.pk, period.pk, actor=request.user, **adjustments)
                count += 1
        messages.success(request, f'Đã tính {count} phiếu lương nháp.')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
    return redirect(f"{reverse('payroll_list')}?period={period.pk}")


@capability_required('customers.add_payroll')
@role_required('ADMIN','MANAGER')
def payroll_calculate(request):
    form=PayrollForm(request.POST if request.method=='POST' else None)
    if request.method=='POST' and form.is_valid():
        data=form.cleaned_data
        try: obj=hr.calculate_payroll(data.pop('employee').pk,data.pop('period').pk,actor=request.user,**data)
        except ValidationError as exc: form.add_error(None,exc)
        else: return redirect('payroll_detail',pk=obj.pk)
    return render(request,'admin/module07/form.html',{'admin_page':'payroll','title':'Tính lương theo giờ công đã xác nhận','form':form,'back':reverse('payroll_list')})

@login_required
def payroll_detail(request,pk):
    qs=Payroll.objects.select_related('employee','period')
    management=get_role(request.user) in ('ADMIN','MANAGER') and has_capability(request.user,'customers.view_payroll')
    if not management: qs=qs.filter(employee__user=request.user)
    obj=get_object_or_404(qs,pk=pk)
    from decimal import Decimal
    from django.utils.dateparse import parse_datetime
    from .personnel_service import exact_hours
    from .models import AuditLog
    salary_change = None
    if management and obj.base_salary != obj.employee.base_salary:
        salary_change = next((entry for entry in AuditLog.objects.filter(
            entity_type='Employee', entity_id=str(obj.employee_id),
        ).order_by('-created_at', '-pk') if entry.before_data.get('base_salary') is not None
            and entry.after_data.get('base_salary') is not None
            and Decimal(entry.before_data['base_salary']) != Decimal(entry.after_data['base_salary'])), None)
    standard = Decimal(obj.calculation_snapshot.get('standard_hours', obj.period.standard_hours))
    worked_days = {}
    for entry in obj.calculation_snapshot.get('attendance', []):
        start, finish = (parse_datetime(str(entry.get(key))) for key in ('in', 'out'))
        if start and finish and timezone.is_aware(start) and timezone.is_aware(finish) and entry.get('status') not in ('ABSENT','LEAVE'):
            day = timezone.localtime(start).date()
            worked_days[day] = worked_days.get(day, Decimal(0)) + exact_hours(finish - start)
    return render(request,'admin/module07/payroll.html' if management else 'staff/payroll.html' if get_role(request.user)=='STAFF' else 'customer/module07/payroll.html',
                  {'payroll':obj,'standard_hours':standard,'hourly_rate':obj.base_salary / standard,'salary_change':salary_change,
                   'can_approve_payroll': management and has_capability(request.user,'customers.change_payroll'),
                   'income_parts':[('Lương trong ca', obj.earned_base), ('Tăng ca', obj.overtime_pay),
                                   ('Phụ cấp', obj.allowance), ('Thưởng', obj.bonus)],
                   'worked_days':sorted(worked_days.items()), 'max_daily_hours':max(worked_days.values(), default=1) or 1,
                   'payroll_history':qs.filter(employee=obj.employee).order_by('-period__start_date')[:24],
                   'admin_page':'payroll','staff_page':'payroll'})

@login_required
@require_POST
@role_required('ADMIN','MANAGER')
def payroll_state(request,pk):
    try: hr.payroll_state(pk,request.POST.get('state'),actor=request.user,
                          salary_evidence=request.POST.get('salary_evidence',''))
    except ValidationError as exc: messages.error(request,' '.join(exc.messages))
    return redirect('payroll_list')

def combos(request):
    from .customer_booking_workspace import menu_context
    return render(request,'customer/module07/combos.html',{'combos':Combo.objects.filter(is_active=True).prefetch_related('items__menu_item'),'page':'combos',**menu_context(request)})

@require_POST
def combo_cart(request,pk):
    from .menu_service import session_cart
    session_cart(request)
    combo=get_object_or_404(Combo,pk=pk,is_active=True)
    cart=request.session.get('combo_cart',{}).copy()
    if request.POST.get('action')=='remove': cart.pop(str(pk),None)
    else: cart[str(pk)]=min(20,cart.get(str(pk),0)+1)
    request.session['combo_cart']=cart
    if request.POST.get('return_to')=='booking_menu': return redirect('/menu/?from=booking')
    if request.POST.get('return_to')=='booking': return redirect('/booking/?view=new')
    return redirect('customer_cart')

@login_required
def history(request,pk=None):
    from django.db.models import Count, Exists, OuterRef
    from django.utils.dateparse import parse_date
    from .membership_service import status as membership_status
    from .models import TableOrderSubmission

    qs = Order.objects.filter(customer=request.user).select_related('table','invoice').prefetch_related(
        'items__menu_item',
    ).annotate(from_qr=Exists(TableOrderSubmission.objects.filter(order_id=OuterRef('pk')))).order_by('-created_at', '-pk')
    if pk:
        order=get_object_or_404(qs,pk=pk)
        return render(request,'customer/module07/history_detail.html',{'order':order,'review_form':ReviewForm(),'page':'history'})
    counts = dict(qs.order_by().values('status').annotate(total=Count('pk')).values_list('status', 'total'))
    unpaid_total = qs.filter(invoice__status='UNPAID').count()
    selected = request.GET.get('status', '')
    active = ('PENDING', 'CONFIRMED', 'PREPARING')
    if selected == 'active':
        qs = qs.filter(status__in=active)
    elif selected == 'unpaid':
        qs = qs.filter(invoice__status='UNPAID')
    elif selected in ('COMPLETED', 'CANCELLED'):
        qs = qs.filter(status=selected)
    query = request.GET.get('q', '').strip()
    if query:
        short_pk = query.rsplit('-', 1)[-1]
        search = Q(order_number__icontains=query) | Q(invoice__invoice_number__icontains=query)
        if short_pk.isascii() and short_pk.isdecimal() and len(short_pk) <= 18:
            search |= Q(pk=int(short_pk))
        qs = qs.filter(search)
    for param, lookup in (('start', 'created_at__date__gte'), ('end', 'created_at__date__lte')):
        try:
            day = parse_date(request.GET.get(param, ''))
        except ValueError:
            day = None
        if day:
            qs = qs.filter(**{lookup: day})
    if request.GET.get('sort') == 'oldest':
        qs = qs.order_by('created_at', 'pk')
    filter_params = request.GET.copy()
    filter_params.pop('page', None)
    return render(request,'customer/module07/history.html',{'orders':Paginator(qs,12).get_page(request.GET.get('page')), 'page':'history',
        'selected':selected, 'order_total':sum(counts.values()), 'active_total':sum(counts.get(state, 0) for state in active),
        'unpaid_total': unpaid_total, 'eligible_spend': membership_status(request.user.pk)['spend'],
        'filter_query': filter_params.urlencode(),
        'completed_total':counts.get('COMPLETED',0), 'cancelled_total':counts.get('CANCELLED',0)})

@capability_required('customers.change_order')
@capability_required('customers.add_orderitem')
@require_POST
def order_combo(request,pk):
    from .commerce_service import add_combo_to_order
    try:
        add_combo_to_order(pk,int(request.POST.get('combo','0')),int(request.POST.get('quantity','0')),actor=request.user)
    except (ValueError,ValidationError) as exc: messages.error(request,' '.join(exc.messages) if isinstance(exc,ValidationError) else 'Số lượng không hợp lệ.')
    return redirect('admin_order_detail',pk=pk)

@login_required
@require_POST
def review_create(request,pk):
    get_object_or_404(Order,pk=pk,customer=request.user)
    form=ReviewForm(request.POST)
    if form.is_valid():
        from .commerce_service import write_review
        data=form.cleaned_data
        try: write_review(actor=request.user,order_id=pk,menu_item_id=data.pop('menu_item'),**data)
        except (ValidationError,IntegrityError) as exc: messages.error(request,' '.join(exc.messages) if isinstance(exc,ValidationError) else 'Bạn đã đánh giá món này.')
        else: messages.success(request,'Đã lưu đánh giá.')
    else: messages.error(request,'Đánh giá không hợp lệ.')
    return redirect(reverse('reviews') + '?kind=dish') if request.POST.get('return_to') == 'reviews' else redirect('purchase_detail',pk=pk)

def reviews(request):
    if request.GET.get('kind', 'restaurant') == 'restaurant' and request.user.is_authenticated and has_capability(request.user, 'customers.view_review'):
        from .models import RestaurantReview
        rows = RestaurantReview.objects.select_related('order__customer').order_by('-pk')
        query = request.GET.get('q', '').strip()
        rating = request.GET.get('rating', '')
        if query:
            rows = rows.filter(Q(order__customer__username__icontains=query) | Q(comment__icontains=query))
        if rating in ('1', '2', '3', '4', '5'):
            rows = rows.filter(rating=rating)
        return render(request, 'admin/restaurant/reviews.html', {'reviews': Paginator(rows, 25).get_page(request.GET.get('page')), 'can_moderate': has_capability(request.user,'customers.change_review')})
    if request.GET.get('kind') != 'dish' and not (request.user.is_authenticated and has_capability(request.user,'customers.view_review')):
        return restaurant_reviews(request)
    from django.db.models import Avg, Count, Exists, OuterRef
    from .membership_service import eligible_invoices
    management=request.user.is_authenticated and has_capability(request.user,'customers.view_review')
    qs=Review.objects.select_related('customer','menu_item','order').order_by('-pk')
    rating=request.GET.get('rating','')
    if rating in ('1','2','3','4','5'): qs=qs.filter(rating=rating)
    q=request.GET.get('q',''); qs=qs.filter(Q(menu_item__name__icontains=q)|Q(customer__username__icontains=q))
    if management:
        return list_page(request,page='reviews',title='Đánh giá',headers=['Khách','Đơn','Món','Rating','Bình luận','Hiển thị'],queryset=qs,cells=lambda x:[x.customer,x.order.order_number,x.menu_item,x.rating,x.comment,x.is_visible],actions=lambda x:[nav_action('Ẩn / Hiện',reverse('review_visibility',args=[x.pk]),{})] if has_capability(request.user,'customers.change_review') else [],filters={'name':'rating','choices':[(str(i),str(i)) for i in range(1,6)],'selected':rating})
    purchased = eligible_invoices()
    visible = qs.filter(is_visible=True).annotate(verified=Exists(purchased.filter(order_id=OuterRef('order_id'), order__customer_id=OuterRef('customer_id'))))
    counts = dict(visible.values('rating').annotate(total=Count('pk')).order_by().values_list('rating', 'total'))
    options = []
    if request.user.is_authenticated and get_role(request.user) == 'CUSTOMER':
        reviewed = Review.objects.filter(order_id=OuterRef('order_id'), menu_item_id=OuterRef('menu_item_id'))
        options = OrderItem.objects.filter(order__customer=request.user, order__in=purchased.values('order_id'), menu_item_id__isnull=False).exclude(kitchen_status='CANCELLED').filter(~Exists(reviewed)).values('order_id', 'menu_item_id', 'menu_item__name').order_by('menu_item__name', 'order_id').distinct()
    return render(request,'customer/module07/reviews.html',{'reviews':Paginator(visible,12).get_page(request.GET.get('page')), 'review_summary':visible.aggregate(average=Avg('rating'), total=Count('pk')), 'rating_counts':[(star,counts.get(star,0)) for star in range(5,0,-1)], 'review_options':options})


def restaurant_reviews(request):
    from django import forms
    from django.db.models import Count
    from .membership_service import eligible_invoices
    from .models import RestaurantReview

    class ExperienceForm(forms.Form):
        order = forms.IntegerField(min_value=1)
        rating = forms.IntegerField(min_value=1, max_value=5)
        comment = forms.CharField(max_length=2000, required=False)

    eligible = Order.objects.none()
    if get_role(request.user) == 'CUSTOMER':
        eligible = Order.objects.filter(customer=request.user, pk__in=eligible_invoices().values('order_id'))
    if request.method == 'POST':
        if not request.user.is_authenticated:
            return redirect(reverse('login') + '?next=' + reverse('reviews'))
        form = ExperienceForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                order = get_object_or_404(eligible.select_for_update(), pk=form.cleaned_data['order'])
                RestaurantReview.objects.update_or_create(order=order, defaults={
                    'rating': form.cleaned_data['rating'], 'comment': form.cleaned_data['comment'],
                })
            messages.success(request, 'Đã lưu đánh giá nhà hàng.')
            return redirect('reviews')
        messages.error(request, 'Vui lòng chọn từ 1 đến 5 sao và nhập tối đa 2.000 ký tự.')
    visible = RestaurantReview.objects.filter(is_visible=True)
    summary = visible.aggregate(average=Avg('rating'), total=Count('pk'))
    counts = dict(visible.values('rating').annotate(total=Count('pk')).values_list('rating', 'total'))
    rating = request.GET.get('rating', '')
    if rating in ('1', '2', '3', '4', '5'):
        visible = visible.filter(rating=rating)
    sort = request.GET.get('sort', '')
    ordering = {'oldest': ('pk',), 'highest': ('-rating', '-pk'), 'lowest': ('rating', '-pk')}
    visible = visible.select_related('order__customer').order_by(*ordering.get(sort, ('-pk',)))
    return render(request, 'customer/restaurant_reviews.html', {
        'orders': eligible.select_related('restaurant_review').order_by('-pk'),
        'reviews': Paginator(visible, 12).get_page(request.GET.get('page')), 'summary': summary,
        'counts': [(star, counts.get(star, 0), round(100 * counts.get(star, 0) / summary['total']) if summary['total'] else 0)
                   for star in range(5, 0, -1)], 'rating': rating, 'sort': sort,
    })

@capability_required('customers.change_review')
@require_POST
def review_visibility(request,pk):
    with transaction.atomic():
        obj=get_object_or_404(Review.objects.select_for_update(),pk=pk); obj.is_visible=not obj.is_visible; obj.save(update_fields=['is_visible'])
    return redirect('reviews')


@capability_required('customers.change_review')
@require_POST
def restaurant_review_visibility(request, pk):
    from .models import RestaurantReview
    with transaction.atomic():
        review = get_object_or_404(RestaurantReview.objects.select_for_update(), pk=pk)
        review.is_visible = not review.is_visible
        review.save(update_fields=['is_visible'])
    return redirect(reverse('reviews') + '?kind=restaurant')

def about(request):
    return render(request,'customer/module07/about.html',{'restaurant':RestaurantInfo.objects.filter(is_active=True).first(),'page':'about'})

@role_required('ADMIN','MANAGER')
def reports(request):
    import csv
    from django.http import HttpResponse, HttpResponseBadRequest
    from django.utils.dateparse import parse_date
    from .report_service import report_data

    try:
        start = parse_date(request.GET.get('start', ''))
        end = parse_date(request.GET.get('end', ''))
    except ValueError:
        return HttpResponseBadRequest('Ngày báo cáo không hợp lệ.')
    if start and end and end < start:
        return HttpResponseBadRequest('Ngày kết thúc phải từ ngày bắt đầu trở đi.')
    sections = report_data(request.user, start=start, end=end)
    if request.GET.get('format') == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="smart-restaurant-report.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow(['Nhóm', 'Chỉ số', 'Giá trị'])
        for title, rows in sections:
            for label, value in rows:
                safe_label = str(label)
                if safe_label.lstrip().startswith(('=', '+', '-', '@')):
                    safe_label = "'" + safe_label
                writer.writerow([title, safe_label, value])
        return response
    return render(request,'admin/module07/reports.html',{'sections':sections,'admin_page':'reports'})

@login_required
def chat(request,pk=None):
    from .chat_service import chat_allowed,create_conversation,send_message
    if get_role(request.user) is None: raise PermissionDenied
    selected=None
    if pk:
        selected=get_object_or_404(Conversation,pk=pk,participants=request.user)
        if not chat_allowed(request.user,selected): raise PermissionDenied
    form=ChatForm(request.POST if request.method=='POST' and selected else None,initial={'request_key':uuid.uuid4()})
    if request.method=='POST':
        try:
            if selected and form.is_valid(): send_message(actor=request.user,conversation_id=selected.pk,**form.cleaned_data)
            elif not selected:
                recipient_id=int(request.POST.get('recipient','0'))
                selected=create_conversation(actor=request.user,recipient_id=recipient_id)
            else: raise ValidationError('Nội dung không hợp lệ.')
        except (ValidationError,ValueError,get_user_model().DoesNotExist) as exc:
            error=' '.join(exc.messages) if isinstance(exc,ValidationError) else 'Người nhận không hợp lệ.'
            if request.headers.get('Accept')=='application/json': return JsonResponse({'error':error},status=400)
            messages.error(request,error)
        else:
            if request.headers.get('Accept')=='application/json': return JsonResponse({'request_key':str(uuid.uuid4())},status=201)
            return redirect('chat_detail',pk=selected.pk)
    from .staff_portal import unread_counts
    qs=Conversation.objects.filter(participants=request.user).prefetch_related('participants').order_by('-pk')
    unread=unread_counts(request.user)
    if get_role(request.user)=='CUSTOMER': qs=qs.filter(is_support=True)
    recipients=get_user_model().objects.filter(is_active=True).exclude(pk=request.user.pk)
    recipients=recipients.filter(Q(groups__name__in=['ADMIN','MANAGER','STAFF'])|Q(is_superuser=True)).distinct()
    pagination=Paginator(selected.messages.select_related('sender').order_by('-pk'),50).get_page(request.GET.get('page')) if selected else None
    if pagination and request.method=='GET':
        from .models import ConversationParticipant
        latest=max(message.created_at for message in pagination)
        ConversationParticipant.objects.filter(conversation=selected,user=request.user).filter(Q(last_read_at__isnull=True)|Q(last_read_at__lt=latest)).update(last_read_at=latest)
        unread=unread_counts(request.user)
    conversations=list(qs)
    for conversation in conversations:
        people=[user.get_full_name() or user.username for user in conversation.participants.all() if user.pk!=request.user.pk]
        conversation.display_name=', '.join(people) or str(conversation);conversation.unread_count=unread.get(conversation.pk,0)
    context={'conversations':conversations,'selected':selected,'chat_messages':pagination or [],'pagination':pagination,'form':form,'recipients':recipients,'admin_page':'messages'}
    if request.headers.get('X-Realtime-Partial')=='1' and selected:
        response=render(request,'shared/module07/chat_messages.html',context); response['Cache-Control']='no-store'; response['Vary']='Cookie, X-Realtime-Partial'; return response
    return render(request,'staff/chat.html' if get_role(request.user)=='STAFF' else 'admin/module07/chat.html' if get_role(request.user)!='CUSTOMER' else 'customer/module07/chat.html',context)
