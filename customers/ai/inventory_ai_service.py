from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING
from itertools import accumulate

from django.utils import timezone

from customers.models import Ingredient, RecipeIngredient
from .replenishment_policy import cycle_proposal

STOCK_LABELS = {'empty': 'Hết hàng', 'shortage': 'Sắp hết', 'enough': 'Còn hàng',
                'invalid': 'Lỗi dữ liệu tồn kho'}


def stock_status(row):
    stock, minimum = row['current_stock'], row['minimum_stock']
    if any(value is None or not Decimal(value).is_finite() or value < 0
           for value in (stock, minimum)):
        return 'invalid'
    if stock == 0:
        return 'empty'
    return 'shortage' if stock <= minimum else 'enough'


def calculate(forecast, *, days=7, safety_days=3, demand_increase=0):
    if days not in (3, 7, 14, 15, 30) or safety_days not in (3, 5, 7) or demand_increase not in (-20, -10, 0, 10, 20):
        raise ValueError('Chính sách dự báo kho không hợp lệ.')
    series = forecast['series']
    factor = Decimal(1) + Decimal(demand_increase) / 100
    daily = defaultdict(lambda: [Decimal(0)] * days)
    launch_daily = defaultdict(lambda: [Decimal(0)] * days)
    dishes = defaultdict(list)
    menu_ids = {int(key[5:]) for key in series if key.startswith('menu_')}
    launch_estimates = forecast.get('launch_estimates', {})
    recipes = RecipeIngredient.objects.filter(
        menu_item__is_available=True, menu_item__category__is_active=True, ingredient__is_active=True,
    ).select_related('menu_item').order_by('menu_item__name')
    for line in recipes:
        dishes[line.ingredient_id].append(line.menu_item.name)
        launch = launch_estimates.get(line.menu_item_id)
        if launch and len(launch['curve']) == days:
            for index, point in enumerate(launch['curve']):
                launch_daily[line.ingredient_id][index] += Decimal(str(point['predicted'])) * line.quantity_required * factor
        if line.menu_item_id not in menu_ids or line.quantity_required <= 0:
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
               'launch_daily': launch_daily.get(ingredient.pk),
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


def pending_ingredient_usage(recipes, *, exclude_item_ids=(), queued_only=False):
    from django.db.models import Exists, OuterRef
    from customers.models import Order, OrderItem, StockMovement
    from customers.inventory_service import PACKAGED_MENU_CATEGORIES

    zero = Decimal(0)
    # Older whole-order stock usage deducted every recipe at once.
    legacy = StockMovement.objects.filter(order_id=OuterRef('order_id'), order_item__isnull=True, movement_type='ORDER_USAGE')
    posted = StockMovement.objects.filter(order_item_id=OuterRef('pk'), movement_type='ORDER_USAGE')
    pending = defaultdict(lambda: zero)
    missing_recipes = set()
    lines = OrderItem.objects.filter(order__status__in=['CONFIRMED', 'PREPARING', 'COMPLETED'],
        inventory_status=OrderItem.InventoryStatus.NOT_PROCESSED).exclude(kitchen_status='CANCELLED').filter(~Exists(legacy), ~Exists(posted))
    if queued_only:
        lines = lines.exclude(kitchen_status='DRAFT')
    else:
        lines = lines.exclude(order__note__startswith=Order.DEMO_TRANSACTION_PREFIX)
    lines = lines.exclude(pk__in=exclude_item_ids)
    for dish_id, quantity, name, category in lines.values_list(
        'menu_item_id', 'quantity', 'item_name', 'menu_item__category__slug',
    ):
        if not recipes[dish_id] and category not in PACKAGED_MENU_CATEGORIES:
            missing_recipes.add(name)
        for line in recipes[dish_id]:
            pending[line.ingredient_id] += quantity * line.quantity_required

    return pending, missing_recipes


