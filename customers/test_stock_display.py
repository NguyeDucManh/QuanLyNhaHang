from decimal import Decimal

from django.test import SimpleTestCase

from .ai.inventory_ai_service import stock_status
from .templatetags.money import vi_quantity


class StockDisplayTests(SimpleTestCase):
    def test_vietnamese_quantities_preserve_decimal_precision(self):
        examples = {'1000.000': '1.000', '1.000': '1', '0.000': '0',
                    '1.745': '1,745', '196.255': '196,255', '1000.0500': '1.000,05'}
        for quantity, expected in examples.items():
            with self.subTest(quantity=quantity):
                self.assertEqual(vi_quantity(Decimal(quantity)), expected)

    def test_stock_status_is_independent_of_forecast_and_handles_bad_data(self):
        examples = [(0, 5, 'empty'), (1, 0, 'enough'), (1, 1, 'shortage'),
                    (2, 1, 'enough'), (None, 0, 'invalid'), (-1, 0, 'invalid')]
        for stock, minimum, expected in examples:
            with self.subTest(stock=stock, minimum=minimum):
                self.assertEqual(
                    stock_status({'current_stock': stock, 'minimum_stock': minimum,
                                  'risk': 'UNKNOWN', 'covered': False}),
                    expected,
                )
