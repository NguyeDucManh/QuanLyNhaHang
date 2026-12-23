"""Per-item atomic inventory consumption, ledger, permissions and migration."""
import uuid
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError,PermissionDenied
from django.db import transaction,IntegrityError,connection,connections
from django.test import TestCase,TransactionTestCase,Client
from django.urls import reverse
from django.utils import timezone
from .test_business import BusinessData
from .models import Ingredient,RecipeIngredient,OrderItem,StockMovement,StockReceipt,StockIssue,Supplier,Order
from .business_forms import IngredientForm,RecipeForm,SupplierForm
from .order_service import transition_order
from .kitchen_service import transition_kitchen_item
from .inventory_service import create_document,confirm_document,save_recipe,consume_order


class InventoryFixtures(BusinessData):
    def cooking(self,menu=None,quantity=2):
        order=self.order(items=[{'menu_item':menu or self.menu,'quantity':quantity}])
        transition_order(order.pk,'CONFIRMED',actor=self.staff)
        item=order.items.get(); transition_kitchen_item(order.pk,item.pk,'PREPARING',actor=self.admin)
        return order,item
    def recipe(self,menu=None,ingredient=None,quantity='.25'):
        return RecipeIngredient.objects.create(menu_item=menu or self.menu,ingredient=ingredient or self.fish,quantity_required=Decimal(quantity))
    def ready(self,order,item,actor=None):
        return transition_kitchen_item(order.pk,item.pk,'READY',actor=actor or self.admin)


