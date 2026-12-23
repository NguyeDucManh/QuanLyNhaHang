"""Only these atomic operations change stock; each change has an immutable ledger."""
from .audit_service import record, with_actor
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.utils import timezone
from .models import (Ingredient, Supplier, MenuItem, RecipeIngredient, StockReceipt,
                     StockReceiptItem, StockIssue, StockIssueItem, StockMovement)
from .business_service import decimal_value, lock_request, existing_request, save_validated
from .rbac import has_capability


def require_inventory_actor(actor,permission):
    if not has_capability(actor,'customers.'+permission):
        raise PermissionDenied('Bạn chưa được cấp quyền nghiệp vụ kho này.')


def locked_ingredients(quantities):
    rows={row.pk:row for row in Ingredient.objects.select_for_update().filter(pk__in=quantities).order_by('pk')}
    if len(rows)!=len(quantities) or any(not row.is_active for row in rows.values()):
        raise ValidationError('Nguyên liệu không tồn tại hoặc đã ngừng hoạt động.')
    return rows


def validate_order_stock(lines):
    """Reserve capacity through queued order lines while holding ingredient locks."""
    from collections import defaultdict
    from .ai.inventory_ai_service import pending_ingredient_usage

    if not lines:
        return
    by_menu = defaultdict(list)
    required = defaultdict(int)
    dishes = defaultdict(set)
    for recipe in RecipeIngredient.objects.filter(menu_item_id__in={line.menu_item_id for line in lines}):
        by_menu[recipe.menu_item_id].append(recipe)
    for line in lines:
        for recipe in by_menu[line.menu_item_id]:
            required[recipe.ingredient_id] += recipe.quantity_required * line.quantity
            dishes[recipe.ingredient_id].add(line.item_name)
    if not required:
        return
    ingredients = {item.pk: item for item in Ingredient.objects.select_for_update().filter(pk__in=required).order_by('pk')}
    recipes = defaultdict(list)
    for recipe in RecipeIngredient.objects.filter(ingredient_id__in=required):
        recipes[recipe.menu_item_id].append(recipe)
    reserved, _ = pending_ingredient_usage(recipes, exclude_item_ids=[line.pk for line in lines], queued_only=True)
    errors = []
    for pk, units in required.items():
        ingredient = ingredients[pk]
        available = max(0, ingredient.current_stock - reserved.get(pk, 0)) if ingredient.is_active else 0
        if available < units:
            names = ', '.join(sorted(dishes[pk]))
            errors.append(f'{names}: thiếu {ingredient.name} (cần {units:g}, còn {available:g} {ingredient.get_unit_display()}).')
    if errors:
        raise ValidationError(errors)


def apply_movements(quantities, *, actor, movement_type, reference, receipt=None, issue=None, order=None, order_item=None):
    ingredients=locked_ingredients(quantities)
    subtract=movement_type!=StockMovement.Type.IMPORT
    committed = {}
    if movement_type == StockMovement.Type.EXPORT:
        from collections import defaultdict
        from .ai.inventory_ai_service import pending_ingredient_usage

        recipes = defaultdict(list)
        for line in RecipeIngredient.objects.filter(ingredient_id__in=ingredients):
            recipes[line.menu_item_id].append(line)
        committed, _ = pending_ingredient_usage(recipes, queued_only=True)
    # Validate every ingredient before writing anything. Caller owns transaction.
    for pk,quantity in quantities.items():
        decimal_value(quantity,positive=True)
        ingredient = ingredients[pk]
        available = max(0, ingredient.current_stock - committed.get(pk, 0))
        if subtract and available < quantity:
            raise ValidationError(f'Không đủ tồn kho: {ingredient.name} (cần {quantity}, khả dụng {available} {ingredient.get_unit_display()}).')
    for pk in sorted(quantities):
        ingredient=ingredients[pk]
        before=ingredient.current_stock
        quantity=quantities[pk]
        after=before-quantity if subtract else before+quantity
        movement=StockMovement(ingredient=ingredient,movement_type=movement_type,quantity=quantity,
            stock_before=before,stock_after=after,reference=reference,created_by=actor,receipt=receipt,issue=issue,order=order,order_item=order_item)
        ingredient.current_stock=after
        save_validated(ingredient)
        save_validated(movement)
    from .realtime import notify_inventory_changed
    notify_inventory_changed()


