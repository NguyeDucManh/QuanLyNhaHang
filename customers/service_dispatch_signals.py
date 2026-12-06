from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Attendance, Booking, BookingVisit, Employee, Shift, WorkSchedule
from .service_dispatch import enabled, plan_booking, reconcile_schedule


@receiver(post_save, sender=Booking)
@receiver(post_save, sender=BookingVisit)
def plan_after_commit(sender, instance, raw, **kwargs):
    if not raw and enabled():
        pk = instance.pk if sender == Booking else instance.booking_id
        transaction.on_commit(lambda: plan_booking(pk), robust=True)


@receiver(post_save, sender=Attendance)
@receiver(post_save, sender=WorkSchedule)
def roster_after_commit(sender, instance, raw, **kwargs):
    if raw or not enabled() or (sender == WorkSchedule and instance.status == 'DRAFT'):
        return
    pk = instance.pk if sender == WorkSchedule else instance.work_schedule_id
    def refresh():
        reconcile_schedule(pk, attendance=sender == Attendance)
        from .booking_advanced_service import notify_floor_changed
        notify_floor_changed()
    transaction.on_commit(refresh, robust=True)


@receiver(post_save, sender=Employee)
@receiver(post_save, sender=Shift)
def roster_change_after_commit(sender, instance, raw, **kwargs):
    if raw or not enabled():
        return
    scope = {'employee_id' if sender == Employee else 'shift_id': instance.pk}
    def refresh():
        from django.utils import timezone
        for pk in WorkSchedule.objects.filter(**scope, end_at__gt=timezone.now()).values_list('pk', flat=True):
            reconcile_schedule(pk)
        from .booking_advanced_service import notify_floor_changed
        notify_floor_changed()
    transaction.on_commit(refresh, robust=True)
