from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING
from itertools import accumulate

from django.utils import timezone

from customers.models import Ingredient, RecipeIngredient


def calculate(forecast, *, days=7, safety_days=3, demand_increase=0):
    if days not in (7, 14, 30) or safety_days not in (3, 5, 7) or demand_increase not in (0, 10, 20):
        raise ValueError('Chính sách dự báo kho không hợp lệ.')
    series = forecast['series']
    factor = Decimal(1) + Decimal(demand_increase) / 100
    daily = defaultdict(lambda: [Decimal(0)] * days)
    dishes = defaultdict(list)
    menu_ids = [int(key[5:]) for key in series if key.startswith('menu_')]
    recipes = RecipeIngredient.objects.filter(
        menu_item__is_available=True, ingredient__is_active=True,
    ).select_related('menu_item').order_by('menu_item__name')
    for line in recipes:
        dishes[line.ingredient_id].append(line.menu_item.name)
        if line.menu_item_id not in menu_ids:
            continue
        forecast_days = series[f'menu_{line.menu_item_id}'][:days]
        if len(forecast_days) != days:
            continue
        for index, day in enumerate(forecast_days):
            portions = Decimal(str(max(0, day['predicted'])))
            daily[line.ingredient_id][index] += portions * line.quantity_required * factor

    rows = []
    for ingredient in Ingredient.objects.filter(is_active=True).select_related('ai_supply_policy__supplier'):
        policy = getattr(ingredient, 'ai_supply_policy', None)
        lead = policy.lead_time_days if policy else 2
        safety = policy.safety_days if policy else safety_days
        stock = ingredient.current_stock
        usage = daily.get(ingredient.pk)
        row = {'ingredient': ingredient, 'current_stock': stock, 'minimum_stock': ingredient.minimum_stock,
               'safety_days': safety, 'lead_time': lead, 'supplier': policy.supplier if policy else None,
               'covered': usage is not None, 'dishes': dishes[ingredient.pk], 'risk': 'UNKNOWN'}
        if usage is None:
            rows.append(row)
            continue
        demand = sum(usage)
        average = demand / days
        buffer = average * safety
        reserve = max(buffer, ingredient.minimum_stock)
        reorder = average * lead + reserve
        purchase = max(Decimal(0), demand + reserve - stock)
        precision = Decimal('1') if ingredient.unit in ('piece', 'portion') else Decimal('.001')
        purchase = purchase.quantize(precision, rounding=ROUND_CEILING)
        remaining = [stock, *(max(Decimal(0), stock - consumed) for consumed in accumulate(usage))]
        stockout = None
        if 'history_days' in forecast:
            if stock == 0:
                stockout = timezone.localdate()
            elif average:
                # Use the weekday curve inside the selected horizon, then extend by the mean.
                first_empty = next((i for i, value in enumerate(remaining[1:]) if value == 0), None)
                if first_empty is None:
                    extra = (remaining[-1] / average).to_integral_value(rounding=ROUND_CEILING)
                    first_empty = days + int(extra) - 1
                if first_empty < 3650:
                    stockout = timezone.localdate() + timedelta(days=first_empty)
        row.update(predicted_usage=demand, average_daily=average, safety_stock=buffer,
                   reorder_point=reorder, expected_remaining=remaining[-1],
                   shortage=max(Decimal(0), demand-stock), recommended_purchase=purchase,
                   risk='CRITICAL' if demand > stock else 'HIGH' if stock < average*lead else 'LOW' if stock < reorder else 'NORMAL',
                   days_left=stock / average if average else None, stockout_date=stockout,
                   remaining=remaining, daily_usage=usage)
        rows.append(row)
    return rows


