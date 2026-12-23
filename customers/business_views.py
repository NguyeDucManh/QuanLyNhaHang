"""Existing Admin shell, real ORM lists and forms, explicit permission on every mutation."""
from django.contrib import messages
from django.core.exceptions import ValidationError,PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError,transaction
from django.db.models import Q,F,Count,Max
from django.shortcuts import render,redirect,get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST
from .models import Category,MenuItem,Supplier,Ingredient,RecipeIngredient,Order,OrderItem,Booking,Invoice,Payment,StockMovement,StockReceipt,StockIssue,Combo
from .business_forms import CategoryForm,SupplierForm,IngredientForm,RecipeForm,OrderForm,OrderLineForm,OrderLines,PaymentForm,ReceiptForm,IssueForm,DocumentForm,ReceiptLines,IssueLines
from .rbac import capability_required,has_capability
from .management_views import edit_resource
from .inventory_service import create_document,confirm_document,save_recipe,delete_recipe,save_ingredient
from .ai.inventory_ai_service import STOCK_LABELS, stock_status
from .order_service import create_order,transition_order,open_order_from_booking,add_order_item,update_order_item,remove_order_item,TRANSITIONS,TRANSITION_LABELS,ACTIVE_ORDER_STATUSES
from .kitchen_service import send_order_to_kitchen, transition_kitchen_item
from .templatetags.money import money, vi_quantity
from .payment_service import issue_invoice,create_payment,confirm_payment


def allowed(request,codename):
    return has_capability(request.user,'customers.'+codename)


def action(request,codename,label,url,*,post=False,data=None):
    if not allowed(request, codename):
        return None
    verb = codename.split('_', 1)[0]
    return {'label': label, 'url': url, 'post': post, 'data': data or {},
            'tone': {'delete': 'delete', 'change': 'edit', 'add': 'add', 'view': 'detail'}.get(verb, ''),
            'confirm': verb == 'delete'}


def list_page(request,*,page,title,headers,queryset,cells,actions=None,tools=None,description='',filters=None,extra_context=None):
    page_size = {'15': 15, '30': 30, '60': 60}.get(request.GET.get('size'), 30) if page == 'orders' else 30
    pagination=Paginator(queryset,page_size).get_page(request.GET.get('page'))
    rows=[{'cells':cells(obj),'actions':[a for a in (actions(obj) if actions else []) if a],
           'stock_state': stock_status({'current_stock': obj.current_stock, 'minimum_stock': obj.minimum_stock}) if page == 'ingredients' else None,
           'order_reference': obj.order_number if page == 'orders' else None} for obj in pagination]
    template = 'admin/business/_list_table.html' if page == 'orders' and request.headers.get('X-Realtime-Partial') == '1' else 'admin/business/list.html'
    response = render(request,template,dict(admin_page=page,title=title,headers=headers,rows=rows,
        pagination=pagination,query=request.GET.get('q',''),tools=[t for t in (tools or []) if t],description=description,filters=filters,**(extra_context or {})))
    if page == 'orders':
        response['Cache-Control'] = 'no-store'
        response['Vary'] = 'Cookie, X-Realtime-Partial'
    return response


@transaction.atomic
def save_master(form):
    return form.save()


RESOURCES={
    'category':(Category,CategoryForm,'menu','Danh mục','admin_categories',save_master),
    'supplier':(Supplier,SupplierForm,'suppliers','Nhà cung cấp','admin_suppliers',save_master),
    'ingredient':(Ingredient,IngredientForm,'ingredients','Nguyên liệu','admin_ingredients',save_ingredient),
    'recipeingredient':(RecipeIngredient,RecipeForm,'recipes','Công thức món','admin_recipes',save_recipe),
}


def resource_edit(request,resource,pk=None):
    if resource not in RESOURCES:
        raise PermissionDenied
    model,form,page,title,destination,save=RESOURCES[resource]
    permission='customers.'+('change_' if pk else 'add_')+resource
    if not request.user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    return edit_resource(request,model=model,form_class=form,save=save,pk=pk,permission=permission,page=page,
        title=('Sửa ' if pk else 'Thêm ')+title,destination=destination)


@capability_required('customers.view_category')
def categories(request):
    return list_page(request,page='menu',title='Danh mục thực đơn',headers=['Tên','Slug','Hoạt động'],
        queryset=Category.objects.filter(name__icontains=request.GET.get('q','')),
        cells=lambda x:[x.name,x.slug,'Có' if x.is_active else 'Không'],
        actions=lambda x:[action(request,'change_category','Sửa',reverse('business_edit',args=['category',x.pk]))],
        tools=[action(request,'add_category','Thêm danh mục',reverse('business_add',args=['category'])),action(request,'view_menuitem','Thực đơn',reverse('admin_menu_list'))])


@capability_required('customers.view_menuitem')
def menu(request):
    queryset=MenuItem.objects.select_related('category').filter(name__icontains=request.GET.get('q',''))
    category=request.GET.get('category','')
    if category.isdigit():
        queryset=queryset.filter(category_id=category)
    active=request.GET.get('active','')
    if active in ('1','0'):
        queryset=queryset.filter(is_available=active=='1')
    pagination=Paginator(queryset,30).get_page(request.GET.get('page'))
    return render(request,'admin/restaurant/menu.html',dict(admin_page='menu',pagination=pagination,query=request.GET.get('q',''),categories=Category.objects.all(),selected_category=category,active=active,
        can_add=allowed(request,'add_menuitem'),can_change=allowed(request,'change_menuitem'),can_categories=allowed(request,'view_category')))


