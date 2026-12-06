from datetime import date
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

def metadata(kind):
    try: return read_json(latest(kind)/'metadata.json')
    except (ValueError,FileNotFoundError): return None


@role_required('ADMIN','MANAGER')
def dashboard(request):
    recommendation=metadata('recommendation'); forecast=metadata('forecast'); chatbot=metadata('chatbot'); evaluation=metadata('evaluation')
    return render(request,'admin/ai/dashboard.html',{'admin_page':'ai-dashboard','employee_total':Employee.objects.filter(is_active=True).count(),'recommendation':recommendation,'forecast':forecast,'chatbot':chatbot,'evaluation':evaluation,'profiles':FaceProfile.objects.count(),'embeddings':FaceEmbedding.objects.count(),'calibrated':FaceProfile.objects.filter(threshold__isnull=False).count(),'audits':dict(Counter(FaceAudit.objects.values_list('success',flat=True)))})

@role_required('ADMIN','MANAGER')
def forecast(request):
    from .ai.operational_forecast import demand_backtest, operational_forecast
    from .models import MenuItem

    source = request.GET.get('source', 'real')
    if source not in ('real', 'demo', 'combined'):
        source = 'real'
    selected_days = request.GET.get('days', '7')
    days = int(selected_days) if selected_days in ('7', '14', '30') else 7
    report = operational_forecast(days, source, observations=True)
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
            dishes.append({'name': item.name, 'active': item.is_available and item.category.is_active,
                           'total': sum(point['predicted'] for point in points),
                           'peak': date.fromisoformat(busiest['date']), 'peak_quantity': busiest['predicted'],
                           'daily': [point['predicted'] for point in points]})
        dishes.sort(key=lambda dish: (-dish['total'], dish['name']))
    return render(request, 'admin/ai/forecast.html', {
        'admin_page': 'ai-forecast', 'operational': report, 'daily': daily, 'totals': totals,
        'peak': peak, 'dishes': dishes, 'top_dishes': [dish for dish in dishes if dish['active']][:5],
        'source': source, 'selected_days': str(days), 'metrics': demand_backtest(report.get('history', [])),
    })


@role_required('ADMIN','MANAGER')
def inventory(request):
    from .ai.inventory_ai_service import warehouse_forecast

    def option(name, allowed, default):
        value = request.GET.get(name, str(default))
        return int(value) if value in {str(number) for number in allowed} else default

    days = option('days', (7, 14, 30), 7)
    safety = option('safety', (3, 5, 7), 3)
    increase = option('increase', (0, 10, 20), 0)
    rows, forecast, missing_recipes = warehouse_forecast(days=days, safety_days=safety, demand_increase=increase)
    summary = {'total': len(rows), 'empty': sum(row['risk'] == 'EMPTY' for row in rows),
               'soon': sum(row['risk'] in ('SOON', 'CRITICAL') for row in rows),
               'low': sum(row['below_minimum'] for row in rows),
               'purchase': sum(row['recommended_purchase'] > 0 for row in rows),
               'unknown': sum(not row['covered'] for row in rows)}
    selected = next((row for row in rows if str(row['ingredient'].pk) == request.GET.get('ingredient')), None)
    chart = []
    if selected:
        chart = [{'day': index, 'stock': value} for index, value in enumerate(selected['remaining'])]
    query = request.GET.copy()
    query.pop('ingredient', None)
    query.pop('source', None)
    return render(request, 'admin/ai/inventory.html', {
        'admin_page': 'ai-inventory', 'rows': rows, 'summary': summary,
        'selected': selected, 'chart': chart, 'forecast': forecast, 'missing_recipes': missing_recipes,
        'suppliers': Supplier.objects.filter(is_active=True), 'query': query.urlencode(),
        'selected_days': str(days), 'selected_safety': str(safety), 'selected_increase': str(increase),
        'source_ignored': request.GET.get('source') not in (None, '', 'real'),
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
    return render(request,'admin/ai/faces.html',{'admin_page':'ai-faces','employees':employees,'link_accounts':accounts,'audits':FaceAudit.objects.filter(employee__in=operational_employees()).select_related('employee').order_by('-created_at')[:30]})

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
def face_quality(request):
    from .ai.face.face_enrollment_service import require_management
    from .ai.face.facenet_service import engine
    if get_role(request.user)=='STAFF':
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
    from .employee_identity import operational_employees
    from .ai.face.policy import effective_threshold
    from django.conf import settings
    from .attendance_status import attendance_context
    state=attendance_context(request.user)
    config=public_config(); config['require_liveness']=settings.FACEID_REQUIRE_LIVENESS
    response=render(request,'customer/ai/face_attendance.html',{**state,'attendance_config':config,'require_liveness':settings.FACEID_REQUIRE_LIVENESS})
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
            data = serialize_item(item)
            cards.append({key: data[key] for key in ('id','name','image','price_display','description')} | {
                'url': reverse('customer_food_detail', args=[pk]),
                'add_url': reverse('update_cart', args=[pk]),
                'stock_label': 'Chưa xác minh tồn kho' if capacity is None else f'Tồn theo công thức: {capacity} phần',
                'reason': (reasons or {}).get(pk, ''),
            })
    return cards


@require_GET
def chat_history(request):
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
    from .ai.chatbot.assistant_service import respond
    from django.core.cache import cache
    if not request.session.session_key: request.session.create()
    now=int(timezone.now().timestamp()/60); rate_key=f'ai-chat:{request.session.session_key}:{now}'
    count=cache.get(rate_key,0)
    if count>=20: return JsonResponse({'error':'Vui lòng chờ một phút trước khi gửi tiếp.'},status=429)
    cache.set(rate_key,count+1,timeout=65)
    try:
        data=payload(request)
        with transaction.atomic():
            user=request.user if request.user.is_authenticated else None
            qs=AIConversation.objects.select_for_update().filter(session_key=request.session.session_key,user=user)
            conversation=qs.order_by('-pk').first() or AIConversation.objects.create(session_key=request.session.session_key,user=user)
            memory=conversation.memory
            result=respond(data.get('message'),memory,request)
            conversation.memory=memory; conversation.save(update_fields=['memory'])
            AIMessage.objects.create(conversation=conversation,question=data['message'],answer=result['answer'],intent=result['intent'],tool=result.get('tool',''),sources=result.get('sources',[]))
    except (ValueError,TypeError,ValidationError) as exc: return JsonResponse({'error':str(exc)},status=400)
    if result['intent'] in ('MENU_SEARCH', 'MENU_RECOMMENDATION', 'MY_DISH_HISTORY'):
        result['dishes'] = chat_dishes(result.get('menu_ids', [])[:5], result.pop('recommendation_reasons', None))
    return JsonResponse(result)
