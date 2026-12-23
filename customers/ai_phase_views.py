from datetime import date, timedelta
from decimal import Decimal
from .ai.face.runtime import face_api
import json
from collections import Counter
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError,PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render,redirect,get_object_or_404
from django.views.decorators.http import require_POST
from django.views.decorators.http import require_GET
from django.utils import timezone
from .rbac import role_required,get_role
from .models import Employee,FaceProfile,FaceAudit,FaceEmbedding,AIConversation,AIMessage,IngredientSupplyPolicy,Ingredient,Supplier,WorkSchedule
from .ai.artifacts import latest,read_json

def planning_source(request):
    from .report_service import management_report_source

    configured = management_report_source(request)
    return ('real' if request.GET.get('scope') == 'operational' else configured), configured != 'real'


def metadata(kind):
    try: return read_json(latest(kind)/'metadata.json')
    except (ValueError,FileNotFoundError): return None


@role_required('ADMIN','MANAGER')
def dashboard(request):
    return redirect('admin_home')

@role_required('ADMIN','MANAGER')
def forecast(request):
    from .ai.operational_forecast import operational_forecast
    from .ai.planning_presentation import METRICS, WEEKDAYS, chart_data, dish_page, explain, portion_plan, waterfall, whole
    from .menu_service import serialize_item
    from django.utils.dateparse import parse_datetime
    from .models import MenuItem, RecipeIngredient

    source, research_available = planning_source(request)
    selected_days = request.GET.get('days', '7')
    days = int(selected_days) if selected_days in ('7', '14', '30') else 7
    item_key = request.GET.get('dish', '')
    selected_item = int(item_key) if item_key.isascii() and item_key.isdecimal() and len(item_key) <= 18 else None
    report = operational_forecast(days, source, observations=True, detail_item=selected_item)
    series = report['series']
    daily = []
    dishes = []
    totals = {}
    peak = None
    if series:
        for index, row in enumerate(series['order_count']):
            daily.append({'date': date.fromisoformat(row['date']), 'orders': row['predicted'],
                          'portions': series.get('portion_count', [{'predicted': 0}] * days)[index]['predicted'],
                          'revenue': series['revenue'][index]['predicted']})
        totals = {key: sum(row[key] for row in daily) for key in ('orders', 'portions', 'revenue')}
        peak = max(daily, key=lambda row: (row['orders'], row['portions'], row['revenue']))
        quantities = {int(key[5:]): points for key, points in series.items() if key.startswith('menu_')}
        for item in MenuItem.objects.filter(pk__in=quantities).select_related('category'):
            points = quantities[item.pk]
            busiest = max(points, key=lambda point: point['predicted'])
            dishes.append({'pk': item.pk, 'name': item.name, 'active': item.is_available and item.category.is_active,
                           'category_key': item.category.slug, 'peak_index': points.index(busiest),
                           'recent_average': report['dish_recent_averages'][f'menu_{item.pk}'],
                           'total': sum(point['predicted'] for point in points),
                           'peak': date.fromisoformat(busiest['date']), 'peak_quantity': busiest['predicted'],
                           'daily': [point['predicted'] for point in points],
                           'image': serialize_item(item)['image'], 'category': item.category.name,
                           'average': sum(point['predicted'] for point in points) / days})
        dishes.sort(key=lambda dish: (-dish['total'], dish['name']))
    portion_plan(dishes, days)
    for index, row in enumerate(daily):
        row['weekday'] = WEEKDAYS[row['date'].weekday()]
        row['plan'] = sum(dish['plan'][index] for dish in dishes)
        row['whole_orders'] = whole(row['orders'])
        row['whole_revenue'] = whole(row['revenue'])
    explain_day = request.GET.get('day', '')
    day_index = next((i for i, row in enumerate(daily) if row['date'].isoformat() == explain_day), None)
    if daily:
        totals.update(plan=sum(row['plan'] for row in daily),
                      whole_orders=whole(totals['orders']), whole_revenue=whole(totals['revenue']))
    page, category, sort = dish_page(dishes, request.GET)
    metric = request.GET.get('metric', 'revenue')
    if metric not in METRICS:
        metric = 'revenue'
    selected = next((dish.copy() for dish in dishes if dish['pk'] == selected_item), None)
    tabs = {'daily': 'Kế hoạch theo ngày', 'dishes': 'Kế hoạch món ăn',
            'priority': 'Món ưu tiên'}
    tab = request.GET.get('tab', 'dishes' if selected else 'daily')
    if tab not in tabs:
        tab = 'daily'
    filter_query = request.GET.copy()
    for key in ('dish', 'day', 'page', 'source'):
        filter_query.pop(key, None)
    filter_query['tab'], filter_query['metric'], filter_query['days'] = tab, metric, str(days)
    detail_query = filter_query.copy()
    detail_query['page'] = page.number
    peak_analysis_url = None
    if peak:
        peak_query = detail_query.copy()
        peak_query['metric'] = 'orders'
        peak_query['day'] = peak['date'].isoformat()
        peak_analysis_url = '?' + peak_query.urlencode()

    def dashboard_links(key, options, current):
        links = []
        for value, label in options:
            query = filter_query.copy()
            query[key] = str(value)
            links.append({'label': label, 'url': '?' + query.urlencode(), 'active': value == current})
        return links
    insight = explain(report['history'], daily, peak) if daily else None
    growth = max(dishes, key=lambda dish: dish['average'] - dish['recent_average'], default=None)
    if growth:
        growth['increase'] = growth['average'] - growth['recent_average']
    dish_chart = None
    if selected:
        selected['ingredients'] = [
            {'line': line, 'amount': line.quantity_required * Decimal(selected['plan_total'])}
            for line in RecipeIngredient.objects.filter(menu_item_id=selected_item).select_related('ingredient')
        ]
        selected['timeline'] = [
            {'date': row['date'], 'expected': whole(expected), 'plan': plan}
            for row, expected, plan in zip(daily, selected['daily'], selected['plan'], strict=True)
        ]
        selected['history_total'] = sum(row['portions'] for row in report['dish_history'])
        selected['history_average'] = selected['history_total'] / len(report['dish_history'])
        selected['historical_peak_day'] = sum(row['portions'] for row in report['dish_history']
                                             if row['date'].weekday() == selected['peak'].weekday())
        selected['historical_peer_days'] = sum(row['date'].weekday() == selected['peak'].weekday()
                                              for row in report['dish_history'])
        dish_chart = chart_data(
            [{**row, 'predicted': False} for row in report['dish_history'][-14:]]
            + [{**row, 'portions': row['plan'], 'predicted': True} for row in selected['timeline']], 'portions',
        )
    tomorrow = timezone.localdate() + timedelta(days=1)
    top_dishes = sorted((dish.copy() for dish in dishes if dish['active'] and dish['plan_total'] > 0),
                        key=lambda dish: (-dish['plan_total'], -dish['total'], dish['pk']))[:5]
    if top_dishes:
        top = top_dishes[0]
        top['supplies'] = [
            {'ingredient': line.ingredient, 'amount': line.quantity_required * Decimal(top['plan_total'])}
            for line in RecipeIngredient.objects.filter(menu_item_id=top['pk']).select_related('ingredient')
            .order_by('ingredient__name')[:3]
        ]
    chart = chart_data([{**point, 'predicted': False} for point in report.get('history', [])[-14:]]
                       + [{**point, 'predicted': True} for point in daily], metric, business=True)
    for graph in (chart, dish_chart):
        if not graph:
            continue
        for point in graph['points']:
            params = detail_query.copy()
            params['day'] = point['date'].isoformat()
            if graph is dish_chart and selected:
                params['dish'] = selected['pk']
            point['url'] = '?' + params.urlencode()
    analysis = None
    kpi_explanation = {}
    for key in ('revenue', 'order_count', 'portion_count'):
        points = series.get(key, [])
        if points and all('base' in point for point in points):
            terms = Counter()
            for point in points:
                for term in point['impacts']:
                    terms[term['name']] += term['amount']
            kpi_explanation[key] = {'base': sum(point['base'] for point in points),
                                    'terms': sorted(terms.items(), key=lambda term: -abs(term[1])),
                                    'floor': sum(point['floor_adjustment'] for point in points)}
    observed = report.get('dish_history' if selected else 'history', [])
    historical_day = next((row for row in observed[-14:] if row['date'].isoformat() == explain_day), None)
    if day_index is not None or historical_day:
        day = daily[day_index] if day_index is not None else historical_day
        metric_key = {'revenue': 'revenue', 'orders': 'order_count', 'portions': 'portion_count'}[metric]
        if selected:
            metric_key = f"menu_{selected['pk']}"
        key = 'portions' if selected else metric
        result = series[metric_key][day_index] if day_index is not None else {'predicted': historical_day[key]}
        peers = [float(row[key]) for row in observed if row['date'].weekday() == day['date'].weekday()]
        past = next((row[key] for row in observed if row['date'] == day['date'] - timedelta(days=7)), None)
        impacts = result.get('impacts', [])
        maximum = max((abs(item['amount']) for item in impacts), default=0)
        average = sum(point['predicted'] for point in series[metric_key]) / days
        method_key = 'portion_count' if selected else metric_key
        methods = (report.get('model') or {}).get('methods', {})
        analysis = {'day': day, 'result': result, 'metric': 'Số phần món' if selected else METRICS[metric][0],
                    'unit': 'phần' if selected else METRICS[metric][1],
                    'historical': historical_day is not None, 'waterfall': waterfall(result),
                    'method': methods.get(method_key, report['serving_method']),
                    'difference': float(result['predicted']) - average,
                    'planned': selected['timeline'][day_index]['plan'] if selected and day_index is not None else None,
                    'peers': sum(peers) / len(peers) if peers else None, 'prior_week': past,
                    'average': average,
                    'ties': [date.fromisoformat(point['date']) for point in series[metric_key]
                             if day_index is not None and point['date'] != explain_day and point['predicted'] == result['predicted']],
                    'bars': [{**item, 'width': round(100*abs(item['amount'])/maximum) if maximum else 0}
                             for item in impacts]}
    return render(request, 'admin/ai/forecast.html', {
        'admin_page': 'ai-forecast', 'operational': report, 'daily': daily, 'totals': totals,
        'peak': peak, 'peak_analysis_url': peak_analysis_url, 'dishes': dishes, 'top_dishes': top_dishes,
        'launch_estimates': [{**estimate, 'portions': whole(sum(point['predicted'] for point in estimate['curve']))}
                             for estimate in report.get('launch_estimates', {}).values()],
        'period_start': tomorrow, 'period_end': tomorrow + timedelta(days=days - 1),
        'average_orders': totals['orders'] / days if daily else None,
        'peak_above_average': (peak['orders'] - totals['orders'] / days) if daily else None,
        'dish_columns': len(daily) + 4,
        'source': source, 'research_available': research_available, 'selected_days': str(days), 'model': report.get('model'),
        'model_updated': parse_datetime(report['model']['trained_at']) if report.get('model') else None,
        'chart': chart, 'analysis': analysis, 'v2': report.get('v2'), 'kpi_explanation': kpi_explanation,
        'insight': insight, 'growth': growth, 'metric': metric, 'metrics': METRICS, 'dish_page': page, 'category': category,
        'sort': sort, 'selected_dish': selected, 'dish_chart': dish_chart,
        'filter_query': filter_query.urlencode(), 'detail_query': detail_query.urlencode(),
        'tab': tab, 'tab_links': dashboard_links('tab', tabs.items(), tab),
        'period_links': dashboard_links('days', ((n, f'{n} ngày') for n in (7, 14, 30)), days),
        'metric_links': dashboard_links('metric', ((key, value[0]) for key, value in METRICS.items()), metric),
        'plan_average': whole(totals['plan'] / days) if daily else None,
        'categories': sorted({(dish['category_key'], dish['category']) for dish in dishes}, key=lambda pair: pair[1]),
    })