@capability_required('customers.view_supplier')
def suppliers(request):
    return list_page(request,page='suppliers',title='Nhà cung cấp',headers=['Mã','Tên','Người liên hệ','Điện thoại','Email','Địa chỉ','Hoạt động'],
        queryset=Supplier.objects.filter(Q(code__icontains=request.GET.get('q',''))|Q(name__icontains=request.GET.get('q',''))),
        cells=lambda x:[x.code,x.display_name,x.contact_name,x.phone,x.email,x.address,'Có' if x.is_active else 'Không'],
        actions=lambda x:[action(request,'change_supplier','Sửa',reverse('business_edit',args=['supplier',x.pk]))],
        tools=[action(request,'add_supplier','Thêm nhà cung cấp',reverse('business_add',args=['supplier']))])


@capability_required('customers.view_ingredient')
def ingredients(request):
    from .ai.inventory_ai_service import warehouse_forecast
    from .models import DemoIngredientCost
    from .report_service import management_report_source

    forecast, _, _ = warehouse_forecast(source=management_report_source(request))
    references = DemoIngredientCost.objects.filter(unit=F('ingredient__unit')).in_bulk(field_name='ingredient_id')

    def price_label(ingredient):
        if ingredient.default_purchase_price is not None:
            return money(ingredient.default_purchase_price)
        reference = references.get(ingredient.pk)
        return f'{money(reference.unit_price)} · Tham khảo, cần xác nhận' if reference else 'Chưa có giá'

    inventory = {row['ingredient'].pk: row for row in forecast}
    can_quick_receipt = all(allowed(request, permission) for permission in
        ('view_stockmovement', 'view_stockreceipt', 'add_stockreceipt'))
    return list_page(request,page='ingredients',title='Nguyên liệu',headers=['Mã','Tên','Đơn vị','Đơn giá nhập','Tồn hiện tại','Tồn tối thiểu','Trạng thái','Dữ liệu dự báo','Hoạt động'],
        queryset=Ingredient.objects.filter(Q(code__icontains=request.GET.get('q',''))|Q(name__icontains=request.GET.get('q',''))),
        cells=lambda x:[x.code,x.name,x.get_unit_display(),price_label(x),vi_quantity(x.current_stock),vi_quantity(x.minimum_stock),
                        STOCK_LABELS[stock_status({'current_stock': x.current_stock, 'minimum_stock': x.minimum_stock})],
                        ('Có dự báo' if inventory.get(x.pk, {}).get('covered') else 'Chưa đủ dữ liệu') if x.is_active else '—',
                        'Có' if x.is_active else 'Không'],
        description='Tồn kho thay đổi qua phiếu nhập/xuất. Không sửa tồn trực tiếp.',
        actions=lambda x:[
            action(request,'change_ingredient','Sửa',reverse('business_edit',args=['ingredient',x.pk])),
            {'label': 'Nhập kho nhanh', 'tone': 'add', 'popup': 'quick-receipt',
             'url': reverse('admin_quick_receipt', args=[x.pk])}
            if x.is_active and can_quick_receipt else None,
        ], extra_context={'stock_popup': 'quick-receipt'},
        tools=[action(request,'add_ingredient','Thêm nguyên liệu',reverse('business_add',args=['ingredient']))])


@capability_required('customers.view_ingredient')
def alerts(request):
    from django.core.paginator import Paginator
    from .ai.inventory_ai_service import warehouse_forecast

    from .report_service import management_report_source

    rows, _, _ = warehouse_forecast(source=management_report_source(request))
    rows = [row for row in rows if row['ingredient'].is_active]
    labels = {code: label for code, label in STOCK_LABELS.items() if code != 'invalid'}
    counts = dict.fromkeys(labels, 0)
    for row in rows:
        state = stock_status(row)
        if state in counts:
            counts[state] += 1
        row['alert_state'], row['alert_label'] = state, STOCK_LABELS[state]
    group = request.GET.get('group', '')
    state = request.GET.get('state', '')
    query = request.GET.get('q', '').strip()
    groups = sorted({row['order_policy']['group'] for row in rows if row['order_policy']['group']})
    shown = [row for row in rows if query.casefold() in row['ingredient'].name.casefold()
             and ((state == 'low' and row['alert_state'] in ('empty', 'shortage')) or (state == 'out' and row['alert_state'] == 'empty')
                  or (state not in ('low', 'out') and (state not in labels or state == row['alert_state'])))
             and (not group or group == row['order_policy']['group'])]
    pagination = Paginator(shown, 25).get_page(request.GET.get('page'))
    return render(request, 'admin/inventory/stock-alerts.html', {
        'admin_page': 'stock-alerts', 'pagination': pagination, 'rows': pagination.object_list,
        'total': len(rows), 'labels': labels, 'counts': [(labels[key], count) for key, count in counts.items()],
        'has_low': counts['shortage'] + counts['empty'], 'groups': groups, 'group': group,
        'state': state, 'query': query, 'can_edit': allowed(request, 'change_ingredient'),
        'can_purchase': allowed(request, 'add_purchaseorder'),
    })


