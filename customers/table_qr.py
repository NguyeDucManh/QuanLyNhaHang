import json
import uuid
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from io import BytesIO
from urllib.parse import urlsplit

import qrcode
from PIL import Image, ImageDraw, ImageFont
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import get_script_prefix, reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .audit_service import audit_actor
from .business_service import lock_request, save_validated
from .booking_service import lock_areas
from .commerce_service import combo_values
from .kitchen_service import change_item_state
from .menu_service import session_cart, validated_cart_quantities
from .models import Booking, BookingVisit, Order, OrderItem, RestaurantTable, TableOrderSubmission, TableServiceRequest
from .order_service import (ACTIVE_ORDER_STATUSES, _create_order, _open_order_from_booking, append_order_item,
                            confirm_qr_order, recalculate_totals)
from .rbac import capability_required, get_role
from .realtime import notify_order_changed

SALT = 'customers.table-qr.checkout'
CART_FIELDS = ('cart', 'combo_cart', 'topping_cart')


def qr_origin():
    base = settings.TABLE_QR_BASE_URL
    try:
        origin = urlsplit(base)
        if (origin.scheme in ('http', 'https') and origin.hostname
                and origin.hostname not in ('localhost', '0.0.0.0', '::', '::1')
                and not origin.hostname.startswith('127.')
                and not (origin.username or origin.password or origin.path not in ('', '/') or origin.query or origin.fragment)):
            return base.rstrip('/')
    except ValueError:
        pass
    return ''


def qr_url(table):
    base = qr_origin()
    if not base or not table.qr_token:
        return ''
    path = reverse('table_qr_scan', args=[table.qr_token])
    return base + '/' + path.removeprefix(get_script_prefix()).lstrip('/')


def public_qr_connected(hostname):
    connection = HTTPSConnection(hostname, timeout=3)
    try:
        path = '/' + reverse('health').removeprefix(get_script_prefix()).lstrip('/')
        connection.request('GET', path, headers={'ngrok-skip-browser-warning': '1'})
        response = connection.getresponse()
        return response.status == 200 and json.loads(response.read(512)) == {'status': 'ok'}
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


@require_GET
def floor_connection(request):
    hostname = settings.TUNNEL_HOST
    if not hostname or not settings.TABLE_QR_PUBLIC_FLOOR:
        raise Http404
    connected = request.is_secure() and request.get_host() == hostname
    if not connected:
        connected = cache.get_or_set(f'table-qr-tunnel:{hostname}',
                                     lambda: public_qr_connected(hostname), timeout=15)
    response = JsonResponse({'connected': connected})
    response['Cache-Control'] = 'no-store'
    return response


@capability_required('customers.change_restauranttable')
@require_GET
def manage(request, pk):
    table = get_object_or_404(RestaurantTable.objects.select_related('area'), pk=pk)
    response = render(request, 'admin/restaurant/table_qr.html', {'table': table, 'qr_url': qr_url(table), 'admin_page': 'tables'})
    response['Cache-Control'] = 'no-store'
    return response


@capability_required('customers.change_restauranttable')
@require_GET
def png(request, pk):
    table = get_object_or_404(RestaurantTable, pk=pk)
    response = qr_image(table)
    if response.status_code == 200 and request.GET.get('download') == '1':
        response['Content-Disposition'] = f'attachment; filename="QR-table-{table.pk}.png"'
    return response


@require_GET
def floor_png(request, pk):
    if not settings.TABLE_QR_PUBLIC_FLOOR or not qr_origin():
        raise Http404
    table = get_object_or_404(usable_tables(), pk=pk, qr_token__isnull=False)
    return qr_image(table, include_label=False)


def qr_image(table, *, include_label=True):
    url = qr_url(table)
    if not url:
        return HttpResponse('QR chưa khả dụng. Kiểm tra cấu hình địa chỉ gốc.', status=409)
    code = qrcode.make(url, error_correction=qrcode.constants.ERROR_CORRECT_Q, border=6).get_image().convert('RGB')
    if include_label:
        canvas = Image.new('RGB', (code.width, code.height + 68), 'white')
        canvas.paste(code)
        ImageDraw.Draw(canvas).text((code.width / 2, code.height + 40), table.code,
                                    fill='#102f26', font=ImageFont.load_default(size=24), anchor='mm')
    else:
        canvas = code
    buffer = BytesIO()
    canvas.save(buffer, format='PNG')
    response = HttpResponse(buffer.getvalue(), content_type='image/png')
    response['Cache-Control'] = 'no-store'
    return response