def warehouse_forecast(*, days=7, safety_days=3, demand_increase=0):
    """Current inventory, open commitments and a real-data-only usage baseline."""
    from django.db.models import Count, Exists, Min, OuterRef, Sum
    from django.db.models.functions import TruncDate
    from customers.models import Order, OrderItem, StockMovement
    from .operational_forecast import operational_forecast

    today = timezone.localdate()
    zero = Decimal(0)
    factor = Decimal(1) + Decimal(demand_increase) / 100
    forecast = operational_forecast(days, 'real', observations=True)
    forecast['paid_today'] = Order.objects.filter(status='COMPLETED', invoice__status='PAID',
        invoice__paid_at__date=today).exclude(note__startswith=Order.DEMO_TRANSACTION_PREFIX).count()
    projected = {row['ingredient'].pk: row for row in
                 calculate(forecast, days=days, safety_days=safety_days, demand_increase=demand_increase)}
    recipes = defaultdict(list)
    by_ingredient = defaultdict(list)
    for line in RecipeIngredient.objects.select_related('menu_item').order_by('menu_item__name'):
        recipes[line.menu_item_id].append(line)
        by_ingredient[line.ingredient_id].append(line)

    movements = StockMovement.objects.exclude(order__note__startswith=Order.DEMO_TRANSACTION_PREFIX)
    window = movements.filter(created_at__date__gte=today - timedelta(days=56), created_at__date__lt=today)
    ledger = {row['ingredient_id']: row for row in window.filter(movement_type='ORDER_USAGE').values('ingredient_id')
              .annotate(total=Sum('quantity'), first=Min(TruncDate('created_at')),
                        observed=Count(TruncDate('created_at'), distinct=True))}
    manual = dict(window.filter(movement_type='EXPORT').values('ingredient_id')
                  .annotate(total=Sum('quantity')).values_list('ingredient_id', 'total'))
    # Older whole-order stock usage deducted every recipe at once.
    legacy = StockMovement.objects.filter(order_id=OuterRef('order_id'), order_item__isnull=True, movement_type='ORDER_USAGE')
    posted = StockMovement.objects.filter(order_item_id=OuterRef('pk'), movement_type='ORDER_USAGE')
    pending = defaultdict(lambda: zero)
    missing_recipes = set()
    lines = OrderItem.objects.filter(order__status__in=['CONFIRMED', 'PREPARING', 'COMPLETED'],
        inventory_status=OrderItem.InventoryStatus.NOT_PROCESSED).exclude(kitchen_status='CANCELLED').exclude(
        order__note__startswith=Order.DEMO_TRANSACTION_PREFIX).filter(~Exists(legacy), ~Exists(posted))
    for dish_id, quantity, name in lines.values_list('menu_item_id', 'quantity', 'item_name'):
        if not recipes[dish_id]:
            missing_recipes.add(name)
        for line in recipes[dish_id]:
            pending[line.ingredient_id] += quantity * line.quantity_required

    rows = []
    for ingredient in Ingredient.objects.select_related('ai_supply_policy__supplier'):
        pk = ingredient.pk
        model = projected.get(pk, {})
        observed = ledger.get(pk)
        observation_days = (today - observed['first']).days if observed else 0
        historical_average = (observed['total'] / observation_days
                              if observed and observed['observed'] >= 2 and observation_days >= 7 else None)
        stock = ingredient.current_stock
        committed = pending[pk]
        available = stock - committed
        policy = getattr(ingredient, 'ai_supply_policy', None)
        lead = policy.lead_time_days if policy else 2
        safety = policy.safety_days if policy else safety_days
        if model.get('covered'):
            method = 'Phần món theo thứ trong tuần'
            usage = model['daily_usage']
        elif historical_average is not None:
            method = 'Trung bình xuất cho món (PostgreSQL)'
            usage = [historical_average * factor] * days
        else:
            method = 'Chỉ kiểm tra tồn và đơn đã xác nhận'
            usage = []
        average = historical_average if historical_average is not None else sum(usage) / days if usage else None
        reserve = max(ingredient.minimum_stock, (average or zero) * safety)
        expected = [max(usage[0], committed), *usage[1:]] if usage else [committed]
        purchase = max(zero, sum(expected) + reserve - stock)
        precision = Decimal('1') if ingredient.unit in ('piece', 'portion') else Decimal('.001')
        curve = [stock, *(max(zero, stock - used) for used in accumulate(expected))]
        empty_day = next((i for i, level in enumerate(curve[1:]) if level == 0), None)
        if stock == 0:
            empty_day = 0
        elif empty_day is None and average:
            extra_days = (curve[-1] / average).to_integral_value(rounding=ROUND_CEILING)
            empty_day = days + int(extra_days) - 1
        risk = ('EMPTY' if not stock else 'CRITICAL' if committed >= stock else
                'SOON' if average and max(zero, available) <= average * lead else
                'LOW' if available < ingredient.minimum_stock else 'UNKNOWN' if average is None else 'NORMAL')
        rows.append(dict(ingredient=ingredient, current_stock=stock, available=max(zero, available),
                         committed=committed, average_daily=average, days_left=max(zero, available) / average if average else None,
                         stockout_date=today + timedelta(days=empty_day) if empty_day is not None and empty_day < 3650 else None,
                         recommended_purchase=purchase.quantize(precision, rounding=ROUND_CEILING),
                         below_minimum=available < ingredient.minimum_stock, risk=risk, method=method,
                         recipes=by_ingredient[pk], lead_time=lead, safety_days=safety,
                         supplier=policy.supplier if policy else None, safety_stock=reserve,
                         observation_days=observation_days, history_usage=observed['total'] if observed else None,
                         manual_export=manual.get(pk), remaining=curve, covered=average is not None))
    severity = {name: index for index, name in enumerate(('EMPTY', 'CRITICAL', 'SOON', 'LOW', 'UNKNOWN', 'NORMAL'))}
    rows.sort(key=lambda row: (severity[row['risk']], not row['ingredient'].is_active, row['ingredient'].name))
    return rows, forecast, sorted(missing_recipes)