@capability_required('customers.view_recipeingredient')
def recipes(request):
    from django.db.models import Count, Prefetch

    query = request.GET.get('q', '').strip()
    menu_id = request.GET.get('menu', '')
    from .inventory_service import PACKAGED_MENU_CATEGORIES
    dishes = MenuItem.objects.annotate(line_count=Count('recipe_lines'))
    missing = dishes.filter(is_available=True, category__is_active=True, line_count=0).exclude(
        category__slug__in=PACKAGED_MENU_CATEGORIES,
    ).order_by('name')
    rows = dishes.filter(Q(line_count__gt=0) | Q(pk__in=missing.values('pk')), name__icontains=query)
    if menu_id.isascii() and menu_id.isdecimal() and len(menu_id) <= 18:
        rows = rows.filter(pk=menu_id)
    rows = rows.prefetch_related(Prefetch('recipe_lines', queryset=RecipeIngredient.objects.select_related(
        'ingredient',
    ).order_by('ingredient__name'))).order_by('name')
    return render(request, 'admin/inventory/recipes.html', {
        'admin_page': 'recipes', 'query': query,
        'pagination': Paginator(rows, 25).get_page(request.GET.get('page')),
        'missing_recipe_items': missing, 'can_add': allowed(request, 'add_recipeingredient'),
        'can_change': allowed(request, 'change_recipeingredient'),
        'can_delete': allowed(request, 'delete_recipeingredient'),
        'active_ingredients': Ingredient.objects.filter(is_active=True).order_by('name'),
    })



@capability_required('customers.delete_recipeingredient')
@require_POST
def recipe_delete(request,pk):
    get_object_or_404(RecipeIngredient,pk=pk)
    delete_recipe(pk)
    return redirect('admin_recipes')


@capability_required('customers.view_order')
def orders(request):
    from .rbac import scope_service_orders
    from .table_assignment_service import can_assign
    from .service_dispatch import live_assignments
    from django.utils.dateparse import parse_date
    from django.utils import timezone
    query=request.GET.get('q','').strip()
    search = Q(order_number__icontains=query)|Q(customer__username__icontains=query)|Q(customer__first_name__icontains=query)|Q(booking__name__icontains=query)|Q(table__code__icontains=query)
    short_id = query.rsplit('-', 1)[-1]
    if short_id.isascii() and short_id.isdecimal() and len(short_id) <= 18:
        search |= Q(pk=int(short_id))
    queryset=Order.objects.select_related('customer','table','booking').annotate(
        last_qr_call=Max('table_qr_submissions__created_at')).filter(search).order_by('-created_at','-pk')
    queryset = scope_service_orders(queryset, request.user)
    assignments = live_assignments()
    assignment_filter = request.GET.get('assigned', '')
    if assignment_filter == 'mine':
        queryset = queryset.filter(pk__in=assignments.filter(work_schedule__employee__user=request.user).values('order_id'))
    elif assignment_filter == 'unassigned':
        queryset = queryset.filter(table__isnull=False, status__in=ACTIVE_ORDER_STATUSES).exclude(pk__in=assignments.values('order_id'))
    elif assignment_filter.isdecimal() and can_assign(request.user):
        queryset = queryset.filter(pk__in=assignments.filter(work_schedule__employee_id=assignment_filter).values('order_id'))
    table = request.GET.get('table', '').strip()
    if table:
        queryset = queryset.filter(table__code__iexact=table)
    employees = assignments.order_by('work_schedule__employee__full_name').values_list(
        'work_schedule__employee_id', 'work_schedule__employee__full_name').distinct() if can_assign(request.user) else []
    today = queryset.filter(created_at__date=timezone.localdate())
    kpis = [('Tổng đơn', queryset.count()), ('Đơn hôm nay', today.count()),
            ('Đã xác nhận', today.filter(status='CONFIRMED').count()),
            ('Đang chế biến', today.filter(status='PREPARING').count()),
            ('Đã hoàn tất', today.filter(status='COMPLETED').count()),
            ('Đã hủy', today.filter(status='CANCELLED').count())]
    if allowed(request, 'view_invoice'):
        kpis.append(('Chờ thanh toán', queryset.filter(invoice__status='UNPAID').count()))
        billing = request.GET.get('billing')
        if billing in Invoice.Status.values:
            queryset = queryset.filter(invoice__status=billing)
    try:
        day = parse_date(request.GET.get('day', ''))
    except ValueError:
        day = None
    if day:
        queryset = queryset.filter(created_at__date=day)
    for field, lookup in (('start', 'created_at__date__gte'), ('end', 'created_at__date__lte')):
        try:
            boundary = parse_date(request.GET.get(field, ''))
        except ValueError:
            boundary = None
        if boundary:
            queryset = queryset.filter(**{lookup: boundary})
    source = request.GET.get('source')
    if source == 'booking':
        queryset = queryset.filter(booking__isnull=False)
    elif source == 'qr':
        queryset = queryset.filter(last_qr_call__isnull=False)
    elif source == 'direct':
        queryset = queryset.filter(booking__isnull=True,last_qr_call__isnull=True)
    status=request.GET.get('status','')
    if status in Order.Status.values:
        queryset=queryset.filter(status=status)
    show_items = allowed(request, 'view_orderitem')
    if show_items:
        queryset = queryset.prefetch_related('items')
    return list_page(request,page='orders',title='Đơn hàng',headers=['Mã đơn','Khách hàng','Bàn / Hình thức','Số suất','Tổng tiền','Trạng thái','Thời gian'],queryset=queryset,
        cells=lambda x:[x.display_number,x.booking.name if x.booking else x.customer.username if x.customer else 'Khách vãng lai',
                        x.table.code if x.table else x.get_order_type_display(),
                        f'{sum(item.quantity for item in x.items.all() if item.kitchen_status != "CANCELLED")} suất' if show_items else '—',
                        money(x.total_amount),x.get_status_display(),timezone.localtime(x.last_qr_call or x.created_at).strftime('%d/%m/%Y %H:%M')],
        actions=lambda x:[action(request,'view_order','Chi tiết',reverse('admin_order_detail',args=[x.pk]))],
        tools=[action(request,'add_order','Tạo đơn hàng',reverse('admin_order_add')),action(request,'add_order','Mở đơn từ đặt bàn',reverse('admin_order_bookings')),action(request,'add_order','Yêu cầu phục vụ QR',reverse('table_service_queue'))],filters={'name':'status','choices':Order.Status.choices,'selected':status},extra_context={'order_kpis':kpis, 'order_employees':employees})