@capability_required('customers.change_restauranttable')
@require_POST
def change(request, pk):
    action = request.POST.get('action')
    if action not in ('rotate', 'disable'):
        return HttpResponse('Thao tác QR không hợp lệ.', status=400)
    with transaction.atomic():
        table = get_object_or_404(RestaurantTable.objects.select_for_update(), pk=pk)
        table.qr_token = uuid.uuid4() if action == 'rotate' else None
        table.save(update_fields=['qr_token', 'updated_at'])
    messages.success(request, 'Đã cấp mã QR mới.' if table.qr_token else 'Đã vô hiệu hóa mã QR.')
    return redirect('table_qr_manage', pk=pk)


def usable_tables():
    return RestaurantTable.objects.filter(is_active=True, area__is_active=True).exclude(status=RestaurantTable.Status.MAINTENANCE)


@require_GET
def scan(request, token):
    table = usable_tables().filter(qr_token=token).first()
    if not table:
        return render(request, 'customer/service_choice.html', {'page': 'booking', 'scan_help': True, 'qr_invalid': True}, status=404)
    if request.session.get('table_qr') != str(token):
        session_cart(request)
        if not request.session.get('table_qr'):
            request.session['regular_cart'] = {name: request.session.get(name, {}) for name in CART_FIELDS}
        elif any(request.session.get(name) for name in CART_FIELDS):
            messages.info(request, 'Bạn đã đổi bàn. Giỏ gọi món của bàn trước không chuyển sang bàn mới.')
        request.session['table_qr'] = str(token)
        request.session.pop('table_qr_order_id', None)
        clear_submitted_cart(request)
    if not request.user.is_authenticated and service_orders(table).filter(booking__isnull=False).exists():
        from urllib.parse import urlencode
        response = redirect(reverse('login') + '?' + urlencode({'next': reverse('customer_menu')}))
    else:
        response = redirect('customer_menu')
    response['Cache-Control'] = 'no-store'
    response['Referrer-Policy'] = 'no-referrer'
    return response


def service_orders(table):
    now = timezone.now()
    from .booking_service import bookings_for_table, overlapping_bookings
    holds = bookings_for_table(overlapping_bookings(now, now + timezone.timedelta(microseconds=1)), table.pk)
    return Order.objects.filter(order_type=Order.Type.DINE_IN,
                                status__in=(Order.Status.CONFIRMED, Order.Status.PREPARING)).filter(
        (Q(table=table, booking__isnull=True) & ~Exists(holds))
        | Q(booking__status='CONFIRMED', booking__visit__state='CHECKED_IN',
            booking__start_time__lte=now, booking_id__in=bookings_for_table(
                Booking.objects.all(), table.pk,
            ).values('pk'))).filter(invoice__isnull=True)


def open_orders(table, user):
    return service_orders(table).filter(customer=user)


def demo_checkout(user):
    return settings.TABLE_QR_AUTO_CONFIRM and get_role(user) == 'CUSTOMER'


def cart_digest(request):
    from .customer_booking_workspace import cart_preview

    preview = cart_preview(request)
    if preview['cart_errors'] or not preview['has_cart'] or any(row['price'] is None for row in preview['selected_food']):
        return None
    payload = [{field: request.session.get(field, {}) for field in CART_FIELDS}, preview['cart_subtotal'],
               sorted((row['id'], row['price'], sorted((top.pk, top.price) for top in row['selected_toppings']))
                      for row in preview['selected_food']),
               sorted((row['combo'].pk, row['total']) for row in preview['combo_rows'])]
    return sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def signed_checkout(request, token, order_id, *, auto=False):
    key = request.session.get('table_qr_request')
    if not key:
        key = request.session['table_qr_request'] = str(uuid.uuid4())
    data = {'order': order_id, 'qr': token, 'key': key, 'user': request.user.pk}
    if auto:
        data['cart'] = cart_digest(request)
        if order_id is None:
            data['last_order'] = latest_order_id(token)
    return signing.dumps(data, salt=SALT)


def latest_order_id(token):
    return Order.objects.filter(table__qr_token=token).order_by('-pk').values_list('pk', flat=True).first()


def checked_in_booking(table, user):
    from .table_service_requests import holds

    held = list(holds(table).select_for_update(of=('self',)).select_related('deposit')[:2])
    if not held:
        return None
    booking = held[0]
    deposit = getattr(booking, 'deposit', None)
    if (len(held) != 1 or booking.user_id != user.pk or booking.status != Booking.Status.CONFIRMED
            or (settings.BOOKING_DEPOSIT_REQUIRED and deposit is None)
            or (deposit is not None and (deposit.status != 'SUCCEEDED' or deposit.reconciliation_required))
            or not BookingVisit.objects.filter(booking=booking, state='CHECKED_IN').exists()):
        raise ValidationError('Bàn có đặt chỗ. Vui lòng liên hệ nhân viên để kiểm tra đặt bàn và xác nhận đã đến.')
    return booking


