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
    'QUEUED': ('PREPARING', 'READY', 'CANCELLED'),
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
    from .inventory_service import validate_order_stock
    validate_order_stock(lines)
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
    # A kitchen action can transition the whole order. Take area/table locks
    # first, as QR checkout and the order transition service do.
    updates_order = status in (OrderItem.KitchenStatus.PREPARING, OrderItem.KitchenStatus.READY)
    if updates_order:
        from .booking_service import lock_areas
        from .models import RestaurantTable

        snapshot = Order.objects.get(pk=order_id)
        if snapshot.table_id:
            lock_areas()
            RestaurantTable.objects.select_for_update().get(pk=snapshot.table_id)
    order = Order.objects.select_for_update().get(pk=order_id)
    from .rbac import require_order_scope
    require_order_scope(order, actor)
    if updates_order and order.table_id != snapshot.table_id:
        raise ValidationError('Đơn vừa đổi bàn. Vui lòng tải lại trước khi chế biến.')
    item = OrderItem.objects.select_for_update().filter(pk=item_id, order=order).first()
    if not item:
        raise ValidationError('Món không thuộc đơn hàng này.')
    if status == OrderItem.KitchenStatus.READY and item.kitchen_status == status:
        return item
    if order.status not in ACTIVE_ORDER_STATUSES:
        raise ValidationError('Đơn đã kết thúc; không thể thao tác bếp.')
    if status in ('QUEUED','PREPARING','READY') and order.status == Order.Status.PENDING:
        raise ValidationError('Cần xác nhận đơn trước khi gửi hoặc chế biến món.')
    now=timezone.now()
    if status == OrderItem.KitchenStatus.QUEUED:
        from .inventory_service import validate_order_stock
        validate_order_stock([item])
    if status==OrderItem.KitchenStatus.READY:
        from .inventory_service import consume_order_item
        consume_order_item(item,actor,now=now)
    change_item_state(item, status, now=now)
    if updates_order and order.status == Order.Status.CONFIRMED:
        from .order_service import transition_order
        transition_order(order.pk, Order.Status.PREPARING, actor=actor)
    if status == OrderItem.KitchenStatus.CANCELLED:
        recalculate_totals(order)
    notify_order_changed(order.pk,item.pk)
    return item


@transaction.atomic
def mark_served(order_id, item_id, *, actor):
    from django.core.exceptions import PermissionDenied
    from .rbac import can_change_kitchen

    require_actor(actor, 'change_order')
    if not can_change_kitchen(actor):
        raise PermissionDenied('Chỉ quản trị viên được xác nhận đã phục vụ.')
    order = Order.objects.select_for_update().get(pk=order_id)
    item = order.items.select_for_update().filter(pk=item_id, kitchen_status='READY').first()
    if not item or order.status not in (Order.Status.CONFIRMED, Order.Status.PREPARING):
        raise ValidationError('Chỉ xác nhận phục vụ món sẵn sàng trong phiên đang mở.')
    if not item.extras.get('served_at'):
        item.extras = {**item.extras, 'served_at': timezone.now().isoformat(), 'served_by': actor.pk}
        item.save(update_fields=['extras'])
        notify_order_changed(order.pk, item.pk)