def entry_form(request,*,form_class,lines_class,title,page,submit,destination,receipt=False):
    form=form_class(request.POST if request.method=='POST' else None)
    lines=lines_class(request.POST if request.method=='POST' else None,prefix='items')
    if request.method=='POST':
        valid=form.is_valid()
        lines_valid=lines.is_valid()
        if valid and lines_valid:
            try:
                obj=submit(form.cleaned_data,[line for line in lines.cleaned_data if line and not line.get('DELETE')])
            except ValidationError as exc:
                form.add_error(None,exc)
            except IntegrityError:
                form.add_error(None,'Dữ liệu trùng hoặc đã thay đổi. Hãy tải lại và thử lại.')
            else:
                messages.success(request,'Đã lưu dữ liệu.')
                return redirect(destination(obj))
    if receipt:
        from .models import DemoIngredientCost
        references = DemoIngredientCost.objects.filter(unit=F('ingredient__unit')).in_bulk(field_name='ingredient_id')
        catalog = {
            row.pk: {'unit': row.get_unit_display(), 'price': row.default_purchase_price,
                      'reference': references[row.pk].unit_price if row.pk in references else None}
            for row in Ingredient.objects.filter(is_active=True)
        }
        return render(request, 'admin/business/receipt-entry.html', {
            'form': form, 'lines': lines, 'title': title, 'admin_page': page, 'catalog': catalog,
        })
    return render(request,'admin/business/entry.html',dict(form=form,lines=lines,title=title,admin_page=page))


@capability_required('customers.add_order')
def order_add(request):
    from .business_forms import QRSessionLines
    lines = QRSessionLines if request.POST.get('open_qr_session') else OrderLines
    return entry_form(request,form_class=OrderForm,lines_class=lines,title='Tạo đơn hàng',page='orders',
        submit=lambda data,items:create_order(actor=request.user,items=items,**data),destination=lambda x:reverse('admin_order_detail',args=[x.pk]))


@capability_required('customers.view_order')
def order_detail(request,pk):
    from .models import AuditLog
    from .service_dispatch import current_assignee
    from .rbac import can_change_kitchen, scope_service_orders
    order=get_object_or_404(scope_service_orders(Order.objects.select_related('customer','table__area','booking','created_by'),request.user),pk=pk)
    active=order.status in ACTIVE_ORDER_STATUSES and allowed(request,'change_order')
    items=list(order.items.order_by('created_at','pk'))
    can_edit=active and allowed(request,'change_orderitem')
    for item in items:
        item.can_edit_draft=can_edit and item.kitchen_status=='DRAFT'
        item.can_cancel=can_edit and item.kitchen_status in ('DRAFT','QUEUED')
    serving=[item for item in items if item.kitchen_status!='CANCELLED']
    transitions=list(TRANSITIONS[order.status]) if allowed(request,'change_order') else []
    if not serving or any(item.kitchen_status!='READY' for item in serving):
        transitions=[state for state in transitions if state!='COMPLETED']
    if any(item.kitchen_status in ('PREPARING','READY') for item in items):
        transitions=[state for state in transitions if state!='CANCELLED']
    if not allowed(request,'change_orderitem'):
        transitions=[state for state in transitions if state not in ('CONFIRMED','CANCELLED')]
    qr_completion = can_change_kitchen(request.user) and 'COMPLETED' in transitions and order.table_qr_submissions.exists()
    template='admin/business/_order_content.html' if request.headers.get('X-Realtime-Partial')=='1' else 'admin/business/order.html'
    assignee = current_assignee(order)
    from .models import Topping
    catalog = list(MenuItem.objects.filter(
        is_available=True, category__is_active=True, price__isnull=False,
    ).select_related('category'))
    from .menu_service import recipe_capacity, recipe_stock
    recipes, pending = recipe_stock()
    for dish in catalog:
        dish.stock_capacity = recipe_capacity(recipes.get(dish.pk, ()), pending)
    response=render(request,template,dict(admin_page='orders',order=order,service_assignee=assignee,
        can_mark_served=active and can_change_kitchen(request.user),
        order_source='Booking' if order.booking_id else 'QR tại bàn' if order.table_qr_submissions.exists() else 'Trực tiếp',
        order_catalog=catalog if active and allowed(request,'add_orderitem') else [],
        order_toppings=Topping.objects.filter(is_available=True).prefetch_related('menu_items') if active and allowed(request,'add_orderitem') else [],
        items=items if allowed(request,'view_orderitem') else [],
        service_notices=AuditLog.objects.filter(entity_type='Order', entity_id=str(order.pk),
            action__in=('TABLE_PAYMENT_REQUESTED', 'TABLE_ASSISTANCE_REQUESTED'))[:5],
        can_view_items=allowed(request,'view_orderitem'),item_form=OrderLineForm(),can_add_item=active and allowed(request,'add_orderitem'),can_edit_item=can_edit,
        combos=Combo.objects.filter(is_active=True),
        can_send=can_edit and order.status in ('CONFIRMED','PREPARING') and any(item.kitchen_status=='DRAFT' for item in items),
        can_view_kitchen=can_change_kitchen(request.user),
        transitions=[(status,'Xác nhận đã phục vụ' if status == 'COMPLETED' and qr_completion else TRANSITION_LABELS[status])
                     for status in transitions],can_invoice=allowed(request,'add_invoice') and order.status=='COMPLETED',
        cashier_requested=AuditLog.objects.filter(action='CASHIER_REQUESTED', entity_type='Order', entity_id=str(order.pk)).exists(),
        can_request_cashier=allowed(request,'change_order') and not allowed(request,'change_payment')
        and order.status in ('CONFIRMED','PREPARING','COMPLETED') and getattr(getattr(order,'invoice',None),'status',None) not in ('PAID','CANCELLED')))
    response['Cache-Control']='no-store'
    response['Vary']='Cookie, X-Realtime-Partial'
    return response