def resolve_demo_order(table, user, data):
    booking = checked_in_booking(table, user)
    orders = list(Order.objects.select_for_update(of=('self',)).filter(
        table=table, status__in=ACTIVE_ORDER_STATUSES)[:2])
    if orders:
        order = orders[0]
        if (len(orders) != 1 or order.customer_id != user.pk or order.booking_id != getattr(booking, 'pk', None)
                or order.order_type != Order.Type.DINE_IN or (data['order'] is not None and order.pk != data['order'])
                or (order.status == Order.Status.PENDING and not booking)):
            raise ValidationError('Bàn đang có phiên phục vụ khác. Vui lòng liên hệ nhân viên.')
        return order
    if data['order'] is not None:
        raise ValidationError('Phiên phục vụ đã kết thúc. Vui lòng liên hệ nhân viên.')
    if latest_order_id(data['qr']) != data['last_order']:
        raise ValidationError('Phiên phục vụ đã thay đổi. Vui lòng liên hệ nhân viên.')
    if booking:
        order = _open_order_from_booking(booking.pk, actor=user)
        if order.status != Order.Status.PENDING:
            raise ValidationError('Phiên phục vụ của đặt bàn đã kết thúc. Vui lòng liên hệ nhân viên.')
        return order
    if table.status != RestaurantTable.Status.AVAILABLE:
        raise ValidationError('Bàn chưa sẵn sàng. Vui lòng liên hệ nhân viên.')
    return _create_order(actor=user, customer=user, table=table, order_type=Order.Type.DINE_IN,
                         request_key=data['key'], items=[], open_qr_session=True)


def table_context(request, *, checkout=False):
    token = request.session.get('table_qr')
    if not token:
        return {}
    table = usable_tables().filter(qr_token=token).first()
    if not table:
        return {'table_qr_inactive': True}
    context = {'qr_table': table}
    if request.user.is_authenticated and request.user.is_active:
        context['qr_current_order_id'] = open_orders(table, request.user).filter(
            Q(booking__isnull=False) | Q(table_qr_submissions__isnull=False),
        ).values_list('pk', flat=True).first()
    if checkout:
        context['qr_service_open'] = service_orders(table).exists()
    if checkout and request.user.is_authenticated and request.user.is_active:
        from .table_service_requests import can_request
        matches = list(open_orders(table, request.user).values_list('pk', 'booking_id')[:2])
        orders = [pk for pk, _ in matches]
        from .table_service_requests import holds
        booked = any(booking_id is not None for _, booking_id in matches)
        protected_booking = service_orders(table).filter(booking__isnull=False).exists()
        if demo_checkout(request.user) and not booked and not protected_booking and (orders or not holds(table).exists()):
            previous_order = request.session.get('table_qr_order_id')
            if previous_order is None or (len(orders) == 1 and previous_order == orders[0]):
                context['qr_checkout'] = signed_checkout(request, token, orders[0] if len(orders) == 1 else None, auto=True)
                context['qr_auto_open'] = not orders
            return context
        if len(orders) == 1:
            previous_order = request.session.get('table_qr_order_id')
            if previous_order and previous_order != orders[0]:
                clear_submitted_cart(request)
                messages.info(request, 'Bàn đã mở phiên mới. Vui lòng chọn món cho phiên mới.')
            if previous_order != orders[0]:
                request.session['table_qr_order_id'] = orders[0]
            context['qr_checkout'] = signed_checkout(request, token, orders[0])
        else:
            ticket = TableServiceRequest.objects.filter(table=table, customer=request.user, qr_token=token).order_by('-pk').first()
            if ticket and ticket.status == 'PENDING' and ticket.created_at >= timezone.now() - timezone.timedelta(minutes=30):
                context['qr_service_waiting'] = True
            elif ticket and ticket.status == 'REJECTED':
                context['qr_service_rejected'] = True
            context['qr_can_request'] = not (context.get('qr_service_waiting') or request.session.get('table_qr_order_id')
                or (context.get('qr_service_rejected') and ticket.created_at >= timezone.now() - timezone.timedelta(minutes=5))
                ) and can_request(table, request.user, token)
    return context


