from datetime import date
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.shortcuts import render,redirect
from django.urls import reverse
from django.utils import timezone
from .rbac import role_required,capability_required,get_role,has_capability
from .ga_service import Seat,require_ga,load_problem,run_ga,save_proposal,eligibility_issue,registration_seat,shift_window
from .ai_forms import GAForm, ShiftDemandForm
from .menu_service import serialize_item

@role_required('ADMIN','MANAGER')
def ai_schedules(request):
    from collections import Counter, defaultdict
    from datetime import timedelta
    from django.utils.dateparse import parse_date
    from django.core.exceptions import PermissionDenied
    from django.db import transaction
    from .models import Employee, Position, Shift, ShiftDemand, ShiftRegistration, WorkSchedule

    require_ga(request.user)
    tab = request.GET.get('tab', 'demand')
    action = request.POST.get('action')
    today = timezone.localdate()
    try:
        selected_week = parse_date(request.GET.get('week', ''))
    except ValueError:
        selected_week = None
    selected_week = selected_week or today + timedelta(days=7)
    week = selected_week - timedelta(days=selected_week.weekday())
    week_days = [week + timedelta(days=i) for i in range(7)]

    if request.method == 'POST' and action == 'approve_registration':
        ids = [int(value) for value in request.POST.getlist('registration_ids') if value.isascii() and value.isdecimal()]
        if not ids and request.POST.get('registration_id','').isdigit():
            ids = [int(request.POST['registration_id'])]
        if not ids:
            messages.error(request, 'Chưa chọn đăng ký ca.')
            return redirect(reverse('ai_schedules') + '?tab=registration&week=' + week.isoformat())
        count = 0
        with transaction.atomic():
            for registration in ShiftRegistration.objects.select_for_update().filter(pk__in=ids, status='PENDING'):
                if registration.work_date < today:
                    continue
                day_problem = load_problem(registration.work_date, registration.work_date, strict_roster=True, registered_only=True, limit_seats=False)
                seat = registration_seat(day_problem, registration)
                issue = eligibility_issue(day_problem, seat, registration.employee_id, {}, require_registration=False) if seat else 'Ca đã đủ người hoặc không mở cho chức vụ này.'
                if issue:
                    continue
                registration.status = 'APPROVED'
                registration.rejection_reason = ''
                registration.reviewed_by = request.user
                registration.reviewed_at = timezone.now()
                registration.save(update_fields=['status','rejection_reason','reviewed_by','reviewed_at','updated_at'])
                count += 1
        messages.success(request, f'Đã duyệt {count} đăng ký hợp lệ. Dữ liệu đã sẵn sàng cho thuật toán tối ưu.')
        return redirect(reverse('ai_schedules') + '?tab=registration&week=' + week.isoformat())
    if request.method == 'POST' and action == 'reject_registration':
        ids = [int(value) for value in request.POST.getlist('registration_ids') if value.isascii() and value.isdecimal()]
        if not ids and request.POST.get('registration_id','').isdigit():
            ids = [int(request.POST['registration_id'])]
        reason = request.POST.get('reason', '').strip()[:1000]
        if not ids:
            messages.error(request, 'Chưa chọn đăng ký ca.')
            return redirect(reverse('ai_schedules') + '?tab=registration&week=' + week.isoformat())
        count = 0
        with transaction.atomic():
            count = ShiftRegistration.objects.select_for_update().filter(
                pk__in=ids, status='PENDING'
            ).update(status='REJECTED', rejection_reason=reason or 'Quản lý đã từ chối đăng ký ca.',
                      reviewed_by=request.user, reviewed_at=timezone.now())
        messages.success(request, f'Đã từ chối {count} đăng ký.')
        return redirect(reverse('ai_schedules') + '?tab=registration&week=' + week.isoformat())
    if request.method == 'POST' and action == 'approve_all_pending':
        count = 0
        with transaction.atomic():
            for registration in ShiftRegistration.objects.select_for_update().filter(
                work_date__range=(week, week_days[-1]), status='PENDING',
            ).select_related('employee','shift'):
                if registration.work_date < today:
                    continue
                day_problem = load_problem(registration.work_date, registration.work_date, strict_roster=True, registered_only=True, limit_seats=False)
                seat = registration_seat(day_problem, registration)
                issue = eligibility_issue(day_problem, seat, registration.employee_id, {}, require_registration=False) if seat else 'Ca đã đủ người hoặc không mở cho chức vụ này.'
                if issue:
                    continue
                registration.status = 'APPROVED'
                registration.rejection_reason = ''
                registration.reviewed_by = request.user
                registration.reviewed_at = timezone.now()
                registration.save(update_fields=['status','rejection_reason','reviewed_by','reviewed_at','updated_at'])
                count += 1
        messages.success(request, f'Đã duyệt tất cả {count} đăng ký hợp lệ đang chờ.')
        return redirect(reverse('ai_schedules') + '?tab=registration&week=' + week.isoformat())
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
        if request.GET.get('week') and week_days[-1] >= today:
            form.initial.update(start_date=max(today, week), end_date=week_days[-1])
        if day and day >= timezone.localdate():
            form.initial.update(start_date=day, end_date=day)
            if proposal and (proposal['start_date'], proposal['end_date']) != (day.isoformat(), day.isoformat()):
                proposal = None
    if request.method=='POST':
        action=request.POST.get('action')
        if action=='adjust_assignment' and proposal:
            try:
                work_date = parse_date(request.POST.get('work_date', ''))
                shift_id = int(request.POST.get('shift_id', '0'))
                old_employee_id = int(request.POST.get('old_employee_id', '0'))
                new_employee_id = int(request.POST.get('new_employee_id', '0'))
                if not work_date or not shift_id or not old_employee_id or not new_employee_id:
                    raise ValidationError('Thông tin điều chỉnh không hợp lệ.')
                registration = ShiftRegistration.objects.select_related('employee','shift').filter(
                    employee_id=new_employee_id, shift_id=shift_id, work_date=work_date,
                    status='APPROVED',
                ).first()
                if not registration:
                    raise ValidationError('Chỉ được điều chỉnh sang nhân viên có đăng ký đã duyệt.')
                problem = load_problem(work_date, work_date, strict_roster=True, registered_only=True, limit_seats=False)
                seat = next((seat for seat in problem.seats
                             if seat.day == work_date and seat.shift_id == shift_id), None)
                if seat is None:
                    raise ValidationError('Ca không còn vị trí phù hợp.')
                issue = eligibility_issue(problem, seat, new_employee_id, {}, require_registration=True)
                if issue:
                    raise ValidationError(issue)
                for row in proposal['rows']:
                    if (row['work_date'] == work_date.isoformat()
                            and row['shift_id'] == shift_id
                            and row['employee_id'] == old_employee_id):
                        row['employee_id'] = new_employee_id
                        break
                else:
                    raise ValidationError('Không tìm thấy nhân viên trong đề xuất.')
                request.session['ga_proposal'] = proposal
                messages.success(request, 'Đã điều chỉnh nhân viên trong đề xuất.')
            except (ValidationError, ValueError, TypeError) as exc:
                messages.error(request, exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return redirect(reverse('ai_schedules') + '?tab=publish&week=' + proposal['start_date'])
        elif action=='preview' and form.is_valid():
            tab = 'automatic'
            values=form.cleaned_data.copy()
            try:
                registered = True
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
            if proposal is None or not proposal.get('registered_only'):messages.error(request,'Đề xuất hết hạn/không tồn tại; tạo lại trước khi lưu.')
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
        registration_qs = ShiftRegistration.objects.filter(work_date__range=(week, week_days[-1]))
        employee_filter = request.GET.get('employee', '').strip()
        work_date_filter = request.GET.get('work_date', '').strip()
        shift_filter = request.GET.get('shift', '').strip()
        status_filter = request.GET.get('status', '').strip()
        if employee_filter.isascii() and employee_filter.isdecimal():
            registration_qs = registration_qs.filter(employee_id=int(employee_filter))
        if work_date_filter:
            try:
                registration_qs = registration_qs.filter(work_date=parse_date(work_date_filter))
            except (TypeError, ValueError):
                pass
        if shift_filter.isascii() and shift_filter.isdecimal():
            registration_qs = registration_qs.filter(shift_id=int(shift_filter))
        if status_filter in ('PENDING','APPROVED','REJECTED','ASSIGNED','PUBLISHED'):
            registration_qs = registration_qs.filter(status=status_filter)
        registrations = list(registration_qs
                             .select_related('shift','employee__position')
                             .order_by('work_date','shift__start_time','employee__full_name'))
        published = set(WorkSchedule.objects.filter(work_date__in=week_days, status='APPROVED')
                        .values_list('work_date', 'employee_id', 'shift_id'))
        for row in registrations:
            row.approved = (row.work_date, row.employee_id, row.shift_id) in published
        for day in {row.work_date for row in registrations if row.work_date >= today}:
            problem = load_problem(day, day, strict_roster=True, registered_only=True, limit_seats=False)
            for row in registrations:
                if row.work_date != day:
                    continue
                start, end = problem.windows.get((day, row.shift_id)) or shift_window(day, row.shift)
                row.duration = (end - start).total_seconds() / 3600
                seat = registration_seat(problem, row)
                row.block_reason = (eligibility_issue(problem, seat, row.employee_id, {}) if seat
                                    else 'Ca đã đủ người hoặc không mở cho chức vụ này.')
    grid = []
    if proposal and tab in ('automatic', 'publish'):
        week = date.fromisoformat(proposal['start_date'])
        week_days = [week + timedelta(days=i) for i in range((date.fromisoformat(proposal['end_date']) - week).days + 1)]
    if tab == 'registration' or (proposal and tab in ('automatic', 'publish')):
        approved_records = WorkSchedule.objects.filter(work_date__in=week_days, status='APPROVED').select_related('employee')
        entries = defaultdict(dict)
        for row in approved_records:
            entries[row.work_date, row.shift_id][row.employee_id] = row.employee.full_name
        if tab == 'registration':
            for row in registrations:
                entries[row.work_date, row.shift_id][row.employee_id] = row.employee.full_name
        else:
            people = dict(Employee.objects.values_list('pk', 'full_name'))
            for row in proposal['rows']:
                entries[date.fromisoformat(row['work_date']), row['shift_id']][row['employee_id']] = people.get(row['employee_id'], '')
        demand = defaultdict(int)
        configured_days = set()
        for row in ShiftDemand.objects.filter(work_date__in=week_days):
            demand[row.work_date, row.shift_id] += row.required_staff
            configured_days.add(row.work_date)
        for shift in Shift.objects.filter(is_active=True).order_by('start_time', 'pk'):
            cells = []
            for day in week_days:
                names = list(entries[day, shift.pk].values())
                required = demand[day, shift.pk] if day in configured_days else shift.required_staff
                cells.append({'date': day, 'shift_id': shift.pk, 'names': names, 'required': required, 'missing': max(0, required-len(names))})
            grid.append((shift, cells))
    if proposal:
        employees={e.pk:e for e in Employee.objects.select_related('position').filter(pk__in=[r['employee_id'] for r in proposal['rows']])}
        shifts={s.pk:s for s in Shift.objects.filter(pk__in=[r['shift_id'] for r in proposal['rows']])}
        rows=[]
        for r in proposal['rows']:
            approved_ids = ShiftRegistration.objects.filter(
                work_date=r['work_date'], shift_id=r['shift_id'], status='APPROVED',
            ).values_list('employee_id', flat=True)
            candidates = Employee.objects.filter(pk__in=approved_ids).select_related('position').order_by('full_name')
            rows.append({
                'day':r['work_date'],'employee':employees.get(r['employee_id']),
                'employee_id':r['employee_id'],'shift':shifts.get(r['shift_id']),
                'shift_id':r['shift_id'],'candidates':candidates,
            })
    if action == 'preview' and form.errors:
        tab = 'automatic'
    if action in ('publish', 'save'):
        tab = 'publish'
    return render(request,'admin/ai/schedules.html',{'admin_page':'ai-schedule','form':form,'proposal':proposal,'rows':rows,
        'tab': tab if tab in ('demand','registration','automatic','publish') else 'demand',
        'can_set_demand': can_set_demand, 'demand_form': demand_form,
        'demands': ShiftDemand.objects.filter(work_date__gte=timezone.localdate()).select_related('shift','position').order_by('work_date','shift__start_time')[:100],
        'registrations': registrations, 'roster_grid': grid, 'week_days': week_days, 'week_start': week,
        'week_end': week_days[-1], 'previous_week': week-timedelta(days=7), 'next_week': week+timedelta(days=7),
        'registration_employees': Employee.objects.filter(is_active=True).order_by('full_name'),
        'registration_shifts': Shift.objects.filter(is_active=True).order_by('start_time','pk'),
        'filter_employee': request.GET.get('employee',''),
        'filter_work_date': request.GET.get('work_date',''),
        'filter_shift': request.GET.get('shift',''),
        'filter_status': request.GET.get('status',''),
        'status_filters': [
            ('PENDING','Chờ duyệt'), ('APPROVED','Đã duyệt'), ('REJECTED','Từ chối'),
            ('ASSIGNED','Đã phân ca'), ('PUBLISHED','Đã công bố'),
        ]})

def customer_recommendations(request):
    from .ai.hybrid_service import operational_recommend
    from .ai.menu_preferences import FLAVORS, preferences, verified_recommendations
    from .report_service import management_report_source

    profile = None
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
        rows = verified_recommendations(filters, request.user, limit=3)
    else:
        try:
            profile = operational_recommend(request.user, n=3, source=management_report_source(request),
                                            audit=get_role(request.user) == 'CUSTOMER', evaluate_models=False)
            rows = profile['recommendations']
        except (ValueError, OSError, ImportError, RuntimeError):
            rows = verified_recommendations({}, request.user, limit=3)
    dishes = [{**serialize_item(row['item']), 'recommendation_reason': row['reason']} for row in rows]
    return render(request, 'customer/ai/recommendations.html', {
        'dishes': dishes, 'page': 'recommendations', 'flavors': FLAVORS, 'profile': profile,
        'flavor': flavor, 'query': query, 'budget': budget,
    })

@role_required('ADMIN','MANAGER')
@capability_required('customers.view_order')
@capability_required('customers.view_menuitem')
def recommendation_demo(request):
    from django.core.paginator import Paginator
    from .ai.hybrid_service import operational_recommend
    from .models import AIMessage

    customers = [user for user in get_user_model().objects.filter(is_active=True).order_by('username')
                 if get_role(user) == 'CUSTOMER']
    selected = request.GET.get('customer')
    from .report_service import management_report_source

    source = management_report_source(request)
    customer = next((user for user in customers if str(user.pk) == selected), None) or (customers[0] if customers else None)
    issued = sum(sum(source.get('source_type') == 'MENU_ITEM' for source in sources)
                 for sources in AIMessage.objects.filter(conversation__user=customer,
                     intent='MENU_RECOMMENDATION').values_list('sources', flat=True).iterator()) if customer else 0
    research = request.GET.get('research') == '1'
    profile = operational_recommend(customer, n=3, audit=True, source=source,
                                    evaluate_models=research, dining_profile=True)
    dining_page = Paginator(profile.pop('dining_orders'), 15).get_page(request.GET.get('history_page'))
    if request.headers.get('X-Popup-Fragment') == '1':
        response = render(request, 'admin/ai/_dining_history.html', {'dining_page': dining_page, 'selected': customer})
        response['X-Popup-Fragment'] = '1'
        response['Cache-Control'] = 'private, no-store'
        return response
    return render(request, 'admin/ai/recommendations.html', {
        'admin_page': 'recommendation-demo', 'customers': customers, 'selected': customer,
        'chat_cards_issued': issued,
        'source': source, 'research': research, 'dining_page': dining_page, **profile,
    })