@capability_required('customers.view_order')
@capability_required('customers.view_orderitem')
def kitchen_queue(request):
    from .rbac import can_change_kitchen, scope_service_orders
    from django.conf import settings
    from django.utils.dateparse import parse_date
    from .service_dispatch import enabled, live_assignments
    from django.core.exceptions import PermissionDenied
    if not can_change_kitchen(request.user):
        raise PermissionDenied('Chỉ quản trị viên được truy cập bảng bếp.')
    visible_orders = scope_service_orders(Order.objects.filter(status__in=['CONFIRMED','PREPARING','COMPLETED']), request.user)
    kitchen_items = OrderItem.objects.select_related('order__table__area').filter(order__in=visible_orders)
    table_code = request.GET.get('table', '').strip()
    if table_code:
        kitchen_items = kitchen_items.filter(order__table__code__icontains=table_code)
    kitchen_day = request.GET.get('day', '')
    try:
        day = parse_date(kitchen_day)
    except ValueError:
        day = None
    if day:
        kitchen_items = kitchen_items.filter(queued_at__date=day)
    served_items = kitchen_items.filter(kitchen_status='READY', extras__has_key='served_at')
    waiting_items = kitchen_items.exclude(order__status='COMPLETED')
    queryset=waiting_items.filter(kitchen_status__in=['QUEUED','PREPARING'])
    status=request.GET.get('status','')
    if status == 'PREPARING':
        status = 'QUEUED'  # Keep old filter links valid.
    elif status not in ('QUEUED', 'READY', 'SERVED'):
        status = ''
    pagination=Paginator(queryset.order_by('queued_at','pk'),30).get_page(request.GET.get('page'))
    template='staff/kitchen_board.html' if request.headers.get('X-Realtime-Partial')=='1' else 'admin/business/kitchen.html'
    rows=list(pagination) if status in ('', 'QUEUED') else []
    ready_items = waiting_items.filter(kitchen_status='READY').exclude(extras__has_key='served_at')
    ready_page = Paginator(ready_items.order_by('queued_at', 'pk'), 30).get_page(request.GET.get('ready_page'))
    served_page = Paginator(served_items.order_by('-ready_at', '-pk'), 30).get_page(request.GET.get('served_page'))
    ready = list(ready_page) if status in ('', 'READY') else []
    served_rows = list(served_page) if status in ('', 'SERVED') else []
    if enabled():
        employees = dict(live_assignments().filter(order_id__in={item.order_id for item in rows + ready})
                         .values_list('order_id', 'work_schedule__employee__full_name'))
        for item in rows + ready:
            item.dispatch_employee = employees.get(item.order_id)
    for item in ready:
        item.can_mark_served = True
    served = served_page.paginator.count
    ready_count = ready_page.paginator.count
    totals = {'QUEUED': pagination.paginator.count, 'READY': ready_count, 'SERVED': served}
    columns = [
        ('QUEUED', 'Chờ chế biến', rows),
        ('READY', 'Chờ phục vụ', ready),
        ('SERVED', 'Đã phục vụ', served_rows),
    ]
    response=render(request,template,dict(admin_page='kitchen',pagination=pagination,status=status,
        kitchen_auto=settings.KITCHEN_AUTO_COMPLETE, kitchen_seconds=settings.KITCHEN_AUTO_COMPLETE_SECONDS, kitchen_day=kitchen_day,
        kitchen_totals=totals, kitchen_ready=ready_count, kitchen_served=served, ready_page=ready_page, served_page=served_page,
        kitchen_tables=kitchen_items.filter(kitchen_status__in=['QUEUED','PREPARING','READY'],
            order__table__isnull=False).values('order__table').distinct().count(), table_filter=table_code,
        kitchen_columns=[{'code':code,'label':label,'items':items,'total':totals.get(code, 0)} for code,label,items in columns
                         if not status or status not in {column[0] for column in columns} or status == code],
        can_change=can_change_kitchen(request.user)))
    response['Cache-Control']='no-store'
    response['Vary']='Cookie, X-Realtime-Partial'
    return response


@capability_required('customers.change_order')
@require_POST
def order_request_cashier(request, pk):
    from .payment_service import request_cashier
    get_object_or_404(Order, pk=pk)
    request_order = lambda: request_cashier(pk, actor=request.user)
    service_message(request, request_order)
    return redirect('admin_order_detail', pk=pk)


@capability_required('customers.change_order')
@require_POST
def order_item_served(request, pk, item_id):
    from .kitchen_service import mark_served
    get_object_or_404(OrderItem, pk=item_id, order_id=pk)
    service_message(request, lambda: mark_served(pk, item_id, actor=request.user))
    if request.POST.get('return_to') == 'kitchen':
        return redirect(kitchen_return_url(request))
    return redirect('admin_order_detail', pk=pk)