@require_GET
def cart_service_status(request):
    from .customer_booking_workspace import cart_preview

    qr = table_context(request, checkout=True)
    if not qr.get('qr_table'):
        raise Http404
    preview = cart_preview(request)
    response = render(request, 'customer/table_qr_service.html', {**qr, 'cart_errors': preview['cart_errors'],
                      'has_unpriced': any(row['price'] is None for row in preview['selected_food'])})
    response['Cache-Control'] = 'no-store'
    return response


@require_POST
def leave(request):
    restore_regular_cart(request)
    return redirect('customer_menu')


def restore_regular_cart(request):
    if not request.session.get('table_qr'):
        return
    request.session.pop('table_qr', None)
    request.session.pop('table_qr_request', None)
    request.session.pop('table_qr_order_id', None)
    saved = request.session.pop('regular_cart', {})
    for name in CART_FIELDS:
        request.session[name] = saved.get(name, {})


def clear_submitted_cart(request):
    for field in CART_FIELDS:
        request.session[field] = {}
    request.session['table_qr_request'] = str(uuid.uuid4())


@login_required
@require_POST
def submit(request):
    try:
        data = signing.loads(request.POST.get('checkout', ''), salt=SALT, max_age=3600)
        if (not request.user.is_active or data['user'] != request.user.pk
                or data['qr'] != request.session.get('table_qr')):
            raise ValidationError('Thông tin bàn đã thay đổi. Hãy quét lại QR và kiểm tra giỏ món.')
        with audit_actor(request.user), transaction.atomic():
            key = lock_request('table-qr', data['key'])
            auto = 'cart' in data
            if auto:
                lock_request('table-qr-customer', uuid.uuid5(uuid.NAMESPACE_OID, str(request.user.pk)))
            receipts = TableOrderSubmission.objects.filter(request_key=key, order__customer=request.user).filter(
                Q(table__qr_token=data['qr']) | Q(table__isnull=True, order__table__qr_token=data['qr']),
            )
            if data['order'] is not None:
                receipts = receipts.filter(order_id=data['order'])
            receipt = receipts.first()
            if receipt:
                if data['key'] == request.session.get('table_qr_request'):
                    request.session['table_qr_order_id'] = receipt.order_id
                    clear_submitted_cart(request)
                if auto or (settings.TABLE_QR_AUTO_CONFIRM and receipt.order.booking_id):
                    return redirect('table_qr_confirmation', pk=key)
                return redirect('table_qr_order', pk=receipt.order_id)
            lock_areas()
            table = usable_tables().select_for_update(of=('self',)).filter(qr_token=data['qr']).first()
            if not table:
                raise ValidationError('QR không còn hiệu lực. Vui lòng liên hệ nhân viên.')
            if data['key'] != request.session.get('table_qr_request'):
                raise ValidationError('Giỏ món đã thay đổi. Vui lòng tải lại trang.')
            if auto:
                if not demo_checkout(request.user) or (
                        request.session.get('table_qr_order_id') and data['order'] != request.session['table_qr_order_id']):
                    raise ValidationError('Phiên phục vụ đã thay đổi. Vui lòng liên hệ nhân viên.')
                recent = TableOrderSubmission.objects.filter(created_at__gte=timezone.now() - timezone.timedelta(minutes=1))
                if (recent.filter(order__customer=request.user).count() >= 8
                        or recent.filter(order__table=table).count() >= 8):
                    raise ValidationError('Bạn đã gửi nhiều lượt gọi món. Vui lòng chờ một phút rồi thử lại.')
                if not data['cart'] or cart_digest(request) != data['cart']:
                    raise ValidationError('Món, số lượng hoặc giá đã thay đổi. Vui lòng kiểm tra giỏ món rồi gửi lại.')
                order = resolve_demo_order(table, request.user, data)
            else:
                order = open_orders(table, request.user).select_for_update(of=('self',)).filter(pk=data['order']).first()
            if not order:
                raise ValidationError('Phiên phục vụ đã kết thúc hoặc chưa được mở cho tài khoản này.')
            quantities = validated_cart_quantities(session_cart(request))
            toppings = request.session.get('topping_cart', {})
            combos = request.session.get('combo_cart', {})
            if not quantities and not combos:
                raise ValidationError('Giỏ món đang trống.')
            lines = []
            for item_id, quantity in sorted(quantities.items()):
                lines.append(append_order_item(order, menu_item_id=item_id, quantity=quantity, toppings=toppings.get(str(item_id), [])))
            for combo_id, quantity in sorted(combos.items()):
                for values in combo_values(combo_id, quantity):
                    lines.append(save_validated(OrderItem(order=order, **values)))
            if auto and cart_digest(request) != data['cart']:
                raise ValidationError('Món hoặc giá vừa thay đổi. Vui lòng kiểm tra giỏ món rồi gửi lại.')
            if order.status != Order.Status.PENDING:
                from .inventory_service import validate_order_stock
                validate_order_stock(lines)
            for line in lines:
                line.extras = {**line.extras, 'qr_submission': str(key), 'service_table_code': table.code}
                line.save(update_fields=['extras'])
                if order.status != Order.Status.PENDING:
                    change_item_state(line, OrderItem.KitchenStatus.QUEUED)
            if auto:
                confirm_qr_order(order, table)
                TableServiceRequest.objects.filter(table=table, customer=request.user, qr_token=data['qr'],
                                                   status=TableServiceRequest.Status.PENDING).update(
                    status=TableServiceRequest.Status.APPROVED, order=order)
            recalculate_totals(order)
            TableOrderSubmission.objects.create(request_key=key, order=order, table=table)
            from .service_dispatch import dispatch_order
            dispatch_order(order.pk)
            notify_order_changed(order.pk)
    except signing.BadSignature:
        messages.error(request, 'Yêu cầu đã hết hạn. Vui lòng tải lại giỏ món.')
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    else:
        request.session['table_qr_order_id'] = order.pk
        clear_submitted_cart(request)
        if auto or (settings.TABLE_QR_AUTO_CONFIRM and order.booking_id):
            return redirect('table_qr_confirmation', pk=key)
        messages.success(request, 'Đã gửi món vào hàng chờ của bếp.')
        return redirect('table_qr_order', pk=order.pk)
    return redirect('customer_cart')


