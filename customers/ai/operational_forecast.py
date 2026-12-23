"""Weekday baseline from completed PostgreSQL service, using closed local days."""
from collections import defaultdict
from datetime import timedelta
from statistics import mean

from django.db.models import Count, F, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from customers.models import Booking, MenuItem, Order, OrderItem
from customers.settled_sales import eligible_invoices, sales_source, scope


def operational_forecast(days, source=None, *, observations=False, training=False, detail_item=None, as_of=None):
    if days not in (3, 7, 14, 15, 30):
        raise ValueError('Chỉ hỗ trợ 3/7/14/15/30 ngày.')
    today = as_of or timezone.localdate()
    source = source or sales_source()
    if source not in ('real', 'demo', 'combined'):
        raise ValueError('Nguồn dữ liệu không hợp lệ.')
    settled = eligible_invoices(require_customer=False, source=source).filter(total_amount__gt=F('refunded_total'))
    invoices = settled.filter(
        paid_at__date__lt=today,
    )
    report = {'source': source, 'orders': invoices.count(), 'demo_orders': invoices.filter(order__note__startswith=Order.DEMO_TRANSACTION_PREFIX).count(),
              'series': {}, 'updated_at': timezone.now(), 'paid_today': settled.filter(paid_at__date=today).count()}
    order_rows = list(invoices.annotate(day=TruncDate('paid_at')).values('day').annotate(
        orders=Count('pk'), revenue=Sum(F('total_amount')-F('refunded_total')),
    ).order_by('day'))
    report['observed_days'] = len(order_rows)
    report['latest_sale_day'] = order_rows[-1]['day'] if order_rows else None
    if len(order_rows) < 3:
        return report if observations else None
    start = order_rows[0]['day']
    history = [start + timedelta(days=i) for i in range((today-start).days)]
    if len(history) < 14 or sum(row['day'] >= start for row in order_rows) < 3:
        return report if observations else None
    series = defaultdict(dict)
    for row in order_rows:
        series['order_count'][row['day']] = row['orders']
        series['revenue'][row['day']] = row['revenue']
    visits = Booking.objects.filter(visit__state='CHECKED_IN', date__range=(start, today-timedelta(days=1)))
    visits = scope(visits, path='note', source=source)
    visits = visits.values('date').annotate(guests=Sum('guests'))
    for row in visits:
        series['recorded_guests'][row['date']] = row['guests']
    items = OrderItem.objects.filter(order__invoice__in=invoices).exclude(
        kitchen_status='CANCELLED',
    )
    for row in items.annotate(day=TruncDate('order__invoice__paid_at')).values('day', 'menu_item_id').annotate(portions=Sum('quantity')):
        series[f'menu_{row["menu_item_id"]}'][row['day']] = row['portions']
        portions = series['portion_count']
        portions[row['day']] = portions.get(row['day'], 0) + row['portions']
    # Combo selections are already expanded into physical portions on OrderItem.
    # Toppings are price/selection snapshots; they have no ingredient recipe in this schema.
    report['combo_portions'] = items.filter(extras__has_key='combo').aggregate(total=Sum('quantity'))['total'] or 0
    report['topping_portions'] = items.filter(extras__has_key='toppings').exclude(extras__toppings=[]).aggregate(total=Sum('quantity'))['total'] or 0
    dates = [today + timedelta(days=i) for i in range(1, days + 1)]
    samples = {key: [float(observed.get(day, 0)) for day in history] for key, observed in series.items()}
    from .demand_models import load_training
    from .demand_v2 import load_snapshot
    snapshot = None if training else load_snapshot(source, history, samples, dates)
    legacy = None if training or snapshot else load_training(source, history, samples)
    if source == 'real' and legacy and legacy['needs_retraining']:
        legacy = None
    saved = snapshot or legacy
    report['serving_method'] = ('V2 · theo từng chỉ số' if snapshot else
                                f"V1 · {legacy['method']}" if legacy else 'Trung bình theo thứ')
    predictions = {}
    available_items = set(MenuItem.objects.filter(is_available=True, category__is_active=True)
                          .values_list('pk', flat=True))
    for key, observed in series.items():
        if key.startswith('menu_') and int(key[5:]) not in available_items:
            continue
        by_weekday = {
            weekday: mean(float(observed.get(day, 0)) for day in history if day.weekday() == weekday)
            for weekday in range(7)
        }
        if legacy and key in legacy['weekday_predictions']:
            by_weekday = legacy['weekday_predictions'][key]
        if snapshot and key in snapshot['curves']:
            predictions[key] = [point.copy() for point in snapshot['curves'][key][1:days+1]]
        else:
            base = mean(by_weekday.values()) if isinstance(by_weekday, dict) else mean(by_weekday)
            predictions[key] = []
            for day in dates:
                point = by_weekday[day.weekday()]
                predictions[key].append({'date': day.isoformat(), 'predicted': point, 'base': base,
                                         'raw': point, 'floor_adjustment': 0,
                                         'impacts': [{'name': 'Ảnh hưởng của thứ trong tuần', 'amount': point-base}]})
    if 'portion_count' in predictions:
        dish_curves = [curve for key, curve in predictions.items() if key.startswith('menu_')]
        for index, point in enumerate(predictions['portion_count']):
            parts = [curve[index] for curve in dish_curves]
            point['predicted'] = sum(part['predicted'] for part in parts)
            if parts:
                impacts = defaultdict(float)
                for part in parts:
                    for impact in part['impacts']:
                        impacts[impact['name']] += impact['amount']
                point.update(base=sum(part['base'] for part in parts), raw=sum(part['raw'] for part in parts),
                             impacts=[{'name': name, 'amount': amount} for name,amount in impacts.items()],
                             floor_adjustment=sum(part['floor_adjustment'] for part in parts))
    modeled = snapshot['curves'] if snapshot else legacy['weekday_predictions'] if legacy else {}
    from .launch_demand import launch_demand
    estimates = {} if training else launch_demand(
        source=source, today=today, history=history, samples=samples, predictions=predictions,
    )
    return {**report, 'series': predictions, 'history_days': len(history), 'start': start, 'days': days,
            'launch_estimates': estimates,
            'model': saved, 'v2': bool(snapshot), 'fallback_series': sum(key not in modeled for key in predictions),
            **({'samples': samples, 'dates': history} if training else {}),
            'history': [{'date': day, 'orders': series['order_count'].get(day, 0),
                         'revenue': series['revenue'].get(day, 0),
                         'portions': series['portion_count'].get(day, 0)} for day in history],
            'dish_history': [{'date': day, 'portions': series.get(f'menu_{detail_item}', {}).get(day, 0)}
                             for day in history] if detail_item is not None else [],
            'dish_recent_averages': {
                key: mean(observed.get(day, 0) for day in history[-days:])
                for key, observed in series.items() if key.startswith('menu_')
            },
            'orders_per_day': mean(float(series['order_count'].get(day, 0)) for day in history),
            'portions_per_day': mean(float(series['portion_count'].get(day, 0)) for day in history)}
