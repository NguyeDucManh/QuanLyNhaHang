from datetime import date
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.shortcuts import render,redirect
from django.urls import reverse
from django.utils import timezone
from .rbac import role_required,capability_required,get_role,has_capability
from .ga_service import Seat,require_ga,load_problem,run_ga,save_proposal,eligibility_issue,approve_registration,registration_seat
from .ai_forms import GAForm, ShiftDemandForm
from .menu_service import serialize_item

@role_required('ADMIN','MANAGER')
def ai_schedules(request):
    from collections import Counter, defaultdict
    from django.core.exceptions import PermissionDenied
    from django.db import transaction
    from .models import Position, Shift, ShiftDemand, ShiftRegistration, WorkSchedule

    require_ga(request.user)
    tab = request.GET.get('tab', 'demand')
    action = request.POST.get('action')
    if request.method == 'POST' and action == 'approve_registration':
        registration_id = request.POST.get('registration_id', '')
        if not registration_id.isascii() or not registration_id.isdecimal() or len(registration_id) > 18:
            messages.error(request, 'Đăng ký không hợp lệ.')
        else:
            try:
                created = approve_registration(int(registration_id), actor=request.user)
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
            else:
                request.session.pop('ga_proposal', None)
                messages.success(request, 'Đã duyệt và đưa ca vào lịch nhân viên.' if created else 'Ca này đã được xếp cho nhân viên.')
        return redirect(reverse('ai_schedules') + '?tab=registration')
    can_set_demand = get_role(request.user) == 'ADMIN' and has_capability(request.user, 'customers.change_shift')
    demand_form = ShiftDemandForm(request.POST if action == 'demand' else None)
    if request.method == 'POST' and action == 'demand':
        if not can_set_demand:
            raise PermissionDenied
        if demand_form.is_valid():
            values = demand_form.cleaned_data
            with transaction.atomic():
                shift = Shift.objects.select_for_update().get(pk=values['shift'].pk)
                ShiftDemand.objects.update_or_create(shift=shift, work_date=values['work_date'], position=values['position'], defaults={
                    'required_staff': values['required_staff'],
                })
            messages.success(request, 'Đã lưu nhu cầu nhân sự.')
            return redirect(reverse('ai_schedules') + '?tab=demand')
        tab = 'demand'
    proposal=request.session.get('ga_proposal')
    if proposal and (proposal.get('owner')!=request.user.pk or timezone.now().timestamp()-proposal.get('created_at',0)>1800):proposal=None
    form=GAForm(request.POST if request.method=='POST' and request.POST.get('action')=='preview' else None)
    if request.method == 'GET' and tab == 'automatic':
        from django.utils.dateparse import parse_date
        try:
            day = parse_date(request.GET.get('date', ''))
        except ValueError:
            day = None
        if day and day >= timezone.localdate():
            form.initial.update(start_date=day, end_date=day)
            if proposal and (proposal['start_date'], proposal['end_date']) != (day.isoformat(), day.isoformat()):
                proposal = None
    if request.method=='POST':
        action=request.POST.get('action')
        if action=='preview' and form.is_valid():
            tab = 'automatic'
            values=form.cleaned_data.copy()
            try:
                registered = request.POST.get('registered_only') == 'yes'
                problem=load_problem(values.pop('start_date'),values.pop('end_date'),
                                     strict_roster=registered, registered_only=registered)
                proposal=run_ga(problem,**values);proposal.update(owner=request.user.pk,created_at=timezone.now().timestamp())
                proposal['registered_only'] = registered
                if registered:
                    allocated = Counter()
                    positions = dict(Position.objects.values_list('pk', 'name'))
                    assigned = defaultdict(list)
                    for row in proposal['rows']:
                        key = date.fromisoformat(row['work_date']), row['shift_id']
                        assigned[row['employee_id']].append(problem.windows[key])
                        requirements = problem.requirements(*key)
                        position = problem.employees[row['employee_id']].position_id
                        allocated[(*key, position if position in requirements else None)] += 1
                    proposal['shortages'] = []
                    vacancies = Counter((seat.day, seat.shift_id, seat.position_id) for seat in problem.seats)
                    registrants = defaultdict(set)
                    for pk, shift_id, day in problem.registrations:
                        registrants[day, shift_id].add(pk)
                    for (day, shift_id, position), vacancies_for_role in vacancies.items():
                        missing = vacancies_for_role - allocated[day, shift_id, position]
                        if missing <= 0:
                            continue
                        candidates = {pk for pk in registrants[day, shift_id]
                                      if not position or problem.employees[pk].position_id == position}
                        seat = Seat(day, shift_id, 0, *problem.windows[day, shift_id], position)
                        reasons = ('Ca đã bắt đầu.' if seat.start <= problem.cutoff else
                                   'Chưa có đăng ký đúng chức vụ.' if not candidates else
                                   'Lý do theo từng đăng ký:')
                        candidate_details = [
                            {'name': problem.employees[pk].full_name,
                             'reason': eligibility_issue(problem, seat, pk, assigned)
                             or 'Đủ điều kiện nhưng chưa có trong đề xuất.'}
                            for pk in sorted(candidates) if not any(
                                row['employee_id'] == pk and row['shift_id'] == shift_id
                                and row['work_date'] == day.isoformat() for row in proposal['rows'])
                        ]
                        proposal['shortages'].append({'date': day.isoformat(), 'shift': problem.shifts[shift_id].name,
                                                      'position': positions.get(position, 'Mọi chức vụ'),
                                                      'count': missing, 'reason': reasons, 'candidates': candidate_details})
                request.session['ga_proposal']=proposal
            except ValidationError as exc:form.add_error(None,exc)
        elif action in ('save', 'publish'):
            if proposal is None:messages.error(request,'Đề xuất hết hạn/không tồn tại; tạo lại trước khi lưu.')
            else:
                try:created=save_proposal(proposal,actor=request.user,publish=action == 'publish')
                except ValidationError as exc:messages.error(request,' '.join(exc.messages))
                else:
                    request.session.pop('ga_proposal', None)
                    if action == 'publish':
                        messages.success(request, f'Đã duyệt và công bố {len(created)} ca làm việc.')
                        return redirect('schedule_calendar')
                    messages.success(request, f'Đã lưu {len(created)} ca nháp.')
                    return redirect('module07_list',resource='workschedule')
        elif action=='discard':
            request.session.pop('ga_proposal',None);return redirect('ai_schedules')
    rows=[]
    registrations = []
    if tab == 'registration':
        registrations = list(ShiftRegistration.objects.filter(work_date__gte=timezone.localdate())
                             .select_related('shift','employee__position')
                             .order_by('work_date','shift__start_time','employee__full_name')[:100])
        for day in {row.work_date for row in registrations}:
            problem = load_problem(day, day, strict_roster=True, registered_only=True, limit_seats=False)
            approved = set(WorkSchedule.objects.filter(work_date=day, status='APPROVED')
                           .values_list('employee_id', 'shift_id'))
            for row in registrations:
                if row.work_date != day:
                    continue
                row.approved = (row.employee_id, row.shift_id) in approved
                seat = registration_seat(problem, row)
                row.block_reason = (eligibility_issue(problem, seat, row.employee_id, {}) if seat
                                    else 'Ca đã đủ người hoặc không mở cho chức vụ này.')
    if proposal:
        from .models import Employee,Shift
        employees={e.pk:e for e in Employee.objects.select_related('position').filter(pk__in=[r['employee_id'] for r in proposal['rows']])}
        shifts={s.pk:s for s in Shift.objects.filter(pk__in=[r['shift_id'] for r in proposal['rows']])}
        rows=[{'day':r['work_date'],'employee':employees.get(r['employee_id']),'shift':shifts.get(r['shift_id'])} for r in proposal['rows']]
    if action == 'preview' and form.errors:
        tab = 'automatic'
    if action in ('publish', 'save'):
        tab = 'publish'
    return render(request,'admin/ai/schedules.html',{'admin_page':'ai-schedule','form':form,'proposal':proposal,'rows':rows,
        'tab': tab if tab in ('demand','registration','automatic','publish') else 'demand',
        'can_set_demand': can_set_demand, 'demand_form': demand_form,
        'demands': ShiftDemand.objects.filter(work_date__gte=timezone.localdate()).select_related('shift','position').order_by('work_date','shift__start_time')[:100],
        'registrations': registrations})