@capability_required('customers.change_order')
@capability_required('customers.change_orderitem')
@require_POST
def order_send_kitchen(request,pk):
    get_object_or_404(Order,pk=pk)
    try:
        count=send_order_to_kitchen(pk,actor=request.user)
    except ValidationError as exc:
        messages.error(request,' '.join(exc.messages))
    else:
        messages.success(request,f'Đã gửi {count} món mới vào bếp.' if count else 'Không có món DRAFT mới để gửi bếp.')
    return redirect('admin_order_detail',pk=pk)


@capability_required('customers.change_order')
@capability_required('customers.change_orderitem')
@require_POST
def kitchen_item_status(request,pk,item_id):
    get_object_or_404(OrderItem,pk=item_id,order_id=pk)
    service_message(request,lambda:transition_kitchen_item(pk,item_id,request.POST.get('status',''),actor=request.user))
    if request.POST.get('return_to')=='kitchen' and allowed(request,'view_order') and allowed(request,'view_orderitem'):
        return redirect(kitchen_return_url(request))
    return redirect('admin_order_detail',pk=pk)


def kitchen_return_url(request):
    from urllib.parse import urlencode
    from django.urls import reverse

    query = urlencode({key: request.GET[key] for key in ('table', 'day', 'status', 'page', 'ready_page', 'served_page')
                       if key in request.GET})
    return reverse('admin_kitchen') + ('?' + query if query else '')


def service_message(request,callback):
    try:
        callback()
    except ValidationError as exc:
        messages.error(request,' '.join(exc.messages))
    else:
        messages.success(request,'Đã xử lý yêu cầu.')


@capability_required('customers.change_order')
@require_POST
def order_status(request,pk):
    get_object_or_404(Order,pk=pk)
    service_message(request,lambda:transition_order(pk,request.POST.get('status',''),actor=request.user))
    return redirect('admin_order_detail',pk=pk)


@capability_required('customers.add_order')
def order_bookings(request):
    from .table_assignment_service import staff_table_ids
    scoped=staff_table_ids(request.user)
    bookings=Booking.objects.filter(status=Booking.Status.CONFIRMED,table__isnull=False,service_order__isnull=True)
    if scoped is not None:bookings=bookings.filter(table_id__in=scoped)
    return list_page(request,page='orders',title='Mở đơn từ Booking',headers=['Booking','Khách','Bàn','Bắt đầu','Kết thúc'],
        queryset=bookings.select_related('table').order_by('start_time','pk'),
        cells=lambda b:[f'#{b.pk}',b.name,b.table.code,b.start_time,b.end_time],
        actions=lambda b:[action(request,'add_order','Mở đơn hàng',reverse('admin_booking_open_order',args=[b.pk]),post=True)],
        description='Chỉ mở đơn khi khách đến. Món đặt trước được sao chép theo tên và giá đã lưu.')


@capability_required('customers.add_order')
@capability_required('customers.add_orderitem')
@require_POST
def booking_open_order(request,pk):
    get_object_or_404(Booking,pk=pk)
    try:
        order=open_order_from_booking(pk,actor=request.user)
    except ValidationError as exc:
        messages.error(request,' '.join(exc.messages))
        return redirect('admin_order_bookings')
    except IntegrityError:
        messages.error(request,'Dữ liệu đã thay đổi. Hãy tải lại và thử lại.')
        return redirect('admin_order_bookings')
    return redirect('admin_order_detail',pk=order.pk)


@capability_required('customers.change_order')
@capability_required('customers.add_orderitem')
@require_POST
def order_item_add(request,pk):
    get_object_or_404(Order,pk=pk)
    form=OrderLineForm(request.POST)
    if form.is_valid():
        data=form.cleaned_data
        service_message(request,lambda:add_order_item(pk,actor=request.user,menu_item_id=data['menu_item'].pk,quantity=data['quantity'],note=data['note'],toppings=data['toppings']))
    else:
        messages.error(request,' '.join(str(e) for errors in form.errors.values() for e in errors))
    return redirect('admin_order_detail',pk=pk)


@capability_required('customers.change_order')
@capability_required('customers.change_orderitem')
@require_POST
def order_item_quantity(request,pk,item_id):
    get_object_or_404(OrderItem,pk=item_id,order_id=pk)
    from django import forms
    try:
        quantity=forms.IntegerField(min_value=1,max_value=1000).clean(request.POST.get('quantity'))
        service_message(request,lambda:update_order_item(pk,item_id,actor=request.user,quantity=quantity))
    except ValidationError as exc:
        messages.error(request,' '.join(exc.messages))
    return redirect('admin_order_detail',pk=pk)


@capability_required('customers.change_order')
@capability_required('customers.change_orderitem')
@require_POST
def order_item_remove(request,pk,item_id):
    get_object_or_404(OrderItem,pk=item_id,order_id=pk)
    service_message(request,lambda:remove_order_item(pk,item_id,actor=request.user))
    return redirect('admin_order_detail',pk=pk)


@capability_required('customers.view_invoice')
def invoices(request):
    return list_page(request,page='payments',title='Hóa đơn & Thanh toán',headers=['Số hóa đơn','Đơn','Tổng tiền','Trạng thái','Ngày xuất'],
        queryset=Invoice.objects.select_related('order').filter(invoice_number__icontains=request.GET.get('q','')),
        cells=lambda x:[x.invoice_number,f'#{x.order_id}',x.total_amount,x.get_status_display(),x.issued_at],
        description='Xuất hóa đơn từ chi tiết đơn đã hoàn thành. Thanh toán tiền mặt/chuyển khoản được nhà hàng đối soát và xác nhận thủ công.',
        actions=lambda x:[action(request,'view_invoice','Chi tiết / Thanh toán',reverse('admin_invoice_detail',args=[x.pk]))])