@role_required('ADMIN','MANAGER')
def inventory(request):
    from django.core.paginator import Paginator
    from .ai.inventory_ai_service import warehouse_forecast
    def option(name, allowed, default):
        value = request.GET.get(name, str(default))
        return int(value) if value in {str(number) for number in allowed} else default

    days = option('days', (3, 7, 14, 15, 30), 7)
    safety = option('safety', (3, 5, 7), 3)
    increase = option('increase', (-20, -10, 0, 10, 20), 0)
    source, research_available = planning_source(request)
    plan_dishes = ()
    plan = None
    if source == 'real':
        from .models import MenuItem

        plan_dishes = list(MenuItem.objects.filter(
            is_available=True, category__is_active=True, recipe_lines__isnull=False,
        ).distinct().order_by('name').values('id', 'name'))
        plan_id, plan_count = request.GET.get('plan_dish', ''), request.GET.get('plan_daily', '')
        if (plan_count.isascii() and plan_count.isdecimal() and len(plan_count) <= 4
                and 1 <= int(plan_count) <= 1000):
            plan_dish = next((dish for dish in plan_dishes if str(dish['id']) == plan_id), None)
            if plan_dish:
                plan = (plan_dish, int(plan_count))
    rows, forecast, missing_recipes = warehouse_forecast(
        days=days, safety_days=safety, demand_increase=increase, source=source,
        additional_plan=(plan[0]['id'], plan[1]) if plan else None,
    )
    rows = [row for row in rows if row['ingredient'].is_active or request.GET.get('inactive') == '1']
    from .ai.inventory_ai_service import STOCK_LABELS

    distribution = Counter(row['stock_state'] for row in rows)
    risk_labels = {'EMPTY': 'Đã hết hàng', 'CRITICAL': 'Thiếu hoặc vừa đủ cho đơn đã nhận',
                   'LEAD': 'Có thể hết trước khi hàng về', 'SOON': 'Có thể hết trong kỳ',
                   'LOW': 'Dưới tồn tối thiểu', 'PURCHASE': 'Cần nhập thêm', 'EXCESS': 'Cao hơn mức khuyến nghị',
                   'UNLINKED': 'Chưa liên kết công thức', 'UNKNOWN': 'Chưa đủ lịch sử tiêu thụ',
                   'NO_DEMAND': 'Không phát sinh nhu cầu', 'NORMAL': 'Đủ dùng'}
    for row in rows:
        row['risk_label'] = risk_labels[row['risk']]
    summary = {'total': len(rows), 'empty': sum(row['risk'] == 'EMPTY' for row in rows),
               'soon': sum(row['risk'] in ('SOON', 'LEAD', 'CRITICAL') for row in rows),
               'low': sum(row['below_minimum'] for row in rows),
               'purchase': sum(bool(row['recommended_purchase']) for row in rows),
               'unknown': sum(not row['covered'] for row in rows)}
    selected = next((row for row in rows if str(row['ingredient'].pk) == request.GET.get('ingredient')), None)
    today = timezone.localdate()
    query = request.GET.copy()
    query.pop('ingredient', None)
    query.pop('source', None)
    query.pop('page', None)
    search = request.GET.get('q', '').strip().casefold()
    risk = request.GET.get('risk', '')
    ingredient_groups = sorted({row['order_policy']['group'] for row in rows if row['order_policy']['group']})
    ingredient_group = request.GET.get('group', '')
    shown = [row for row in rows if search in row['ingredient'].name.casefold()
             and (not ingredient_group or ingredient_group == row['order_policy']['group'])
             and (not risk or risk == row['risk'] or risk == row['stock_state']
                  or (risk == 'history' and row['recipes'] and not row['covered']))]
    sort = request.GET.get('sort', 'risk')
    if sort == 'name':
        shown.sort(key=lambda row: row['ingredient'].name.casefold())
    elif sort == 'stockout':
        shown.sort(key=lambda row: row['stockout_date'] or date.max)
    else:
        sort = 'risk'
    priority = [row for row in rows if row['recommended_purchase']][:5]
    excess = sorted((row for row in rows if row['excess_stock']),
                    key=lambda row: (row['days_left'] is not None, row['days_left'] or 0), reverse=True)
    unlinked = [row for row in rows if not row['recipes']]
    tabs = {'overview': 'Tổng quan kho', 'purchase': 'Cần nhập hàng',
            'excess': 'Tồn vượt mức', 'recipes': 'Thiếu công thức'}
    tab = request.GET.get('tab', 'overview')
    if tab not in tabs:
        tab = 'overview'
    tab_rows = {
        'overview': shown,
        'purchase': [row for row in shown if row['recommended_purchase']],
        'excess': [row for row in shown if row['excess_stock']],
        'recipes': [row for row in shown if not row['recipes']],
    }
    page = Paginator(tab_rows[tab], 10).get_page(request.GET.get('page'))
    query['tab'], query['days'] = tab, str(days)
    detail_query = query.copy()
    detail_query['page'] = page.number

    def links(key, options, current):
        result = []
        for value, label in options:
            params = query.copy()
            params[key] = str(value)
            result.append({'label': label, 'url': '?' + params.urlencode(), 'active': value == current})
        return result

    groups = [(code, label, distribution[code]) for code, label in STOCK_LABELS.items() if code != 'invalid']
    scenario_query = query.copy()
    scenario_query.pop('increase', None)
    scenario_query.pop('safety', None)
    scenario_query.pop('plan_dish', None)
    scenario_query.pop('plan_daily', None)
    tab_links = links('tab', tabs.items(), tab)
    for link, count in zip(tab_links, (len(rows), summary['purchase'], len(excess), len(unlinked))):
        link['count'] = count
    return render(request, 'admin/ai/inventory.html', {
        'admin_page': 'ai-inventory', 'rows': page, 'stock_page': page, 'summary': summary,
        'tab': tab, 'tab_links': tab_links, 'detail_query': detail_query.urlencode(),
        'period_links': links('days', ((n, f'{n} ngày') for n in (3, 7, 15)), days),
        'stock_groups': [{'code': code, 'label': label, 'count': count} for code, label, count in groups],
        'distribution': [{'code': code, 'label': label} for code, label in
                         STOCK_LABELS.items() if code != 'invalid'],
        'source': source, 'research_available': research_available, 'risk': risk, 'sort': sort, 'priority': priority,
        'plan_dishes': plan_dishes, 'plan_dish': plan[0] if plan else None, 'plan_daily': plan[1] if plan else None,
        'plan_total': plan[1] * days if plan else None,
        'excess': excess, 'unlinked': unlinked,
        'period_start': today + timedelta(days=1), 'period_end': today + timedelta(days=days),
        'selected': selected, 'forecast': forecast, 'missing_recipes': missing_recipes,
        'suppliers': Supplier.objects.filter(is_active=True), 'query': query.urlencode(),
        'selected_days': str(days), 'selected_safety': str(safety), 'selected_increase': str(increase),
        'ingredient_groups': ingredient_groups, 'ingredient_group': ingredient_group,
        'scenario_query': scenario_query.urlencode(),
    })


