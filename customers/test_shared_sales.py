from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from .ai.demand_models import load_training
from .ai.inventory_ai_service import warehouse_forecast
from .models import Ingredient, Invoice, InvoiceRefund, MenuItem, Order, Payment, RecipeIngredient
from .settled_sales import eligible_invoices
from .test_business import BusinessData


class SharedSalesTests(BusinessData, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.initialize()

    def settle(self, *, demo=False, received=None):
        order = self.order(customer=self.customer)
        Order.objects.filter(pk=order.pk).update(
            status='COMPLETED', note=Order.FORECAST_RESEARCH_MARKER if demo else '',
        )
        invoice = Invoice.objects.create(
            order=order, invoice_number=f'SCOPE-{order.pk}', subtotal=order.subtotal,
            discount_amount=order.discount_amount, total_amount=order.total_amount,
            status='PAID', paid_at=timezone.now(),
        )
        Payment.objects.create(
            invoice=invoice, amount=invoice.total_amount if received is None else received,
            payment_method='CASH', status='SUCCEEDED', created_by=self.manager,
            confirmed_by=self.manager, paid_at=invoice.paid_at,
        )
        return invoice

    def test_scope_and_incomplete_settlement_are_shared(self):
        actual = self.settle()
        demo = self.settle(demo=True)
        self.settle(received=Decimal(1))
        cancelled = self.settle()
        Order.objects.filter(pk=cancelled.order_id).update(status='CANCELLED')
        with override_settings(LOCAL_DEMO_SALES=False):
            self.assertQuerySetEqual(eligible_invoices(), [actual, demo], ordered=False)
        with override_settings(LOCAL_DEMO_SALES=True):
            self.assertQuerySetEqual(eligible_invoices(), [actual, demo], ordered=False)
            self.assertQuerySetEqual(eligible_invoices(source='real'), [actual])

    def test_demo_membership_sync_does_not_award_twice(self):
        from .loyalty_service import earn_invoice
        from .membership_service import status
        from .models import LoyaltyTransaction

        invoice = self.settle(demo=True)
        with override_settings(LOCAL_DEMO_SALES=False):
            first = earn_invoice(invoice.pk)
            self.assertIsNotNone(first)
            self.assertEqual(status(self.customer.pk)['orders'], 1)
        with override_settings(LOCAL_DEMO_SALES=True):
            first = earn_invoice(invoice.pk)
            self.assertEqual(earn_invoice(invoice.pk).pk, first.pk)
            self.assertEqual(status(self.customer.pk)['spend'], invoice.total_amount)
        self.assertEqual(LoyaltyTransaction.objects.filter(source_id=str(invoice.pk)).count(), 1)

    def test_refund_retains_payment_and_reduces_membership_spend(self):
        from .ai.hybrid_service import operational_interactions
        from .membership_service import status

        invoice = self.settle()
        InvoiceRefund.objects.create(invoice=invoice, amount=invoice.total_amount, reference='SCOPE-FULL',
                                     reason='Refund test', actor=self.manager)
        settled = eligible_invoices().get(pk=invoice.pk)
        self.assertEqual(settled.received_total, settled.refunded_total)
        self.assertEqual(status(self.customer.pk)['spend'], 0)
        self.assertFalse(operational_interactions())

    def test_saved_model_survives_a_new_data_snapshot(self):
        metadata = {'source': 'combined', 'fingerprint': 'previous', 'weekday_predictions': {'revenue': [1]*7}}
        with patch('customers.ai.demand_models.read_json', return_value=metadata), patch(
            'customers.ai.demand_models.latest', return_value=Path('.'),
        ):
            saved = load_training('combined', [date(2026, 12, 8)], {'revenue': [200]})
            self.assertTrue(saved['needs_retraining'])
            self.assertEqual(saved['weekday_predictions'], metadata['weekday_predictions'])
            self.assertIsNone(load_training('real', [], {}))

    @override_settings(LOCAL_DEMO_SALES=True)
    def test_launch_estimate_is_separate_and_flows_to_stock_once(self):
        from .ai.launch_demand import launch_demand
        from .models import MenuItem

        self.import_stock()
        peers = [self.menu, MenuItem.objects.create(
            name='Comparable', category=self.menu.category, price=self.menu.price, image='',
        )]
        target = MenuItem.objects.create(name='Launch', category=self.menu.category, price=self.menu.price, image='')
        for menu in (*peers, target):
            RecipeIngredient.objects.create(menu_item=menu, ingredient=self.fish, quantity_required=Decimal('.25'))
        today = timezone.localdate()
        history = [today - timedelta(days=offset) for offset in range(14, 0, -1)]
        samples = {f'menu_{peer.pk}': [2] * len(history) for peer in peers}
        series = {key: [{'date': (today + timedelta(days=day)).isoformat(), 'predicted': 2}
                        for day in range(1, 8)] for key in samples}
        kwargs = {'today': today, 'history': history, 'samples': samples, 'predictions': series}
        self.assertFalse(launch_demand(source='real', **kwargs))
        estimates = launch_demand(source='demo', **kwargs)
        self.assertEqual([point['predicted'] for point in estimates[target.pk]['curve']], [2] * 7)
        self.assertNotIn(f'menu_{target.pk}', series)
        forecast = {'series': series, 'launch_estimates': estimates}
        with patch('customers.ai.operational_forecast.operational_forecast', return_value=forecast):
            rows, _, _ = warehouse_forecast(source='demo')
        fish = next(row for row in rows if row['ingredient'].pk == self.fish.pk)
        self.assertEqual(fish['launch_usage'], Decimal('3.5'))
        self.assertEqual(fish['predicted_usage'], Decimal('10.5'))
        samples[f'menu_{target.pk}'] = [1] * len(history)
        self.assertNotIn(target.pk, launch_demand(source='demo', **kwargs))

    def test_confirmed_plan_estimates_stock_without_creating_sales(self):
        self.import_stock()
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.25'))
        self.order(quantity=2)
        Order.objects.update(status='CONFIRMED')
        with patch('customers.ai.operational_forecast.operational_forecast', return_value={'series': {}}):
            rows, forecast, _ = warehouse_forecast(days=7, source='real', additional_plan=(self.menu.pk, 4))
            research, _, _ = warehouse_forecast(days=7, source='demo', additional_plan=(self.menu.pk, 4))
        fish = next(row for row in rows if row['ingredient'].pk == self.fish.pk)
        self.assertEqual((fish['committed'], fish['available']), (Decimal('.5'), Decimal('9.5')))
        self.assertEqual((fish['planned_usage'], fish['predicted_usage']), (Decimal('7'), Decimal('7')))
        self.assertFalse(forecast['series'])
        self.assertIsNone(next(row for row in research if row['ingredient'].pk == self.fish.pk)['planned_usage'])
        self.assertEqual(Order.objects.count(), 1)

    def test_inventory_sums_recipe_portions_across_supported_horizons(self):
        from .ai.inventory_ai_service import calculate

        self.import_stock(200)
        series = {}
        for name, portions, quantity in (
            ('Thịt heo nướng', 10, '.5'), ('Sườn heo nướng', 6, '.4'), ('Thịt heo kho', 4, '.3'),
        ):
            dish = MenuItem.objects.create(name=name, category=self.menu.category, price=100000)
            RecipeIngredient.objects.create(menu_item=dish, ingredient=self.fish, quantity_required=Decimal(quantity))
            series[f'menu_{dish.pk}'] = [{'predicted': portions}] * 15
        for days in (3, 7, 15):
            with self.subTest(days=days):
                rows = calculate({'series': series}, days=days)
                fish = next(row for row in rows if row['ingredient'].pk == self.fish.pk)
                self.assertEqual(fish['average_daily'], Decimal('8.6'))
                self.assertEqual(fish['predicted_usage'], Decimal('8.6') * days)
                self.assertEqual(fish['expected_remaining'], 200 - Decimal('8.6') * days)
                self.assertEqual(fish['recommended_purchase'], 0)

    def test_inventory_reserves_open_orders_before_consuming_future_demand(self):
        from .order_service import transition_order

        self.import_stock()
        unknown = Ingredient.objects.create(code='UNLINKED', name='Chưa có công thức', unit='kg')
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.5'))
        order = self.order(quantity=4)
        transition_order(order.pk, 'CONFIRMED', actor=self.admin)
        forecast = {'series': {f'menu_{self.menu.pk}': [{'predicted': 2}]*7}}
        with patch('customers.ai.operational_forecast.operational_forecast', return_value=forecast):
            rows, _, _ = warehouse_forecast(source='combined')
        fish = next(row for row in rows if row['ingredient'].pk == self.fish.pk)
        self.assertEqual(fish['available'], Decimal(8))
        self.assertEqual(fish['predicted_usage'], Decimal(7))
        self.assertEqual(fish['remaining'][0], Decimal(8))
        self.assertEqual(fish['remaining'][-1], Decimal(1))
        self.assertEqual(fish['stockout_date'], timezone.localdate() + timedelta(days=8))
        self.assertEqual(fish['recommended_purchase'], Decimal(2))
        from customers.ai.hybrid_service import operational_recommend

        recommendation = operational_recommend(allowed={self.menu.pk}, source='real')['recommendations'][0]
        self.assertEqual(recommendation['capacity'], 16)
        self.assertEqual(recommendation['limiting']['available'], Decimal(8))
        butter = next(row for row in rows if row['ingredient'].pk == self.butter.pk)
        self.assertIsNone(butter['average_daily'])
        self.assertEqual(butter['risk'], 'EMPTY')
        self.assertIn('Chưa có công thức', butter['data_note'])
        self.assertEqual(butter['recommended_purchase'], Decimal(1))
        self.assertTrue(butter['purchase_floor_only'])
        unknown_row = next(row for row in rows if row['ingredient'].pk == unknown.pk)
        self.assertIsNone(unknown_row['recommended_purchase'])
        self.assertFalse(unknown_row['purchase_floor_only'])

    def test_inventory_reports_surplus_without_suggesting_purchase(self):
        self.import_stock(100)
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.5'))
        forecast = {'series': {f'menu_{self.menu.pk}': [{'predicted': 2}]*7}}
        with patch('customers.ai.operational_forecast.operational_forecast', return_value=forecast):
            rows, _, _ = warehouse_forecast(source='combined')
        fish = next(row for row in rows if row['ingredient'].pk == self.fish.pk)
        self.assertEqual(fish['risk'], 'EXCESS')
        self.assertEqual(fish['maximum_stock'], Decimal(10))
        self.assertEqual(fish['excess_stock'], Decimal(90))
        self.assertEqual(fish['recommended_purchase'], Decimal(0))

    def test_inventory_at_planning_target_has_a_known_zero_purchase(self):
        self.import_stock(10)
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.5'))
        forecast = {'series': {f'menu_{self.menu.pk}': [{'predicted': 2}]*7}}
        with patch('customers.ai.operational_forecast.operational_forecast', return_value=forecast):
            rows, _, _ = warehouse_forecast(source='combined')
        fish = next(row for row in rows if row['ingredient'].pk == self.fish.pk)
        self.assertEqual(fish['risk'], 'NORMAL')
        self.assertEqual(fish['available'], fish['maximum_stock'])
        self.assertEqual(fish['recommended_purchase'], Decimal(0))

    def test_dish_plan_rounds_to_daily_total_and_filters_exact_category(self):
        from .ai.planning_presentation import dish_page, portion_plan

        dishes = [
            {'pk': 1, 'name': 'Súp cua', 'category_key': 'sup', 'daily': [1.4, 2.6], 'peak_index': 1},
            {'pk': 2, 'name': 'Súp cao cấp', 'category_key': 'sup-cao-cap', 'daily': [1.4, 2.6], 'peak_index': 1},
        ]
        portion_plan(dishes, 2)
        self.assertEqual([sum(dish['plan'][day] for dish in dishes) for day in range(2)], [3, 5])
        page, _, _ = dish_page(dishes, {'category': 'sup', 'q': 'súp', 'sort': 'name', 'page': '9'})
        self.assertEqual([dish['pk'] for dish in page], [1])

    def test_v2_recursive_inputs_and_local_contributions(self):
        from .ai.demand_v2 import features, fit, predict

        start = date(2026, 9, 1)
        dates = [start + timedelta(days=i) for i in range(60)]
        values = [float(2 + day.weekday() + i * .07) for i, day in enumerate(dates)]
        self.assertEqual(features(dates[15], values[1:15])[8:11], [values[14], values[8], values[1]])
        future = [dates[-1] + timedelta(days=i) for i in range(1, 31)]
        for method in ('Ridge Regression', 'Random Forest', 'Seasonal Naive'):
            with self.subTest(method=method):
                fitted = fit(method, dates, values)
                thirty = predict(method, fitted, future, values, explain=True)
                seven = predict(method, fitted, future[:7], values, explain=True)
                self.assertEqual(thirty[:7], seven)
                self.assertIn(1, thirty[1]['recursive_lags'])
                for point in thirty:
                    self.assertAlmostEqual(point['base'] + sum(term['amount'] for term in point['impacts']),
                                           point['raw'], places=7)

    def test_stock_decrease_scenario_updates_curve_and_reorder_marker(self):
        self.import_stock(5)
        RecipeIngredient.objects.create(menu_item=self.menu, ingredient=self.fish, quantity_required=Decimal('.5'))
        forecast = {'series': {f'menu_{self.menu.pk}': [{'predicted': 2}]*7}}
        with patch('customers.ai.operational_forecast.operational_forecast', return_value=forecast):
            rows, _, _ = warehouse_forecast(source='combined', demand_increase=-20)
        fish = next(row for row in rows if row['ingredient'].pk == self.fish.pk)
        self.assertEqual(fish['predicted_usage'], Decimal('5.6'))
        self.assertEqual(fish['remaining'][-1], 0)
        self.assertEqual(fish['order_date'], timezone.localdate() + timedelta(days=2))

    def test_waterfall_uses_cumulative_levels_and_nonnegative_adjustment(self):
        from .ai.planning_presentation import waterfall

        result = waterfall({'base': 8, 'impacts': [{'name': 'Giảm', 'amount': -10},
                                                   {'name': 'Tăng', 'amount': 1}],
                            'floor_adjustment': 1, 'predicted': 0})
        self.assertEqual([bar['level'] for bar in result['bars']], [8, -2, -1, 0, 0])
        self.assertEqual([bar['kind'] for bar in result['bars']], ['total', 'loss', 'gain', 'gain', 'total'])
        self.assertIsNone(waterfall({'predicted': 8}))

    def test_cycle_target_differs_by_purchasing_group(self):
        from .ai.replenishment_policy import cycle_proposal
        from .models import Ingredient

        fish = Ingredient(name='Cá hồi', unit='kg', minimum_stock=0)
        flour = Ingredient(name='Bột mì', unit='kg', minimum_stock=0)
        available = Decimal(20)
        fresh = cycle_proposal(fish, average=Decimal(2), available=available, configured_policy=None)
        dry = cycle_proposal(flour, average=Decimal(2), available=available, configured_policy=None)
        self.assertEqual((fresh['minimum'], fresh['reorder'], fresh['target'], fresh['excess']), (2, 4, 8, 12))
        self.assertEqual((dry['minimum'], dry['reorder'], dry['target'], dry['excess']), (6, 12, 40, 0))
        self.assertIsNone(cycle_proposal(fish, average=None, available=available, configured_policy=None)['target'])
