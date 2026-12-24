"""Real queries/services on Django's isolated test database; no production writes."""
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from django.contrib.auth.models import Permission
from django.test import TestCase,TransactionTestCase,Client,RequestFactory,override_settings
from django.urls import reverse
from django.utils import timezone
from channels.testing import WebsocketCommunicator
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from .test_business import BusinessData
from .control_center import snapshot,forecast_data
from .booking_service import create_booking
from .models import Booking,BookingDeposit,AuditLog,RestaurantTable


@override_settings(BOOKING_DEPOSIT_REQUIRED=True)
class ControlCenterTests(BusinessData,TestCase):
    @classmethod
    def setUpTestData(cls):cls.initialize()
    def request(self,user=None):
        r=RequestFactory().get('/management/');r.user=user or self.admin;r.session={};return r
    def booking(self,**extra):
        future=timezone.localtime()+timedelta(days=2)
        args=dict(user=self.customer,name='Contact',phone='0912345678',date=future.date(),time=future.time().replace(tzinfo=None),guests=2,online=True,food_cart={str(self.menu.pk):1})
        args.update(extra);return create_booking(**args)
    def test_dashboard_and_refresh_use_same_scoped_data(self):
        self.client.force_login(self.admin)
        page=self.client.get(reverse('admin_home'))
        self.assertContains(page,'data-control-center')
        data=self.client.get(reverse('admin_home'),{'control_data':'1'})
        self.assertEqual(data.status_code,200);self.assertEqual(data['Cache-Control'],'no-store')
        self.assertIn('control-center-data',data.json()['fragment'])
        self.assertEqual(data.json()['finance']['today'],'0')
        self.assertEqual(data.json()['missing_bookings'],list(range(15,25)))
    def test_missing_permissions_remove_data_and_markup(self):
        # Remove every model permission from the MANAGER role for this isolated test.
        self.manager.groups.get(name='MANAGER').permissions.clear()
        self.manager.user_permissions.add(Permission.objects.get(codename='view_order',content_type__app_label='customers'))
        self.client.force_login(self.manager)
        result=self.client.get(reverse('admin_home'),{'control_data':'1'}).json()
        self.assertIn('orders',result)
        for name in ['finance','bookings','deposits','stock','top_items','ga','forecast']:
            self.assertNotIn(name,result)
        self.assertNotIn('Theo dõi booking #15',result['fragment'])
        self.assertNotIn('Doanh thu thực thu',result['fragment'])
    def test_customer_cannot_access_management_data(self):
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse('admin_home'),{'control_data':'1'}).status_code,403)

    def test_period_changes_history_without_changing_current_tables(self):
        self.completed()
        self.client.force_login(self.admin)
        url = reverse('admin_home')
        today = self.client.get(url, {'control_data': '1', 'period': 'today'}).json()
        yesterday = self.client.get(url, {'control_data': '1', 'period': 'yesterday'}).json()
        self.assertGreater(today['orders']['period'], yesterday['orders']['period'])
        self.assertEqual(today['tables'], yesterday['tables'])
        self.assertEqual(len(yesterday['finance']['series']), 1)
        self.assertNotEqual(today['period']['first'], yesterday['period']['first'])
    def test_explicit_day_takes_precedence_over_stale_today(self):
        from .control_center import selected_period

        day = timezone.localdate() - timedelta(days=3)
        self.assertEqual(selected_period({'period': 'today', 'from': day.isoformat()}),
                         (day, day, 'day', False))

    def test_single_date_and_custom_range_preserve_filter_mode(self):
        from .control_center import selected_period

        today = timezone.localdate()
        day = today - timedelta(days=3)
        self.assertEqual(selected_period({'period': 'today', 'report_date': day.isoformat()}),
                         (day, day, 'day', False))
        self.assertEqual(selected_period({'period': 'custom', 'from': day.isoformat(),
                                          'to': day.isoformat()}),
                         (day, day, 'custom', False))
        self.assertTrue(selected_period({'period': 'custom', 'from': day.isoformat()})[-1])
        self.assertEqual(selected_period({'period': '7'}), (today - timedelta(days=6), today, '7', False))

    def test_snapshot_does_not_expire_or_change_existing_bookings(self):
        b=self.booking();BookingDeposit.objects.filter(booking=b).update(expires_at=timezone.now()-timedelta(minutes=1))
        # PK range must match the explicitly requested monitored group.
        snapshot(self.request())
        b.refresh_from_db();b.deposit.refresh_from_db()
        self.assertEqual(b.status,'PENDING_DEPOSIT');self.assertEqual(b.deposit.status,'PENDING')
    def test_table_counts_do_not_double_count_occupied_reserved(self):
        now=timezone.localtime()
        Booking.objects.create(user=self.customer,name='Current',phone='0912345678',date=now.date(),time=now.time(),guests=2,table=self.table,start_time=now-timedelta(minutes=5),end_time=now+timedelta(minutes=50),status='CONFIRMED')
        self.table.status='OCCUPIED';self.table.save()
        counts=snapshot(self.request())['tables']
        self.assertEqual((counts['occupied'],counts['reserved'],counts['available']),(1,0,0))
    def test_monitored_expired_hold_reports_deadline_without_mutating_status(self):
        future=timezone.localtime()+timedelta(days=2)
        b=Booking.objects.create(pk=15,user=self.customer,name='Fixture',phone='0912345678',date=future.date(),time=future.time(),guests=2,status='PENDING_DEPOSIT',table=self.table,start_time=future,end_time=future+timedelta(hours=2))
        BookingDeposit.objects.create(booking=b,customer=self.customer,amount=200000,expires_at=timezone.now()-timedelta(seconds=1))
        row=snapshot(self.request())['bookings'][0]
        self.assertEqual(row['deposit_status'],'PENDING');self.assertTrue(row['deadline_passed'])
        self.assertEqual(row['webhook'],'Chưa ghi nhận webhook cho đơn')
        b.refresh_from_db();self.assertEqual(b.status,'PENDING_DEPOSIT')
    def test_revenue_comes_only_from_successful_invoice_payments(self):
        from .payment_service import issue_invoice,create_payment,confirm_payment
        import uuid
        order=self.completed();invoice=issue_invoice(order.pk,actor=self.admin)
        payment=create_payment(invoice_id=invoice.pk,actor=self.admin,payment_method='CASH',request_key=uuid.uuid4())
        self.assertEqual(snapshot(self.request())['finance']['today'],'0')
        confirm_payment(payment.pk,actor=self.admin)
        self.assertEqual(snapshot(self.request())['finance']['today'],str(payment.amount))
    def test_simulated_invoice_is_separate_in_reports_and_dashboard(self):
        from uuid import uuid4
        from .models import Order
        from .payment_service import issue_invoice, create_payment, confirm_payment
        from .report_service import report_data

        order = self.completed()
        Order.objects.filter(pk=order.pk).update(note=Order.DEMO_TRANSACTION_PREFIX + 'isolation]')
        invoice = issue_invoice(order.pk, actor=self.admin)
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin,
                                 payment_method='CASH', request_key=uuid4())
        confirm_payment(payment.pk, actor=self.admin)

        sections = dict(report_data(self.admin))
        self.assertEqual(dict(sections['Doanh thu Payment SUCCEEDED'])['Thực thu'], 0)
        self.assertEqual(dict(sections['Doanh thu Payment SUCCEEDED'])['Invoice PAID'], 0)
        self.assertEqual(dict(sections['Giao dịch mô phỏng'])['Hóa đơn đã thanh toán mô phỏng'], 1)
        self.assertEqual(sections['Món bán chạy (đơn đã thanh toán)'], [(self.menu.name, 2)])
        data = snapshot(self.request())
        self.assertEqual(data['finance']['today'], '0')
        self.assertTrue(data['top_items'])

    def test_mixed_forecast_is_never_plotted_as_real(self):
        with tempfile.TemporaryDirectory() as folder,override_settings(AI_MODEL_ROOT=Path(folder)):
            from .ai.artifacts import new_version,publish
            publish(new_version('forecast'),{'data_provenance':{'synthetic_days':3,'real_days':67},'series':{'revenue':{'best_model':'Random Forest','metrics':{'Random Forest':{'MAE':1}}}}})
            result = forecast_data()
            self.assertFalse(result['verified'])
            self.assertEqual(result['points'], [])
            self.assertIsNone(result['metrics'])

    def test_verified_real_forecast_preserves_actual_dates_and_metrics(self):
        report = {'source': 'real', 'series': {'revenue': [{'date': '2026-01-01', 'predicted': 123}]},
                  'model': {'method': 'Linear Regression', 'test': {'Linear Regression': {'mae': 12, 'rmse': 15, 'mape': 0}}}}
        with patch('customers.control_center.operational_forecast', return_value=report):
            result = forecast_data()
        self.assertTrue(result['verified'])
        self.assertEqual(result['metrics']['MAPE'], 0)
        self.assertEqual(result['points'][0]['date'], '2026-01-01')

    def test_rebook_is_owned_post_only_and_creates_draft_not_booking(self):
        b=self.booking();before=Booking.objects.count();self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse('customer_booking_rebook',args=[b.pk])).status_code,405)
        self.menu.price=222;self.menu.save()
        response=self.client.post(reverse('customer_booking_rebook',args=[b.pk]),{'copy_food':'1'})
        self.assertEqual(response.status_code,302);self.assertEqual(Booking.objects.count(),before)
        session=self.client.session
        self.assertEqual(session['cart'],{str(self.menu.pk):1})
        fields=session['customer_booking_draft']['fields']
        self.assertEqual((fields['date'],fields['time']),('',''))
        self.assertEqual(b.deposit.status,'PENDING')
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(reverse('customer_booking_rebook',args=[b.pk])).status_code,404)
    def test_rebook_keeps_existing_cart_unless_customer_opts_in(self):
        b=self.booking();self.client.force_login(self.customer)
        s=self.client.session;s['cart']={str(self.second.pk):2};s.save()
        self.client.post(reverse('customer_booking_rebook',args=[b.pk]))
        self.assertEqual(self.client.session['cart'],{str(self.second.pk):2})