@role_required('ADMIN','MANAGER')
@require_POST
def supply_policy(request):
    from django.urls import reverse
    from .rbac import has_capability
    if not has_capability(request.user,'customers.change_ingredient'): raise PermissionDenied
    try:
        ingredient=get_object_or_404(Ingredient,pk=int(request.POST['ingredient']))
        supplier=get_object_or_404(Supplier,pk=int(request.POST['supplier']),is_active=True) if request.POST.get('supplier') else None
        policy=IngredientSupplyPolicy.objects.filter(ingredient=ingredient).first() or IngredientSupplyPolicy(ingredient=ingredient)
        policy.supplier=supplier; policy.lead_time_days=int(request.POST['lead']); policy.safety_days=int(request.POST['safety']); policy.full_clean(); policy.save()
    except (ValueError,KeyError,ValidationError) as exc: return JsonResponse({'error':str(exc)},status=400)
    return redirect(f'{reverse("ai_inventory")}?ingredient={ingredient.pk}#ingredient-detail')

@role_required('ADMIN','MANAGER')
def faces(request):
    from .ai.face.face_enrollment_service import require_management
    require_management(request.user)
    from django.db.models import Max
    from .employee_identity import operational_employees,account_audit
    from .ai.face.policy import effective_threshold
    employees=list(operational_employees().select_related('position','user','face_profile').prefetch_related('face_profile__samples').annotate(last_verification=Max('faceaudit__created_at')))
    for employee in employees:
        if hasattr(employee,'face_profile'): employee.face_threshold,employee.threshold_type=effective_threshold(employee.face_profile)
    accounts=[a for a in account_audit()['accounts'] if a['active'] and a['role'] in ('ADMIN','MANAGER','STAFF') and not a['seed_account'] and (not a['employee_code'] or a['employee_code'].upper().startswith('DEMO-'))]
    audits = FaceAudit.objects.filter(employee__in=operational_employees(),
                                     action__in=['in', 'out', 'IN', 'OUT'])
    return render(request, 'admin/ai/faces.html', {'admin_page': 'ai-faces', 'employees': employees,
        'link_accounts': accounts, 'audits': audits.select_related('employee').order_by('-created_at')[:30]})