class Module06Tests(InventoryFixtures,TestCase):
    @classmethod
    def setUpTestData(cls): cls.initialize()

    def test_quick_receipt_draft_confirmation_and_history_popup(self):
        self.client.force_login(self.manager)
        url = reverse('admin_quick_receipt', args=[self.fish.pk])
        popup = self.client.get(url, HTTP_X_POPUP_FRAGMENT='1')
        self.assertEqual(popup.headers['X-Popup-Fragment'], '1')
        self.assertEqual(popup.context['form'].initial['ingredient'].pk, self.fish.pk)
        data = {'ingredient': self.fish.pk, 'supplier': self.supplier.pk, 'quantity': '2',
                'unit_price': '5000', 'note': 'Kiểm tra phiếu nhanh',
                'request_key': str(uuid.uuid4()), 'date': timezone.localdate().isoformat()}
        response = self.client.post(url, data)
        receipt = StockReceipt.objects.get(request_key=data['request_key'])
        self.assertEqual(receipt.status, 'DRAFT')
        self.assertEqual(response.status_code, 302)
        self.assertFalse(StockMovement.objects.filter(receipt=receipt).exists())
        confirm = reverse('admin_stock_confirm', args=['receipt', receipt.pk])
        for _ in range(2):
            self.assertEqual(self.client.post(confirm).status_code, 302)
        movement = StockMovement.objects.get(receipt=receipt)
        self.fish.refresh_from_db()
        self.assertEqual(movement.stock_after, self.fish.current_stock)
        self.assertEqual(movement.quantity, Decimal(2))
        history = self.client.get(reverse('admin_transactions'))
        self.assertContains(history, receipt.display_code)
        self.assertNotContains(history, 'STOCK_RECEIPT')
        detail = self.client.get(response.url, HTTP_X_POPUP_FRAGMENT='1')
        self.assertEqual(detail.headers['X-Popup-Fragment'], '1')
        self.assertContains(detail, data['note'])

    def test_issue_cannot_consume_stock_committed_to_confirmed_orders(self):
        self.import_stock(2)
        self.recipe(quantity='.75')
        self.cooking(quantity=2)
        issue = self.issue(1)
        with self.assertRaisesMessage(ValidationError, 'khả dụng'):
            confirm_document(issue.pk, kind='issue', actor=self.admin)
        issue.refresh_from_db()
        self.assertEqual(issue.status, 'DRAFT')
        self.assertFalse(StockMovement.objects.filter(issue=issue).exists())

    def test_supplier_contact_and_disable_preserves_protected_documents(self):
        doc=self.receipt()
        form=SupplierForm({'code':self.supplier.code,'name':'Supplier updated','contact_name':'Người liên hệ','phone':'0912345678','email':'test@example.test','address':'Address'},instance=self.supplier)
        self.assertTrue(form.is_valid()); form.save(); self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.contact_name,'Người liên hệ'); self.assertFalse(self.supplier.is_active)
        from django.db.models.deletion import ProtectedError
        with self.assertRaises(ProtectedError): self.supplier.delete()
        with self.assertRaises(ValidationError): self.receipt()
        self.assertTrue(StockReceipt.objects.filter(pk=doc.pk).exists())

    def test_stock_minimum_and_recipe_constraints(self):
        self.assertFalse(IngredientForm({'code':'BAD','name':'Bad','unit':'kg','minimum_stock':'-1'}).is_valid())
        for field in ('current_stock','minimum_stock'):
            with self.assertRaises(IntegrityError),transaction.atomic(): Ingredient.objects.filter(pk=self.fish.pk).update(**{field:-1})
        self.recipe()
        for quantity in ('0','-1'):
            with self.assertRaises(IntegrityError),transaction.atomic(): RecipeIngredient.objects.create(menu_item=self.second,ingredient=self.fish,quantity_required=quantity)
        with self.assertRaises(IntegrityError),transaction.atomic(): self.recipe()

    def test_ingredient_edit_preserves_rendered_code_and_rejects_other_records_code(self):
        ingredient = self.fish
        ingredient.code = 'DEMO-NL-EDIT'
        ingredient.save(update_fields=['code'])
        duplicate = Ingredient.objects.create(code='NL-EDIT', name='Nguyên liệu khác', unit=ingredient.unit)
        self.import_stock(2)
        self.client.force_login(self.manager)
        path = reverse('business_edit', args=['ingredient', ingredient.pk])
        page = self.client.get(path)
        self.assertContains(page, 'name="code" value="DEMO-NL-EDIT"')
        data = {'code': ingredient.code, 'name': ingredient.name, 'unit': ingredient.unit,
                'minimum_stock': '0.125', 'is_active': 'on'}
        before = Ingredient.objects.count()
        self.assertRedirects(self.client.post(path, data), reverse('admin_ingredients'))
        ingredient.refresh_from_db()
        self.assertEqual((ingredient.code, ingredient.minimum_stock, ingredient.current_stock),
                         ('DEMO-NL-EDIT', Decimal('.125'), Decimal(2)))
        self.assertEqual(Ingredient.objects.count(), before)
        for url, code in ((path, duplicate.code), (reverse('business_add', args=['ingredient']), ingredient.code)):
            response = self.client.post(url, {**data, 'code': code})
            self.assertContains(response, 'Mã nguyên liệu đã tồn tại. Vui lòng nhập mã khác.')
            self.assertNotContains(response, 'Ingredient có')
        self.assertEqual(Ingredient.objects.count(), before)

    def test_master_data_edit_preserves_code_and_address(self):
        self.supplier.code = 'DEMO-NCC-EDIT'
        self.supplier.address = 'Địa chỉ kho DEMO, lô A'
        self.supplier.save(update_fields=['code', 'address'])
        self.client.force_login(self.manager)
        path = reverse('business_edit', args=['supplier', self.supplier.pk])
        page = self.client.get(path)
        self.assertContains(page, 'name="code" value="DEMO-NCC-EDIT"')
        self.assertContains(page, self.supplier.address)
        data = {'code': self.supplier.code, 'name': self.supplier.name, 'is_active': 'on',
                'address': self.supplier.address, 'contact_name': 'Liên hệ cập nhật'}
        self.assertRedirects(self.client.post(path, data), reverse('admin_suppliers'))
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.code, 'DEMO-NCC-EDIT')
        self.assertEqual(self.supplier.address, 'Địa chỉ kho DEMO, lô A')
        self.assertEqual(self.supplier.contact_name, 'Liên hệ cập nhật')

    def test_recipe_list_groups_lines_and_excludes_packaged_products_from_missing(self):
        from .models import Category, MenuItem

        line = self.recipe()
        self.recipe(ingredient=Ingredient.objects.create(code='NEW', name='Gia vị kiểm thử', unit='kg'))
        bottled = Category.objects.get(slug='nuoc-khoang')
        item = MenuItem.objects.create(category=bottled, name='Sản phẩm đóng chai kiểm thử', price=1)
        self.client.force_login(self.manager)
        response = self.client.get(reverse('admin_recipes'), {'menu': self.menu.pk})
        self.assertContains(response, f'data-popup-open="recipe-{self.menu.pk}"', count=1)
        self.assertContains(response, '2 nguyên liệu')
        self.assertNotIn(item.pk, [dish.pk for dish in response.context['missing_recipe_items']])
        packaged_response = self.client.get(reverse('admin_recipes'), {'menu': item.pk})
        self.assertNotContains(packaged_response, f'data-popup-open="recipe-{item.pk}"')
        self.assertContains(response, 'Gia vị kiểm thử')
        edit_url = reverse('business_edit', args=['recipeingredient', line.pk])
        self.client.force_login(self.customer)
        forbidden = self.client.post(edit_url, {'menu_item': self.menu.pk,
                                              'ingredient': self.fish.pk, 'quantity_required': 3})
        self.assertEqual(forbidden.status_code, 403)
        line.refresh_from_db()
        self.assertEqual(line.quantity_required, Decimal('.25'))

    def test_menu_and_cart_warn_when_recipe_exceeds_available_stock(self):
        from .menu_service import CATALOG_VERSION

        self.import_stock(Decimal('.4'))
        self.recipe(quantity='.25')
        warning = 'Không đủ nguyên liệu'
        menu_url = reverse('customer_food_detail', args=[self.menu.pk])
        self.assertNotContains(self.client.get(menu_url), warning)
        session = self.client.session
        session['catalog_version'] = CATALOG_VERSION
        session['cart'] = {str(self.menu.pk): 2}
        session.save()
        self.assertContains(self.client.get(reverse('customer_cart')), warning)
        self.cooking(quantity=1)
        self.assertContains(self.client.get(menu_url), warning)

    def test_menu_uses_all_recipe_ingredients_and_reopens_after_receipt(self):
        from .menu_service import get_dishes
        from .models import MenuItem

        self.import_stock(5)
        self.recipe(quantity='.5')
        self.recipe(ingredient=self.butter, quantity='.1')
        self.assertEqual(next(row for row in get_dishes() if row['id'] == self.menu.pk)['stock_capacity'], 0)
        page = self.client.get(reverse('customer_menu'))
        self.assertContains(page, self.menu.name)
        self.assertContains(page, 'Hết nguyên liệu')
        self.assertContains(page, 'Tạm hết món')
        self.assertContains(page, 'disabled')
        self.assertContains(page, self.menu.image)

        receipt = create_document(
            actor=self.admin, kind='receipt', date=timezone.localdate(), supplier=self.supplier,
            items=[{'ingredient': self.butter, 'quantity': Decimal('.05'), 'unit_price': 5}],
            request_key=uuid.uuid4(),
        )
        confirm_document(receipt.pk, kind='receipt', actor=self.admin)
        dish = next(row for row in get_dishes() if row['id'] == self.menu.pk)
        self.assertEqual((dish['stock_capacity'], dish['is_orderable'], dish['status']), (0, False, 'Hết nguyên liệu'))

        receipt = create_document(
            actor=self.admin, kind='receipt', date=timezone.localdate(), supplier=self.supplier,
            items=[{'ingredient': self.butter, 'quantity': Decimal('.15'), 'unit_price': 5}],
            request_key=uuid.uuid4(),
        )
        confirm_document(receipt.pk, kind='receipt', actor=self.admin)
        dish = next(row for row in get_dishes() if row['id'] == self.menu.pk)
        self.assertEqual((dish['stock_capacity'], dish['is_orderable'], dish['status']), (2, True, 'Đang phục vụ'))
        self.assertTrue(MenuItem.objects.get(pk=self.menu.pk).is_available)

    def test_confirm_rechecks_combined_recipe_stock_before_queueing(self):
        self.import_stock(Decimal('.5'))
        self.recipe(quantity='.25')
        self.recipe(menu=self.second, quantity='.25')
        order = self.order(items=[
            {'menu_item': self.menu, 'quantity': 1},
            {'menu_item': self.second, 'quantity': 2},
        ])
        with self.assertRaisesMessage(ValidationError, 'thiếu'):
            transition_order(order.pk, 'CONFIRMED', actor=self.staff)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(set(order.items.values_list('kitchen_status', flat=True)), {'DRAFT'})
        self.assertFalse(StockMovement.objects.filter(order=order).exists())
        self.fish.refresh_from_db()
        self.assertEqual(self.fish.current_stock, Decimal('.5'))

    def test_direct_order_add_rejects_an_exhausted_recipe(self):
        self.recipe(quantity='.1')
        order = self.order()
        with self.assertRaisesMessage(ValidationError, 'khả dụng'):
            from .order_service import add_order_item
            add_order_item(order.pk, actor=self.staff, menu_item_id=self.menu.pk, quantity=1)
        self.assertEqual(order.items.count(), 1)

    def test_committed_order_reduces_capacity_without_double_deduction(self):
        from .menu_service import get_dishes

        self.import_stock(1)
        self.recipe(quantity='.4')
        committed = self.order(quantity=2)
        transition_order(committed.pk, 'CONFIRMED', actor=self.staff)
        dish = next(row for row in get_dishes() if row['id'] == self.menu.pk)
        self.assertEqual(dish['stock_capacity'], 0)

        rejected = self.order(quantity=1)
        with self.assertRaisesMessage(ValidationError, 'thiếu'):
            transition_order(rejected.pk, 'CONFIRMED', actor=self.staff)
        self.fish.refresh_from_db()
        self.assertEqual(self.fish.current_stock, 1)
        self.assertFalse(StockMovement.objects.filter(order=committed).exists())

    def test_stale_cart_warns_and_rejects_another_add(self):
        from .menu_service import CATALOG_VERSION

        self.import_stock(Decimal('.5'))
        self.recipe(quantity='.25')
        self.client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        issue = create_document(
            actor=self.admin, kind='issue', date=timezone.localdate(),
            items=[{'ingredient': self.fish, 'quantity': Decimal('.5')}],
            request_key=uuid.uuid4(), reason='Điều chỉnh tồn kiểm thử',
        )
        confirm_document(issue.pk, kind='issue', actor=self.admin)
        cart = self.client.get(reverse('customer_cart'))
        self.assertContains(cart, 'Không đủ nguyên liệu')
        self.assertContains(cart, 'disabled')
        response = self.client.post(reverse('update_cart', args=[self.menu.pk]), {'quantity': 1})
        self.assertEqual(response.status_code, 400)
        self.assertIn('khả dụng', response.json()['error'])

    def test_recommendations_exclude_unavailable_recipe_items(self):
        from types import SimpleNamespace
        import numpy as np
        from .ai.hybrid_service import operational_recommend

        self.recipe(quantity='.1')
        self.second.is_available = True
        self.second.save(update_fields=['is_available'])
        with patch('customers.ai.hybrid_service.item_vectors',
                   return_value=([self.menu, self.second], None, np.zeros((2, 1)), None)), \
             patch('customers.ai.hybrid_service.operational_interactions', return_value=[]), \
             patch('customers.ai.hybrid_service.CollaborativeService.fit',
                   return_value=SimpleNamespace(users=[], ids=[self.menu.pk, self.second.pk])):
            result = operational_recommend(n=2, evaluate_models=False)
        self.assertNotIn(self.menu.pk, [row['item'].pk for row in result['recommendations']])
        self.assertIn(self.second.pk, [row['item'].pk for row in result['recommendations']])

    def test_capacity_is_independent_of_forecast_time_and_no_recipe_drinks(self):
        from datetime import datetime, timedelta, timezone as datetime_timezone
        from .menu_service import get_dishes
        from .models import Category, MenuItem

        self.import_stock(Decimal('.5'))
        self.recipe(quantity='.25')
        bottled = MenuItem.objects.create(
            category=Category.objects.get(slug='nuoc-khoang'),
            name='Đồ uống không công thức kiểm thử', price=1000,
        )
        capacities = []
        for hour, minute in ((16, 59), (17, 1)):
            local_stamp = datetime(
                2026, 12, 23, hour, minute,
                tzinfo=datetime_timezone(timedelta(hours=7)),
            )
            with patch('django.utils.timezone.now', return_value=local_stamp):
                capacities.append({row['id']: row['stock_capacity'] for row in get_dishes()})
        self.assertEqual(capacities[0], capacities[1])
        self.assertEqual(capacities[0][self.menu.pk], 2)
        self.assertIsNone(capacities[0][bottled.pk])

    def test_empty_stock_retains_forecast_uncertainty_and_respects_pending_order(self):
        from .ai.inventory_ai_service import warehouse_forecast

        order, _ = self.cooking(quantity=2)
        self.recipe()
        with patch('customers.ai.forecast_service.predict', side_effect=ValueError('no history')):
            rows, _, _ = warehouse_forecast(source='real')
        row = next(entry for entry in rows if entry['ingredient'].pk == self.fish.pk)
        self.assertEqual(row['current_stock'], Decimal('0'))
        self.assertEqual(row['stock_state'], 'empty')
        self.assertEqual(row['committed'], Decimal('.5'))
        self.assertFalse(row['covered'])
        self.assertGreaterEqual(row['recommended_purchase'], row['committed'])
        self.assertFalse(StockMovement.objects.filter(order=order).exists())

    def test_ready_multiplies_recipe_qty_and_writes_ledger(self):
        self.import_stock(2); self.recipe(); order,item=self.cooking(quantity=3)
        item=self.ready(order,item); self.fish.refresh_from_db()
        self.assertEqual(self.fish.current_stock,Decimal('1.250'))
        movement=StockMovement.objects.get(order_item=item)
        self.assertEqual((movement.quantity,movement.stock_before,movement.stock_after),(Decimal('.750'),Decimal('2'),Decimal('1.250')))
        self.assertEqual((movement.order_id,movement.created_by_id),(order.pk,self.admin.pk))
        self.assertEqual((movement.reference_type,movement.reference_id),('ORDER_ITEM',item.pk))
        self.assertIn(f'ITEM-{item.pk}',movement.reference)
        self.assertEqual(item.inventory_status,'DEDUCTED'); self.assertEqual(item.inventory_processed_at,item.ready_at)

    def test_retry_ready_and_order_completion_never_deduct_twice(self):
        self.import_stock(1); self.recipe(); order=self.order()
        transition_order(order.pk,'CONFIRMED',actor=self.staff)
        item=order.items.get()
        first=self.ready(order,item)
        self.assertIsNone(first.preparing_at)
        self.assertEqual(self.ready(order,item).ready_at,first.ready_at)
        transition_order(order.pk,'COMPLETED',actor=self.staff)
        self.assertEqual(self.ready(order,item).ready_at,first.ready_at)
        with self.assertRaises(ValidationError): consume_order(order,self.admin)
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,Decimal('.5'))
        self.assertEqual(StockMovement.objects.filter(order_item=item).count(),1)

    def test_same_ingredient_two_items_same_order_have_separate_ledger(self):
        self.import_stock(2); self.recipe(); self.recipe(menu=self.second,quantity='.1')
        order=self.order(items=[{'menu_item':self.menu,'quantity':2},{'menu_item':self.second,'quantity':3}])
        transition_order(order.pk,'CONFIRMED',actor=self.staff)
        for item in order.items.all():
            transition_kitchen_item(order.pk,item.pk,'PREPARING',actor=self.admin); self.ready(order,item)
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,Decimal('1.2'))
        self.assertEqual(StockMovement.objects.filter(order=order).count(),2)

    def test_missing_one_ingredient_rolls_back_state_stock_ledger_and_event(self):
        self.import_stock(1); self.recipe()
        order,item=self.cooking()
        self.recipe(ingredient=self.butter,quantity='.02')
        with patch('customers.realtime.broadcast_order') as broadcast:
            with self.assertRaises(ValidationError): self.ready(order,item)
            self.assertEqual(broadcast.call_count,0)
        item.refresh_from_db(); self.fish.refresh_from_db(); self.butter.refresh_from_db()
        self.assertEqual((self.fish.current_stock,self.butter.current_stock),(1,0))
        self.assertEqual((item.kitchen_status,item.inventory_status),('PREPARING','NOT_PROCESSED'))
        self.assertIsNone(item.inventory_processed_at); self.assertIsNone(item.ready_at)
        self.assertFalse(StockMovement.objects.filter(order_item=item).exists())

    def test_inactive_ingredient_rejects_ready_without_partial_deduction(self):
        self.import_stock(1); self.recipe()
        order,item=self.cooking()
        Ingredient.objects.filter(pk=self.fish.pk).update(is_active=False)
        with self.assertRaises(ValidationError): self.ready(order,item)
        item.refresh_from_db(); self.assertEqual(item.kitchen_status,'PREPARING')

    def test_no_recipe_ready_records_warning_no_guessing_or_retroactive_deduction(self):
        self.import_stock(1); order,item=self.cooking(); item=self.ready(order,item)
        self.assertEqual(item.inventory_status,'NO_RECIPE'); self.assertIsNotNone(item.inventory_processed_at)
        self.assertFalse(StockMovement.objects.filter(order_item=item).exists())
        self.recipe()
        self.assertEqual(self.ready(order,item).ready_at,item.ready_at)
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,1)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse('admin_order_detail',args=[order.pk])),'Chưa có công thức')

    def test_cancelled_draft_queued_do_not_consume(self):
        self.import_stock(1); self.recipe(); order=self.order(); item=order.items.get()
        transition_order(order.pk,'CONFIRMED',actor=self.staff)
        transition_kitchen_item(order.pk,item.pk,'CANCELLED',actor=self.staff)
        with self.assertRaises(ValidationError): self.ready(order,item)
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,1)
        self.assertFalse(StockMovement.objects.filter(order_item=item).exists())

    def test_recipe_edit_after_ready_keeps_original_movement(self):
        self.import_stock(1); line=self.recipe(); order,item=self.cooking(); self.ready(order,item)
        form=RecipeForm({'menu_item':self.menu.pk,'ingredient':self.fish.pk,'quantity_required':'.4'},instance=line)
        self.assertTrue(form.is_valid()); save_recipe(form)
        self.assertEqual(StockMovement.objects.get(order_item=item).quantity,Decimal('.5'))

    def test_receipt_and_issue_retries_once_reason_and_balances(self):
        receipt=self.receipt(2); confirm_document(receipt.pk,kind='receipt',actor=self.manager); confirm_document(receipt.pk,kind='receipt',actor=self.manager)
        issue=self.issue('.75',reason='Sơ chế hao hụt'); confirm_document(issue.pk,kind='issue',actor=self.manager); confirm_document(issue.pk,kind='issue',actor=self.manager)
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,Decimal('1.25'))
        self.assertEqual(StockMovement.objects.filter(receipt=receipt).count(),1)
        movement=StockMovement.objects.get(issue=issue); self.assertEqual((movement.stock_before,movement.stock_after),(Decimal('2'),Decimal('1.25')))
        self.assertEqual(issue.reason,'Sơ chế hao hụt'); self.assertEqual(movement.reference_type,'STOCK_ISSUE')

    def test_issue_overdraw_rolls_back_all_and_keeps_draft(self):
        self.import_stock(1); issue=self.issue(items=[{'ingredient':self.fish,'quantity':'.5'},{'ingredient':self.butter,'quantity':1}])
        with self.assertRaises(ValidationError): confirm_document(issue.pk,kind='issue',actor=self.manager)
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,1)
        issue.refresh_from_db(); self.assertEqual(issue.status,'DRAFT'); self.assertFalse(StockMovement.objects.filter(issue=issue).exists())

    def test_per_item_duplicate_movement_database_constraint(self):
        self.import_stock(1); self.recipe(); order,item=self.cooking(); self.ready(order,item)
        with self.assertRaises(IntegrityError),transaction.atomic(): StockMovement.objects.create(ingredient=self.fish,movement_type='ORDER_USAGE',quantity='.1',stock_before='.5',stock_after='.4',order=order,order_item=item,reference='duplicate',created_by=self.admin)

    def test_supplier_ingredient_recipe_stock_pages_real_filters_and_permissions(self):
        self.import_stock(3)
        urls=[reverse('admin_suppliers'),reverse('admin_ingredients'),reverse('admin_recipes'),reverse('admin_transactions'),reverse('admin_stock_alerts')]
        for actor in (self.admin,self.manager):
            self.client.force_login(actor)
            for url in urls: self.assertEqual(self.client.get(url).status_code,200)
            self.assertContains(self.client.get(reverse('admin_recipes')),self.menu.name)
        for actor in (self.staff,self.customer):
            self.client.force_login(actor)
            for url in urls: self.assertEqual(self.client.get(url).status_code,403)
        self.client.force_login(self.manager)
        all_rows=self.client.get(reverse('admin_stock_alerts'),{'state':''}).context['rows']
        low=self.client.get(reverse('admin_stock_alerts'),{'state':'low'}).context['rows']
        out=self.client.get(reverse('admin_stock_alerts'),{'state':'out'}).context['rows']
        self.assertEqual((len(all_rows),len(low),len(out)),(2,1,1))
        Ingredient.objects.filter(pk=self.fish.pk).update(current_stock=1)
        self.assertEqual(len(self.client.get(reverse('admin_stock_alerts'),{'state':'low'}).context['rows']),2)

    def test_only_admin_can_consume_stock_via_kitchen(self):
        for actor in (self.staff,self.customer):
            with self.assertRaises(PermissionDenied): self.receipt(actor=actor)
        doc=self.receipt()
        with self.assertRaises(PermissionDenied): confirm_document(doc.pk,kind='receipt',actor=self.staff)
        self.import_stock(1); self.recipe(); order,item=self.cooking()
        with self.assertRaises(PermissionDenied): self.ready(order,item,self.staff)
        self.assertEqual(self.ready(order,item).inventory_status,'DEDUCTED')

    def test_csrf_and_http_cannot_set_stock_or_inventory_flags(self):
        self.client.force_login(self.manager)
        self.client.post(reverse('business_edit',args=['ingredient',self.fish.pk]),{'code':self.fish.code,'name':'Fish','unit':'kg','minimum_stock':1,'is_active':'on','current_stock':999})
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,0)
        protected=Client(enforce_csrf_checks=True); protected.force_login(self.manager)
        doc=self.receipt(); url=reverse('admin_stock_confirm',args=['receipt',doc.pk])
        self.assertEqual(protected.get(url).status_code,405); self.assertEqual(protected.post(url).status_code,403)
        order,item=self.cooking()
        self.client.force_login(self.admin)
        self.client.post(reverse('admin_kitchen_item_status',args=[order.pk,item.pk]),{'status':'READY','inventory_status':'DEDUCTED','inventory_processed_at':'2099-01-01'})
        item.refresh_from_db(); self.assertEqual(item.inventory_status,'NO_RECIPE')


