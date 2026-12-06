"""Add only vacant staffing seats; approvals use actual time, never Attendance."""
from collections import defaultdict,Counter
from datetime import date,datetime,time,timedelta
import random
from django.core.exceptions import ValidationError,PermissionDenied
from django.db import transaction
from django.utils import timezone
from .models import Employee,Shift,WorkSchedule,Payroll,RestaurantInfo
from .rbac import get_role,has_capability


def week_start(day):return day-timedelta(days=day.weekday())
def window(day,shift):
    a=timezone.make_aware(datetime.combine(day,shift.start_time));b=timezone.make_aware(datetime.combine(day,shift.end_time))
    return a,b if b>a else b+timedelta(days=1)
def hours_by_week(intervals):
    totals=defaultdict(float)
    for a,b in intervals:
        while a<b:
            local=timezone.localtime(a);boundary=timezone.make_aware(datetime.combine(local.date()+timedelta(days=1),datetime.min.time()));stop=min(b,boundary);totals[week_start(local.date())]+=(stop-a).total_seconds()/3600;a=stop
    return totals


def preview_staff_weeks(reference_date, *, start_date=None, end_date=None, selected_shifts=None, round_the_clock=False):
    start=start_date or week_start(reference_date)-timedelta(days=7);end=end_date or start+timedelta(days=13)
    if end<start or (end-start).days>30:raise ValidationError('Khoảng phân ca phải từ 1 đến 31 ngày.')
    people={e.pk:e for e in Employee.objects.filter(is_active=True,user__is_active=True,employment_status='ACTIVE',position__is_active=True).select_related('user','position').order_by('pk') if get_role(e.user) in ('STAFF','MANAGER','ADMIN')}
    shifts=list(selected_shifts) if selected_shifts is not None else list(Shift.objects.filter(is_active=True).exclude(name__in=[s[0] for s in ROUND_CLOCK_SHIFTS]).order_by('start_time','pk'));info=RestaurantInfo.objects.filter(is_active=True).first()
    if not people or not shifts or (not info and not round_the_clock):raise ValidationError('Cần hồ sơ nhân viên, ca làm và giờ mở cửa đang hoạt động.')
    records=list(WorkSchedule.objects.filter(start_at__lt=timezone.make_aware(datetime.combine(end+timedelta(days=8),datetime.min.time())),end_at__gt=timezone.make_aware(datetime.combine(start-timedelta(days=7),datetime.min.time()))))
    blocks=defaultdict(list);coverage=defaultdict(set);cancelled=set()
    for row in records:
        if row.status=='CANCELLED':cancelled.add((row.work_date,row.shift_id));continue
        blocks[row.employee_id].append((row.start_at,row.end_at));coverage[(row.work_date,row.shift_id)].add(row.employee_id)
    frozen=list(Payroll.objects.filter(status__in=['APPROVED','PAID']).values_list('employee_id','period__start_date','period__end_date'))
    seats=[];skipped=[]
    for offset in range((end-start).days+1):
        day=start+timedelta(days=offset)
        for shift in shifts:
            a,b=window(day,shift)
            if not round_the_clock:
                opening=timezone.make_aware(datetime.combine(day,info.opening_time));closing=timezone.make_aware(datetime.combine(day,info.closing_time))
                if closing<=opening:closing+=timedelta(days=1)
                if a<opening or b>closing:raise ValidationError('Giờ ca vượt giờ mở cửa; cần quản lý kiểm tra.')
            count=max(0,shift.required_staff-len(coverage[(day,shift.pk)]))
            if count and (day,shift.pk) in cancelled:skipped.append({'date':str(day),'shift_id':shift.pk,'reason':'Giữ nguyên ca đã được quản lý hủy.'});continue
            seats.extend((day,shift,a,b) for _ in range(count))
    best=None
    for seed in range(64):
        rng=random.Random(seed);assigned=defaultdict(list);rows=[];missing=[]
        totals=Counter({pk:sum(start<=timezone.localtime(a).date()<=end for a,b in blocks[pk]) for pk in people})
        for day,shift,a,b in seats:
            candidates=[]
            for pk,e in people.items():
                if e.hire_date>day or any(eid==pk and begin<=day<=finish for eid,begin,finish in frozen):continue
                intervals=blocks[pk]+assigned[pk]
                if any(left<b and right>a or (a-right if right<=a else left-b).total_seconds()<11*3600 for left,right in intervals):continue
                all_intervals=[*intervals,(a,b)];week=week_start(day);n=sum(week_start(timezone.localtime(x).date())==week for x,y in all_intervals)
                if n>6 or any(h>48 for wk,h in hours_by_week(all_intervals).items() if wk in hours_by_week([(a,b)])):continue
                candidates.append((n,totals[pk],rng.random(),pk))
            if not candidates:missing.append({'date':str(day),'shift_id':shift.pk});continue
            pk=min(candidates)[-1];totals[pk]+=1;assigned[pk].append((a,b));rows.append({'employee_id':pk,'shift_id':shift.pk,'work_date':day,'start_at':a,'end_at':b})
        score=(len(missing),max(totals.values())-min(totals.values()),sum(v*v for v in totals.values()))
        if best is None or score<best[0]:best=(score,rows,missing,totals)
    return {'start':start,'end':end,'rows':best[1],'missing':best[2],'skipped':skipped,'staff':[{'employee_id':pk,'username':e.user.username,'name':e.full_name,'position':e.position.name,'role':get_role(e.user),'total':best[3][pk]} for pk,e in people.items()],
        'policy':'Giữ chuyên môn/chức vụ hiện hữu; số suất nhân viên chung theo Shift.required_staff; nghỉ >=11h, <=48h và <=6ca/tuần. Không suy ra đủ mọi chức vụ trong từng ca.'}