def customer_recommendations(request):
    from .ai.hybrid_service import operational_recommend
    from .ai.menu_preferences import FLAVORS, preferences, verified_recommendations

    query = request.GET.get('q', '').strip()[:120]
    flavor = request.GET.get('flavor', '')
    budget = request.GET.get('budget', '')
    budget = int(budget) if budget.isascii() and budget.isdecimal() and len(budget) <= 9 else None
    filters, unresolved = preferences(query) if query else ({}, [])
    unknown_query = bool(query and not filters)
    if flavor in FLAVORS:
        filters['flavor'] = flavor
    if budget is not None:
        filters['max_price'] = budget
        filters.pop('max_exclusive', None)
    if unresolved or unknown_query:
        rows = []
    elif filters:
        rows = verified_recommendations(filters, request.user)
    else:
        try:
            rows = operational_recommend(request.user, n=12)['recommendations']
        except (ValueError, OSError, ImportError, RuntimeError):
            rows = verified_recommendations({}, request.user)
    dishes = [{**serialize_item(row['item']), 'recommendation_reason': row['reason']} for row in rows]
    return render(request, 'customer/ai/recommendations.html', {
        'dishes': dishes, 'page': 'recommendations', 'flavors': FLAVORS,
        'flavor': flavor, 'query': query, 'budget': budget,
    })

@role_required('ADMIN','MANAGER')
@capability_required('customers.view_order')
@capability_required('customers.view_menuitem')
def recommendation_demo(request):
    from .ai.hybrid_service import operational_recommend
    from .models import AIMessage

    customers = [user for user in get_user_model().objects.filter(is_active=True).order_by('username')
                 if get_role(user) == 'CUSTOMER']
    selected = request.GET.get('customer')
    customer = next((user for user in customers if str(user.pk) == selected), None) or (customers[0] if customers else None)
    issued = sum(sum(source.get('source_type') == 'MENU_ITEM' for source in sources)
                 for sources in AIMessage.objects.filter(conversation__user=customer,
                     intent='MENU_RECOMMENDATION').values_list('sources', flat=True).iterator()) if customer else 0
    return render(request, 'admin/ai/recommendations.html', {
        'admin_page': 'recommendation-demo', 'customers': customers, 'selected': customer,
        'chat_cards_issued': issued,
        **operational_recommend(customer, audit=True),
    })