@with_actor
@transaction.atomic
def count_stock(*, actor, ingredient, counted_stock, reason, request_key):
    require_inventory_actor(actor, 'change_ingredient')
    require_inventory_actor(actor, 'change_stockreceipt')
    require_inventory_actor(actor, 'change_stockissue')
    reference = f'KK-{lock_request("stock-count", request_key)}'
    existing = StockMovement.objects.filter(movement_type=StockMovement.Type.COUNT, reference=reference).first()
    if existing:
        if existing.created_by_id != actor.pk or existing.ingredient_id != ingredient.pk:
            raise ValidationError('Mã yêu cầu kiểm kê đã được sử dụng.')
        return existing
    counted_stock = decimal_value(counted_stock)
    if not reason.strip():
        raise ValidationError('Cần ghi lý do điều chỉnh.')
    ingredient = locked_ingredients([ingredient.pk])[ingredient.pk]
    before = ingredient.current_stock
    if counted_stock == before:
        raise ValidationError('Số kiểm kê bằng tồn hiện tại.')
    if counted_stock < before:
        from collections import defaultdict
        from .ai.inventory_ai_service import pending_ingredient_usage

        recipes = defaultdict(list)
        for line in RecipeIngredient.objects.filter(ingredient=ingredient):
            recipes[line.menu_item_id].append(line)
        committed, _ = pending_ingredient_usage(recipes, queued_only=True)
        if counted_stock < committed.get(ingredient.pk, 0):
            raise ValidationError('Số kiểm kê thấp hơn lượng đã dành cho đơn đang phục vụ. Hãy xử lý các đơn liên quan trước.')
    movement = save_validated(StockMovement(
        ingredient=ingredient, movement_type=StockMovement.Type.COUNT,
        quantity=abs(counted_stock - before), stock_before=before, stock_after=counted_stock,
        reference=reference, created_by=actor,
    ))
    ingredient.current_stock = counted_stock
    save_validated(ingredient)
    record(action='STOCK_COUNT', entity=movement, actor=actor,
           before={'stock': str(before)}, after={'stock': str(counted_stock), 'reason': reason.strip()})
    from .realtime import notify_inventory_changed
    notify_inventory_changed()
    return movement


@with_actor
@transaction.atomic
def create_document(*, actor, kind, date, items, request_key, supplier=None, note='',reason='Xuất kho thủ công'):
    if kind not in ('receipt','issue'):
        raise ValidationError('Loại phiếu không hợp lệ.')
    model=StockReceipt if kind=='receipt' else StockIssue
    require_inventory_actor(actor,'add_stockreceipt' if kind=='receipt' else 'add_stockissue')
    key=lock_request(kind,request_key)
    existing=existing_request(model,key,actor)
    if existing:
        return existing
    if not items:
        raise ValidationError('Phiếu phải có ít nhất một nguyên liệu.')
    if date>timezone.localdate():
        raise ValidationError('Ngày phiếu không được ở tương lai.')
    rows={}
    for item in items:
        pk=item['ingredient'].pk
        if pk in rows:
            raise ValidationError('Nguyên liệu bị trùng trong phiếu.')
        rows[pk]=decimal_value(item['quantity'],positive=True)
    locked_ingredients(rows)
    values=dict(created_by=actor,date=date,note=note,request_key=key,code=('NK-' if kind=='receipt' else 'XK-')+str(key))
    if kind=='receipt':
        supplier=Supplier.objects.select_for_update().filter(pk=getattr(supplier,'pk',None),is_active=True).first()
        if not supplier:
            raise ValidationError('Nhà cung cấp không hợp lệ hoặc đã ngừng hoạt động.')
        values['supplier']=supplier
    else:
        if not reason.strip():
            raise ValidationError('Cần ghi lý do xuất kho.')
        values['reason']=reason.strip()
    document=save_validated(model(**values))
    for item in items:
        if kind=='receipt':
            save_validated(StockReceiptItem(receipt=document,ingredient=item['ingredient'],quantity=rows[item['ingredient'].pk],unit_price=decimal_value(item.get('unit_price',0),2)))
        else:
            save_validated(StockIssueItem(issue=document,ingredient=item['ingredient'],quantity=rows[item['ingredient'].pk]))
    return document


