"""Purchase-based recipe costing with a separately labelled LOCAL estimate."""
from decimal import Decimal, InvalidOperation
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import F, OuterRef, Subquery, Sum
from .models import DemoIngredientCost, Ingredient, StockReceiptItem, MenuItem, OrderItem


def convert_quantity(quantity, source, target):
    units = {'kg':('mass',Decimal(1000)), 'g':('mass',Decimal(1)), 'l':('volume',Decimal(1000)), 'ml':('volume',Decimal(1)), 'piece':('piece',Decimal(1)), 'portion':('portion',Decimal(1))}
    if source not in units or target not in units or units[source][0] != units[target][0]: raise ValidationError('Đơn vị không tương thích.')
    try: quantity = Decimal(str(quantity))
    except (InvalidOperation,TypeError,ValueError): raise ValidationError('Lượng không hợp lệ.')
    if not quantity.is_finite() or quantity < 0: raise ValidationError('Lượng không hợp lệ.')
    return quantity * units[source][1] / units[target][1]


def latest_costs():
    latest = StockReceiptItem.objects.filter(
        ingredient_id=OuterRef('pk'), receipt__status='CONFIRMED', unit_price__gt=0,
    ).exclude(receipt__note__startswith='[DEMO').order_by('-receipt__date', '-receipt__confirmed_at', '-pk')
    return dict(Ingredient.objects.annotate(cost=Subquery(latest.values('unit_price')[:1])).values_list('pk','cost'))


def demo_costs():
    if not getattr(settings, 'LOCAL_DEMO_SALES', False):
        return {}
    return DemoIngredientCost.objects.filter(unit=F('ingredient__unit')).in_bulk(field_name='ingredient_id')


def calculate_food_cost(menu, costs=None, reference_costs=None):
    costs = latest_costs() if costs is None else costs
    reference_costs = demo_costs() if reference_costs is None else reference_costs
    lines = list(menu.recipe_lines.all()) if 'recipe_lines' in getattr(menu,'_prefetched_objects_cache',{}) else list(menu.recipe_lines.select_related('ingredient'))
    contributions, missing = [], []
    for line in lines:
        cost = costs.get(line.ingredient_id)
        reference = reference_costs.get(line.ingredient_id) if cost is None else None
        if reference:
            cost = reference.unit_price
        if cost is None:
            missing.append(line.ingredient.name)
        else:
            # Recipe quantities already use Ingredient.unit, as does the inventory engine.
            contributions.append({'ingredient':line.ingredient.name, 'quantity':line.quantity_required, 'unit':line.ingredient.unit,
                                  'cost':line.quantity_required * cost, 'reference': reference})
    complete = bool(lines) and not missing
    value = sum((i['cost'] for i in contributions), Decimal(0)) if complete else None
    profit = menu.price-value if value is not None and menu.price is not None else None
    percentage = value/menu.price*100 if value is not None and menu.price is not None and menu.price>0 else None
    threshold = getattr(settings,'FOOD_COST_WARNING_PERCENT',None)
    has_reference = any(line['reference'] for line in contributions)
    status = ('Chưa đủ dữ liệu' if not complete else 'Giá vốn tham khảo · trình diễn' if has_reference else
              'Đã tính theo giá nhập gần nhất')
    if threshold is not None and percentage is not None and percentage > Decimal(str(threshold)):
        status += ' · Tỷ lệ giá vốn cao'
    return {'menu':menu,'cost':value,'profit':profit,'percentage':percentage,'status':status,'missing':missing,'contributions':sorted(contributions,key=lambda i:i['cost'],reverse=True)}


def food_cost_report(query='', category=''):
    from .settled_sales import eligible_invoices

    menus = MenuItem.objects.select_related('category').prefetch_related('recipe_lines__ingredient').filter(
        name__icontains=query, is_available=True, category__is_active=True,
    )
    if category: menus = menus.filter(category_id=category)
    costs = latest_costs()
    reference_costs = demo_costs()
    invoices = eligible_invoices(require_customer=False).filter(total_amount__gt=F('refunded_total'))
    sales = dict(OrderItem.objects.filter(order__invoice__in=invoices).exclude(kitchen_status='CANCELLED')
                 .values('menu_item_id').annotate(total=Sum('quantity')).values_list('menu_item_id', 'total'))
    return [dict(calculate_food_cost(menu, costs, reference_costs), sold=sales.get(menu.pk,0)) for menu in menus]