class Module06ConcurrencyTests(InventoryFixtures,TransactionTestCase):
    def setUp(self): self.initialize()
    def race(self,callbacks):
        barrier=Barrier(2)
        def worker(index):
            connections.close_all()
            try:
                barrier.wait(timeout=10); callbacks[index](User.objects.get(pk=self.admin.pk)); return 'ok'
            except ValidationError: return 'rejected'
            finally: connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool: return list(pool.map(worker,[0,1]))

    def test_only_one_order_can_commit_the_last_portion(self):
        from .menu_service import get_dishes

        self.import_stock(Decimal('.5'))
        self.recipe(quantity='.5')
        orders = [self.order(quantity=1), self.order(quantity=1)]
        responses = self.race([
            lambda actor, order=order: transition_order(order.pk, 'CONFIRMED', actor=actor)
            for order in orders
        ])
        self.assertCountEqual(responses, ['ok', 'rejected'])
        self.assertCountEqual(
            Order.objects.filter(pk__in=[order.pk for order in orders]).values_list('status', flat=True),
            ['CONFIRMED', 'PENDING'],
        )
        self.fish.refresh_from_db()
        self.assertEqual(self.fish.current_stock, Decimal('.5'))
        self.assertFalse(StockMovement.objects.filter(movement_type='ORDER_USAGE').exists())
        dish = next(row for row in get_dishes() if row['id'] == self.menu.pk)
        self.assertEqual(dish['stock_capacity'], 0)
        self.assertFalse(dish['is_orderable'])

    def test_two_different_menus_shared_ingredient_no_lost_update(self):
        self.import_stock(1); self.recipe(); self.recipe(menu=self.second)
        pairs=[self.cooking(self.menu),self.cooking(self.second)]
        callbacks=[lambda actor,o=o,i=i:self.ready(o,i,actor) for o,i in pairs]
        self.assertEqual(self.race(callbacks),['ok','ok'])
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,0)
        self.assertEqual(StockMovement.objects.filter(movement_type='ORDER_USAGE').count(),2)
        self.assertEqual(sorted(StockMovement.objects.filter(movement_type='ORDER_USAGE').values_list('stock_before','stock_after')),[(Decimal('.5'),Decimal('0')),(Decimal('1'),Decimal('.5'))])

    def test_two_different_menus_insufficient_for_both_one_rejected(self):
        self.import_stock('.5'); self.recipe()
        pairs=[self.cooking(self.menu),self.cooking(self.second)]
        self.recipe(menu=self.second)
        self.assertCountEqual(self.race([lambda actor,o=o,i=i:self.ready(o,i,actor) for o,i in pairs]),['ok','rejected'])
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,0)
        self.assertEqual(OrderItem.objects.filter(kitchen_status='READY').count(),1)
        self.assertEqual(OrderItem.objects.filter(kitchen_status='PREPARING').count(),1)

    def test_same_item_concurrent_ready_deducts_once(self):
        self.import_stock(1); self.recipe(); order,item=self.cooking()
        self.assertCountEqual(self.race([lambda actor:self.ready(order,item,actor)]*2),['ok','ok'])
        self.assertEqual(StockMovement.objects.filter(order_item=item).count(),1)
        self.fish.refresh_from_db(); self.assertEqual(self.fish.current_stock,Decimal('.5'))


