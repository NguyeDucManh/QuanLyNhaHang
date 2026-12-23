"""Booking-state presentation and AI form integrity on an isolated test database."""
from datetime import timedelta
from unittest.mock import patch
from django.test import TestCase,override_settings
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from .test_business import BusinessData
from .booking_service import create_booking,transition_booking
from .customer_booking_workspace import payment_state
from .models import BookingDeposit,IngredientSupplyPolicy


@override_settings(BOOKING_DEPOSIT_REQUIRED=True)
class ProjectPolishTests(BusinessData,TestCase):
    @classmethod
    def setUpTestData(cls):cls.initialize()
    def test_admin_table_popup_draws_one_chair_per_seat(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse('admin_tables'), {'q': self.table.code})
        self.assertContains(response, f'data-popup-open="manage-table-{self.table.pk}"')
        seats = '<i></i>' * self.table.capacity
        self.assertContains(response, f'<b></b>{seats}</span>')

    def booking(self):
        future=timezone.localtime()+timedelta(days=3)
        return create_booking(user=self.customer,name='Khách kiểm thử',phone='0912345678',date=future.date(),time=future.time().replace(tzinfo=None),guests=2,food_cart={str(self.menu.pk):1},online=True)
    def forecast(self,days=14):
        return {'days':days,'version':'isolated-qa','forecast_origin':'2026-01-01',
                'series':{'revenue':[{'date':'2026-01-01','predicted':200}]},
                'metadata':{'version':'isolated-qa','data_provenance':{'real_days':1,'synthetic_days':69},
                            'series':{'revenue':{'best_model':'Random Forest','metrics':{'Random Forest':{'MAE':1,'RMSE':2,'MAPE':None,'mape_excluded_zeros':2}},
                                                'actual_vs_predicted':{'Linear Regression':[{'date':'2026-01-01','actual':100,'predicted':900}],
                                                                       'Random Forest':[{'date':'2026-01-01','actual':100,'predicted':200}]}}}}}
    def test_booking_monitor_shows_walk_in_service_without_booking(self):
        order = self.order(customer=self.customer, table=self.table, order_type='DINE_IN')
        self.prepare(order)
        self.client.force_login(self.admin)
        response = self.client.get(reverse('booking_monitor'))
        self.assertContains(response, order.display_number)
        self.assertContains(response, self.menu.name)
        self.assertContains(response, 'Chưa phân công')
        self.assertContains(response, 'Chưa lập hóa đơn')
        self.assertContains(response, 'Chưa có lịch đặt trong ngày.')

    def test_cancelled_booking_history_has_vietnamese_and_no_payment_invitation(self):
        b=self.booking();transition_booking(b.pk,'CANCELLED',owner=self.customer)
        self.client.force_login(self.customer)
        r=self.client.get('/booking/?view=mine&tab=cancelled')
        self.assertContains(r,'Tiền cọc đặt bàn');self.assertContains(r,'Xem trạng thái tiền cọc')
        self.assertNotContains(r,'Ti?n c?c');self.assertNotContains(r,'Thanh toán tiền cọc</a>')
        b.refresh_from_db();self.assertEqual(b.status,'CANCELLED')
    def test_expired_hold_presentation_does_not_mutate_deposit(self):
        b=self.booking();BookingDeposit.objects.filter(booking=b).update(expires_at=timezone.now()-timedelta(seconds=1))
        b.deposit.refresh_from_db()
        state=payment_state(b,self.customer)
        self.assertFalse(state['deposit_can_pay'])
        html=render_to_string('customer/booking_payment.html',{'payment':state})
        self.assertIn('Xem trạng thái tiền cọc',html)
        b.refresh_from_db();self.assertEqual(b.status,'PENDING_DEPOSIT');self.assertEqual(b.deposit.status,'PENDING')
    def test_pending_valid_hold_still_offers_checkout(self):
        b=self.booking();state=payment_state(b,self.customer)
        self.assertTrue(state['deposit_can_pay'])
        html=render_to_string('customer/booking_payment.html',{'payment':state})
        self.assertIn('Thanh toán tiền cọc</a>',html)
    def test_cancelled_deposit_page_is_not_a_new_payment_request(self):
        b=self.booking();transition_booking(b.pk,'CANCELLED',owner=self.customer)
        self.client.force_login(self.customer)
        r=self.client.get(reverse('booking_deposit',args=[b.pk]))
        self.assertContains(r,'<h1>Đặt bàn đã hủy</h1>',html=True)
        self.assertContains(r,'không phải yêu cầu thanh toán mới')
        self.assertNotContains(r,'Còn lại dự kiến')
        self.assertFalse(r.context['can_pay'])
    def test_forecast_retains_period_and_declares_selected_model_and_research_data(self):
        self.client.force_login(self.manager)
        with self.settings(LOCAL_DEMO_SALES=False), patch(
            'customers.ai.forecast_service.predict', side_effect=AssertionError('Old artifact accessed'),
        ):
            r=self.client.get(reverse('ai_forecast'),{'days':'14', 'source':'demo', 'tab':'model'})
        self.assertEqual([link['label'] for link in r.context['period_links'] if link['active']], ['14 ngày'])
        self.assertEqual(r.context['source'], 'real')
        self.assertNotContains(r, 'name="source"')
        with self.settings(LOCAL_DEMO_SALES=True):
            demo = self.client.get(reverse('ai_forecast'), {'days': '14', 'source': 'real'})
        self.assertEqual(demo.context['source'], 'combined')
        self.assertNotContains(demo, 'Chế độ trình diễn')
        self.assertNotContains(r, 'Cơ sở và đánh giá dự báo')
        self.assertEqual(r.context['tab'], 'daily')
    def test_inventory_keeps_query_and_saved_row_policy_without_writes(self):
        IngredientSupplyPolicy.objects.create(ingredient=self.fish,supplier=self.supplier,lead_time_days=4,safety_days=7)
        self.client.force_login(self.manager);before=IngredientSupplyPolicy.objects.count()
        with patch('customers.ai.forecast_service.predict',return_value=self.forecast()):
            r=self.client.get(reverse('ai_inventory'),{'days':'14','safety':'5','increase':'20','ingredient':self.fish.pk})
        self.assertEqual(r.context['selected_days'],'14');self.assertEqual(r.context['selected_safety'],'5');self.assertEqual(r.context['selected_increase'],'20')
        fish=next(row for row in r.context['rows'] if row['ingredient'].pk==self.fish.pk)
        self.assertEqual(fish['safety_days'],7)
        self.assertContains(r, 'Cần nhập ngay')
        self.assertNotContains(r, 'Lưu chính sách')
        self.assertEqual(IngredientSupplyPolicy.objects.count(),before)
        self.assertEqual(self.fish.ai_supply_policy.safety_days,7)
    def test_forecast_error_does_not_reset_valid_selected_period(self):
        self.client.force_login(self.manager)
        with patch('customers.ai.forecast_service.predict',side_effect=ValueError('Chưa có dữ liệu')):
            r=self.client.get(reverse('ai_forecast'),{'days':'14'})
        self.assertEqual(r.context['selected_days'], '14')
        self.assertContains(r,'Chưa đủ lịch sử cho kỳ dự báo')

    def test_forecast_navigation_keeps_filters_without_rendering_other_panels(self):
        from urllib.parse import parse_qs, urlsplit

        self.client.force_login(self.manager)
        response = self.client.get(reverse('ai_forecast'), {
            'tab': 'dishes', 'days': '30', 'metric': 'orders', 'category': 'sup', 'q': 'súp', 'sort': 'name',
        })
        self.assertContains(response, 'data-server-table-controls')
        self.assertContains(response, 'name="q"', count=1)
        self.assertNotContains(response, 'Đọc dữ liệu lúc')
        for link in response.context['period_links']:
            state = parse_qs(urlsplit(link['url']).query)
            self.assertEqual(state['tab'], ['dishes'])
            self.assertEqual(state['category'], ['sup'])
            self.assertEqual(state['q'], ['súp'])
            self.assertEqual(state['metric'], ['orders'])

    def test_planning_defaults_to_seven_days_and_ignores_url_source(self):
        self.client.force_login(self.manager)
        for name in ('ai_forecast', 'ai_inventory'):
            for value, expected in (('', '7'), ('invalid', '7'), ('14', '14'), ('30', '30')):
                with self.subTest(page=name, value=value), self.settings(LOCAL_DEMO_SALES=True):
                    response = self.client.get(reverse(name), {'days': value, 'source': 'real'})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.context['selected_days'], expected)
                    self.assertEqual(response.context['source'], 'combined')
                    self.assertNotContains(response, 'name="source"')

    def test_stock_dashboard_tabs_paginate_and_keep_selected_period(self):
        from .models import Ingredient

        Ingredient.objects.bulk_create([
            Ingredient(code=f'BI-{i}', name=f'Tham chiếu {i:02}', unit='kg')
            for i in range(12)
        ])
        self.client.force_login(self.manager)
        url = reverse('ai_inventory')
        response = self.client.get(url, {'tab': 'recipes', 'q': 'Tham chiếu', 'page': 2, 'days': 30})
        self.assertEqual(response.context['stock_page'].paginator.count, 12)
        self.assertEqual(len(response.context['rows']), 2)
        self.assertContains(response, 'name="q"', count=1)
        self.assertContains(response, 'data-server-table-controls')
        self.assertNotContains(response, 'Tồn vượt kỳ')
        self.assertIn('tab=recipes', response.context['period_links'][0]['url'])
        self.assertIn('q=Tham+chi', response.context['period_links'][0]['url'])
        ingredient = response.context['rows'][0]['ingredient']
        response = self.client.get(url, {'tab': 'recipes', 'ingredient': ingredient.pk})
        self.assertContains(response, '<dialog open', html=False)
        self.assertContains(response, 'management-popup compact')
        for days in (3, 7, 15):
            response = self.client.get(url, {'days': days})
            self.assertEqual([link['label'] for link in response.context['period_links']], ['3 ngày', '7 ngày', '15 ngày'])
            self.assertEqual([link['label'] for link in response.context['period_links'] if link['active']], [f'{days} ngày'])

    def test_live_baseline_counts_combo_parts_and_topping_once(self):
        from .ai.operational_forecast import operational_forecast
        from .models import Invoice, Order, Payment

        for offset in (7, 14, 21):
            order = self.order(items=[{'menu_item': self.menu, 'quantity': 2},
                                      {'menu_item': self.second, 'quantity': 3}])
            Order.objects.filter(pk=order.pk).update(status='COMPLETED', note=Order.DEMO_TRANSACTION_PREFIX + 'test]')
            order.items.filter(menu_item=self.menu).update(extras={'combo': {'id': 1}, 'toppings': [{'id': 1}]})
            order.items.filter(menu_item=self.second).update(kitchen_status='CANCELLED')
            invoice = Invoice.objects.create(order=order, invoice_number=f'TEST-{order.pk}', subtotal=order.subtotal,
                                   discount_amount=order.discount_amount, total_amount=order.total_amount,
                                   status='PAID', paid_at=timezone.now()-timedelta(days=offset))
            Payment.objects.create(invoice=invoice, amount=invoice.total_amount, payment_method='CASH',
                                   status='SUCCEEDED', created_by=self.manager, confirmed_by=self.manager,
                                   paid_at=invoice.paid_at)
        demo = operational_forecast(7, 'demo')
        self.assertEqual(demo['history_days'], 21)
        self.assertEqual(demo['orders_per_day'], 3 / 21)
        self.assertEqual(demo['portions_per_day'], 6 / 21)
        self.assertEqual((demo['combo_portions'], demo['topping_portions']), (6, 6))
        self.assertNotIn(f'menu_{self.second.pk}', demo['series'])
        self.assertIsNone(operational_forecast(7, 'real'))
    def test_ai_navigation_exposes_only_existing_authorized_modules(self):
        from django.test import RequestFactory
        from .context_processors import customer_context
        request=RequestFactory().get('/');request.session={};request.user=self.customer
        self.assertEqual(customer_context(request)['ai_navigation'],[])
        request.user=self.manager
        links=customer_context(request)['ai_navigation']
        self.assertIn(reverse('ai_forecast'),[link['url'] for link in links])
        self.assertIn(reverse('ai_inventory'),[link['url'] for link in links])