@capability_required('customers.add_invoice')
@require_POST
def invoice_issue(request,pk):
    get_object_or_404(Order,pk=pk)
    try:
        invoice=issue_invoice(pk,actor=request.user)
    except ValidationError as exc:
        messages.error(request,' '.join(exc.messages))
        return redirect('admin_order_detail',pk=pk)
    return redirect('admin_invoice_detail',pk=invoice.pk)


@capability_required('customers.view_invoice')
def invoice_detail(request,pk):
    invoice=get_object_or_404(Invoice.objects.select_related('order__customer','order__table'),pk=pk)
    from .rbac import require_order_scope
    if not allowed(request,'view_payment'):
        require_order_scope(invoice.order, request.user)
    form=PaymentForm()
    can_view_payments=allowed(request,'view_payment')
    from .membership_service import enabled
    can_record_refund = enabled() and invoice.status == 'PAID' and can_view_payments and allowed(request, 'record_invoice_refund')
    from .payment_views import partial
    template='admin/business/_invoice_content.html' if request.headers.get('X-Realtime-Partial')=='1' else 'admin/business/invoice.html'
    return partial(request,template,dict(admin_page='payments',invoice=invoice,form=form,can_view_items=allowed(request,'view_orderitem'),
        payments=invoice.payments.select_related('confirmed_by','created_by').all() if can_view_payments else [],
        can_view_payments=can_view_payments,can_record_refund=can_record_refund,can_pay=allowed(request,'add_payment') and invoice.status=='UNPAID' and not invoice.payments.filter(status__in=['PENDING','SUCCEEDED']).exists(),can_confirm=allowed(request,'change_payment')))


@capability_required('customers.add_payment')
@require_POST
def payment_add(request,pk):
    invoice=get_object_or_404(Invoice,pk=pk)
    form=PaymentForm(request.POST)
    if form.is_valid():
        service_message(request,lambda:create_payment(invoice_id=pk,actor=request.user,**form.cleaned_data))
    else:
        messages.error(request,' '.join(str(error) for errors in form.errors.values() for error in errors))
    return redirect('admin_invoice_detail',pk=invoice.pk)


@capability_required('customers.change_payment')
@require_POST
def payment_confirm(request,pk):
    payment=get_object_or_404(Payment,pk=pk)
    outcome=request.POST.get('outcome')
    if outcome not in ('success','failed','cancelled'):
        messages.error(request,'Kết quả xác nhận không hợp lệ.')
    else:
        service_message(request,lambda:confirm_payment(pk,actor=request.user,outcome={'success':'SUCCEEDED','failed':'FAILED','cancelled':'CANCELLED'}[outcome]))
    if request.POST.get('return_to')=='receipt':
        return redirect('admin_payment_receipt',pk=payment.pk)
    return redirect('admin_invoice_detail',pk=payment.invoice_id)


@capability_required('customers.view_stockmovement')
def transactions(request):
    from django.db.models import OuterRef, Subquery, CharField
    from django.db.models.functions import Cast
    from django.db.models.fields.json import KeyTextTransform
    from .models import AuditLog

    query = request.GET.get('q', '').strip()
    count_reason = AuditLog.objects.filter(action='STOCK_COUNT', entity_type='StockMovement',
                                           entity_id=Cast(OuterRef('pk'), CharField()))
    queryset = StockMovement.objects.select_related('ingredient', 'receipt', 'issue', 'order').filter(
        Q(reference__icontains=query) | Q(ingredient__name__icontains=query),
    ).annotate(count_reason=Subquery(count_reason.annotate(
        reason=KeyTextTransform('reason', 'after_data')).values('reason')[:1])).order_by('-created_at', '-pk')

    def detail(row):
        for kind in ('receipt', 'issue'):
            document_id = getattr(row, f'{kind}_id')
            if document_id and allowed(request, f'view_stock{kind}'):
                return [{'label': 'Chi tiết phiếu', 'tone': 'detail', 'popup': 'stock-detail',
                         'url': reverse('admin_stock_detail', args=[kind, document_id])}]
        if row.order_id and allowed(request, 'view_order'):
            return [action(request, 'view_order', 'Xem đơn', reverse('admin_order_detail', args=[row.order_id]))]
        return []

    return list_page(request, page='transactions', title='Nhập / Xuất kho',
        headers=['Thời gian', 'Nguyên liệu', 'Giao dịch', 'Số lượng', 'Tồn sau', 'Tham chiếu'],
        queryset=queryset, actions=detail,
        cells=lambda row: [row.created_at, f'{row.ingredient.name} ({row.ingredient.get_unit_display()})',
            f'{row.get_movement_type_display()} · {row.count_reason}' if row.count_reason else row.get_movement_type_display(),
            vi_quantity(row.quantity), vi_quantity(row.stock_after),
            row.receipt.display_code if row.receipt_id else row.issue.display_code if row.issue_id else
            row.order.display_number if row.order_id else f'KK-{row.pk:06d}' if row.count_reason else row.reference],
        tools=[action(request, 'change_stockissue', 'Điều chỉnh kiểm kê', reverse('admin_stock_count'))
               if allowed(request, 'change_ingredient') and allowed(request, 'change_stockreceipt') else None,
               action(request, 'add_stockreceipt', 'Nhập kho', reverse('admin_stock_add', args=['receipt'])),
               action(request, 'add_stockissue', 'Xuất kho', reverse('admin_stock_add', args=['issue'])),
               action(request, 'view_stockreceipt', 'Phiếu nhập', reverse('admin_stock_list', args=['receipt'])),
               action(request, 'view_stockissue', 'Phiếu xuất', reverse('admin_stock_list', args=['issue']))],
        extra_context={'stock_popup': 'stock-detail'})


