from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from .business_forms import ReceiptLineForm
from .inventory_service import confirm_document
from .models import StockMovement, StockReceiptItem
from .test_business import BusinessData


class ReceiptPriceTests(BusinessData, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()

    def test_quantity_accepts_plain_thousands_and_decimal(self):
        for value in ('1000', '1', '0.5'):
            form = ReceiptLineForm({'ingredient': self.fish.pk, 'quantity': value, 'unit_price': '120000'})
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.cleaned_data['quantity'], Decimal(value))
        for quantity, price in (('-1', '120000'), ('1', '-1'), ('1', '')):
            form = ReceiptLineForm({'ingredient': self.fish.pk, 'quantity': quantity, 'unit_price': price})
            self.assertFalse(form.is_valid())

    def test_default_price_catalog_and_receipt_preserve_actual_price(self):
        self.fish.default_purchase_price = Decimal('120000')
        self.fish.save(update_fields=['default_purchase_price'])
        self.client.force_login(self.admin)
        response = self.client.get(reverse('admin_stock_add', args=['receipt']))
        self.assertEqual(response.context['catalog'][self.fish.pk]['price'], Decimal('120000'))
        self.assertEqual(len(response.context['lines'].forms), 1)

        draft = self.receipt(Decimal('0.5'))
        line = StockReceiptItem.objects.get(receipt=draft)
        self.assertEqual((line.unit_price, line.line_total), (Decimal(5), Decimal('2.50')))
        self.fish.refresh_from_db()
        self.assertEqual(self.fish.current_stock, 0)
        self.fish.default_purchase_price = Decimal('130000')
        self.fish.save(update_fields=['default_purchase_price'])
        confirm_document(draft.pk, kind='receipt', actor=self.admin)
        confirm_document(draft.pk, kind='receipt', actor=self.admin)
        self.fish.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(self.fish.current_stock, Decimal('0.5'))
        self.assertEqual(line.unit_price, 5)
        self.assertEqual(StockMovement.objects.filter(receipt=draft).count(), 1)