def payload(request):
    if len(request.body)>35*1024*1024: raise ValidationError('Yêu cầu quá lớn.')
    try: data=json.loads(request.body)
    except (ValueError,UnicodeDecodeError): raise ValidationError('JSON không hợp lệ.')
    if not isinstance(data,dict): raise ValidationError('JSON phải là object.')
    return data

@face_api

@role_required('ADMIN','MANAGER')
@require_POST
def enrollment(request,pk):
    from .ai.face.face_enrollment_service import enroll
    from .employee_identity import operational_employees
    from django.shortcuts import get_object_or_404
    get_object_or_404(operational_employees(),pk=pk)
    try:
        data=payload(request)
        if data.get('consent') is not True: raise ValidationError('Cần xác nhận consent của người được đăng ký.')
        profile=enroll(pk,data.get('frames'),request.user)
    except (ValidationError,ValueError) as exc: return JsonResponse({'error':str(exc)},status=400)
    from .ai.face.policy import effective_threshold
    threshold,kind=effective_threshold(profile)
    return JsonResponse({'samples':profile.samples.count(),'threshold':threshold,'threshold_type':kind,'message':'Đã đăng ký. Ngưỡng tạm thời — chưa hiệu chỉnh bằng dữ liệu validation thật.'})

@face_api

