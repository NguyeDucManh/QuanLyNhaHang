"""Local contract/security tests. Signed fixtures are NOT a Stripe Test Mode run."""
import hashlib,hmac,json,time,uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch,MagicMock
import stripe
from django.conf import settings
from django.core.exceptions import ValidationError,PermissionDenied,ImproperlyConfigured
from django.test import TestCase,TransactionTestCase,override_settings,Client
from django.urls import reverse
from django.utils import timezone
from .test_business import BusinessData
from .models import *
from .booking_service import create_booking,transition_booking,overlaps
from .deposit_service import checkout,expire_booking,deposit_amount,metadata
from .kitchen_service import transition_kitchen_item
from .order_service import create_order,open_order_from_booking,transition_order
from .payment_service import issue_invoice,create_payment,confirm_payment


@override_settings(BOOKING_DEPOSIT_REQUIRED=True, MEMBERSHIP_DISCOUNTS_ENABLED=True, TABLE_QR_AUTO_CONFIRM=False, STRIPE_SECRET_KEY='sk_test_unit_fixture',STRIPE_WEBHOOK_SECRET='whsec_unit_fixture')
class DepositTests(BusinessData,TestCase):
    @classmethod
    def setUpTestData(cls): cls.initialize();cls.menu.price=1000000;cls.menu.save()
    def booking(self,**kwargs):
        future=timezone.localtime()+timedelta(days=2)
        values=dict(user=self.customer,name='Guest',phone='0912345678',date=future.date(),time=future.time().replace(tzinfo=None,microsecond=0),guests=4,food_cart={str(self.menu.pk):1},online=True)
        values.update(kwargs);return create_booking(**values)

    def test_management_booking_payment_summary_follows_verified_webhook(self):
        b = self.booking()
        self.client.force_login(self.admin)
        url = reverse('admin_bookings')
        params = {'tab': 'upcoming', 'table': b.table_id, 'deposit_status': 'PENDING'}
        page = self.client.get(url, params)
        self.assertContains(page, 'Cọc yêu cầu')
        self.assertEqual(page.context['workspace_rows'][0]['financials']['received'], 0)
        event = self.event(b)
        self.assertEqual(self.webhook(event).status_code, 200)
        page = self.client.get(url, {**params, 'deposit_status': 'SUCCEEDED'})
        self.assertEqual(page.context['workspace_rows'][0]['financials']['received'], b.deposit.amount)
        partial = self.client.get(url, {'tab': 'upcoming'}, HTTP_X_REALTIME_PARTIAL='1')
        self.assertContains(partial, 'Đã thanh toán')
        self.assertNotContains(partial, '<html')
        detail = self.client.get(reverse('admin_booking_detail', args=[b.pk]))
        self.assertContains(detail, 'Lịch sử giao dịch')
        self.assertContains(detail, 'Đã xác minh thanh toán')
    def attempt(self,b):
        return StripeCheckoutAttempt.objects.create(deposit=b.deposit,session_id='cs_test_'+uuid.uuid4().hex,status='OPEN',stripe_expires_at=b.deposit.expires_at,checkout_url='https://checkout.stripe.com/c/pay/cs_test_fixture')
    def event(self,b,attempt=None,kind='checkout.session.completed',**updates):
        attempt=attempt or self.attempt(b)
        obj={'id':attempt.session_id,'object':'checkout.session','metadata':metadata(b.deposit,attempt),'currency':'vnd','amount_total':int(b.deposit.amount),'status':'complete','payment_status':'paid','payment_intent':'pi_'+uuid.uuid4().hex}
        obj.update(updates)
        return {'id':'evt_'+uuid.uuid4().hex,'type':kind,'livemode':False,'data':{'object':obj}}
    def webhook(self,event,valid=True):
        body=json.dumps(event,separators=(',',':')).encode();timestamp=int(time.time())
        signature=hmac.new(settings.STRIPE_WEBHOOK_SECRET.encode(),str(timestamp).encode()+b'.'+body,hashlib.sha256).hexdigest()
        return self.client.post(reverse('stripe_webhook'),body,content_type='application/json',HTTP_STRIPE_SIGNATURE=f't={timestamp},v1={signature if valid else "invalid"}')
    def paid(self):
        b=self.booking();self.assertEqual(self.webhook(self.event(b)).status_code,200);b.refresh_from_db();return b
    def final_invoice(self,b):
        order=open_order_from_booking(b.pk,actor=self.admin);self.prepare(order);transition_order(order.pk,'COMPLETED',actor=self.admin)
        return issue_invoice(order.pk,actor=self.admin)
    def test_online_pending_and_snapshot(self):
        b=self.booking();self.assertEqual(b.status,'PENDING_DEPOSIT');self.assertEqual(b.deposit.amount,200000);self.assertEqual(b.deposit.remaining_estimated_amount,800000)

    def test_paid_online_booking_without_preorder_opens_an_empty_service_order(self):
        from .booking_advanced_service import mark_arrival

        booking = self.booking(food_cart={})
        self.assertEqual(self.webhook(self.event(booking)).status_code, 200)
        now = timezone.now()
        Booking.objects.filter(pk=booking.pk).update(start_time=now-timedelta(minutes=5),
                                                     end_time=now+timedelta(hours=1))
        mark_arrival(booking.pk, actor=self.admin, state='CHECKED_IN')
        order = Order.objects.get(booking=booking)
        self.assertEqual(order.status, 'CONFIRMED')
        self.assertFalse(order.items.exists())

    def test_monitor_arrival_validates_table_and_replaces_button_with_order(self):
        booking = self.paid()
        now = timezone.now()
        Booking.objects.filter(pk=booking.pk).update(start_time=now-timedelta(minutes=5),
                                                     end_time=now+timedelta(hours=1))
        self.client.force_login(self.manager)
        monitor = reverse('booking_monitor')
        endpoint = reverse('booking_operations', args=[booking.pk])
        self.assertContains(self.client.get(monitor), 'data-booking-monitor-arrival')
        wrong = {'action': 'CHECKED_IN', 'monitor_table': booking.table_id + 1000}
        self.assertContains(self.client.post(endpoint, wrong, follow=True), 'Bàn của lượt đặt đã thay đổi')
        self.assertFalse(Order.objects.filter(booking=booking).exists())
        payload = {'action': 'CHECKED_IN', 'monitor_table': booking.table_id}
        for _ in range(2):
            response = self.client.post(endpoint, payload, follow=True, HTTP_X_REALTIME_PARTIAL='1')
            self.assertContains(response, 'Xem đơn hàng')
            self.assertNotContains(response, 'data-booking-monitor-arrival')
        self.assertEqual(Order.objects.filter(booking=booking, status='CONFIRMED').count(), 1)
        self.assertEqual(BookingVisit.objects.filter(booking=booking, state='CHECKED_IN').count(), 1)
        booking.table.refresh_from_db()
        self.assertEqual(booking.table.status, 'OCCUPIED')

    def test_qr_uses_the_paid_booking_order_and_preserves_deposit(self):
        booking = self.paid()
        now = timezone.now()
        Booking.objects.filter(pk=booking.pk).update(start_time=now-timedelta(minutes=10),
                                                     end_time=now+timedelta(hours=1))
        booking.refresh_from_db()
        with self.assertRaises(ValidationError):
            create_order(actor=self.admin, customer=self.customer, table=booking.table,
                         order_type=Order.Type.DINE_IN, items=[], request_key=uuid.uuid4(), open_qr_session=True)
        from .booking_advanced_service import mark_arrival
        mark_arrival(booking.pk, actor=self.admin, state='CHECKED_IN')
        order = Order.objects.get(booking=booking, status='CONFIRMED')
        self.client.force_login(self.customer)
        mine = reverse('customer_booking')
        self.assertNotContains(self.client.get(mine, {'view': 'mine'}), f'booking-mine-title-{booking.pk}')
        serving = self.client.get(mine, {'view': 'mine', 'tab': 'serving'})
        self.assertContains(serving, reverse('table_qr_order', args=[order.pk]))
        self.assertNotContains(serving, reverse('customer_booking_cancel', args=[booking.pk]))
        self.client.get(reverse('table_qr_scan', args=[booking.table.qr_token]))
        self.client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        key = self.client.get('/cart/').context['qr_checkout']
        self.assertRedirects(self.client.post(reverse('table_qr_submit'), {'checkout': key}),
                             reverse('table_qr_order', args=[order.pk]))
        self.assertEqual(Order.objects.filter(table=booking.table).count(), 1)
        for item in order.items.all():
            ready = transition_kitchen_item(order.pk, item.pk, 'READY', actor=self.admin)
            self.assertIsNone(ready.preparing_at)
        transition_order(order.pk, 'COMPLETED', actor=self.admin)
        self.assertEqual(issue_invoice(order.pk, actor=self.admin).deposit_applied_amount, Decimal('200000'))

    @override_settings(TABLE_QR_AUTO_CONFIRM=True, MEMBERSHIP_DISCOUNTS_ENABLED=True)
    def test_qr_auto_checkout_requires_check_in_and_keeps_paid_booking(self):
        from .models import RecipeIngredient, StockMovement
        from .rbac import assign_role
        from django.contrib.auth import get_user_model
        from django.test import Client

        self.import_stock()
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.25'))
        booking = self.paid()
        now = timezone.now()
        Booking.objects.filter(pk=booking.pk).update(start_time=now - timedelta(minutes=10),
                                                     end_time=now + timedelta(hours=1))
        self.client.force_login(self.customer)
        self.client.get(reverse('table_qr_scan', args=[booking.table.qr_token]))
        self.client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        endpoint = reverse('table_qr_submit')
        self.assertNotIn('qr_checkout', self.client.get('/cart/').context)
        self.assertFalse(Order.objects.filter(table=booking.table).exists())
        staff = Client()
        staff.force_login(self.manager)
        arrival_url = reverse('booking_operations', args=[booking.pk])
        self.assertContains(staff.get(arrival_url), 'Xác nhận khách đã đến')
        self.assertRedirects(staff.post(arrival_url, {'action': 'CHECKED_IN'}), arrival_url)
        self.assertRedirects(staff.post(arrival_url, {'action': 'CHECKED_IN'}), arrival_url)
        order = Order.objects.get(table=booking.table)
        guest = Client()
        scan_url = reverse('table_qr_scan', args=[booking.table.qr_token])
        self.assertRedirects(guest.get(scan_url), reverse('login') + '?next=%2Fmenu%2F')
        stranger = get_user_model().objects.create_user('other-booking-guest')
        assign_role(stranger, 'CUSTOMER')
        other = Client()
        other.force_login(stranger)
        other.get(reverse('table_qr_scan', args=[booking.table.qr_token]))
        other.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        self.assertNotIn('qr_checkout', other.get('/cart/').context)
        self.assertEqual(other.get(reverse('table_qr_order', args=[order.pk])).status_code, 404)
        preorder = order.items.get(source='PREORDER')
        transition_kitchen_item(order.pk, preorder.pk, 'PREPARING', actor=self.admin)
        transition_kitchen_item(order.pk, preorder.pk, 'READY', actor=self.admin)
        checkout = self.client.get('/cart/').context['qr_checkout']
        first = self.client.post(endpoint, {'checkout': checkout}, follow=True)
        self.assertContains(first, 'GỌI MÓN THÀNH CÔNG!')
        self.assertRedirects(self.client.post(endpoint, {'checkout': checkout}), first.redirect_chain[0][0])
        self.assertEqual(order.items.count(), 2)
        self.client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        checkout = self.client.get('/cart/').context['qr_checkout']
        self.assertContains(self.client.post(endpoint, {'checkout': checkout}, follow=True), 'GỌI MÓN THÀNH CÔNG!')
        self.assertEqual(order.items.count(), 3)
        preorder.refresh_from_db()
        self.assertEqual(preorder.kitchen_status, 'READY')
        for item in order.items.exclude(pk=preorder.pk):
            transition_kitchen_item(order.pk, item.pk, 'PREPARING', actor=self.admin)
            transition_kitchen_item(order.pk, item.pk, 'READY', actor=self.admin)
        transition_order(order.pk, 'COMPLETED', actor=self.admin)
        invoice = issue_invoice(order.pk, actor=self.admin)
        self.assertEqual(StockMovement.objects.filter(order=order, movement_type='ORDER_USAGE').count(), 3)
        self.assertEqual(invoice.discount_amount, Decimal('90000'))
        self.assertEqual(invoice.balance_due, Decimal('2710000'))
        self.assertEqual(invoice.deposit_applied_amount, Decimal('200000'))
        self.assertEqual(issue_invoice(order.pk, actor=self.admin).pk, invoice.pk)
        booking.table.refresh_from_db()
        self.assertEqual(booking.table.status, 'OCCUPIED')
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH',
                                 request_key=uuid.uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        booking.table.refresh_from_db()
        self.assertEqual(booking.table.status, 'AVAILABLE')
        self.assertNotIn('qr_checkout', self.client.get('/cart/').context)
        paid_page = self.client.get(reverse('table_qr_order', args=[order.pk]))
        self.assertEqual(paid_page.context['qr_balance_due'], 0)
        self.assertFalse(paid_page.context['can_add'])
        from .settled_sales import recognized_revenue
        self.assertEqual(recognized_revenue(source='real'), invoice.total_amount)

    @override_settings(MEMBERSHIP_DISCOUNTS_ENABLED=True)
    def test_discount_snapshot_is_applied_before_verified_deposit(self):
        from customers.membership_models import default_tiers
        tiers = default_tiers()
        tiers[1]['minimum'] = '900000'
        MembershipPolicy.objects.create(tiers=tiers)
        previous = self.final_invoice(self.paid())
        payment = create_payment(invoice_id=previous.pk, actor=self.admin, payment_method='CASH',
                                 amount=previous.balance_due, request_key=uuid.uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        reservation = self.paid()
        invoice = self.final_invoice(reservation)
        self.assertEqual(invoice.discount_amount, Decimal('50000'))
        self.assertEqual(invoice.deposit_applied_amount, Decimal('200000'))
        self.assertEqual(invoice.balance_due, Decimal('750000'))
        self.assertEqual(issue_invoice(invoice.order_id, actor=self.admin).pk, invoice.pk)
        previous.refresh_from_db()
        self.assertEqual(previous.total_amount, Decimal('970000'))
    def test_report_separates_deposit_cash_and_refund(self):
        from .membership_service import record_refund
        from .report_service import confirmed_invoice_receipts, sales_report

        invoice = self.final_invoice(self.paid())
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH',
                                 amount=invoice.balance_due, request_key=uuid.uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        day = timezone.localdate()
        for refund in (Decimal('0'), Decimal('100000')):
            if refund:
                record_refund(invoice.pk, amount=refund, reference='REPORT-REFUND',
                              reason='Đã đối soát trong dữ liệu kiểm thử', actor=self.admin)
            indicators, tables = sales_report(self.admin, day, day)
            self.assertEqual(indicators[0][1], invoice.total_amount - refund)
            self.assertEqual(invoice.deposit_applied_amount, 200000)
            self.assertEqual(confirmed_invoice_receipts((day, day)).get().amount, invoice.balance_due)
            self.assertEqual(tables[0][2][-1], ('', 'Tổng cộng', 1, invoice.total_amount - refund))
            self.client.force_login(self.admin)
            dashboard = self.client.get(reverse('admin_home'), {'control_data': 1}).json()
            self.assertEqual(Decimal(dashboard['finance']['recognized_revenue']), invoice.total_amount - refund)

    def test_checkout_error_logs_metadata_without_exception_secrets(self):
        b=self.booking();self.client.force_login(self.customer)
        error=stripe.PermissionError('sensitive response sk_test_never_log',code='permission_missing',http_status=403,headers={'request-id':'req_safe123'})
        with patch('customers.deposit_service.checkout',side_effect=error),self.assertLogs('customers.deposit_views',level='WARNING') as logs:
            response=self.client.post(reverse('booking_deposit_checkout',args=[b.pk]))
        self.assertEqual(response.status_code,302)
        output=' '.join(logs.output)
        self.assertIn('permission_missing',output)
        self.assertIn('req_safe123',output)
        self.assertNotIn('sensitive response',output)
        self.assertNotIn('sk_test_',output)
        b.deposit.refresh_from_db();self.assertEqual(b.deposit.status,'PENDING')
    @override_settings(STRIPE_SECRET_KEY='',STRIPE_WEBHOOK_SECRET='')
    def test_missing_configuration_disables_checkout_and_never_calls_api(self):
        from .stripe_configuration import configuration_errors
        b=self.booking();self.client.force_login(self.customer)
        self.assertEqual(len(configuration_errors()),2)
        response=self.client.get(reverse('booking_deposit',args=[b.pk]))
        self.assertFalse(response.context['stripe_ready'])
        with patch('stripe.StripeClient') as api:
            self.assertEqual(self.client.post(reverse('booking_deposit_checkout',args=[b.pk])).status_code,302)
            api.assert_not_called()
        self.assertFalse(StripeCheckoutAttempt.objects.exists())
    @override_settings(STRIPE_PUBLISHABLE_KEY='')
    def test_hosted_checkout_does_not_require_publishable_key(self):
        from .stripe_configuration import configuration_errors
        self.assertEqual(configuration_errors(),[])
        b=self.booking();self.client.force_login(self.customer)
        self.assertTrue(self.client.get(reverse('booking_deposit',args=[b.pk])).context['stripe_ready'])
    @override_settings(STRIPE_WEBHOOK_SECRET='invalid')
    def test_invalid_webhook_secret_blocks_session_creation(self):
        b=self.booking()
        with patch('stripe.StripeClient') as api:
            with self.assertRaises(ImproperlyConfigured):checkout(b.pk,actor=self.customer)
            api.assert_not_called()
    @override_settings(STRIPE_PUBLIC_BASE_URL='http://localhost:8000/unexpected/path')
    def test_invalid_return_origin_blocks_session_creation(self):
        from .stripe_configuration import configuration_errors
        self.assertTrue(configuration_errors())
    def test_manual_booking_preserved(self): self.assertEqual(self.booking(online=False).status,'CONFIRMED')
    @override_settings(BOOKING_DEPOSIT_REQUIRED=False)
    def test_config_opt_out(self): self.assertEqual(self.booking().status,'CONFIRMED')
    def test_disabled_checkout_preserves_historical_record(self):
        booking = self.booking()
        self.client.force_login(self.customer)
        with self.settings(BOOKING_DEPOSIT_REQUIRED=False), patch('customers.deposit_service.checkout') as checkout:
            self.assertContains(self.client.get(reverse('booking_deposit', args=[booking.pk])), 'Giao dịch cọc')
            self.assertRedirects(self.client.post(reverse('booking_deposit_checkout', args=[booking.pk])),
                                 reverse('booking_deposit', args=[booking.pk]))
            checkout.assert_not_called()
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'PENDING_DEPOSIT')
        self.assertEqual(booking.deposit.status, 'PENDING')
    @override_settings(BOOKING_DEPOSIT_TYPE='PERCENT',BOOKING_DEPOSIT_VALUE='20',BOOKING_DEPOSIT_MINIMUM='100000')
    def test_percentage_and_no_preorder(self):
        self.assertEqual(deposit_amount(Decimal('1000000')),200000);self.assertEqual(deposit_amount(0),100000)

    @override_settings(BOOKING_DEPOSIT_TYPE='FIXED', BOOKING_DEPOSIT_VALUE='275000')
    def test_online_booking_with_retry_key_uses_configured_deposit(self):
        from datetime import time
        from uuid import uuid4

        params = dict(user=self.customer, name='Khách đặt bàn', phone='0912345678',
                      date=timezone.localdate() + timedelta(days=1), time=time(18),
                      guests=2, online=True, online_request_key=uuid4())
        booking = create_booking(**params)
        self.assertEqual(booking.deposit.amount, Decimal('275000'))
        self.assertEqual(create_booking(**params).pk, booking.pk)

    @override_settings(BOOKING_DEPOSIT_TYPE='FIXED', BOOKING_DEPOSIT_VALUE='200000')
    def test_group_booking_stripe_qr_and_single_invoice(self):
        from .booking_advanced_service import mark_arrival
        from .table_qr import open_orders

        primary = RestaurantTable.objects.first()
        extra = RestaurantTable.objects.create(area=primary.area, code='GROUP-EXTRA', capacity=4)
        third = RestaurantTable.objects.create(area=primary.area, code='GROUP-THIRD', capacity=4)
        booking = self.booking(selected_tables=[extra, primary, third], guests=8, online_request_key=uuid.uuid4())
        self.assertEqual(set(booking.table_ids()), {primary.pk, extra.pk, third.pk})
        self.assertEqual(booking.deposit.amount, Decimal('600000'))
        for table in (primary, extra, third):
            self.assertTrue(overlaps(table.pk, booking.start_time, booking.end_time))
        self.assertEqual(self.webhook(self.event(booking)).status_code, 200)
        now = timezone.now()
        Booking.objects.filter(pk=booking.pk).update(start_time=now - timedelta(minutes=1), end_time=now + timedelta(hours=1))
        mark_arrival(booking.pk, actor=self.admin, state='CHECKED_IN', expected_table_id=extra.pk)
        booking.refresh_from_db()
        order = booking.service_order
        self.assertEqual(open_orders(extra, self.customer).get().pk, order.pk)
        self.assertFalse(open_orders(third, self.manager).exists())
        with self.assertRaisesMessage(ValidationError, 'đang thuộc nhóm'):
            self.order(table=extra, order_type=Order.Type.DINE_IN)
        self.client.force_login(self.customer)
        self.client.get(reverse('table_qr_scan', args=[extra.qr_token]))
        self.client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        payload = {'checkout': self.client.get('/cart/').context['qr_checkout']}
        url = reverse('table_qr_submit')
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(TableOrderSubmission.objects.get(order=order).table_id, extra.pk)
        self.assertEqual(order.items.get(source='DIRECT').extras['service_table_code'], extra.code)
        for line in order.items.all():
            transition_kitchen_item(order.pk, line.pk, 'READY', actor=self.admin)
        transition_order(order.pk, 'COMPLETED', actor=self.admin)
        invoice = issue_invoice(order.pk, actor=self.admin)
        self.assertEqual(invoice.deposit_applied_amount, Decimal('600000'))
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH', request_key=uuid.uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        self.assertFalse(open_orders(extra, self.customer).exists())
        self.assertEqual(Order.objects.filter(booking=booking).count(), 1)
        self.assertEqual(RestaurantTable.objects.filter(pk__in=booking.table_ids(), status='AVAILABLE').count(), 3)

    def test_late_group_deposit_does_not_reclaim_held_tables(self):
        primary = RestaurantTable.objects.first()
        extra = RestaurantTable.objects.create(area=primary.area, code='GROUP-LATE', capacity=4)
        booking = self.booking(selected_tables=[primary, extra], guests=6)
        attempt = self.attempt(booking)
        BookingDeposit.objects.filter(pk=booking.deposit.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        expire_booking(booking.pk)
        for table in (primary, extra):
            self.assertFalse(overlaps(table.pk, booking.start_time, booking.end_time))
        replacement = self.booking(selected_tables=[primary, extra], guests=6)
        self.assertEqual(self.webhook(self.event(booking, attempt)).status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'CANCELLED')
        self.assertTrue(booking.deposit.reconciliation_required)
        replacement.refresh_from_db()
        self.assertEqual(replacement.status, 'PENDING_DEPOSIT')
    @override_settings(BOOKING_DEPOSIT_TYPE='PERCENT',BOOKING_DEPOSIT_VALUE='101')
    def test_invalid_percentage(self):
        with self.assertRaises(ValidationError):self.booking()
    def test_staff_cannot_confirm_without_deposit(self):
        b=self.booking()
        with self.assertRaises(ValidationError):transition_booking(b.pk,'CONFIRMED')
        b.status='CONFIRMED'
        with self.assertRaises(ValidationError):b.full_clean()
    def test_pending_blocks_availability(self):
        b=self.booking();self.assertTrue(overlaps(b.table_id,b.start_time,b.end_time))
    def test_expired_hold_does_not_block_even_without_cron(self):
        b=self.booking();BookingDeposit.objects.filter(booking=b).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertFalse(overlaps(b.table_id,b.start_time,b.end_time))
    def test_expiration_releases_booking(self):
        b=self.booking();BookingDeposit.objects.filter(booking=b).update(expires_at=timezone.now()-timedelta(seconds=1));expire_booking(b.pk);b.refresh_from_db()
        self.assertEqual(b.status,'CANCELLED');self.assertEqual(b.deposit.status,'EXPIRED')
    def test_signature_required(self):
        b=self.booking();self.assertEqual(self.webhook(self.event(b),False).status_code,400);b.refresh_from_db();self.assertEqual(b.status,'PENDING_DEPOSIT')
    def test_success_confirms_atomic(self):
        b=self.paid();self.assertEqual(b.status,'CONFIRMED');self.assertEqual(b.deposit.status,'SUCCEEDED');self.assertIsNotNone(b.deposit.paid_at)
    def test_duplicate_event_and_session(self):
        b=self.booking();event=self.event(b);self.webhook(event);self.webhook(event)
        event['id']='evt_'+uuid.uuid4().hex;self.webhook(event)
        self.assertEqual(BookingDeposit.objects.count(),1);self.assertEqual(AuditLog.objects.filter(action='BOOKING_CONFIRMED_FROM_DEPOSIT').count(),1)
    def test_webhook_no_stock_or_loyalty(self):
        self.paid();self.assertFalse(StockMovement.objects.exists());self.assertFalse(LoyaltyTransaction.objects.exists())
    def test_wrong_amount(self):
        b=self.booking();self.assertEqual(self.webhook(self.event(b,amount_total=1)).status_code,409);self.assertEqual(Booking.objects.get(pk=b.pk).status,'PENDING_DEPOSIT')
    def test_wrong_currency(self):
        b=self.booking();self.assertEqual(self.webhook(self.event(b,currency='usd')).status_code,409)
    def test_wrong_session(self):
        b=self.booking();self.assertEqual(self.webhook(self.event(b,id='cs_test_wrong')).status_code,409)
    def test_wrong_customer(self):
        b=self.booking();event=self.event(b);event['data']['object']['metadata']['customer_id']=str(self.admin.pk);self.assertEqual(self.webhook(event).status_code,409)
    def test_live_event_rejected(self):
        b=self.booking();event=self.event(b);event['livemode']=True;self.assertEqual(self.webhook(event).status_code,409)
    def test_unpaid_completed_does_not_confirm(self):
        b=self.booking();self.webhook(self.event(b,payment_status='unpaid'));b.refresh_from_db();self.assertEqual(b.status,'PENDING_DEPOSIT')
    def test_failed_payment(self):
        b=self.booking();self.webhook(self.event(b,kind='checkout.session.async_payment_failed',payment_status='unpaid'));b.refresh_from_db();self.assertEqual(b.status,'PENDING_DEPOSIT');self.assertEqual(b.deposit.status,'FAILED')
    def test_expired_session_allows_new_attempt_within_hold(self):
        b=self.booking();self.webhook(self.event(b,kind='checkout.session.expired',status='expired',payment_status='unpaid'));b.refresh_from_db();self.assertEqual(b.status,'PENDING_DEPOSIT');self.assertEqual(b.deposit.attempts.get().status,'EXPIRED')
    def test_late_payment_is_review_not_new_hold(self):
        b=self.booking();event=self.event(b);BookingDeposit.objects.filter(booking=b).update(expires_at=timezone.now()-timedelta(seconds=1));expire_booking(b.pk);self.webhook(event);b.refresh_from_db()
        self.assertEqual(b.status,'CANCELLED');self.assertEqual(b.deposit.status,'SUCCEEDED');self.assertTrue(b.deposit.reconciliation_required)
    def test_cancel_preserves_paid_deposit(self):
        b=self.paid();transition_booking(b.pk,'CANCELLED',owner=self.customer,accept_forfeit=True);self.assertEqual(BookingDeposit.objects.get(booking=b).status,'SUCCEEDED')
        self.assertEqual(AuditLog.objects.filter(action='DEPOSIT_FORFEITED',entity_id=str(b.deposit.pk)).count(),1)
        transition_booking(b.pk,'CANCELLED',owner=self.customer,accept_forfeit=True)
        self.assertEqual(AuditLog.objects.filter(action='DEPOSIT_FORFEITED',entity_id=str(b.deposit.pk)).count(),1)
    def test_cancel_paid_requires_forfeiture_acceptance_and_keeps_booking(self):
        b=self.paid()
        with self.assertRaises(ValidationError):transition_booking(b.pk,'CANCELLED',owner=self.customer)
        b.refresh_from_db();self.assertEqual(b.status,'CONFIRMED')
        self.client.force_login(self.customer)
        self.client.post(reverse('customer_booking_cancel',args=[b.pk]))
        b.refresh_from_db();self.assertEqual(b.status,'CONFIRMED')
        self.client.post(reverse('customer_booking_cancel',args=[b.pk]),{'accept_forfeit':'1'})
        b.refresh_from_db();self.assertEqual(b.status,'CANCELLED')
        self.assertEqual(b.deposit.status,'SUCCEEDED')
    def test_webhook_audit_links_real_processed_event_to_deposit(self):
        b=self.booking();event=self.event(b);self.webhook(event)
        audit=AuditLog.objects.get(action='STRIPE_WEBHOOK_PROCESSED',entity_type='BookingDeposit',entity_id=str(b.deposit.pk))
        self.assertEqual(audit.after_data['event_id'],event['id'])
        self.assertEqual(audit.after_data['outcome'],'CONFIRMED')
    def test_cancel_pending(self):
        b=self.booking();transition_booking(b.pk,'CANCELLED',owner=self.customer);self.assertEqual(BookingDeposit.objects.get(booking=b).status,'CANCELLED')
    def test_paid_webhook_after_customer_cancellation_requires_review_and_blocks_invoice(self):
        # This reproduces the real #26 ordering on the isolated test DB only.
        b=self.booking();attempt=self.attempt(b);event=self.event(b,attempt)
        transition_booking(b.pk,'CANCELLED',owner=self.customer)
        self.assertEqual(self.webhook(event).json()['outcome'],'RECONCILIATION_REQUIRED')
        b.refresh_from_db();deposit=BookingDeposit.objects.get(booking=b);attempt.refresh_from_db()
        self.assertEqual(b.status,'CANCELLED')
        self.assertEqual(deposit.status,'SUCCEEDED');self.assertTrue(deposit.reconciliation_required)
        self.assertEqual(attempt.status,'PAID');self.assertEqual(attempt.payment_intent_id,event['data']['object']['payment_intent'])
        self.assertTrue(AuditLog.objects.filter(action='DEPOSIT_SUCCEEDED_REVIEW',entity_id=str(deposit.pk)).exists())
        self.assertFalse(AuditLog.objects.filter(action='DEPOSIT_FORFEITED',entity_id=str(deposit.pk)).exists())
        with self.assertRaises(ValidationError):open_order_from_booking(b.pk,actor=self.admin)
        self.assertFalse(Invoice.objects.filter(order__booking=b).exists())
        self.assertEqual(self.webhook(event).json()['outcome'],'DUPLICATE')
        self.assertEqual(StripeWebhookEvent.objects.filter(event_id=event['id']).count(),1)
        self.assertEqual(AuditLog.objects.filter(action='DEPOSIT_SUCCEEDED_REVIEW',entity_id=str(deposit.pk)).count(),1)
    def test_success_url_is_read_only(self):
        b=self.booking();self.client.force_login(self.customer);r=self.client.get(reverse('booking_deposit_success',args=[b.pk]),{'session_id':'cs_test_fake'})
        self.assertEqual(r.status_code,200);self.assertNotContains(r,'<h1>Thanh toán thành công</h1>',html=True);self.assertEqual(Booking.objects.get(pk=b.pk).status,'PENDING_DEPOSIT')
    def test_other_customer_cannot_view_status_or_pay(self):
        b=self.booking();self.client.force_login(self.staff)
        for name in ('booking_deposit','booking_deposit_success','booking_deposit_status'):self.assertEqual(self.client.get(reverse(name,args=[b.pk])).status_code,404)
        self.assertEqual(self.client.post(reverse('booking_deposit_checkout',args=[b.pk])).status_code,404)
        protected=Client(enforce_csrf_checks=True);protected.force_login(self.customer)
        self.assertEqual(protected.post(reverse('booking_deposit_checkout',args=[b.pk])).status_code,403)
    def test_cancel_url_does_not_cancel_booking(self):
        b=self.booking();self.client.force_login(self.customer);self.assertContains(self.client.get(reverse('booking_deposit',args=[b.pk]),{'cancelled':'1'}),'Thanh toán chưa hoàn tất');self.assertEqual(Booking.objects.get(pk=b.pk).status,'PENDING_DEPOSIT')
    def test_final_invoice_deduction(self):
        invoice=self.final_invoice(self.paid());self.assertEqual((invoice.total_amount,invoice.deposit_applied_amount,invoice.balance_due),(970000,200000,770000))
        payment=create_payment(invoice_id=invoice.pk,actor=self.admin,payment_method='CASH',request_key=uuid.uuid4());self.assertEqual(payment.amount,770000)
        confirm_payment(payment.pk,actor=self.admin);self.assertEqual(self.customer.loyalty.points_balance,97)
    def test_invoice_retry_applies_once(self):
        invoice=self.final_invoice(self.paid());self.assertEqual(issue_invoice(invoice.order_id,actor=self.admin).pk,invoice.pk);self.assertEqual(invoice.balance_due,770000)
    @override_settings(BOOKING_DEPOSIT_VALUE='2000000')
    def test_deposit_exceeding_invoice_has_no_negative_balance(self):
        invoice=self.final_invoice(self.paid());self.assertEqual(invoice.balance_due,0);self.assertEqual(invoice.deposit_applied_amount,970000);self.assertEqual(invoice.status,'PAID');self.assertFalse(invoice.payments.exists());self.assertEqual(self.customer.loyalty.points_balance,97)
    def test_checkout_vnd_amount_and_retry(self):
        b=self.booking();client=MagicMock()
        def create(params,options):
            obj=stripe.StripeObject.construct_from({'id':'cs_test_contract','livemode':False,'amount_total':200000,'currency':'vnd','metadata':params['metadata'],'url':'https://checkout.stripe.com/c/pay/cs_test_contract','status':'open'},key=None)
            client.v1.checkout.sessions.retrieve.return_value=obj
            return obj
        client.v1.checkout.sessions.create.side_effect=create
        self.client.force_login(self.customer)
        with patch('customers.deposit_service.stripe_client',return_value=client):
            for _ in range(2):self.assertEqual(self.client.post(reverse('booking_deposit_checkout',args=[b.pk]),{'amount':'1','deposit_amount':'1'}).status_code,302)
        params=client.v1.checkout.sessions.create.call_args.args[0];self.assertEqual(params['line_items'][0]['price_data']['unit_amount'],200000)
        self.assertNotIn('payment_method_types',params);self.assertEqual(StripeCheckoutAttempt.objects.count(),1);self.assertEqual(client.v1.checkout.sessions.create.call_count,1)
    def test_network_retry_reuses_persisted_idempotency_key(self):
        b=self.booking();client=MagicMock();client.v1.checkout.sessions.create.side_effect=stripe.APIConnectionError('Unit fixture')
        with patch('customers.deposit_service.stripe_client',return_value=client):
            for _ in range(2):
                with self.assertRaises(stripe.APIConnectionError):checkout(b.pk,actor=self.customer)
        calls=client.v1.checkout.sessions.create.call_args_list;self.assertEqual(calls[0].kwargs['options'],calls[1].kwargs['options']);self.assertEqual(StripeCheckoutAttempt.objects.count(),1)

    @override_settings(ALLOWED_HOSTS=['127.0.0.1', '10.9.8.7', 'demo.ngrok-free.dev'],
                       STRIPE_PUBLIC_BASE_URL='http://10.1.1.121:8000')
    def test_web_checkout_uses_validated_request_origin(self):
        from django.conf import settings

        self.client.force_login(self.customer)
        self.client.cookies['customer_sessionid'] = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        for offset, host, secure in (
            (2, '127.0.0.1:8000', False), (3, '10.9.8.7:8000', False),
            (4, 'demo.ngrok-free.dev', True),
        ):
            with self.subTest(host=host):
                b = self.booking(date=timezone.localdate() + timedelta(days=offset))
                client = MagicMock()
                def create(params, options):
                    return {'id': 'cs_test_' + uuid.uuid4().hex, 'livemode': False,
                            'amount_total': 200000, 'currency': 'vnd', 'metadata': params['metadata'],
                            'url': 'https://checkout.stripe.com/c/pay/cs_test_origin', 'status': 'open'}
                client.v1.checkout.sessions.create.side_effect = create
                url = reverse('booking_deposit_checkout', args=[b.pk])
                with patch('customers.deposit_service.stripe_client', return_value=client):
                    response = self.client.post(url, {'return_url': 'https://external.invalid/'},
                                                HTTP_HOST=host, secure=secure)
                    rejected = self.client.post(url, HTTP_HOST='external.invalid')
                self.assertEqual(response.url, 'https://checkout.stripe.com/c/pay/cs_test_origin')
                self.assertEqual(rejected.status_code, 400)
                params = client.v1.checkout.sessions.create.call_args.args[0]
                origin = ('https://' if secure else 'http://') + host
                self.assertEqual(params['success_url'], origin + reverse('booking_deposit_success', args=[b.pk])
                                 + '?session_id={CHECKOUT_SESSION_ID}')
                self.assertEqual(params['cancel_url'], origin + reverse('booking_deposit', args=[b.pk]) + '?cancelled=1')

    def test_confirmed_return_shows_booking_details_and_never_starts_another_payment(self):
        b = self.paid()
        self.client.force_login(self.customer)
        url = reverse('booking_deposit_success', args=[b.pk])
        with patch('customers.deposit_service.stripe_client') as provider:
            for _ in range(2):
                response = self.client.get(url, {'session_id': 'cs_test_wrong'})
                self.assertContains(response, 'Đặt bàn thành công')
                self.assertContains(response, b.table.code)
                self.assertContains(response, b.name)
            self.client.post(reverse('booking_deposit_checkout', args=[b.pk]))
            provider.assert_not_called()
            self.assertEqual(b.deposit.attempts.count(), 1)
    @override_settings(STRIPE_SECRET_KEY='sk_live_forbidden_fixture')
    def test_live_key_is_never_used(self):
        b=self.booking()
        with self.assertRaises(ImproperlyConfigured):checkout(b.pk,actor=self.customer)
    def test_audit_has_no_card_or_secrets(self):
        self.paid();data=str(list(AuditLog.objects.values('before_data','after_data')))
        for value in ('sk_test_unit_fixture','whsec_unit_fixture','card_number','cvc'):self.assertNotIn(value,data)
    def test_payment_page_has_no_card_fields_or_manual_confirm(self):
        b=self.booking();self.client.force_login(self.customer);r=self.client.get(reverse('booking_deposit',args=[b.pk]))
        self.assertContains(r,'Thanh toán an toàn qua Stripe');self.assertNotContains(r,'Tôi đã thanh toán');self.assertNotContains(r,'name="cvc"');self.assertNotContains(r,'name="card_number"')


@override_settings(BOOKING_DEPOSIT_REQUIRED=True, STRIPE_WEBHOOK_SECRET='whsec_concurrent_contract_fixture')
class DepositConcurrentTests(BusinessData,TransactionTestCase):
    def setUp(self):self.initialize()
    def test_concurrent_duplicate_webhooks_confirm_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        future=timezone.localtime()+timedelta(days=1)
        b=create_booking(user=self.customer,name='Guest',phone='0912345678',date=future.date(),time=future.time().replace(tzinfo=None),guests=4,online=True)
        attempt=StripeCheckoutAttempt.objects.create(deposit=b.deposit,session_id='cs_test_concurrent_fixture',status='OPEN',stripe_expires_at=b.deposit.expires_at)
        event={'id':'evt_concurrent_contract','type':'checkout.session.completed','livemode':False,'data':{'object':{'id':attempt.session_id,'metadata':metadata(b.deposit,attempt),'currency':'vnd','amount_total':int(b.deposit.amount),'status':'complete','payment_status':'paid','payment_intent':'pi_concurrent_fixture'}}}
        body=json.dumps(event).encode();stamp=int(time.time());signature=hmac.new(settings.STRIPE_WEBHOOK_SECRET.encode(),str(stamp).encode()+b'.'+body,hashlib.sha256).hexdigest()
        barrier=Barrier(2)
        def worker(_):
            try:
                barrier.wait(timeout=10)
                return Client().post(reverse('stripe_webhook'),body,content_type='application/json',HTTP_STRIPE_SIGNATURE=f't={stamp},v1={signature}').status_code
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(list(pool.map(worker,range(2))),[200,200])
        self.assertEqual(StripeWebhookEvent.objects.filter(event_id=event['id']).count(),1)
        self.assertEqual(AuditLog.objects.filter(action='BOOKING_CONFIRMED_FROM_DEPOSIT').count(),1)
        self.assertEqual(Booking.objects.get(pk=b.pk).status,'CONFIRMED')
