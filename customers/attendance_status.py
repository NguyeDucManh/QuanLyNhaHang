"""Own-account attendance readiness; same time window as personnel_service.punch."""
from django.utils import timezone
from decimal import Decimal, ROUND_HALF_UP
from .employee_identity import operational_employees
from .models import WorkSchedule


def worked_minutes(hours):
    return int((Decimal(str(hours)) * 60).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def worked_time_label(hours):
    whole, minutes = divmod(worked_minutes(hours), 60)
    return f'{whole} giờ {minutes} phút' if whole and minutes else f'{minutes} phút' if minutes else f'{whole} giờ'


def punch_state(schedule,now=None):
    now=now or timezone.now();attendance=getattr(schedule,'attendance',None)
    inside=schedule.status=='APPROVED' and schedule.start_at-timezone.timedelta(hours=1)<=now<=schedule.end_at+timezone.timedelta(hours=4)
    check_in=attendance.check_in_time if attendance else None;check_out=attendance.check_out_time if attendance else None
    locked=bool(attendance and attendance.confirmed_at)
    seconds=max(0,((check_out or now)-check_in).total_seconds()) if check_in else 0
    return {'can_check_in':inside and not attendance,'can_check_out':inside and bool(check_in) and not check_out and not locked and now>check_in,
        'check_in_time':check_in.isoformat() if check_in else None,'check_out_time':check_out.isoformat() if check_out else None,'worked_hours':round(seconds/3600,2)}


def attendance_context(user):
    now = timezone.now()
    employee = operational_employees().select_related('face_profile', 'position').filter(user=user).first()
    schedules = []
    reason, code = 'Tài khoản chưa liên kết hồ sơ nhân viên đang hoạt động.', 'NO_EMPLOYEE'
    if employee:
        own = WorkSchedule.objects.filter(employee=employee)
        schedules = list(own.filter(status='APPROVED', start_at__lte=now+timezone.timedelta(hours=1),
            end_at__gte=now-timezone.timedelta(hours=4)).select_related('shift','attendance').order_by('start_at')[:20])
        if schedules:
            reason, code = 'Có ca đã duyệt trong thời gian cho phép chấm công.', 'AVAILABLE'
        elif own.filter(status='DRAFT', start_at__lte=now+timezone.timedelta(hours=1), end_at__gte=now-timezone.timedelta(hours=4)).exists():
            reason, code = 'Ca làm trong thời gian này đang ở trạng thái nháp, chưa được quản lý duyệt.', 'UNAPPROVED'
        elif own.filter(status='APPROVED').exists():
            reason, code = 'Có ca đã duyệt nhưng ngoài thời gian chấm công (từ 1 giờ trước đến 4 giờ sau ca).', 'OUTSIDE_WINDOW'
        elif own.filter(status='DRAFT').exists():
            reason, code = 'Ca làm đang ở trạng thái nháp, chưa được quản lý duyệt.', 'UNAPPROVED'
        elif own.exists():
            reason, code = 'Các ca hiện có đã hủy; chưa có ca được duyệt để chấm công.', 'CANCELLED'
        else:
            reason, code = 'Bạn chưa được xếp ca làm. Liên hệ quản lý tạo và duyệt ca.', 'NO_SCHEDULE'
    next_schedule=WorkSchedule.objects.filter(employee=employee,status='APPROVED',end_at__gte=now).select_related('shift').order_by('start_at').first() if employee else None
    return {'employee': employee, 'schedules': schedules, 'schedule_reason': reason, 'schedule_status': code,'next_schedule':next_schedule}