def warehouse_forecast(*, days=7, safety_days=3, demand_increase=0, source=None, additional_plan=None):
    """Current inventory, open commitments and settled-sale evidence."""
    from django.db.models import Count, F, Min, Sum
    from django.db.models.functions import TruncDate
    from customers.models import OrderItem, StockMovement
    from .operational_forecast import operational_forecast
    from customers.settled_sales import eligible_invoices, sales_source, scope

    source = source or sales_source()
    today = timezone.localdate()
    zero = Decimal(0)
    factor = Decimal(1) + Decimal(demand_increase) / 100
    forecast = operational_forecast(days, source, observations=True)
    projected = {row['ingredient'].pk: row for row in
                 calculate(forecast, days=days, safety_days=safety_days, demand_increase=demand_increase)}
    recipes = defaultdict(list)
    by_ingredient = defaultdict(list)
    for line in RecipeIngredient.objects.select_related('menu_item__category').order_by('menu_item__name'):
        recipes[line.menu_item_id].append(line)
        by_ingredient[line.ingredient_id].append(line)

    planned_daily = defaultdict(lambda: zero)
    if source == 'real' and additional_plan:
        dish_id, portions_per_day = additional_plan
        for line in recipes[dish_id]:
            planned_daily[line.ingredient_id] += portions_per_day * line.quantity_required

    invoices = eligible_invoices(require_customer=False, source=source).filter(
        total_amount__gt=F('refunded_total'), paid_at__date__lte=today)
    sold_portions = dict(OrderItem.objects.filter(order__invoice__in=invoices)
                         .exclude(kitchen_status='CANCELLED').values('menu_item_id')
                         .annotate(portions=Sum('quantity')).values_list('menu_item_id', 'portions'))
    movements = StockMovement.objects.all()
    window = movements.filter(created_at__date__gte=today - timedelta(days=90), created_at__date__lt=today)
    ledger = {row['ingredient_id']: row for row in scope(window.filter(movement_type='ORDER_USAGE'), source=source).values('ingredient_id')
              .annotate(total=Sum('quantity'), first=Min(TruncDate('created_at')),
                        observed=Count(TruncDate('created_at'), distinct=True))}
    manual = dict(window.filter(movement_type='EXPORT').exclude(issue__note__startswith='[DEMO KHO LOCAL V2]')
                  .values('ingredient_id')
                  .annotate(total=Sum('quantity')).values_list('ingredient_id', 'total'))
    pending, missing_recipes = pending_ingredient_usage(recipes)

    rows = []
    for ingredient in Ingredient.objects.select_related('ai_supply_policy__supplier'):
        pk = ingredient.pk
        model = projected.get(pk, {})
        observed = ledger.get(pk)
        observation_days = (today - observed['first']).days if observed else 0
        historical_average = (observed['total'] / observation_days
                              if observed and observed['observed'] >= 2
                              and observation_days >= 7 else None)
        stock = ingredient.current_stock
        committed = pending[pk]
        available = stock - committed
        policy = getattr(ingredient, 'ai_supply_policy', None)
        lead = policy.lead_time_days if policy else 2
        safety = policy.safety_days if policy else safety_days
        if model.get('covered'):
            method = 'Dự báo số phần theo công thức' if source == 'real' else 'Kịch bản nghiên cứu theo công thức'
            usage = model['daily_usage']
        elif historical_average is not None:
            method = 'Trung bình xuất cho món (PostgreSQL)'
            usage = [historical_average * factor] * days
        else:
            method = 'Chỉ kiểm tra tồn và đơn đã xác nhận'
            usage = []
        launch_usage = model.get('launch_daily')
        if launch_usage is not None:
            method = method + ' + ước tính món mới' if usage else 'Ước tính trình diễn từ món tương đồng'
            usage = [base + extra for base, extra in zip(usage or [zero] * days, launch_usage, strict=True)]
        planned = planned_daily.get(pk)
        if planned:
            method = method + ' + kế hoạch bổ sung' if usage else 'Kịch bản số phần do quản lý nhập'
            usage = [base + planned for base in usage or [zero] * days]
        average = sum(usage) / days if usage else None
        days_left = zero if available <= 0 else available / average if average else None
        reserve = max(ingredient.minimum_stock, (average or zero) * safety)
        demand = sum(usage) if usage else None
        maximum = demand + reserve if demand is not None else None
        excess = max(zero, available - maximum) if maximum is not None else None
        purchase = max(zero, (demand or zero) + reserve - available)
        precision = Decimal('1') if ingredient.unit in ('piece', 'portion') else Decimal('.001')
        curve = [max(zero, available), *(max(zero, available - used) for used in accumulate(usage))]
        empty_day = next((i for i, level in enumerate(curve[1:], start=1) if level == 0), None)
        if available <= 0:
            empty_day = 0
        elif empty_day is None and average:
            extra_days = (curve[-1] / average).to_integral_value(rounding=ROUND_CEILING)
            empty_day = days + int(extra_days)
        risk = ('EMPTY' if not stock else 'CRITICAL' if committed >= stock else
                'LEAD' if empty_day is not None and empty_day <= lead else
                'SOON' if empty_day is not None and empty_day <= days else
                'LOW' if available <= ingredient.minimum_stock else
                'UNLINKED' if not by_ingredient[pk] and average is None else
                'UNKNOWN' if average is None else 'NO_DEMAND' if not average else
                'PURCHASE' if purchase else 'EXCESS' if excess else 'NORMAL')
        active_recipes = [line for line in by_ingredient[pk]
                          if line.menu_item.is_available and line.menu_item.category.is_active]
        if usage:
            data_note = method
        elif not ingredient.is_active:
            data_note = 'Nguyên liệu đã ngừng sử dụng'
        elif not by_ingredient[pk]:
            data_note = 'Chưa có công thức món liên kết'
        elif not active_recipes:
            data_note = 'Công thức chỉ thuộc món chưa phục vụ'
        elif not any(line.quantity_required > 0 for line in active_recipes):
            data_note = 'Định lượng công thức chưa hợp lệ'
        else:
            data_note = ('Chưa đủ lịch sử bán hoặc xuất kho; đã đối chiếu nhu cầu đơn xác nhận'
                         if committed else 'Chưa đủ lịch sử bán và xuất kho cho món liên kết')
        if not usage and active_recipes and any(line.quantity_required > 0 for line in active_recipes) and not observed and not any(sold_portions.get(line.menu_item_id) for line in active_recipes):
            data_note = 'Chưa phát sinh tiêu thụ từ các món có công thức liên kết'
        if not stock and not purchase and average is None and not ingredient.minimum_stock:
            data_note += '. Cần cấu hình tồn tối thiểu để đề xuất lượng nhập.'
        purchase = purchase.quantize(precision, rounding=ROUND_CEILING)
        order_policy = cycle_proposal(ingredient, average=sum(usage[:7]) / min(7, len(usage)) if usage else None,
                                      available=available, configured_policy=policy)
        reorder = (average or zero)*lead+reserve
        trigger = next((i for i, level in enumerate(curve) if level <= reorder), None)
        order_date = today + timedelta(days=trigger) if trigger is not None and (usage or purchase) else None
        purchase_reason = ('Thiếu cho đơn đã xác nhận' if available < 0 else
                           'Dưới tồn tối thiểu' if available < ingredient.minimum_stock else
                           'Cần đủ cho kỳ dự báo và mức dự phòng' if purchase else '')
        rows.append(dict(ingredient=ingredient, current_stock=stock, available=max(zero, available),
                         committed=committed, average_daily=average, days_left=days_left,
                         slow_relative_to_plan=days_left is not None and days_left > days + lead + safety,
                         minimum_stock=ingredient.minimum_stock,
                         stockout_date=today + timedelta(days=empty_day) if empty_day is not None and empty_day < 3650 else None,
                         recommended_purchase=purchase if demand is not None or purchase else None,
                         purchase_floor_only=demand is None and purchase > 0,
                         estimated_purchase_cost=(purchase * ingredient.default_purchase_price
                                                  if (demand is not None or purchase) and ingredient.default_purchase_price is not None else None),
                         purchase_reason=purchase_reason, data_note=data_note, order_policy=order_policy,
                         configured_target=order_policy['target'] if policy else None,
                         below_minimum=available < ingredient.minimum_stock, risk=risk, method=method,
                         recipes=by_ingredient[pk], serving_recipes=active_recipes, lead_time=lead, safety_days=safety,
                         supplier=policy.supplier if policy else None, safety_stock=reserve,
                         observation_days=observation_days, history_usage=observed['total'] if observed else None,
                         manual_export=manual.get(pk), remaining=curve, covered=average is not None,
                         predicted_usage=demand,
                         planned_usage=planned * days if planned else None,
                         launch_usage=sum(launch_usage) if launch_usage is not None else None,
                         maximum_stock=maximum, excess_stock=excess,
                         reorder_point=reorder, order_date=order_date))
    severity = {name: index for index, name in enumerate(
        ('EMPTY', 'CRITICAL', 'LEAD', 'SOON', 'LOW', 'PURCHASE', 'EXCESS', 'UNLINKED', 'UNKNOWN', 'NO_DEMAND', 'NORMAL')
    )}
    rows.sort(key=lambda row: (severity[row['risk']], not row['ingredient'].is_active, row['ingredient'].name))
    for row in rows:
        row['stock_state'] = stock_status(row)
        row['stock_label'] = STOCK_LABELS[row['stock_state']]
    return rows, forecast, sorted(missing_recipes)