@with_actor
@transaction.atomic
def confirm_document(document_id, *, kind, actor):
    if kind not in ('receipt','issue'):
        raise ValidationError('Loại phiếu không hợp lệ.')
    model=StockReceipt if kind=='receipt' else StockIssue
    require_inventory_actor(actor,'change_stockreceipt' if kind=='receipt' else 'change_stockissue')
    document=model.objects.select_for_update().get(pk=document_id)
    if document.status==model.Status.CONFIRMED:
        return document
    items=list(document.items.order_by('ingredient_id'))
    if not items:
        raise ValidationError('Phiếu chưa có chi tiết.')
    quantities={item.ingredient_id:item.quantity for item in items}
    apply_movements(quantities,actor=actor,movement_type=StockMovement.Type.IMPORT if kind=='receipt' else StockMovement.Type.EXPORT,
        reference=document.code,receipt=document if kind=='receipt' else None,issue=document if kind=='issue' else None)
    document.status=model.Status.CONFIRMED
    document.confirmed_at=timezone.now()
    return save_validated(document)


def consume_order(order, actor):
    # Legacy entry point cannot become a second deduction trigger.
    raise ValidationError('Trừ kho theo từng món khi xác nhận làm xong, không trừ lại toàn đơn.')


def consume_order_item(item,actor,*,now=None):
    """Internal: kitchen service owns atomic Order -> OrderItem locks.

    Menu lock serializes recipe edits. Ingredients lock by PK across all writers.
    Flags are saved together with READY by change_item_state, never beforehand.
    """
    from .models import OrderItem
    from .order_service import require_actor
    require_actor(actor,'change_order')
    require_actor(actor,'change_orderitem')
    if item.kitchen_status not in ('QUEUED', 'PREPARING') or item.inventory_status != 'NOT_PROCESSED':
        raise ValidationError('Món đã xử lý kho hoặc chưa được gửi xuống bếp.')
    MenuItem.objects.select_for_update().get(pk=item.menu_item_id)
    recipes=list(RecipeIngredient.objects.filter(menu_item_id=item.menu_item_id).order_by('ingredient_id'))
    if recipes:
        quantities={line.ingredient_id:line.quantity_required*item.quantity for line in recipes}
        apply_movements(quantities,actor=actor,movement_type=StockMovement.Type.ORDER_USAGE,
            reference=f'{item.order.order_number}/ITEM-{item.pk}',order=item.order,order_item=item)
        item.inventory_status=OrderItem.InventoryStatus.DEDUCTED
    else:
        item.inventory_status=OrderItem.InventoryStatus.NO_RECIPE
    item.inventory_processed_at=now or timezone.now()


PACKAGED_MENU_CATEGORIES = ('ruou-vang-do', 'ruou-vang-trang', 'vang-sui', 'ruou-manh', 'bia', 'nuoc-khoang')

@with_actor
@transaction.atomic
def save_recipe(form):
    menu_id=form.cleaned_data['menu_item'].pk
    ids={menu_id}
    if form.instance.pk:
        ids.add(RecipeIngredient.objects.get(pk=form.instance.pk).menu_item_id)
    list(MenuItem.objects.select_for_update().filter(pk__in=ids).order_by('pk'))
    Ingredient.objects.select_for_update().get(pk=form.cleaned_data['ingredient'].pk)
    return form.save()


@with_actor
@transaction.atomic
def delete_recipe(pk):
    original=RecipeIngredient.objects.get(pk=pk)
    MenuItem.objects.select_for_update().get(pk=original.menu_item_id)
    RecipeIngredient.objects.filter(pk=pk).delete()


@with_actor
@transaction.atomic
def save_ingredient(form):
    if form.instance.pk:
        original=Ingredient.objects.select_for_update().get(pk=form.instance.pk)
        if original.unit!=form.cleaned_data['unit'] and (original.current_stock or original.stockmovement_set.exists() or original.recipeingredient_set.exists() or original.purchaseorderitem_set.exists()):
            raise ValidationError('Không đổi đơn vị khi nguyên liệu đã có tồn kho, lịch sử hoặc công thức.')
        if original.unit != form.cleaned_data['unit'] and original.default_purchase_price and form.instance.default_purchase_price == original.default_purchase_price:
            raise ValidationError('Nhập lại đơn giá theo đơn vị mới.')
        form.instance.current_stock=original.current_stock
    return form.save()
