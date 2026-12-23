from collections import defaultdict
from math import floor
from statistics import mean

from django.core.paginator import Paginator


WEEKDAYS = ('Thứ Hai', 'Thứ Ba', 'Thứ Tư', 'Thứ Năm', 'Thứ Sáu', 'Thứ Bảy', 'Chủ Nhật')
METRICS = {'revenue': ('Doanh thu', 'đ'), 'orders': ('Số đơn', 'đơn'), 'portions': ('Số phần món', 'phần')}


def whole(value):
    return floor(value + .5)


def portion_plan(dishes, count):
    """Keep daily totals and distribute each day's rounding remainder by portion share."""
    for dish in dishes:
        dish['plan'] = []
    for index in range(count):
        portions = [dish['daily'][index] for dish in dishes]
        units = [floor(quantity) for quantity in portions]
        ranked = sorted(range(len(dishes)), key=lambda i: (-(portions[i] - units[i]), dishes[i]['pk']))
        for i in ranked[:whole(sum(portions)) - sum(units)]:
            units[i] += 1
        for dish, quantity in zip(dishes, units, strict=True):
            dish['plan'].append(quantity)
    for dish in dishes:
        dish['plan_total'] = sum(dish['plan'])
        dish['plan_average'] = whole(dish['plan_total'] / count)
        dish['peak_plan'] = dish['plan'][dish['peak_index']]


def dish_page(dishes, query):
    category = query.get('category', '').strip()
    search = query.get('q', '').strip().casefold()
    sort = query.get('sort', 'total')
    shown = [dish for dish in dishes if search in dish['name'].casefold()
             and (not category or dish['category_key'] == category)]
    if sort == 'name':
        shown.sort(key=lambda dish: (dish['name'].casefold(), dish['pk']))
    elif sort == 'peak':
        shown.sort(key=lambda dish: (-dish['peak_plan'], -dish['plan_total'], dish['pk']))
    else:
        sort = 'total'
        shown.sort(key=lambda dish: (-dish['plan_total'], dish['name'].casefold(), dish['pk']))
    return Paginator(shown, 12).get_page(query.get('page')), category, sort


def chart_data(rows, metric, *, stock_unit=None, reserve=None, business=False):
    label, unit = ('Tồn kho', stock_unit) if stock_unit else METRICS[metric]
    if not rows:
        return None
    values = [float(row[metric]) for row in rows]
    ceiling = max(max(values), float(reserve or 0), 1)
    dx = 612 / max(1, len(rows) - 1)
    points = []
    for index, (row, value) in enumerate(zip(rows, values, strict=True)):
        points.append({
            'x': f'{66 + index * dx:.2f}', 'y': f'{174 - 140 * value / ceiling:.2f}',
            'raw_x': 66 + index * dx, 'date': row['date'],
            'value': row[metric] if business or stock_unit else whole(value),
            'predicted': row['predicted'],
            'tick': index in (0, len(rows)-1) or (index % max(1, len(rows)//5) == 0 and index < len(rows)-2),
        })
    past = [point for point in points if not point['predicted']]
    future = [point for point in points if point['predicted']]

    def path(group):
        return ' '.join(f"{point['x']},{point['y']}" for point in group)

    boundary = max(66, future[0]['raw_x'] - dx / 2) if future else 678
    return {
        'label': label, 'unit': unit, 'points': points,
        'past': path(past), 'future': path(past[-1:] + future) if future else '',
        'split_x': f'{boundary:.2f}', 'shade_width': f'{678 - boundary:.2f}',
        'ticks': [{'y': 174 - level * 35, 'value': round(ceiling * level / 4000000, 1)
                   if business and metric == 'revenue' else round(ceiling * level / 4, 2) if stock_unit
                   else whole(ceiling * level / 4)} for level in range(5)],
        'reserve_y': f'{174 - 140 * float(reserve) / ceiling:.2f}' if reserve is not None else None,
        'stock': bool(stock_unit),
        'business': business, 'million_axis': business and metric == 'revenue',
    }


def explain(history, daily, peak):
    by_weekday = defaultdict(list)
    for row in history:
        by_weekday[row['date'].weekday()].append(row['orders'])
    orders = mean(row['orders'] for row in daily)
    peers = by_weekday[peak['date'].weekday()]
    return {
        'weekday': WEEKDAYS[peak['date'].weekday()], 'historical_orders': mean(peers) if peers else None,
        'peer_days': len(peers), 'order_delta': peak['orders'] - orders,
        'tie_dates': [row['date'] for row in daily if row['orders'] == peak['orders'] and row != peak],
        'average_orders': orders, 'average_revenue': mean(row['revenue'] for row in daily),
        'historical_revenue': mean(row['revenue'] for row in history),
        'historical_portions': mean(row['portions'] for row in history),
        'high_revenue': max(daily, key=lambda row: row['revenue']),
        'low_revenue': min(daily, key=lambda row: row['revenue']),
    }


def waterfall(point):
    if 'base' not in point:
        return None
    level = point['base']
    steps = [('Mức cơ sở', 0, level, 'total')]
    changes = list(point['impacts'])
    if point['floor_adjustment']:
        changes.append({'name': 'Điều chỉnh không âm', 'amount': point['floor_adjustment']})
    for change in changes:
        next_level = level + change['amount']
        steps.append((change['name'], level, next_level, 'gain' if change['amount'] >= 0 else 'loss'))
        level = next_level
    steps.append(('Kết quả', 0, point['predicted'], 'total'))
    bottom = min(min(start, end) for _, start, end, _ in steps)
    top = max(max(start, end) for _, start, end, _ in steps)
    span = top - bottom or 1
    width = 530 / len(steps)

    def y(value):
        return 142 - (value-bottom)*118/span

    return {'zero': f'{y(0):.2f}', 'bars': [
        {'label': label, 'index': index+1, 'kind': kind,
         'x': f'{12+index*width:.2f}', 'width': f'{width*.75:.2f}',
         'y': f'{min(y(start),y(end)):.2f}', 'height': f'{max(1,abs(y(start)-y(end))):.2f}',
         'amount': end-start, 'level': end}
        for index,(label,start,end,kind) in enumerate(steps)
    ]}