@role_required('ADMIN','MANAGER','STAFF')
@require_POST
def face_quality(request, *, self_service=False):
    from .ai.face.face_enrollment_service import require_management
    from .ai.face.facenet_service import engine
    if self_service:
        from .employee_identity import operational_employees
        from django.shortcuts import get_object_or_404
        get_object_or_404(operational_employees(),user=request.user)
    else: require_management(request.user)
    try:
        _,quality,_=engine().process(payload(request).get('frame'))
    except ValidationError as exc:
        return JsonResponse({'error':' '.join(exc.messages)},status=400)
    except ValueError as exc:
        return JsonResponse({'error':str(exc)},status=400)
    return JsonResponse({'accepted':True,'quality':quality})

@role_required('ADMIN','MANAGER')
@require_POST
def face_delete(request,pk):
    from .ai.face.face_enrollment_service import require_management
    from .employee_identity import operational_employees
    from django.shortcuts import get_object_or_404
    require_management(request.user); employee=get_object_or_404(operational_employees(),pk=pk); FaceProfile.objects.filter(employee=employee).delete()
    return redirect('ai_faces')

@role_required('STAFF','ADMIN','MANAGER')
def face_attendance(request):
    from .face_attendance_views import public_config
    from django.conf import settings
    from .attendance_status import attendance_context
    from .models import Attendance
    state=attendance_context(request.user)
    state['attendance_day'] = timezone.localdate()
    state['recent_attendance'] = Attendance.objects.filter(
        employee__user=request.user).order_by('-work_date', '-pk')[:10]
    config=public_config(); config['require_liveness']=settings.FACEID_REQUIRE_LIVENESS
    response=render(request,'customer/ai/face_attendance.html',{
        **state, 'personal_base': 'staff/base.html', 'attendance_config': config,
        'require_liveness': settings.FACEID_REQUIRE_LIVENESS,
    })
    response['Cache-Control']='no-store, private'
    return response

