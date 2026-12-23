import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .kitchen_service import transition_kitchen_item
from .models import Booking, BookingDeposit, Order, Payment, RestaurantTable, TableOrderSubmission, TableServiceRequest
from .order_service import create_order, transition_order
from .payment_service import confirm_payment, issue_invoice
from .test_module07 import Module07Fixtures


def decode_qr_png(pixels):
    """Decode at native scale, then retry detector sampling at alternate scales."""
    import cv2

    detector = cv2.QRCodeDetector()
    for scale in (1, 0.5, 0.75, 1.5, 2):
        sample = pixels if scale == 1 else cv2.resize(
            pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST,
        )
        decoded, _, _ = detector.detectAndDecode(sample)
        if decoded:
            return decoded
    # The two OpenCV detectors differ in how they locate and sample modules.
    decoded, _ = cv2.wechat_qrcode_WeChatQRCode().detectAndDecode(pixels)
    if len(decoded) == 1:
        return decoded[0]
    return ''


@override_settings(BOOKING_DEPOSIT_REQUIRED=True, TABLE_QR_AUTO_CONFIRM=False, TABLE_QR_BASE_URL='http://192.168.1.10:8000')
class TableQrBookingTests(Module07Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()
        cls.other_table = RestaurantTable.objects.create(area=cls.table.area, code='QR-OTHER', capacity=8)

    def setUp(self):
        self.client.force_login(self.customer)
        self.data = {'name': 'Khách', 'phone': '0912345678', 'date': str(timezone.localdate() + timedelta(days=3)),
                     'time': '18:00', 'guests': 2, 'selected_table': self.table.pk, 'intent': 'confirm'}

    def test_guest_qr_cart_and_table_survive_customer_login(self):
        from django.conf import settings

        self.customer.set_password('isolated-qr-fixture-password')
        self.customer.save(update_fields=['password'])
        guest = Client()
        guest.get(reverse('table_qr_scan', args=[self.table.qr_token]))
        add = reverse('update_cart', args=[self.menu.pk])
        self.assertEqual(guest.post(add, {'quantity': 2}, HTTP_ACCEPT='application/json').status_code, 200)
        cart_url = reverse('customer_cart')
        self.assertContains(guest.get(cart_url), 'Đăng nhập để gửi món cho bàn')
        session_before = guest.cookies[settings.SESSION_COOKIE_NAME].value
        login_url = reverse('login') + '?next=' + cart_url
        response = guest.post(login_url, {'username': self.customer.username,
                                         'password': 'isolated-qr-fixture-password'})
        self.assertRedirects(response, cart_url)
        self.assertNotEqual(guest.cookies[settings.SESSION_COOKIE_NAME].value, session_before)
        cart = guest.get(cart_url)
        self.assertEqual(cart.context['qr_table'].pk, self.table.pk)
        self.assertEqual(cart.context['qr_cart_count'], 2)
        self.assertContains(cart, 'Bàn chưa được nhân viên mở phục vụ')
        self.assertNotIn('qr_checkout', cart.context)

    def test_home_opens_floor_and_keeps_cart(self):
        response = self.client.get('/')
        self.assertContains(response, '/booking/')
        self.assertNotContains(response, 'customer-home-aside')
        self.assertContains(self.client.get('/booking/'), 'Đặt bàn online')
        self.assertContains(self.client.get('/booking/?view=new'), 'data-booking-floor')

    def test_selected_table_requires_deposit_and_cannot_overlap(self):
        self.data['booking_request_key'] = uuid.uuid4()
        response = self.client.post('/booking/', self.data)
        booking = Booking.objects.get()
        self.assertEqual(booking.table, self.table)
        self.assertEqual(booking.status, 'PENDING_DEPOSIT')
        self.assertEqual(booking.deposit.amount, 200000)
        self.assertEqual(response.url, reverse('booking_deposit', args=[booking.pk]))
        self.assertEqual(self.client.post('/booking/', self.data).url, response.url)
        conflict = self.client.post('/booking/', {**self.data, 'time': '19:00', 'booking_request_key': uuid.uuid4()})
        self.assertContains(conflict, 'Bàn đã chọn không còn phù hợp')
        self.assertEqual(Booking.objects.count(), 1)
        availability = self.client.get(reverse('booking_availability'), self.data).json()
        statuses = {row['id']: row['slot'] for row in availability['tables']}
        self.assertEqual(statuses[self.table.pk], 'reserved')
        self.assertEqual(statuses[self.other_table.pk], 'available')

    def test_capacity_maintenance_and_current_status_are_separate(self):
        self.table.status = RestaurantTable.Status.OCCUPIED
        self.table.save()
        self.other_table.status = RestaurantTable.Status.MAINTENANCE
        self.other_table.save()
        availability = self.client.get(reverse('booking_availability'), self.data).json()
        rows = {row['id']: row for row in availability['tables']}
        self.assertEqual(rows[self.table.pk]['current'], 'serving')
        self.assertEqual(rows[self.table.pk]['slot'], 'available')
        self.assertEqual(rows[self.other_table.pk]['slot'], 'maintenance')
        for changes in ({'guests': self.table.capacity + 1}, {'selected_table': self.other_table.pk}, {'selected_table': ''}):
            self.assertEqual(self.client.post('/booking/', {**self.data, **changes}).status_code, 200)
        self.assertFalse(Booking.objects.exists())

    def scan(self, client=None, table=None):
        return (client or self.client).get(reverse('table_qr_scan', args=[(table or self.table).qr_token]))

    def open(self, *, customer=None, table=None):
        return create_order(actor=self.manager, customer=customer or self.customer, table=table or self.table, order_type=Order.Type.DINE_IN,
                            items=[{'menu_item': self.menu, 'quantity': 1}], request_key=uuid.uuid4())

    def test_admin_decodable_png_print_and_rotation(self):
        import cv2
        import numpy as np

        self.assertNotEqual(self.table.qr_token, self.other_table.qr_token)
        image_url = reverse('table_qr_png', args=[self.table.pk])
        page_url = reverse('table_qr_manage', args=[self.table.pk])
        action = reverse('table_qr_change', args=[self.table.pk])
        token = self.table.qr_token
        for account in (self.customer, self.staff):
            self.client.force_login(account)
            self.assertEqual(self.client.get(page_url).status_code, 403)
            self.assertEqual(self.client.get(image_url).status_code, 403)
            self.assertEqual(self.client.post(action, {'action': 'disable'}).status_code, 403)
        self.table.refresh_from_db()
        self.assertEqual(self.table.qr_token, token)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(page_url).status_code, 200)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(page_url), 'In QR')
        image = self.client.get(image_url + '?download=1')
        self.assertEqual(image.headers['Content-Type'], 'image/png')
        self.assertIn('attachment', image.headers['Content-Disposition'])
        pixels = cv2.imdecode(np.frombuffer(image.content, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        value = decode_qr_png(pixels)
        self.assertEqual(value, 'http://192.168.1.10:8000' + reverse('table_qr_scan', args=[self.table.qr_token]))
        old = self.table.qr_token
        self.client.post(action, {'action': 'rotate'})
        self.table.refresh_from_db()
        self.assertNotEqual(self.table.qr_token, old)
        self.assertEqual(self.client.get(reverse('table_qr_scan', args=[old])).status_code, 404)
        self.client.post(action, {'action': 'disable'})
        self.assertEqual(self.client.get(image_url).status_code, 409)

    @override_settings(TABLE_QR_BASE_URL='http://127.0.0.1:8000')
    def test_loopback_origin_cannot_generate_qr(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('table_qr_png', args=[self.table.pk])).status_code, 409)

    def test_scan_only_reads_menu_and_does_not_open_order(self):
        guest = Client()
        response = self.scan(guest)
        self.assertRedirects(response, '/menu/')
        self.assertContains(guest.get('/menu/'), f'Bạn đang gọi món tại bàn {self.table.code}')
        self.assertFalse(Order.objects.exists())

    def test_public_floor_does_not_publish_qr(self):
        guest = Client()
        self.assertNotContains(guest.get('/booking/?view=new'), 'Xem QR')
        floor = guest.get(reverse('booking_availability'))
        self.assertNotContains(floor, str(self.table.qr_token))
        self.assertNotContains(floor, 'qr_image')
        self.assertEqual(guest.get(f'/booking/tables/{self.table.pk}/qr.png').status_code, 404)

    @override_settings(TABLE_QR_PUBLIC_FLOOR=False)
    def test_walk_in_floor_displays_current_states_without_exposing_qr(self):
        self.other_table.status = RestaurantTable.Status.MAINTENANCE
        self.other_table.save()
        order = self.open()
        transition_order(order.pk, 'CONFIRMED', actor=self.manager)
        response = Client().get('/booking/?view=dine-in')
        self.assertContains(response, 'Sơ đồ bàn')
        self.assertContains(response, self.table.code)
        self.assertContains(response, 'data-state="serving"')
        self.assertContains(response, 'data-state="maintenance"')
        self.assertNotContains(response, str(self.table.qr_token))
        self.assertNotContains(response, 'Phóng to QR')
        self.assertEqual(Client().get(reverse('table_qr_floor_png', args=[self.table.pk])).status_code, 404)
        self.assertEqual(Order.objects.count(), 1)
        self.assertFalse(Booking.objects.exists())

    @override_settings(TABLE_QR_PUBLIC_FLOOR=True)
    def test_walk_in_floor_publishes_distinct_pngs_without_opening_service(self):
        import cv2
        import numpy as np

        guest = Client()
        tables = [RestaurantTable.objects.create(area=self.table.area, code=code, capacity=4)
                  for code in ('B01', 'B15')]
        floor = guest.get('/booking/?view=dine-in')
        for table in tables:
            with self.subTest(table=table.code):
                image_url = reverse('table_qr_floor_png', args=[table.pk])
                self.assertContains(floor, image_url)
                self.assertNotContains(floor, str(table.qr_token))
                response = guest.get(image_url)
                self.assertEqual(response['Content-Type'], 'image/png')
                self.assertEqual(response['Cache-Control'], 'no-store')
                pixels = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
                decoded = decode_qr_png(pixels)
                scan_path = reverse('table_qr_scan', args=[table.qr_token])
                self.assertEqual(decoded, 'http://192.168.1.10:8000' + scan_path)
                self.assertRedirects(guest.get(scan_path), '/menu/')
                self.assertContains(guest.get('/menu/'), f'Bạn đang gọi món tại bàn {table.code}')
                self.assertEqual(RestaurantTable.objects.get(pk=table.pk).qr_token, table.qr_token)
        self.assertNotContains(Client().get('/booking/?view=new'), 'Phóng to QR')
        tables[0].status = RestaurantTable.Status.MAINTENANCE
        tables[0].save()
        self.assertEqual(guest.get(reverse('table_qr_floor_png', args=[tables[0].pk])).status_code, 404)
        self.assertFalse(Order.objects.exists())
        self.assertFalse(Booking.objects.exists())

    def test_other_table_and_account_cannot_send(self):
        order = self.open()
        transition_order(order.pk, 'CONFIRMED', actor=self.manager)
        self.scan()
        self.add_to_cart()
        key = self.client.get('/cart/').context['qr_checkout']
        self.scan(table=self.other_table)
        self.client.post(reverse('table_qr_submit'), {'checkout': key})
        stranger = Client()
        stranger.force_login(self.manager)
        self.scan(stranger)
        self.assertNotIn('qr_checkout', stranger.get('/cart/').context)
        stranger.post(reverse('table_qr_submit'), {'checkout': key})
        self.assertEqual(order.items.count(), 1)
        self.assertFalse(TableOrderSubmission.objects.exists())

    def test_qr_cart_is_not_moved_to_another_table_or_online_booking(self):
        self.add_to_cart()
        self.scan()
        self.assertEqual(self.client.session['cart'], {})
        self.add_to_cart()
        self.scan(table=self.other_table)
        self.assertEqual(self.client.session['cart'], {})
        self.client.get('/booking/?view=new')
        self.assertEqual(self.client.session['cart'], {str(self.menu.pk): 2})
        self.assertNotIn('table_qr', self.client.session)

    def test_staff_can_open_service_before_customer_selects_items(self):
        operator = Client()
        operator.force_login(self.manager)
        response = operator.post(reverse('admin_order_add'), {
            'open_qr_session': 'on', 'request_key': uuid.uuid4(), 'order_type': 'DINE_IN',
            'customer': self.customer.pk, 'table': self.table.pk,
            'items-TOTAL_FORMS': 1, 'items-INITIAL_FORMS': 0,
        })
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(table=self.table)
        self.assertFalse(order.items.exists())
        transition_order(order.pk, 'CONFIRMED', actor=self.manager)
        self.scan()
        self.add_to_cart()
        checkout = self.client.get('/cart/').context['qr_checkout']
        self.assertRedirects(self.client.post(reverse('table_qr_submit'), {'checkout': checkout}),
                             reverse('table_qr_order', args=[order.pk]))
        self.assertEqual(order.items.get().kitchen_status, 'QUEUED')

    def add_to_cart(self):
        self.client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 2})

    def test_pending_cart_and_cookie_survive_enabling_demo_checkout(self):
        self.scan()
        self.add_to_cart()
        with override_settings(TABLE_QR_AUTO_CONFIRM=False):
            self.client.post(reverse('table_qr_service_request'))
            self.assertContains(self.client.get('/cart/'), 'Đang chờ nhân viên xác nhận')
        ticket = TableServiceRequest.objects.get()
        old_cart = self.client.session['cart']
        with override_settings(TABLE_QR_AUTO_CONFIRM=True):
            cart = self.client.get('/cart/')
            self.assertNotContains(cart, 'Đang chờ nhân viên xác nhận')
            self.assertEqual(self.client.session['cart'], old_cart)
            self.assertFalse(Order.objects.exists())
            payload = {'checkout': cart.context['qr_checkout']}
            url = self.client.post(reverse('table_qr_submit'), payload).url
            self.assertContains(self.client.get(url), 'GỌI MÓN THÀNH CÔNG!')
            self.assertEqual(self.client.post(reverse('table_qr_submit'), payload).url, url)
        order = Order.objects.get()
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.order_id), ('APPROVED', order.pk))
        self.assertEqual(order.items.get().kitchen_status, 'QUEUED')
        operator = Client()
        operator.force_login(self.manager)
        self.assertContains(operator.get(reverse('admin_orders')), order.order_number)
        self.assertEqual(operator.get(reverse('admin_kitchen')).status_code, 403)
        operator.force_login(self.admin)
        self.assertContains(operator.get(reverse('admin_kitchen')), order.order_number)

    @override_settings(TABLE_QR_AUTO_CONFIRM=True)
    def test_demo_cannot_claim_a_table_served_by_another_customer(self):
        from django.contrib.auth import get_user_model
        from .rbac import assign_role

        other = get_user_model().objects.create_user('other-qr-customer')
        assign_role(other, 'CUSTOMER')
        order = self.open(customer=other)
        transition_order(order.pk, 'CONFIRMED', actor=self.manager)
        self.scan()
        self.add_to_cart()
        checkout = self.client.get('/cart/').context['qr_checkout']
        result = self.client.post(reverse('table_qr_submit'), {'checkout': checkout}, follow=True)
        self.assertContains(result, 'Bàn đang có phiên phục vụ khác')
        self.assertEqual(self.client.session['cart'], {str(self.menu.pk): 2})
        self.assertEqual(Order.objects.get().customer_id, other.pk)
        self.assertFalse(TableOrderSubmission.objects.exists())

    @override_settings(TABLE_QR_AUTO_CONFIRM=True)
    def test_demo_accepts_once_and_sends_only_new_items(self):
        self.scan()
        self.add_to_cart()
        ticket = TableServiceRequest.objects.create(table=self.table, customer=self.customer, qr_token=self.table.qr_token)
        endpoint = reverse('table_qr_submit')
        checkout = self.client.get('/cart/').context['qr_checkout']
        response = self.client.post(endpoint, {'checkout': checkout, 'table': self.other_table.pk})
        order = Order.objects.get(table=self.table)
        self.table.refresh_from_db()
        self.assertEqual(self.table.status, RestaurantTable.Status.OCCUPIED)
        self.assertEqual((order.status, order.booking_id), (Order.Status.CONFIRMED, None))
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.order_id), (TableServiceRequest.Status.APPROVED, order.pk))
        self.assertEqual(order.items.get().kitchen_status, 'QUEUED')
        self.assertContains(self.client.get(response.url), 'GỌI MÓN THÀNH CÔNG!')
        self.assertEqual(self.client.post(endpoint, {'checkout': checkout}).url, response.url)
        transition_kitchen_item(order.pk, order.items.get().pk, 'PREPARING', actor=self.admin)
        self.add_to_cart()
        next_checkout = self.client.get('/cart/').context['qr_checkout']
        new_receipt = self.client.post(endpoint, {'checkout': next_checkout})
        self.assertNotEqual(new_receipt.url, response.url)
        self.assertEqual(Order.objects.filter(table=self.table).count(), 1)
        self.assertCountEqual(order.items.values_list('kitchen_status', flat=True), ['PREPARING', 'QUEUED'])
        self.assertEqual(len(self.client.get(new_receipt.url).context['lines']), 1)
        stranger = Client()
        stranger.force_login(self.manager)
        self.assertEqual(stranger.get(response.url).status_code, 404)

    @override_settings(TABLE_QR_AUTO_CONFIRM=True)
    def test_demo_rejects_price_changes_and_preserves_cart(self):
        self.scan()
        self.add_to_cart()
        checkout = self.client.get('/cart/').context['qr_checkout']
        self.menu.price += 1000
        self.menu.save(update_fields=['price'])
        result = self.client.post(reverse('table_qr_submit'), {'checkout': checkout}, follow=True)
        self.assertContains(result, 'Món, số lượng hoặc giá đã thay đổi')
        self.assertFalse(Order.objects.exists())
        self.assertEqual(self.client.session['cart'], {str(self.menu.pk): 2})

    def test_service_request_approval_requires_staff_and_preserves_cart_until_confirmed(self):
        self.scan()
        self.add_to_cart()
        self.assertContains(self.client.get('/cart/'), 'Gửi yêu cầu phục vụ')
        for _ in range(2):
            self.client.post(reverse('table_qr_service_request'), {'table': self.other_table.pk})
        ticket = TableServiceRequest.objects.get()
        self.assertEqual(ticket.table_id, self.table.pk)
        self.assertFalse(Order.objects.exists())
        status_url = reverse('table_qr_service_status')
        self.assertContains(self.client.get(status_url), 'Đang chờ nhân viên xác nhận')
        approve = reverse('table_service_decide', args=[ticket.pk])
        self.assertEqual(self.client.post(approve, {'decision': 'approve'}).status_code, 403)
        operator = Client()
        operator.force_login(self.manager)
        self.assertContains(operator.get(reverse('table_service_queue')), self.customer.username)
        for _ in range(2):
            self.assertEqual(operator.post(approve, {'decision': 'approve'}).status_code, 302)
        order = Order.objects.get()
        self.assertEqual((order.table_id, order.customer_id, order.status),
                         (self.table.pk, self.customer.pk, Order.Status.CONFIRMED))
        self.assertFalse(order.items.exists())
        checkout = self.client.get(status_url).context['qr_checkout']
        self.assertEqual(self.client.session['cart'], {str(self.menu.pk): 2})
        for _ in range(2):
            self.client.post(reverse('table_qr_submit'), {'checkout': checkout})
        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.items.get().kitchen_status, 'QUEUED')

    def test_two_sessions_add_separately_and_cannot_submit_after_service_closes(self):
        order = self.open()
        transition_order(order.pk, 'CONFIRMED', actor=self.manager)
        endpoint = reverse('table_qr_submit')
        second = Client()
        second.force_login(self.customer)
        for client in (self.client, second):
            self.scan(client)
            client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 2})
        keys = [client.get('/cart/').context['qr_checkout'] for client in (self.client, second)]
        for client, key in zip((self.client, second), keys):
            self.assertRedirects(client.post(endpoint, {'checkout': key}),
                                 reverse('table_qr_order', args=[order.pk]))
        self.assertEqual(order.items.filter(quantity=2).count(), 2)
        self.add_to_cart()
        stale_key = self.client.get('/cart/').context['qr_checkout']
        for item in order.items.all():
            transition_kitchen_item(order.pk, item.pk, 'PREPARING', actor=self.admin)
            transition_kitchen_item(order.pk, item.pk, 'READY', actor=self.admin)
        transition_order(order.pk, 'COMPLETED', actor=self.manager)
        self.client.post(endpoint, {'checkout': stale_key})
        self.assertEqual(TableOrderSubmission.objects.filter(order=order).count(), 2)
        self.assertNotIn('qr_checkout', self.client.get('/cart/').context)

    def test_submit_once_existing_order_with_kitchen_and_payment(self):
        self.scan()
        item_url = reverse('update_cart', args=[self.menu.pk])
        for count in range(1, 5):
            response = self.client.post(item_url, HTTP_ACCEPT='application/json').json()
            self.assertEqual(response['food_count'], count)
            self.assertEqual(response['food_total'], str(100 * count))
        menu = self.client.get('/menu/')
        self.assertContains(menu, 'Xem giỏ hàng (<span data-qr-cart-count>4</span> món)')
        waiting = self.client.get('/cart/')
        self.assertContains(waiting, 'Bàn chưa được nhân viên mở phục vụ')
        self.assertContains(waiting, 'Xác nhận gọi món')
        self.assertContains(waiting, 'type="button" disabled aria-describedby="qr-checkout-help"')
        self.assertContains(waiting, '400 VND')
        order = self.open()
        self.assertNotIn('qr_checkout', self.client.get('/cart/').context)
        transition_order(order.pk, 'CONFIRMED', actor=self.manager)
        ready = self.client.get('/cart/')
        self.assertContains(ready, 'type="submit">Xác nhận gọi món')
        payload = {'checkout': ready.context['qr_checkout'], 'table': self.other_table.pk}
        endpoint = reverse('table_qr_submit')
        url = reverse('table_qr_order', args=[order.pk])
        self.assertRedirects(self.client.post(endpoint, payload), url)
        self.assertRedirects(self.client.post(endpoint, payload), url)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(order.items.count(), 2)
        self.assertEqual(TableOrderSubmission.objects.count(), 1)
        self.assertEqual(self.client.session['cart'], {})
        added = order.items.get(quantity=4)
        self.assertEqual(added.kitchen_status, 'QUEUED')
        self.assertIsNotNone(added.queued_at)
        kitchen = Client()
        kitchen.force_login(self.admin)
        queue = kitchen.get(reverse('admin_kitchen'))
        self.assertEqual(queue.status_code, 200)
        self.assertIn(added.pk, [item.pk for item in queue.context['pagination']])
        for item in order.items.all():
            transition_kitchen_item(order.pk, item.pk, 'PREPARING', actor=self.admin)
            transition_kitchen_item(order.pk, item.pk, 'READY', actor=self.admin)
        transition_order(order.pk, 'COMPLETED', actor=self.manager)
        invoice = issue_invoice(order.pk, actor=self.manager)
        self.assertContains(self.client.get(url), reverse('customer_invoice_detail', args=[invoice.pk]))
        self.client.post(reverse('customer_payment_start', args=[invoice.pk]),
                         {'request_key': uuid.uuid4(), 'payment_method': 'CASH'})
        payment = Payment.objects.get(invoice=invoice)
        self.assertEqual(payment.status, 'PENDING')
        self.client.post(reverse('customer_payment_report', args=[payment.pk]))
        confirm_payment(payment.pk, actor=self.manager)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'PAID')
        self.assertIsNone(invoice.booking_deposit_id)
        self.assertEqual(invoice.deposit_applied_amount, 0)


@override_settings(TABLE_QR_AUTO_CONFIRM=True)
class TableQrAutoConcurrentTests(Module07Fixtures, TransactionTestCase):
    def test_parallel_retry_and_separate_carts_share_one_order(self):
        self.initialize()
        clients = [Client(), Client()]
        checkouts = []
        for client in clients:
            client.force_login(self.customer)
            client.get(reverse('table_qr_scan', args=[self.table.qr_token]))
            client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
            checkouts.append(client.get('/cart/').context['qr_checkout'])

        retry = Client()
        retry.cookies = clients[0].cookies.copy()
        start = Barrier(3, timeout=10)

        def submit(client, checkout):
            try:
                start.wait()
                return client.post(reverse('table_qr_submit'), {'checkout': checkout}).url
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(submit, client, checkout) for client, checkout in
                    zip([*clients, retry], [*checkouts, checkouts[0]])]
            first, second, repeated = [job.result(timeout=30) for job in jobs]
        order = Order.objects.get(table=self.table)
        self.assertEqual(first, repeated)
        self.assertNotEqual(first, second)
        self.assertEqual(order.table_qr_submissions.count(), 2)
        self.assertEqual(order.items.filter(kitchen_status='QUEUED').count(), 2)