@capability_required('customers.view_stockmovement')
@capability_required('customers.change_ingredient')
@capability_required('customers.change_stockreceipt')
@capability_required('customers.change_stockissue')
def stock_count(request):
    from .business_forms import StockCountForm
    from .inventory_service import count_stock

    form = StockCountForm(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        try:
            count_stock(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, 'Đã ghi biến động và lý do điều chỉnh kiểm kê.')
            return redirect('admin_transactions')
    return render(request, 'admin/business/stock-count.html', {'form': form, 'admin_page': 'transactions'})


@capability_required('customers.view_stockmovement')
@capability_required('customers.add_stockreceipt')
@capability_required('customers.view_stockreceipt')
def quick_receipt(request, pk):
    from .business_forms import QuickReceiptForm

    ingredient = get_object_or_404(Ingredient, pk=pk, is_active=True)
    form = QuickReceiptForm(request.POST if request.method == 'POST' else None,
                            initial={'ingredient': ingredient, 'unit_price': ingredient.default_purchase_price})
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data.copy()
        line = {key: data.pop(key) for key in ('ingredient', 'quantity', 'unit_price')}
        try:
            receipt = create_document(actor=request.user, kind='receipt', items=[line], **data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, 'Đã tạo phiếu nhập. Xác nhận phiếu để cập nhật tồn kho.')
            return redirect('admin_stock_detail', kind='receipt', pk=receipt.pk)
    catalog = {item.pk: {'unit': item.get_unit_display(), 'price': item.default_purchase_price}
               for item in Ingredient.objects.filter(is_active=True)}
    context = {'form': form, 'ingredient': ingredient, 'catalog': catalog, 'admin_page': 'ingredients'}
    fragment = request.headers.get('X-Popup-Fragment') == '1'
    response = render(request, 'admin/business/_quick_receipt.html' if fragment else
                      'admin/business/quick_receipt.html', context)
    if fragment:
        response['X-Popup-Fragment'] = '1'
    response['Cache-Control'] = 'private, no-store'
    response['Vary'] = 'X-Popup-Fragment'
    return response


def document_model(kind):
    if kind=='receipt':
        return StockReceipt,'stockreceipt'
    if kind=='issue':
        return StockIssue,'stockissue'
    from django.http import Http404
    raise Http404


def require_document_permission(request,kind,verb):
    model,codename=document_model(kind)
    if not allowed(request,verb+'_'+codename):
        raise PermissionDenied('Bạn chưa được cấp quyền thao tác phiếu kho.')
    return model,codename


@capability_required('customers.view_stockmovement')
def stock_list(request,kind):
    model,codename=require_document_permission(request,kind,'view')
    return list_page(request,page='transactions',title='Phiếu nhập' if kind=='receipt' else 'Phiếu xuất',headers=['Mã','Ngày','Trạng thái','Nhà cung cấp','Người tạo'],
        queryset=model.objects.select_related('created_by',*(['supplier'] if kind=='receipt' else [])).filter(code__icontains=request.GET.get('q','')),cells=lambda x:[x.display_code,x.date,x.get_status_display(),x.supplier.display_name if kind=='receipt' else '—',x.created_by.username],
        actions=lambda x:[{'label': 'Chi tiết', 'tone': 'detail', 'popup': 'stock-detail',
                           'url': reverse('admin_stock_detail', args=[kind,x.pk])}],
        extra_context={'stock_popup': 'stock-detail'},
        tools=[action(request,'add_'+codename,'Tạo phiếu',reverse('admin_stock_add',args=[kind])),action(request,'view_stockmovement','Lịch sử',reverse('admin_transactions'))])


@capability_required('customers.view_stockmovement')
def stock_add(request,kind):
    require_document_permission(request,kind,'add')
    return entry_form(request,form_class=ReceiptForm if kind=='receipt' else IssueForm,lines_class=ReceiptLines if kind=='receipt' else IssueLines,
        title='Tạo phiếu nhập' if kind=='receipt' else 'Tạo phiếu xuất',page='transactions',
        submit=lambda data,items:create_document(actor=request.user,kind=kind,items=items,**data),destination=lambda x:reverse('admin_stock_detail',args=[kind,x.pk]),receipt=kind=='receipt')


@capability_required('customers.view_stockmovement')
def stock_detail(request,kind,pk):
    model,codename=require_document_permission(request,kind,'view')
    document=get_object_or_404(model,pk=pk)
    fragment = request.headers.get('X-Popup-Fragment') == '1'
    template = 'admin/business/_stock_detail.html' if fragment else 'admin/business/stock.html'
    response = render(request, template, dict(admin_page='transactions', document=document, kind=kind,
        items=document.items.select_related('ingredient'), fragment=fragment,
        purchase_receiving=getattr(document, 'purchasereceiving', None)
        if kind == 'receipt' and allowed(request, 'view_purchaseorder') else None,
        can_confirm=allowed(request,'change_'+codename) and document.status=='DRAFT'))
    if fragment:
        response['X-Popup-Fragment'] = '1'
    response['Cache-Control'] = 'private, no-store'
    response['Vary'] = 'X-Popup-Fragment'
    return response


@capability_required('customers.view_stockmovement')
@require_POST
def stock_confirm(request,kind,pk):
    model,_=require_document_permission(request,kind,'change')
    get_object_or_404(model,pk=pk)
    service_message(request,lambda:confirm_document(pk,kind=kind,actor=request.user))
    return redirect('admin_stock_detail',kind=kind,pk=pk)