@face_api

@role_required('STAFF','ADMIN','MANAGER')
@require_POST
def challenge(request):
    from .ai.face.liveness_service import issue
    from django.conf import settings
    return JsonResponse(issue(request.user,require_liveness=settings.FACEID_REQUIRE_LIVENESS))

def verify(request):
    # The canonical view owns auth, method and inference capacity guards.
    # Wrapping it twice would make this request compete with itself (429).
    from .face_attendance_views import attendance
    return attendance(request)

def chat_page(request):
    return render(request,'customer/ai/chat.html',{})


def chat_dishes(ids, reasons=None):
    from django.urls import reverse
    from .ai.chatbot.tool_registry import active_menu
    from .menu_service import serialize_item

    from .ai.hybrid_service import stock_capacity
    items = active_menu().prefetch_related('recipe_lines__ingredient').in_bulk(ids)
    cards = []
    for pk in ids:
        if pk in items:
            item = items[pk]
            capacity = stock_capacity(item)
            if capacity == 0:
                continue
            data = serialize_item(item, capacity=capacity)
            cards.append({key: data[key] for key in ('id','name','image','price_display','description')} | {
                'url': reverse('customer_food_detail', args=[pk]),
                'add_url': reverse('update_cart', args=[pk]),
                'stock_label': 'Chưa xác minh tồn kho' if capacity is None else f'Tồn theo công thức: {capacity} phần',
                'reason': (reasons or {}).get(pk, ''),
            })
    return cards