class Module06MigrationTests(TransactionTestCase):
    def test_ready_legacy_marked_without_retroactive_movement_or_money_changes(self):
        from django.db.migrations.executor import MigrationExecutor
        old_target=[('customers','0012_remove_invoice_invoice_amounts_status_valid_and_more')]
        executor=MigrationExecutor(connection); executor.migrate(old_target)
        try:
            old=executor.loader.project_state(old_target).apps
            user=old.get_model('auth','User').objects.create(username='legacy-inventory')
            category=old.get_model('customers','Category').objects.create(name='Legacy',slug='legacy')
            menu=old.get_model('customers','MenuItem').objects.create(name='Legacy item',category=category)
            order=old.get_model('customers','Order').objects.create(created_by_id=user.pk,status='COMPLETED',subtotal=100,discount_amount=0,total_amount=100)
            now=timezone.now()
            item=old.get_model('customers','OrderItem').objects.create(order=order,menu_item=menu,item_name='Original',quantity=1,unit_price=100,line_total=100,kitchen_status='READY',queued_at=now,preparing_at=now,ready_at=now)
            executor=MigrationExecutor(connection); executor.migrate(executor.loader.graph.leaf_nodes())
            current=OrderItem.objects.get(pk=item.pk)
            self.assertEqual((current.inventory_status,current.ready_at,current.line_total),('LEGACY',now,100))
            self.assertIsNone(current.inventory_processed_at); self.assertFalse(StockMovement.objects.exists())
            self.assertEqual(Order.objects.get(pk=order.pk).status,'COMPLETED')
        finally:
            restore=MigrationExecutor(connection); restore.migrate(restore.loader.graph.leaf_nodes())
