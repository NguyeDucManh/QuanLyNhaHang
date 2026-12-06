"""Weekday baseline from completed PostgreSQL service, using closed local days."""
from collections import defaultdict
from datetime import timedelta
from statistics import mean

from django.db.models import Count, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from customers.models import Booking, Order, OrderItem


def operational_forecast(days, source='real', *, observations=False):
    if days not in (7, 14, 30):
        raise ValueError('Chỉ hỗ trợ 7/14/30 ngày.')
    today = timezone.localdate()
    if source not in ('real', 'demo', 'combined'):
        raise ValueError('Nguồn dữ liệu không hợp lệ.')
    marker = {'note__startswith': Order.DEMO_TRANSACTION_PREFIX}
    orders = Order.objects.filter(status='COMPLETED', invoice__status='PAID',
                                  invoice__paid_at__date__lt=today)
    if source == 'real':
        orders = orders.exclude(**marker)
    elif source == 'demo':
        orders = orders.filter(**marker)
    report = {'source': source, 'orders': orders.count(), 'demo_orders': orders.filter(**marker).count(),
              'series': {}, 'updated_at': timezone.now()}
    order_rows = list(orders.annotate(day=TruncDate('invoice__paid_at')).values('day').annotate(
        orders=Count('pk'), revenue=Sum('invoice__total_amount'),
    ).order_by('day'))
    report['observed_days'] = len(order_rows)
    if len(order_rows) < 3:
        return report if observations else None
    start = max(order_rows[0]['day'], today - timedelta(days=56))
    history = [start + timedelta(days=i) for i in range((today-start).days)]
    if len(history) < 14 or sum(row['day'] >= start for row in order_rows) < 3:
        return report if observations else None
    series = defaultdict(dict)
    for row in order_rows:
        series['order_count'][row['day']] = row['orders']
        series['revenue'][row['day']] = row['revenue']
    visits = Booking.objects.filter(visit__state='CHECKED_IN', date__range=(start, today-timedelta(days=1)))
    if source == 'real':
        visits = visits.exclude(**marker)
    elif source == 'demo':
        visits = visits.filter(**marker)
    visits = visits.values('date').annotate(guests=Sum('guests'))
    for row in visits:
        series['recorded_guests'][row['date']] = row['guests']
    items = OrderItem.objects.filter(order__in=orders, order__invoice__paid_at__date__gte=start).exclude(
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
    dates = [today + timedelta(days=i) for i in range(days)]
    predictions = {}
    for key, observed in series.items():
        by_weekday = {
            weekday: mean(float(observed.get(day, 0)) for day in history if day.weekday() == weekday)
            for weekday in range(7)
        }
        predictions[key] = [{'date': day.isoformat(), 'predicted': by_weekday[day.weekday()]} for day in dates]
    return {**report, 'series': predictions, 'history_days': len(history), 'start': start, 'days': days,
            'history': [{'date': day, 'orders': series['order_count'].get(day, 0)} for day in history],
            'orders_per_day': mean(float(series['order_count'].get(day, 0)) for day in history),
            'portions_per_day': mean(float(series['portion_count'].get(day, 0)) for day in history)}
