"""Process only explicitly marked demo items, using durable kitchen timestamps."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .booking_service import lock_areas
from .inventory_service import consume_order_item
from .kitchen_service import change_item_state
from .models import BookingVisit, Order, OrderItem
from .rbac import has_capability
from .realtime import notify_order_changed
from .service_dispatch import current_assignee, dispatch_order


@transaction.atomic
def process_order(order_id, *, now):
    lock_areas()
    # Direct staff-created orders may not have an assignment yet.
    dispatch_order(order_id)
    order = Order.objects.select_for_update().filter(pk=order_id, status__in=['CONFIRMED', 'PREPARING']).first()
    if not order or (order.booking_id and not BookingVisit.objects.filter(booking_id=order.booking_id, state='CHECKED_IN').exists()):
        return 0
    employee = current_assignee(order)
    if not employee or not has_capability(employee.user, 'customers.change_orderitem'):
        return 0
    count = 0
    items = order.items.select_for_update().filter(kitchen_status__in=['QUEUED', 'PREPARING'],
                                                    extras__demo_kitchen_requested=True).order_by('pk')
    for item in items:
        if item.kitchen_status == 'QUEUED':
            started = max(now, item.queued_at)
            item.extras = {**item.extras, 'demo_kitchen_due': (started + timezone.timedelta(
                seconds=settings.KITCHEN_AUTO_COMPLETE_SECONDS)).isoformat()}
            change_item_state(item, 'PREPARING', now=started)
            count += 1
        elif item.extras.get('demo_kitchen_due') and parse_datetime(item.extras['demo_kitchen_due']) <= now:
            try:
                with transaction.atomic():
                    consume_order_item(item, employee.user, now=now)
                    item.extras = {**item.extras, 'demo_kitchen_finished': True}
                    change_item_state(item, 'READY', now=now)
            except ValidationError:
                continue  # Keep the item visible in the kitchen while stock is resolved.
            count += 1
    if count:
        if order.status == 'CONFIRMED':
            order.status = 'PREPARING'
            order.save(update_fields=['status'])
        notify_order_changed(order.pk)
    return count


def run_due(*, now=None):
    if not settings.KITCHEN_AUTO_COMPLETE:
        return 0
    candidates = OrderItem.objects.filter(order__status__in=['CONFIRMED', 'PREPARING'],
        extras__demo_kitchen_requested=True, kitchen_status__in=['QUEUED', 'PREPARING']).values_list('order_id', flat=True).order_by('order_id').distinct()
    now = now or timezone.now()
    return sum(process_order(pk, now=now) for pk in list(candidates))
