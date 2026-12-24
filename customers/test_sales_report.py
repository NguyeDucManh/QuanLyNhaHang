import csv
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Invoice, Order
from .payment_service import confirm_payment, create_payment, issue_invoice
from .test_business import BusinessData


class SalesReportTests(BusinessData, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()

    def test_paid_real_invoice_matches_report_csv_and_dashboard(self):
        order = self.completed()
        invoice = issue_invoice(order.pk, actor=self.admin)
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH',
                                 request_key=uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        day = timezone.localdate().isoformat()
        params = {'start': day, 'end': day}
        self.client.force_login(self.admin)
        url = reverse('admin_reports')
        response = self.client.get(url, params)
        self.assertContains(response, 'Thống kê đơn hàng')
        for removed in ('report-bars', 'Món bán chạy', 'Giao dịch mô phỏng', 'Thực thu theo phương thức', 'Tiền cọc đã khấu trừ', 'Hoàn tiền của hóa đơn trong kỳ'):
            self.assertNotContains(response, removed)
        table = response.context['report_tables'][0]
        self.assertEqual(table[0], 'Thống kê doanh thu')
        download = self.client.get(url, {**params, 'format': 'csv'})
        rows = list(csv.reader(StringIO(download.content.decode('utf-8-sig'))))
        self.assertIn(['Tổng doanh thu', str(invoice.total_amount)], rows)
        self.assertIn(['STT', 'Ngày', 'Số hóa đơn đã thanh toán', 'Doanh thu (VND)'], rows)
        self.assertIn(['', 'Tổng cộng', '1', str(invoice.total_amount)], rows)
        dashboard = self.client.get(reverse('admin_home'), {'control_data': 1, 'period': 'day', 'report_date': day})
        self.assertEqual(Decimal(dashboard.json()['finance']['total']), payment.amount)
        self.assertEqual(Decimal(dashboard.json()['finance']['recognized_revenue']), invoice.total_amount)
        invoices = self.client.get(reverse('admin_invoices'), {'period': 'day', 'report_date': day})
        self.assertEqual(invoices.context['finance']['recognized_revenue'], invoice.total_amount)
        old = (timezone.localdate() - timedelta(days=1)).isoformat()
        self.assertContains(self.client.get(url, {'start': old, 'end': old}), 'Không có dữ liệu trong kỳ.')

    def test_provenance_is_included_and_cancelled_invoices_are_excluded(self):
        order = self.completed()
        invoice = issue_invoice(order.pk, actor=self.admin)
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH',
                                 request_key=uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        self.client.force_login(self.admin)
        url = reverse('admin_reports')
        Order.objects.filter(pk=order.pk).update(note=Order.DEMO_TRANSACTION_PREFIX + 'report]')
        with self.settings(LOCAL_DEMO_SALES=False):
            self.assertEqual(self.client.get(url).context['indicators'][0][1], invoice.total_amount)
        Order.objects.filter(pk=order.pk).update(note='')
        Invoice.objects.filter(pk=invoice.pk).update(status='CANCELLED')
        self.assertEqual(self.client.get(url).context['indicators'][0][1], 0)

    def test_history_is_included_independently_of_demo_flag_and_cash_stays_real(self):
        order = self.completed()
        Order.objects.filter(pk=order.pk).update(customer=self.customer,
                                                note=Order.DEMO_TRANSACTION_PREFIX + 'report]')
        invoice = issue_invoice(order.pk, actor=self.admin)
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH',
                                 request_key=uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        self.client.force_login(self.admin)
        for demo in (False, True):
            with self.subTest(demo=demo), self.settings(LOCAL_DEMO_SALES=demo):
                result = self.client.get(reverse('admin_reports'))
                counts = {label: value for label, value, _ in result.context['indicators']}
                self.assertEqual(counts['Tổng đơn hàng'], 1)
                self.assertEqual(counts['Khách có đơn hàng'], 1)
                tables = {title: rows for title, _, rows in result.context['report_tables']}
                self.assertEqual(counts['Tổng doanh thu'], invoice.total_amount)
                self.assertEqual(tables['Thống kê doanh thu'][-1][-1][0], invoice.total_amount)
                self.assertNotIn('Doanh thu mô phỏng', tables)
                dashboard = self.client.get(reverse('admin_home'), {'control_data': 1}).json()
                self.assertEqual(dashboard['orders']['period'], 1)
                self.assertEqual(Decimal(dashboard['finance']['total']), 0)

    def test_hostname_does_not_change_operational_history_scope(self):
        from django.test import RequestFactory
        from .report_service import management_report_source

        tunnel = 'demo.trycloudflare.com'
        with self.settings(TUNNEL_HOST=tunnel, LOCAL_DEMO_PRIVATE_REPORTS=True,
                           LOCAL_DEMO_SALES=False, ALLOWED_HOSTS=['localhost', tunnel]):
            factory = RequestFactory()
            self.assertEqual(management_report_source(factory.get('/', HTTP_HOST='localhost:8000')), 'combined')
            self.assertEqual(management_report_source(factory.get('/', HTTP_HOST=tunnel, secure=True)), 'combined')

    def test_reports_deny_customer_and_staff(self):
        for user in (self.customer, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('admin_reports')).status_code, 403)
