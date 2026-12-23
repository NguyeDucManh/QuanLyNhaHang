import uuid
from unittest.mock import patch
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings

from .membership_service import quote, record_refund, status
from .models import LoyaltyTransaction
from .order_service import transition_order
from .payment_service import confirm_payment, create_payment, issue_invoice
from .test_business import BusinessData


@override_settings(MEMBERSHIP_DISCOUNTS_ENABLED=True)
class MembershipCheckoutTests(BusinessData, TestCase):
    def test_configured_tier_labels_active_thresholds_and_point_rate(self):
        from django.core.exceptions import ValidationError
        from .membership_service import save_policy

        tiers = [
            {'tier': 'MEMBER', 'minimum': '0', 'percent': '3', 'name': 'Thành viên'},
            {'tier': 'PLUS', 'minimum': '500000', 'percent': '4', 'name': 'Thành viên Plus',
             'points_multiplier': '1.25', 'active': True},
            {'tier': 'LEGACY', 'minimum': '1000000', 'percent': '8', 'active': False},
        ]
        save_policy(tiers, actor=self.admin)
        member = status(self.customer.pk, summary={'spend': Decimal(2000000)})
        self.assertEqual(member['tier_name'], 'Thành viên Plus')
        self.assertEqual(member['points_multiplier'], Decimal('1.25'))
        tiers[2]['minimum'] = '500000'
        with self.assertRaises(ValidationError):
            save_policy(tiers, actor=self.admin)
        self.assertEqual(status(self.customer.pk, summary={'spend': Decimal(2000000)})['tier'], 'PLUS')

    def test_four_rates_and_guest_exclusion(self):
        from django.contrib.auth.models import AnonymousUser
        amount = Decimal('1000000')
        self.assertIsNone(quote(AnonymousUser(), amount))
        self.assertIsNone(quote(self.admin, amount))
        for spend, rate, discount in ((0, 3, 30000), (2000000, 5, 50000), (5000000, 7, 70000), (15000000, 12, 120000)):
            with self.subTest(rate=rate), patch('customers.membership_service.spend_summaries',
                    return_value={self.customer.pk: {'spend': Decimal(spend)}}):
                result = quote(self.customer, amount)
                self.assertEqual(result['percent'], rate)
                self.assertEqual(result['discount'], discount)
                self.assertEqual(result['estimated_total'], amount - discount)

    @classmethod
    def setUpTestData(cls):
        cls.initialize()
        cls.menu.price = Decimal('1000000')
        cls.menu.save(update_fields=['price'])

    def test_verified_receipts_set_tier_and_next_staff_order_discount(self):
        first = self.order(quantity=3, customer=self.customer)
        self.assertEqual(status(self.customer.pk)['tier'], 'MEMBER')
        self.prepare(first)
        transition_order(first.pk, 'COMPLETED', actor=self.admin)
        invoice = issue_invoice(first.pk, actor=self.admin)
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH',
                                 amount=invoice.total_amount, request_key=uuid.uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        member = status(self.customer.pk)
        self.assertEqual((member['orders'], member['spend'], member['tier']), (1, Decimal('2910000'), 'SILVER'))
        next_order = self.order(customer=self.customer)
        self.assertEqual(next_order.discount_amount, Decimal('100000'))
        self.assertEqual(next_order.membership_discount.snapshot['tier'], 'SILVER')
        for _ in range(2):
            call_command('sync_membership', username=self.customer.username, apply=True, stdout=StringIO())
        self.assertEqual(LoyaltyTransaction.objects.filter(customer=self.customer, source_type='INVOICE').count(), 1)
        invoice.refresh_from_db()
        self.assertEqual(invoice.total_amount, Decimal('2910000'))

    def test_vip_refund_preserves_paid_invoice_and_refund_retry(self):
        order = self.order(quantity=16, customer=self.customer)
        self.prepare(order)
        transition_order(order.pk, 'COMPLETED', actor=self.admin)
        invoice = issue_invoice(order.pk, actor=self.admin)
        payment = create_payment(invoice_id=invoice.pk, actor=self.admin, payment_method='CASH',
                                 amount=invoice.total_amount, request_key=uuid.uuid4())
        confirm_payment(payment.pk, actor=self.admin)
        self.assertEqual(status(self.customer.pk)['tier'], 'VIP')
        self.assertEqual(self.order(customer=self.customer).discount_amount, Decimal('240000'))
        values = dict(amount='1000000', reference='RECEIPT-1', reason='Đã đối soát', actor=self.admin)
        refund = record_refund(invoice.pk, **values)
        self.assertEqual(record_refund(invoice.pk, **values).pk, refund.pk)
        self.assertEqual(status(self.customer.pk)['tier'], 'GOLD')
        invoice.refresh_from_db()
        self.assertEqual((invoice.status, invoice.total_amount), ('PAID', Decimal('15520000')))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get('/management/loyalty/'), '14.520.000')
        self.client.force_login(self.customer)
        self.assertContains(self.client.get('/membership/'), 'GOLD')
