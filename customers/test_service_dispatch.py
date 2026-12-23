from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Attendance, Booking, BookingDeposit, Employee, Message, Order, Position, RestaurantTable, Shift, WorkSchedule
from .booking_advanced_service import mark_arrival
from .order_service import transition_order
from .rbac import assign_role
from .service_dispatch import current_assignee, dispatch_order, plan_booking, roster
from .test_business import BusinessData


@override_settings(TABLE_SERVICE_AUTO_DISPATCH=True, TABLE_QR_AUTO_CONFIRM=True, TABLE_SERVICE_POSITIONS=['Phục vụ'])
class ServiceDispatchTests(BusinessData, TransactionTestCase):
    def setUp(self):
        self.initialize()
        self.now = timezone.now()
        self.position = Position.objects.create(name='Phục vụ')
        self.shift = Shift.objects.create(name='Ca kiểm thử', start_time='21:00', end_time='03:00')

    def server(self, name, *, position=None, start=None, attended=True, status='APPROVED'):
        user = get_user_model().objects.create_user(name)
        assign_role(user, 'STAFF')
        employee = Employee.objects.create(user=user, employee_code=name, full_name=name, position=position or self.position,
                                           hire_date=timezone.localdate(), base_salary=0)
        start = start or self.now - timedelta(hours=1)
        schedule = WorkSchedule.objects.create(employee=employee, shift=self.shift, work_date=timezone.localdate(start),
            start_at=start, end_at=start + timedelta(hours=4), status=status)
        if attended:
            Attendance.objects.create(employee=employee, work_schedule=schedule, work_date=schedule.work_date,
                                      check_in_time=start, status='PRESENT')
        return schedule

    def open_qr(self, table, client=None):
        client = client or Client()
        client.force_login(self.customer)
        client.get(reverse('table_qr_scan', args=[table.qr_token]))
        client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        checkout = client.get('/cart/').context['qr_checkout']
        result = client.post(reverse('table_qr_submit'), {'checkout': checkout}, follow=True)
        self.assertContains(result, 'GỌI MÓN THÀNH CÔNG!')
        return Order.objects.get(table=table), client

    def test_qr_distributes_and_retains_assignment_for_additions(self):
        first = self.server('First')
        second = self.server('Second')
        self.server('Absent', attended=False)
        self.server('Kitchen', position=Position.objects.create(name='Bếp'))
        self.server('Future', start=self.now + timedelta(days=1), attended=False)
        order, client = self.open_qr(self.table)
        self.assertEqual(current_assignee(order), first.employee)
        another_table = RestaurantTable.objects.create(area=self.area, code='OTHER', capacity=4)
        other, _ = self.open_qr(another_table)
        self.assertEqual(current_assignee(other), second.employee)
        self.open_qr(self.table, client)
        self.assertEqual(order.service_assignments.count(), 1)
        self.assertEqual(order.items.count(), 2)
        self.assertContains(client.get(reverse('table_qr_order', args=[order.pk])), first.employee.full_name)
        for _ in range(2):
            client.post(reverse('table_qr_support', args=[order.pk]))
        from .models import AuditLog
        notice = AuditLog.objects.get(entity_type='Order', entity_id=str(order.pk), action='TABLE_ASSISTANCE_REQUESTED')
        self.assertEqual(notice.actor_id, self.customer.pk)
        self.assertEqual(notice.after_data['recipient_id'], first.employee.user_id)
        self.assertFalse(Message.objects.filter(sender=self.customer).exists())

    def test_handover_preserves_order_and_history_and_rejects_no_attendance(self):
        first = self.server('First')
        order, _ = self.open_qr(self.table)
        attendance = first.attendance
        attendance.check_out_time = timezone.now()
        attendance.save(update_fields=['check_out_time'])
        self.assertIsNone(current_assignee(order))
        self.assertEqual(dispatch_order(order.pk).work_schedule_id, first.pk)
        second = self.server('Second')
        later = dispatch_order(order.pk, actor=self.manager, schedule_id=second.pk)
        self.assertEqual(later.work_schedule_id, second.pk)
        self.assertEqual(order.service_assignments.count(), 2)
        self.assertEqual(order.service_assignments.filter(revoked_at__isnull=True).count(), 1)
        self.assertEqual(order.items.count(), 1)
        transition_order(order.pk, 'CANCELLED', actor=self.manager)
        order.refresh_from_db()
        self.assertIsNone(current_assignee(order))

    def test_future_booking_uses_arrival_window_and_replans_when_approved(self):
        night_start = timezone.localtime(self.now + timedelta(days=2)).replace(hour=22, minute=0)
        arrival = night_start + timedelta(hours=3)
        booking = Booking.objects.create(user=self.customer, table=self.table, name='Khách đặt trước',
            phone='0912345678', date=arrival.date(), time=arrival.time(), guests=2,
            start_time=arrival, end_time=arrival + timedelta(hours=1), status=Booking.Status.CONFIRMED)
        self.assertFalse(booking.service_assignments.exists())
        self.server('Today')
        night = self.server('Night', start=night_start, attended=False)
        assignment = booking.service_assignments.get()
        self.assertEqual(assignment.work_schedule_id, night.pk)
        self.assertNotIn(night, roster(arrival, checked_in=True))
        self.assertEqual(plan_booking(booking.pk).pk, assignment.pk)
        night.status = 'CANCELLED'
        night.save(update_fields=['status'])
        assignment.refresh_from_db()
        self.assertIsNotNone(assignment.revoked_at)

    def test_parallel_dispatch_uses_one_assignment_for_the_order(self):
        self.server('First')
        order = self.order(table=self.table, customer=self.customer, order_type=Order.Type.DINE_IN)
        transition_order(order.pk, 'CONFIRMED', actor=self.manager)
        start = Barrier(2, timeout=10)

        def assign():
            try:
                start.wait()
                return dispatch_order(order.pk).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [executor.submit(assign) for _ in range(2)]
            self.assertEqual(jobs[0].result(timeout=20), jobs[1].result(timeout=20))
        self.assertEqual(order.service_assignments.count(), 1)

    def test_unassigned_qr_still_reaches_kitchen_and_assigns_when_server_punches_in(self):
        schedule = self.server('WaitingForPunch', attended=False)
        order, client = self.open_qr(self.table)
        self.assertFalse(order.service_assignments.exists())
        self.assertEqual(order.items.get().kitchen_status, 'QUEUED')
        self.assertContains(client.get(reverse('table_qr_order', args=[order.pk])), 'Nhà hàng đang sắp xếp nhân viên')
        Attendance.objects.create(employee=schedule.employee, work_schedule=schedule, work_date=schedule.work_date,
                                  check_in_time=timezone.now(), status='PRESENT')
        self.assertEqual(current_assignee(order), schedule.employee)

    def test_checked_in_paid_booking_and_qr_share_the_assignment_context(self):
        first = self.server('Predicted', attended=False)
        arrived = timezone.localtime(self.now - timedelta(minutes=5))
        booking = Booking.objects.create(user=self.customer, table=self.table, name='Khách đã cọc',
            phone='0912345678', date=arrived.date(), time=arrived.time(), guests=2,
            start_time=arrived, end_time=self.now + timedelta(hours=1), status=Booking.Status.PENDING_DEPOSIT)
        deposit = BookingDeposit.objects.create(booking=booking, customer=self.customer, amount=200000,
            status='SUCCEEDED', paid_at=self.now, expires_at=self.now + timedelta(hours=1))
        booking.status = Booking.Status.CONFIRMED
        booking.save(update_fields=['status'])
        self.assertEqual(booking.service_assignments.get(revoked_at__isnull=True).work_schedule_id, first.pk)
        second = self.server('Available')
        mark_arrival(booking.pk, actor=self.admin, state='CHECKED_IN')
        order, _ = self.open_qr(self.table)
        self.assertEqual(order.booking_id, booking.pk)
        self.assertEqual(current_assignee(order), second.employee)
        self.assertEqual(BookingDeposit.objects.get(pk=deposit.pk).amount, 200000)

    @override_settings(KITCHEN_AUTO_COMPLETE=True, KITCHEN_AUTO_COMPLETE_SECONDS=15)
    def test_demo_kitchen_durable_deadline_and_role_boundary(self):
        import os
        import subprocess
        import sys
        import uuid
        from django.core.exceptions import PermissionDenied
        from .kitchen_automation import run_due
        from .kitchen_service import mark_served, transition_kitchen_item
        from .payment_service import confirm_payment, create_payment, issue_invoice, request_cashier
        from .models import AuditLog
        from .rbac import has_capability

        order, _ = self.open_qr(self.table)
        self.assertEqual(run_due(), 0)
        employee = self.server('DemoWaiter').employee
        self.assertFalse(has_capability(employee.user, 'customers.change_payment'))
        item = order.items.get()
        with self.assertRaises(PermissionDenied):
            transition_kitchen_item(order.pk, item.pk, 'PREPARING', actor=employee.user)
        start = timezone.now()
        self.assertEqual(run_due(now=start), 1)
        self.assertEqual(run_due(now=start + timedelta(seconds=14)), 0)
        # The original process queued the deadline. A fresh interpreter must be
        # able to pick it up using only the state committed in the test database.
        database = connections['default'].settings_dict['NAME']
        self.assertTrue(database.startswith('test_'))
        worker = subprocess.run([sys.executable, 'manage.py', 'shell', '-c', """
import os
from django.db import connection
from django.test import override_settings
from django.utils.dateparse import parse_datetime
from customers.kitchen_automation import run_due

database = os.environ['DB_TEST_NAME']
deadline = os.environ['KITCHEN_TEST_DEADLINE']
if not database.startswith('test_') or connection.settings_dict['NAME'] == database:
    raise RuntimeError('Expected a separate test database')
connection.settings_dict['NAME'] = database
with connection.cursor() as cursor:
    cursor.execute('SELECT current_database()')
    if cursor.fetchone()[0] != database:
        raise RuntimeError('Unexpected PostgreSQL database')
with override_settings(KITCHEN_AUTO_COMPLETE=True, KITCHEN_AUTO_COMPLETE_SECONDS=15):
    if run_due(now=parse_datetime(deadline)) != 1:
        raise RuntimeError('Worker did not finish the queued item after restart')
"""], env={**os.environ, 'DB_TEST_NAME': database,
             'KITCHEN_TEST_DEADLINE': (start + timedelta(seconds=15)).isoformat()},
            capture_output=True, text=True, timeout=45)
        self.assertEqual(worker.returncode, 0, worker.stderr)
        self.assertEqual(run_due(now=start + timedelta(seconds=16)), 0)
        item.refresh_from_db()
        self.assertEqual(item.kitchen_status, 'READY')
        request_cashier(order.pk, actor=employee.user)
        request_cashier(order.pk, actor=employee.user)
        self.assertEqual(AuditLog.objects.filter(action='CASHIER_REQUESTED', entity_id=str(order.pk)).count(), 1)
        self.assertFalse(hasattr(order, 'invoice'))
        with self.assertRaises(PermissionDenied):
            mark_served(order.pk, item.pk, actor=employee.user)
        mark_served(order.pk, item.pk, actor=self.admin)
        transition_order(order.pk, 'COMPLETED', actor=employee.user)
        with self.assertRaises(PermissionDenied):
            issue_invoice(order.pk, actor=employee.user)
        cashier = self.server('DemoCashier', position=Position.objects.create(name='Thu ngân')).employee
        client = Client()
        client.force_login(cashier.user)
        self.assertContains(client.get(reverse('admin_invoices')), 'Đang chờ thu ngân xử lý')
        invoice = issue_invoice(order.pk, actor=cashier.user)
        payment = create_payment(invoice_id=invoice.pk, actor=cashier.user, request_key=uuid.uuid4(), payment_method='CASH')
        confirm_url = reverse('admin_payment_confirm', args=[payment.pk])
        client.force_login(employee.user)
        self.assertEqual(client.post(confirm_url, {'outcome': 'success'}).status_code, 403)
        confirm_payment(payment.pk, actor=cashier.user)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'PAID')
