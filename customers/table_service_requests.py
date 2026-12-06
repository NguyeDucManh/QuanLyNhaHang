from asgiref.sync import async_to_sync
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.layers import get_channel_layer
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .booking_service import lock_areas, overlapping_bookings
from .models import Booking, Order, RestaurantTable, TableServiceRequest
from .order_service import ACTIVE_ORDER_STATUSES, create_order, open_order_from_booking, transition_order
from .rbac import capability_required, get_role
from .table_assignment_service import staff_table_ids


def pending():
    return TableServiceRequest.objects.filter(status=TableServiceRequest.Status.PENDING,
                                              created_at__gte=timezone.now() - timezone.timedelta(minutes=30))


def holds(table):
    now = timezone.now()
    return overlapping_bookings(now, now + timezone.timedelta(microseconds=1)).filter(table=table)


def can_request(table, user, token):
    if not user.is_authenticated or not user.is_active or get_role(user) != 'CUSTOMER':
        return False
    # A cart that already belonged to an earlier order must not silently open a replacement.
    return (bool(token) and table.status != RestaurantTable.Status.OCCUPIED
            and not Order.objects.filter(table=table, status__in=ACTIVE_ORDER_STATUSES).exists()
            and not holds(table).exclude(user=user, status=Booking.Status.CONFIRMED).exists())


@login_required
@require_POST
def request_service(request):
    from .table_qr import usable_tables
    token = request.session.get('table_qr')
    if not token:
        raise Http404
    with transaction.atomic():
        lock_areas()
        table = get_object_or_404(usable_tables().select_for_update(of=('self',)), qr_token=token)
        tickets = TableServiceRequest.objects.filter(table=table, customer=request.user)
        if request.session.get('table_qr_order_id') or not can_request(table, request.user, token):
            messages.error(request, 'Không thể mở yêu cầu cho bàn này. Vui lòng liên hệ nhân viên.')
        elif not tickets.filter(status='REJECTED', created_at__gte=timezone.now() - timezone.timedelta(minutes=5)).exists():
            tickets.filter(status='PENDING').exclude(pk__in=pending()).update(status='REJECTED')
            tickets.filter(status='PENDING').exclude(qr_token=token).update(status='REJECTED')
            tickets.get_or_create(table=table, customer=request.user, status='PENDING', defaults={'qr_token': token})
    return redirect('customer_cart')


def notify(customer_id):
    channel = get_channel_layer()
    transaction.on_commit(lambda: async_to_sync(channel.group_send)(
        f'qr.service.{customer_id}', {'type': 'service.changed'}), robust=True)


@capability_required('customers.add_order')
@require_GET
def queue(request):
    scope = staff_table_ids(request.user)
    rows = pending().select_related('customer', 'table').order_by('created_at', 'pk')
    if scope is not None:
        rows = rows.filter(table_id__in=scope)
    response = render(request, 'admin/business/service_requests.html', {'service_requests': rows[:100], 'admin_page': 'orders'})
    response['Cache-Control'] = 'no-store'
    return response


@capability_required('customers.add_order')
@require_POST
def decide(request, pk):
    from .table_qr import open_orders, usable_tables
    try:
        with transaction.atomic():
            lock_areas()
            ticket = get_object_or_404(TableServiceRequest.objects.select_for_update(), pk=pk)
            scope = staff_table_ids(request.user)
            if scope is not None and ticket.table_id not in scope:
                raise PermissionDenied
            if not pending().filter(pk=ticket.pk).exists():
                return redirect('table_service_queue')
            decision = request.POST.get('decision')
            if decision == 'approve':
                table = get_object_or_404(usable_tables().select_for_update(of=('self',)),
                                          pk=ticket.table_id, qr_token=ticket.qr_token)
                if not ticket.customer.is_active or get_role(ticket.customer) != 'CUSTOMER':
                    raise ValidationError('Tài khoản khách không còn đủ điều kiện.')
                order = open_orders(table, ticket.customer).first()
                if order is None:
                    if table.status == RestaurantTable.Status.OCCUPIED:
                        raise ValidationError('Bàn đang phục vụ. Vui lòng kiểm tra phiên hiện tại.')
                    bookings = list(holds(table)[:2])
                    if bookings:
                        if len(bookings) != 1 or bookings[0].user_id != ticket.customer_id:
                            raise ValidationError('Bàn thuộc đặt chỗ của khách khác.')
                        order = open_order_from_booking(bookings[0].pk, actor=request.user)
                    else:
                        order = create_order(actor=request.user, items=[], request_key=ticket.request_key,
                                             customer=ticket.customer, table=table, order_type=Order.Type.DINE_IN,
                                             open_qr_session=True)
                    if order.status == Order.Status.PENDING:
                        transition_order(order.pk, Order.Status.CONFIRMED, actor=request.user)
                if not open_orders(table, ticket.customer).filter(pk=order.pk).exists():
                    raise ValidationError('Phiên phục vụ không còn hợp lệ.')
                ticket.order = order
                ticket.status = TableServiceRequest.Status.APPROVED
            elif decision == 'reject':
                ticket.status = TableServiceRequest.Status.REJECTED
            else:
                raise ValidationError('Thao tác không hợp lệ.')
            ticket.save(update_fields=['status', 'order'])
            notify(ticket.customer_id)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    return redirect('table_service_queue')


class ServiceUpdates(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope['user']
        if not user.is_authenticated or not user.is_active or not self.scope['session'].get('table_qr'):
            await self.close()
            return
        self.group = f'qr.service.{user.pk}'
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, 'group'):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def service_changed(self, event):
        await self.send_json({'changed': True})
