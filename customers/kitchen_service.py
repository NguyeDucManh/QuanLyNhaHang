"""Kitchen transitions share Order -> OrderItem locks with every order mutation."""
from django.core.exceptions import ValidationError
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from .models import Order, OrderItem
from .business_service import save_validated
from .order_service import require_actor, recalculate_totals, ACTIVE_ORDER_STATUSES
from .realtime import notify_order_changed

TRANSITIONS = {
    'DRAFT': ('QUEUED', 'CANCELLED'),
    'QUEUED': ('PREPARING', 'CANCELLED'),
    'PREPARING': ('READY',),
    'READY': (), 'CANCELLED': (),
}


def change_item_state(item, status, *, now=None):
    """Internal primitive: caller owns Order and item locks in an atomic transaction."""
    if status not in TRANSITIONS.get(item.kitchen_status, ()):
        raise ValidationError('Không được chuyển trạng thái bếp của món như yêu cầu.')
    now = now or timezone.now()
    if status == OrderItem.KitchenStatus.QUEUED:
        item.queued_at = now
        if settings.KITCHEN_AUTO_COMPLETE:
            item.extras = {**item.extras, 'demo_kitchen_requested': True}
    elif status == OrderItem.KitchenStatus.PREPARING:
        item.preparing_at = now
    elif status == OrderItem.KitchenStatus.READY:
        item.ready_at = now
    item.kitchen_status = status
    return save_validated(item)


def queue_drafts(order):
    """Called inside confirmation/send transactions; retries do not overwrite timestamps."""
    now = timezone.now()
    lines = list(order.items.select_for_update().filter(kitchen_status='DRAFT').order_by('pk'))
    for line in lines:
        change_item_state(line, OrderItem.KitchenStatus.QUEUED, now=now)
    return len(lines)


@transaction.atomic
def send_order_to_kitchen(order_id, *, actor):
    require_actor(actor, 'change_order')
    require_actor(actor, 'change_orderitem')
    order = Order.objects.select_for_update().get(pk=order_id)
    from .rbac import require_order_scope
    require_order_scope(order, actor)
    if order.status not in (Order.Status.CONFIRMED, Order.Status.PREPARING):
        raise ValidationError('Xác nhận đơn trước khi gửi món mới vào bếp; đơn kết thúc không thể gửi.')
    count=queue_drafts(order)
    if count:
        notify_order_changed(order.pk)
    return count


@transaction.atomic
def transition_kitchen_item(order_id, item_id, status, *, actor):
    from django.core.exceptions import PermissionDenied
    from .rbac import can_change_kitchen
    if status in ('PREPARING', 'READY') and not can_change_kitchen(actor):
        raise PermissionDenied
    require_actor(actor, 'change_order')
    require_actor(actor, 'change_orderitem')
    # Starting a line can transition the whole order. Take area/table locks
    # first, as QR checkout and the order transition service do.
    if status == OrderItem.KitchenStatus.PREPARING:
        from .booking_service import lock_areas
        from .models import RestaurantTable

        snapshot = Order.objects.get(pk=order_id)
        if snapshot.table_id:
            lock_areas()
            RestaurantTable.objects.select_for_update().get(pk=snapshot.table_id)
    order = Order.objects.select_for_update().get(pk=order_id)
    from .rbac import require_order_scope
    require_order_scope(order, actor)
    if status == OrderItem.KitchenStatus.PREPARING and order.table_id != snapshot.table_id:
        raise ValidationError('Đơn vừa đổi bàn. Vui lòng tải lại trước khi chế biến.')
    if order.status not in ACTIVE_ORDER_STATUSES:
        raise ValidationError('Đơn đã kết thúc; không thể thao tác bếp.')
    item = OrderItem.objects.select_for_update().filter(pk=item_id, order=order).first()
    if not item:
        raise ValidationError('Món không thuộc đơn hàng này.')
    if status in ('QUEUED','PREPARING','READY') and order.status == Order.Status.PENDING:
        raise ValidationError('Cần xác nhận đơn trước khi gửi hoặc chế biến món.')
    now=timezone.now()
    if status==OrderItem.KitchenStatus.READY:
        if item.kitchen_status!=OrderItem.KitchenStatus.PREPARING:
            raise ValidationError('Chỉ món đang chế biến mới được làm xong.')
        from .inventory_service import consume_order_item
        consume_order_item(item,actor,now=now)
    change_item_state(item, status, now=now)
    if status == OrderItem.KitchenStatus.PREPARING and order.status == Order.Status.CONFIRMED:
        from .order_service import transition_order
        transition_order(order.pk, Order.Status.PREPARING, actor=actor)
    if status == OrderItem.KitchenStatus.CANCELLED:
        recalculate_totals(order)
    notify_order_changed(order.pk,item.pk)
    return item


@transaction.atomic
def mark_served(order_id, item_id, *, actor):
    from django.core.exceptions import PermissionDenied
    from .rbac import get_role
    from .service_dispatch import current_assignee

    require_actor(actor, 'change_order')
    order = Order.objects.select_for_update().get(pk=order_id)
    employee = getattr(actor, 'employee', None)
    if get_role(actor) == 'STAFF' and (not employee or current_assignee(order) != employee):
        raise PermissionDenied
    item = order.items.select_for_update().filter(pk=item_id, kitchen_status='READY').first()
    if not item or order.status not in (Order.Status.CONFIRMED, Order.Status.PREPARING):
        raise ValidationError('Chỉ xác nhận phục vụ món sẵn sàng trong phiên đang mở.')
    if not item.extras.get('served_at'):
        item.extras = {**item.extras, 'served_at': timezone.now().isoformat(), 'served_by': actor.pk}
        item.save(update_fields=['extras'])
        notify_order_changed(order.pk, item.pk)