@login_required
@require_GET
def order_status(request, pk):
    from .service_dispatch import current_assignee, enabled

    order = get_object_or_404(Order.objects.select_related('table', 'invoice', 'booking__deposit').filter(
        Q(table_qr_submissions__isnull=False) | Q(booking__visit__state='CHECKED_IN'),
        customer=request.user).distinct(), pk=pk)
    deposit = getattr(order.booking, 'deposit', None) if order.booking_id else None
    invoice = getattr(order, 'invoice', None)
    received = (deposit.amount if deposit and deposit.status == 'SUCCEEDED'
                and not deposit.reconciliation_required else 0)
    applied = (invoice.deposit_applied_amount if invoice else
               min(order.total_amount, received))
    balance_due = 0 if invoice and invoice.status == 'PAID' else (
        invoice.balance_due if invoice else order.total_amount - applied)
    scanned_table = usable_tables().filter(qr_token=request.session.get('table_qr')).first()
    can_add = bool(scanned_table and open_orders(scanned_table, request.user).filter(pk=pk).exists())
    response = render(request, 'customer/table_qr_order.html', {'order': order,
                      'service_assignee': current_assignee(order),
                      'service_dispatch_enabled': enabled(), 'qr_deposit_applied': applied,
                      'qr_deposit_received': received, 'qr_balance_due': balance_due,
                      'can_add': can_add})
    response['Cache-Control'] = 'no-store'
    return response


@login_required
@require_GET
def confirmation(request, pk):
    from .service_dispatch import current_assignee, enabled

    receipt = get_object_or_404(TableOrderSubmission.objects.select_related('table__area', 'order__table__area',
                                  'order__membership_discount'), pk=pk, order__customer=request.user)
    lines = list(receipt.order.items.filter(extras__qr_submission=str(pk)).order_by('pk'))
    if not lines:
        raise Http404
    service_table = receipt.table or receipt.order.table
    response = render(request, 'customer/table_qr_confirmation.html', {
        'receipt': receipt, 'order': receipt.order, 'lines': lines,
        'service_table': service_table,
        'service_assignee': current_assignee(receipt.order), 'service_dispatch_enabled': enabled(),
        'subtotal': sum(line.line_total for line in lines),
        'can_add': request.session.get('table_qr') == str(service_table.qr_token)
        and open_orders(service_table, request.user).filter(pk=receipt.order_id).exists(),
    })
    response['Cache-Control'] = 'no-store'
    return response


@login_required
@require_POST
def request_support(request, pk):
    from .service_dispatch import send_support_request

    try:
        order = get_object_or_404(Order.objects.select_related('table'), pk=pk, customer=request.user)
        if order.booking_id and not open_orders(order.table, request.user).filter(pk=pk).exists():
            raise ValidationError('Phiên phục vụ đã kết thúc hoặc chưa mở.')
        send_support_request(pk, customer=request.user, payment=request.POST.get('kind') == 'payment')
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    else:
        messages.success(request, 'Nhà hàng đã nhận yêu cầu của quý khách.')
    return redirect('table_qr_order', pk=pk)