@transaction.atomic
def apply_staff_weeks(reference_date,*,actor,**planning):
    if get_role(actor) not in ('ADMIN','MANAGER') or not has_capability(actor,'customers.add_workschedule') or not has_capability(actor,'customers.change_workschedule'):raise PermissionDenied
    list(Employee.objects.select_for_update().order_by('pk'));list(Shift.objects.select_for_update().order_by('pk'))
    plan=preview_staff_weeks(reference_date,**planning)
    if plan['missing']:raise ValidationError('Chưa đủ nhân sự hợp lệ; không nhập lịch thiếu hoặc chồng giờ.')
    from .audit_service import record
    from .personnel_service import period_frozen
    now=timezone.now();created=[]
    for row in plan['rows']:
        if period_frozen(row['employee_id'],row['work_date']):raise ValidationError('Kỳ lương đã khóa.')
        obj=WorkSchedule(**row,source='MANUAL',status='APPROVED',approved_by=actor,approved_at=now,note='Phân ca bổ sung theo yêu cầu chủ hệ thống ngày '+timezone.localdate().isoformat()+'; duyệt tại thời điểm thực; lịch không xác nhận đã đi làm.')
        obj.full_clean();obj.save();created.append(obj.pk)
        record(action='STAFF_WEEK_ASSIGNMENT_APPROVED',entity=obj,actor=actor,after={'reference_date':str(reference_date),'retrospective':obj.end_at<now,'attendance_created':False})
    return plan,created


ROUND_CLOCK_SHIFTS = (
    ('Ca đêm 24h',time(0),time(8)),
    ('Ca sáng 24h',time(8),time(16)),
    ('Ca chiều 24h',time(16),time(0)),
)


def round_clock_shifts(*,create=False):
    shifts=[]
    for index,(name,start,end) in enumerate(ROUND_CLOCK_SHIFTS):
        shift=Shift.objects.filter(name=name).first()
        if shift:
            if (shift.start_time,shift.end_time)!=(start,end) or not shift.is_active:
                raise ValidationError('Cấu hình ca 24h đã có khác giờ hoặc không hoạt động; không tự ghi đè.')
        elif create:
            shift=Shift(name=name,start_time=start,end_time=end,required_staff=1)
            shift.full_clean();shift.save()
        else:
            shift=Shift(pk=-index-1,name=name,start_time=start,end_time=end,required_staff=1)
        shifts.append(shift)
    return shifts


def preview_round_clock_week(start):
    if start.weekday()!=0 or start<=timezone.localdate():raise ValidationError('Lịch 24h mới phải bắt đầu từ thứ Hai trong tương lai.')
    return preview_staff_weeks(start,start_date=start,end_date=start+timedelta(days=6),selected_shifts=round_clock_shifts(),round_the_clock=True)


@transaction.atomic
def apply_round_clock_week(start,*,actor):
    if get_role(actor) not in ('ADMIN','MANAGER') or not has_capability(actor,'customers.add_workschedule') or not has_capability(actor,'customers.change_workschedule'):raise PermissionDenied
    if start.weekday()!=0 or start<=timezone.localdate():raise ValidationError('Không áp dụng cấu hình 24h vào lịch quá khứ hoặc tuần đang diễn ra.')
    list(Employee.objects.select_for_update().order_by('pk'));list(Shift.objects.select_for_update().order_by('pk'))
    shifts=round_clock_shifts(create=True)
    return apply_staff_weeks(start,actor=actor,start_date=start,end_date=start+timedelta(days=6),selected_shifts=shifts,round_the_clock=True)