class ControlSocketTests(BusinessData,TransactionTestCase):
    def setUp(self):
        self.initialize();self.clients={}
        for role in ['admin','manager','customer']:
            c=Client();c.force_login(getattr(self,role));self.clients[role]=c
    def socket(self,role):
        from restaurant_system.asgi import application
        value=self.clients[role].cookies['sessionid'].value
        return WebsocketCommunicator(application,'/ws/management/control/',headers=[(b'cookie',('sessionid='+value).encode()),(b'origin',b'http://testserver')])
    async def test_socket_sends_only_invalidation_and_rechecks_revocation(self):
        socket=self.socket('manager');self.assertTrue((await socket.connect())[0])
        await get_channel_layer().group_send('management.payments',{'type':'realtime.changed','payload':{'type':'payment.updated','secret':'must-not-relay'}})
        self.assertEqual(await socket.receive_json_from(),{'type':'control.updated'})
        await database_sync_to_async(self.clients['manager'].logout)()
        await get_channel_layer().group_send('management.payments',{'type':'realtime.changed','payload':{}})
        self.assertEqual((await socket.receive_output())['code'],4403)
        await socket.disconnect()
    async def test_customer_socket_rejected(self):
        socket=self.socket('customer');self.assertFalse((await socket.connect())[0]);await socket.disconnect()
    async def test_partial_permission_revocation_closes_connected_socket(self):
        socket=self.socket('manager');self.assertTrue((await socket.connect())[0])
        @database_sync_to_async
        def revoke():
            permission=Permission.objects.get(codename='view_invoice',content_type__app_label='customers')
            self.manager.groups.get(name='MANAGER').permissions.remove(permission)
        await revoke()
        await get_channel_layer().group_send('management.payments',{'type':'realtime.changed','payload':{'invoice_id':123}})
        self.assertEqual((await socket.receive_output())['code'],4403)
        await socket.disconnect()