@require_GET
def chat_history(request):
    if not request.session.session_key:
        request.session.create()
    user=request.user if request.user.is_authenticated else None
    conversation=AIConversation.objects.filter(session_key=request.session.session_key or '',user=user).order_by('-pk').first()
    rows=list(conversation.messages.order_by('-pk')[:30]) if conversation else []
    results = []
    for row in reversed(rows):
        ids = [source['source_id'] for source in row.sources if source.get('source_type') == 'MENU_ITEM'
               and isinstance(source.get('source_id'), int)] if row.intent in ('MENU_SEARCH','MENU_RECOMMENDATION','MY_DISH_HISTORY') else []
        results.append({'question': row.question, 'answer': row.answer,
                        'created_at': row.created_at.isoformat(), 'dishes': chat_dishes(ids[:5]) if ids else []})
    response=JsonResponse({'messages': results})
    response['Cache-Control']='no-store';response['Vary']='Cookie'
    return response

@require_POST
def chat_message(request):
    from uuid import NAMESPACE_URL, UUID, uuid5

    from django.core.cache import cache
    from django.db import OperationalError

    from .ai.chatbot.assistant_service import respond
    from .business_service import lock_request

    try:
        data = payload(request)
        message = data.get('message')
        if not isinstance(message, str) or not 1 <= len(message.strip()) <= 2000:
            raise ValidationError('Tin nhắn phải từ 1 đến 2.000 ký tự.')
        key = str(UUID(str(data['request_id']))) if 'request_id' in data else None
        if not request.session.session_key:
            request.session.create()
        user = request.user if request.user.is_authenticated else None
        with transaction.atomic():
            session_key = request.session.session_key
            owner = uuid5(NAMESPACE_URL, f'smart-restaurant/chat/{session_key}/{getattr(user, "pk", None)}')
            lock_request('chat-conversation', owner)
            conversation = AIConversation.objects.filter(session_key=session_key, user=user).order_by('-pk').first()
            memory = conversation.memory if conversation else {}
            completed = memory.get('completed_requests', {})
            replay = completed.get(key) if key else None
            if replay:
                if AIMessage.objects.filter(pk=replay['message_id'], conversation=conversation, question=message).exists():
                    return JsonResponse(replay['result'])
                return JsonResponse({'error': 'Mã gửi đã dùng cho một tin nhắn khác.'}, status=409)

            minute = int(timezone.now().timestamp() / 60)
            rate_key = f'ai-chat:{owner}:{minute}'
            count = cache.get(rate_key, 0)
            if count >= 20:
                return JsonResponse({'error': 'Vui lòng chờ một phút trước khi gửi tiếp.'}, status=429)
            cache.set(rate_key, count + 1, timeout=65)

            result = respond(message, memory, request)
            if result['intent'] in ('MENU_SEARCH', 'MENU_RECOMMENDATION', 'MY_DISH_HISTORY'):
                result['dishes'] = chat_dishes(result.get('menu_ids', [])[:5],
                                               result.pop('recommendation_reasons', None))
                for dish in result['dishes']:
                    if 'quantities' in result:
                        dish['quantity'] = result['quantities'].get(str(dish['id']), 1)
            if not conversation:
                conversation = AIConversation.objects.create(session_key=session_key, user=user)
            entry = AIMessage.objects.create(conversation=conversation, question=message, answer=result['answer'],
                                             intent=result['intent'], tool=result.get('tool', ''),
                                             sources=result.get('sources', []))
            if key:
                from django.core.serializers.json import DjangoJSONEncoder
                completed[key] = {'message_id': entry.pk, 'result': json.loads(json.dumps(result, cls=DjangoJSONEncoder))}
                # Keep a recent retry window even if PostgreSQL JSONB reorders object keys.
                latest = sorted(completed.items(), key=lambda pair: pair[1]['message_id'])[-30:]
                memory['completed_requests'] = dict(latest)
            conversation.memory = memory
            conversation.save(update_fields=['memory'])
        return JsonResponse(result)
    except (ValueError, TypeError, ValidationError):
        return JsonResponse({'error': 'Tin nhắn hoặc mã yêu cầu không hợp lệ. Vui lòng kiểm tra và gửi lại.'}, status=400)
    except OperationalError:
        return JsonResponse({'error': 'Trợ lý đang gặp sự cố kết nối. Vui lòng bấm Thử lại.'}, status=503)
