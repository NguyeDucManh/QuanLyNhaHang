import unicodedata
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.http import JsonResponse
from django.urls import reverse
from django.shortcuts import redirect, render, get_object_or_404
from django.views.decorators.http import require_POST
from .menu_service import get_dishes, get_categories, menu_items, serialize_item, session_cart, format_money, booking_cart_preview
from .models import MenuItem
from .forms import CustomerRegistrationForm, BookingForm, MenuItemForm
from .rbac import get_role, is_admin, can_manage, has_capability, assign_role, role_required, capability_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db import IntegrityError


def role_home(user):
    role = get_role(user)
    if role in ('ADMIN', 'MANAGER'):
        return 'admin_home'
    if role == 'STAFF':
        return 'staff_home'
    return 'customer_home'


def home(request):
    if get_role(request.user) in ("ADMIN", "MANAGER", "STAFF"):
        return redirect(role_home(request.user))
    dishes = get_dishes()
    from django.utils.functional import SimpleLazyObject
    def load_suggestions():
        from .ai.hybrid_service import operational_recommend
        from .report_service import management_report_source
        result = operational_recommend(request.user, n=3, source=management_report_source(request))
        return [{**row['dish'], 'recommendation_reason': row['reason']}
                for row in result['recommendations']]
    # Preserve the context without loading ML when the template only renders its link.
    suggestions = SimpleLazyObject(load_suggestions)
    from django.db.models import Avg, Count
    from .membership_service import policy
    from .models import Combo, RestaurantReview
    reviews = RestaurantReview.objects.filter(is_visible=True)
    return render(request, 'customer/home.html', {
        'featured': dishes[:4], 'suggestions': suggestions, 'page': 'home',
        'home_combos': Combo.objects.filter(is_active=True).prefetch_related('items__menu_item').order_by('pk')[:3],
        'home_tiers': policy()[0],
        'restaurant_review_summary': reviews.aggregate(average=Avg('rating'), total=Count('pk')),
        'restaurant_reviews': reviews.select_related('order__customer').order_by('-pk')[:3],
    })


def normalize(value):
    return "".join(c for c in unicodedata.normalize("NFD", value.lower().replace("đ", "d")) if not unicodedata.combining(c))


def menu(request):
    query = request.GET.get("q", "").strip()
    category = request.GET.get("category", "")
    dishes = [d for d in get_dishes() if (not category or d["category"] == category) and normalize(query) in normalize(d["name"])]
    from decimal import Decimal,InvalidOperation
    filters={}
    for key in ['min_price','max_price']:
        raw=request.GET.get(key,'').strip()
        if raw:
            try:
                value=Decimal(raw)
                if not value.is_finite() or value<0: raise InvalidOperation
                filters[key]=value
            except InvalidOperation: messages.error(request,'Khoảng giá không hợp lệ.')
    dishes=[d for d in dishes if d['price'] is not None and ('min_price' not in filters or d['price']>=filters['min_price']) and ('max_price' not in filters or d['price']<=filters['max_price'])] if filters else dishes
    sort=request.GET.get('sort','catalog')
    if sort in ['price_asc','price_desc','name']:
        dishes.sort(key=(lambda d:(d['price'] is None,d['price'] or 0)) if sort in ['price_asc','price_desc'] else lambda d:d['name'],reverse=sort=='price_desc')
    from .customer_booking_workspace import cart_preview, menu_context
    from .table_qr import table_context
    qr = table_context(request)
    mode = {**qr, **cart_preview(request)} if qr.get('qr_table') else {**menu_context(request), **qr}
    from .ai.hybrid_service import operational_recommend
    suggestions = []
    if not (query or category or filters):
        suggestions = contextual_dishes(request) if qr.get('qr_table') or mode.get('booking_menu') else []
        if not suggestions:
            from .report_service import management_report_source
            suggestions = [row['dish'] for row in operational_recommend(request.user, n=3, source=management_report_source(request))['recommendations']]
    response = render(request, "customer/menu.html", {"dishes": dishes, "categories": get_categories(), "category": category, "query": query, "page": "menu", "suggestions": suggestions, **mode})
    if request.session.get('table_qr'):
        response['Cache-Control'] = 'no-store'
    return response


def login_view(request):
    from urllib.parse import urlsplit
    from django.utils.http import url_has_allowed_host_and_scheme
    from .login_workspace import WORKSPACES, request_roles, select_login_workspace
    from .authentication import CustomerAuthenticationForm

    roles = request_roles(request)
    login_form = CustomerAuthenticationForm if not roles or 'CUSTOMER' in roles else AuthenticationForm
    form = login_form(request, data=request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        role = get_role(form.get_user())
        if roles and role not in roles:
            form.add_error(None, 'Tài khoản không thuộc khu vực đăng nhập này.')
        else:
            prefix = select_login_workspace(request, role)
            login(request, form.get_user())
            next_url = request.GET.get('next', '')
            if next_url.startswith('/') and not next_url.startswith('//') and url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
            ):
                path = urlsplit(next_url).path
                first = path.lstrip('/').split('/', 1)[0]
                target_workspace = WORKSPACES.get(first)
                if target_workspace and role in target_workspace[1] and prefix == '/' + first:
                    return redirect(next_url)
                if not target_workspace and role in ('ADMIN', 'MANAGER') and path.startswith('/management/'):
                    return redirect(prefix + next_url)
                if not target_workspace and role == 'STAFF':
                    if path == '/management/module07/attendance/':
                        return redirect(prefix + '/work/?tab=attendance')
                    if path.startswith(('/work/', '/staff/')):
                        return redirect(prefix + next_url)
                if not target_workspace and role == 'CUSTOMER' and not path.startswith(
                    ('/management/', '/work/', '/staff/', '/django-admin/'),
                ):
                    return redirect(prefix + next_url)
            current_prefix = request.workspace_prefix
            return redirect(prefix + reverse(role_home(form.get_user())).removeprefix(current_prefix))
    return render(request, "customer/auth/login.html", {
        "form": form, "page": "login",
        "customer_registration": not roles or 'CUSTOMER' in roles,
    })


def register(request):
    from .login_workspace import request_roles
    roles = request_roles(request)
    if roles and 'CUSTOMER' not in roles:
        raise PermissionDenied('Đăng ký tài khoản chỉ có ở khu vực khách hàng.')
    if request.user.is_authenticated:
        return redirect(role_home(request.user))
    form = CustomerRegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.is_staff = False
        user.is_superuser = False
        try:
            with transaction.atomic():
                from django.contrib.auth import get_user_model
                from .account_identity import validate_identifiers
                list(get_user_model().objects.select_for_update().order_by('pk'))
                validate_identifiers(user.username, user.email, None)
                user.save()
                assign_role(user, "CUSTOMER")
        except (ValidationError, IntegrityError):
            form.add_error(None, 'Tên đăng nhập hoặc email đã được sử dụng. Vui lòng kiểm tra lại.')
        else:
            login(request, user)
            messages.success(request, "Chào mừng bạn đến với Smart Restaurant!")
            return redirect("customer_home")
    return render(request, "customer/auth/register.html", {"form": form, "page": "register"})


@require_POST
def logout_view(request):
    logout(request)
    from .login_workspace import request_workspace
    namespace = request_workspace(request)
    if namespace in ('admin', 'staff'):
        return redirect('login')
    return redirect('customer_home')


@login_required
def management(request):
    if not can_manage(request.user):
        raise PermissionDenied("Bạn không có quyền truy cập khu vực quản lý.")
    if get_role(request.user)=='STAFF':
        from .staff_portal import dashboard
        from .pos_presentation import workspace
        return render(request,'staff/dashboard.html',{**dashboard(request), **workspace(request)})
    from .rbac import management_access
    access = management_access(request.user)
    from .control_center import snapshot
    control=snapshot(request)
    if request.GET.get('control_data')=='1':
        from django.http import JsonResponse
        from django.template.loader import render_to_string
        control['fragment']=render_to_string('admin/dashboard/control_content.html',{'control_center':control})
        response=JsonResponse(control)
        response['Cache-Control']='no-store'
        return response
    return render(request, 'admin/dashboard.html', {
        'admin_page': 'dashboard',
        'admin_identity': {'name': request.user.get_full_name() or request.user.username},
        'dishes': get_dishes(include_unavailable=True) if access['view_menu'] else [],
        'rbac_access': access,
        'control_center':control,
    })


@role_required('ADMIN', 'MANAGER', 'STAFF')
def staff_home(request):
    from .staff_portal import dashboard, operations_summary
    if request.GET.get('view') == 'pos' or {'table', 'scope', 'assigned'} & request.GET.keys():
        from .pos_presentation import workspace
        return render(request, 'staff/dashboard.html', workspace(request))
    return render(request, 'staff/overview_workspace.html', {
        **dashboard(request), 'operations': operations_summary(request),
    })


@login_required
def profile(request):
    from .rbac import get_role
    from .forms import AccountContactForm
    form = AccountContactForm(request.user, request.POST if request.method == 'POST' else None)
    if request.method=='POST' and form.is_valid():
        try:
            form.save()
        except (ValidationError, IntegrityError):
            form.add_error(None, 'Thông tin liên hệ bị trùng hoặc không hợp lệ. Vui lòng kiểm tra lại.')
        else:
            messages.success(request, 'Đã cập nhật thông tin cá nhân.')
            return redirect('customer_profile')
    role = get_role(request.user)
    context = {'staff_page': 'profile', 'admin_page': 'personal-profile', 'profile_form': form}
    if role == 'CUSTOMER':
        from . import membership_service
        from .ai.hybrid_service import operational_recommend
        profile = operational_recommend(request.user, audit=True, evaluate_models=False)
        context.update(member=membership_service.status(request.user.pk),
                       discounts_enabled=membership_service.enabled(),
                       favorite_dishes=profile['favorites'],
                       recent_dishes=profile['history'][:5])
    template = {
        'STAFF': 'staff/profile.html',
        'MANAGER': 'admin/system/personal-profile.html',
        'ADMIN': 'admin/system/personal-profile.html',
    }.get(role, 'customer/account/profile.html')
    return render(request, template, context)


@login_required
def account_password_change(request):
    from django.contrib.auth import update_session_auth_hash
    from django.contrib.auth.forms import PasswordChangeForm

    form = PasswordChangeForm(request.user, request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        update_session_auth_hash(request, form.save())
        messages.success(request, 'Đã đổi mật khẩu.')
        return redirect('customer_profile')
    return render(request, 'customer/account/password_change.html', {'form': form})


def cart(request):
    from .table_qr import table_context
    suggestions = contextual_dishes(request)
    qr = table_context(request, checkout=True)
    if qr.get('qr_table'):
        from .customer_booking_workspace import cart_preview
        from .membership_service import quote
        preview = cart_preview(request)
        rows = preview['selected_food']
        response = render(request, "customer/cart.html", {
            "rows": rows, "total": preview['food_total'], "combo_rows": preview['combo_rows'],
            "cart_errors": preview['cart_errors'], "qr_cart_count": preview['food_count'],
            "has_unpriced": any(dish['price'] is None for dish in rows),
            "membership_quote": quote(request.user, preview['cart_subtotal']), "page": "cart", "suggestions": suggestions, **qr,
        })
        response['Cache-Control'] = 'no-store'
        return response
    quantities = session_cart(request)
    rows = []
    dishes = get_dishes()
    active_ids = {str(d["id"]) for d in dishes}
    quantities = {key: value for key, value in quantities.items() if key in active_ids}
    if quantities != session_cart(request):
        request.session["cart"] = quantities
    for dish in dishes:
        quantity = quantities.get(str(dish["id"]), 0)
        if quantity:
            rows.append({**dish, "quantity": quantity, "subtotal": format_money(dish["price"] * quantity) + " VND" if dish["price"] is not None else "Liên hệ"})
    from .module07_cart import enrich_preview
    preview=enrich_preview(request,rows)
    response = render(request, "customer/cart.html", {"rows": preview['rows'], "total": format_money(preview['total']), "combo_rows":preview['combo_rows'], "cart_errors":preview['errors'], "has_unpriced": any(d["price"] is None for d in rows), "page": "cart", "suggestions": suggestions, **qr})
    response['Cache-Control'] = 'no-store'
    return response


@require_POST
def update_cart(request, dish_id):
    item = get_object_or_404(MenuItem.objects.select_related("category"), pk=dish_id)
    quantities = session_cart(request).copy()
    key = str(dish_id)
    action = request.POST.get("action", "add")
    current = quantities.get(key, 0)
    if isinstance(current,bool) or not isinstance(current,int) or not 0 <= current <= 99:
        current = 0
    if action == "remove":
        quantities.pop(key, None)
    elif action == "decrease":
        if current <= 1:
            quantities.pop(key, None)
        else:
            quantities[key] = current - 1
    elif action == "add":
        if not item.is_available or not item.category.is_active:
            return JsonResponse({"error": "Món đang ngừng phục vụ."}, status=400)
        from .cart_service import add_to_cart
        try:
            quantity=int(request.POST.get('quantity','1'))
            if not 1<=quantity<=99: raise ValueError
        except (ValueError,TypeError): return JsonResponse({'error':'Số lượng phải từ 1 đến 99.'},status=400)
        if request.POST.get('topping_selection')=='1':
            from .commerce_service import identifiers
            from .models import Topping
            try:
                ids=identifiers(request.POST.getlist('toppings'))
                if Topping.objects.filter(pk__in=ids,is_available=True,menu_items=item).distinct().count()!=len(ids): raise ValidationError('Topping không hợp lệ.')
            except ValidationError as exc: return JsonResponse({'error':' '.join(exc.messages)},status=400)
            selected=request.session.get('topping_cart',{}).copy(); selected[key]=ids; request.session['topping_cart']=selected
        try: quantities = add_to_cart(request,item,quantity,cap=True)
        except ValidationError as exc: return JsonResponse({'error':' '.join(exc.messages)},status=400)
    else:
        return JsonResponse({"error": "Thao tác không hợp lệ."}, status=400)
    request.session["cart"] = quantities
    if key not in quantities:
        selected=request.session.get('topping_cart',{}).copy(); selected.pop(key,None); request.session['topping_cart']=selected
    if "application/json" in request.headers.get("Accept", ""):
        from .customer_booking_workspace import cart_preview
        preview = cart_preview(request)
        warning = next((row['stock_warning'] for row in preview['selected_food'] if row['id'] == dish_id), '')
        message = 'Đã cập nhật giỏ món.'
        if action == 'add' and warning:
            message = f'{message} {warning}'
        return JsonResponse({"food_count": preview["food_count"], "food_total": preview["food_total"],
                             "count": sum(quantities.values()), "message": message})
    if request.POST.get("return_to") == "booking_menu":
        return redirect(reverse('customer_menu') + '?from=booking')
    if request.POST.get('return_to') == 'booking':
        return redirect(reverse('customer_booking') + '?view=new')
    return redirect('customer_cart')


def booking(request):
    if request.method == 'GET' and not request.GET:
        upcoming = []
        if request.user.is_authenticated:
            from django.utils import timezone
            from .models import Booking
            upcoming = Booking.objects.filter(user=request.user, end_time__gte=timezone.now()).exclude(
                status='CANCELLED',
            ).order_by('start_time')[:3]
        return render(request, 'customer/service_choice.html', {'page': 'booking', 'upcoming': upcoming})
    if request.method == 'GET' and request.GET.get('view') == 'dine-in':
        from .table_qr import table_context
        if table_context(request).get('qr_table'):
            return redirect('customer_menu')
        from .booking_workspace import dine_in_floor
        response = render(request, 'customer/dine_in.html', {'page': 'booking', **dine_in_floor()})
        response['Cache-Control'] = 'no-store'
        return response
    if (request.GET.get('view') == 'new' or request.method == 'POST') and request.session.get('table_qr'):
        from .table_qr import restore_regular_cart
        restore_regular_cart(request)
    if not request.user.is_authenticated and (request.method != 'GET' or request.GET.get('view') in ('mine', 'success') or 'tab' in request.GET):
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    from .customer_booking_workspace import workspace
    return workspace(request)


@login_required
@require_POST
def cancel_booking(request, booking_id):
    from .models import Booking
    from .booking_service import transition_booking
    reservation = get_object_or_404(Booking, pk=booking_id, user=request.user)
    deposit=getattr(reservation,'deposit',None)
    if deposit and deposit.status=='SUCCEEDED' and reservation.status!='CANCELLED' and request.POST.get('accept_forfeit')!='1':
        messages.error(request,'Hủy đặt bàn sẽ mất toàn bộ tiền cọc đã thanh toán. Vui lòng xác nhận điều kiện trước khi hủy.')
        return redirect(reverse('customer_booking') + '?view=mine')
    try:
        transition_booking(reservation.pk, Booking.Status.CANCELLED, owner=request.user,accept_forfeit=request.POST.get('accept_forfeit')=='1')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
    else:
        messages.success(request, f'Đã hủy đặt bàn #{reservation.pk}. Khung giờ đã giữ được giải phóng.'+(' Tiền cọc đã thanh toán không được hoàn lại.' if deposit and deposit.status=='SUCCEEDED' else ''))
    if getattr(reservation,'deposit',None): return redirect('booking_deposit',pk=reservation.pk)
    return redirect(reverse('customer_booking') + '?view=mine')


@login_required
@require_POST
def rebook_booking(request,booking_id):
    from .customer_booking_workspace import DRAFT_KEY
    from .models import Booking
    source=get_object_or_404(Booking.objects.prefetch_related('preorder_items__menu_item__category'),pk=booking_id,user=request.user)
    request.session[DRAFT_KEY]={'owner':request.user.pk,'fields':{'name':source.name,'phone':source.phone,'guests':str(source.guests),'note':f'Đặt lại từ booking #{source.pk}','date':'','time':''}}
    request.session.pop('booking_confirmation',None)
    if request.POST.get('copy_food')=='1':
        cart={};skipped=False
        for line in source.preorder_items.all():
            item=line.menu_item
            if item.is_available and item.category.is_active and item.price is not None and not line.extras:
                cart[str(item.pk)]=min(99,cart.get(str(item.pk),0)+line.quantity)
            else: skipped=True
        request.session['cart']=cart
        request.session['topping_cart']={};request.session['combo_cart']={}
        if skipped: messages.warning(request,'Một số món hoặc tùy chọn cũ không thể dùng lại. Vui lòng kiểm tra và chọn lại trong thực đơn.')
    messages.info(request,'Đã chuẩn bị bản nháp đặt lại. Chọn ngày giờ mới, kiểm tra món và giá hiện tại trước khi gửi. Tiền cọc cũ không chuyển sang đơn mới.')
    return redirect(reverse('customer_booking')+'?view=new')


def about(request):
    return render(request, "customer/about.html", {"page": "about"})


def membership_overview(request):
    return redirect('loyalty_customer', permanent=True)


def offers(request):
    dishes = [dish for dish in get_dishes()[4:] if dish['is_orderable']]
    return render(request, "customer/recommendations.html", {"dishes": dishes, "page": "offers"})



def food_detail(request, dish_id):
    item = get_object_or_404(menu_items(), pk=dish_id)
    from .menu_service import recipe_stock, recipe_capacity, stock_warning
    recipes, pending = recipe_stock()
    lines = recipes.get(item.pk, ())
    dish = serialize_item(item, warning=stock_warning(lines, pending),
                          capacity=recipe_capacity(lines, pending))
    related = contextual_dishes(request, anchor=item.pk, strategy='similar')
    pairing = contextual_dishes(request, anchor=item.pk, skip=[row['id'] for row in related])
    from django.db.models import Avg
    from .customer_booking_workspace import menu_context
    return render(request, "customer/food-detail.html", {"dish": dish, "related": related, "pairing": pairing,'recipe_summary':item.recipe_lines.select_related('ingredient'), "toppings":item.toppings.filter(is_available=True), "rating":item.reviews.filter(is_visible=True).aggregate(n=Avg('rating'))['n'], "page": "menu", **menu_context(request)})


def contextual_dishes(request, *, anchor=None, strategy='pairing', skip=()):
    from .ai.hybrid_service import operational_recommend
    from .menu_service import validated_cart_quantities
    try:
        cart = validated_cart_quantities(session_cart(request))
    except ValidationError:
        cart = {}
    anchors = [anchor] if anchor else list(cart)
    if not anchors:
        return []
    from .report_service import management_report_source
    result = operational_recommend(request.user, n=3, anchors=anchors, strategy=strategy, source=management_report_source(request),
                                    skip=[*cart, *anchors, *skip], cart=cart)
    return [{**row['dish'], 'recommendation_reason': row['reason']} for row in result['recommendations']]


@role_required('ADMIN', 'MANAGER', 'STAFF')
def admin_menu_form(request, dish_id=None):
    permission = 'customers.add_menuitem' if dish_id is None else 'customers.change_menuitem'
    if not has_capability(request.user, permission):
        raise PermissionDenied("Bạn chưa được cấp quyền sửa thực đơn.")
    item = get_object_or_404(MenuItem, pk=dish_id) if dish_id is not None else None
    form = MenuItemForm(request.POST if request.method == 'POST' else None, instance=item)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, "Đã lưu món ăn / đồ uống.")
        return redirect(reverse('admin_home') + '#menu')
    return render(request, 'admin/restaurant/menu-form.html', {'form': form, 'item': item, 'admin_page':'menu'})


@capability_required('customers.change_menuitem')
@require_POST
def admin_menu_toggle(request, dish_id):
    item = get_object_or_404(MenuItem, pk=dish_id)
    value = request.POST.get('is_available')
    if value not in ('true', 'false'):
        return JsonResponse({'error': 'Trạng thái không hợp lệ.'}, status=400)
    item.is_available = value == 'true'
    item.save(update_fields=['is_available', 'updated_at'])
    return redirect(reverse('admin_home') + '#menu')


@role_required('ADMIN')
def account_list(request):
    from django.contrib.auth.models import User
    from django.db.models import Q
    from django.core.paginator import Paginator
    from .rbac import get_assigned_role
    query = request.GET.get('q', '').strip()
    from .account_identity import ROLE_LABELS, phone_for, account_name, account_state
    role_filter, status = request.GET.get('role', ''), request.GET.get('status', '')
    users = User.objects.select_related('account_contact', 'employee').prefetch_related('groups').order_by('id')
    if query:
        from django.db.models import Value
        from django.db.models.functions import Concat
        users = users.annotate(search_name=Concat('first_name', Value(' '), 'last_name'))
        users = users.filter(Q(username__icontains=query) | Q(email__icontains=query) | Q(search_name__icontains=query) |
                             Q(first_name__icontains=query) | Q(last_name__icontains=query) |
                             Q(employee__full_name__icontains=query) |
                             Q(account_contact__phone__icontains=query) | Q(employee__phone__icontains=query))
    if status in ('active', 'inactive'):
        users = users.filter(is_active=status == 'active')
    users = [user for user in users if (not role_filter or get_assigned_role(user) == role_filter)
             and (status != 'pending' or account_state(user) == 'pending')]
    if status == 'active':
        users = [user for user in users if account_state(user) == 'active']
    if status == 'inactive':
        users = [user for user in users if account_state(user) == 'inactive']
    page = Paginator(users, 30).get_page(request.GET.get('page'))
    rows = [{'user': user, 'name': account_name(user), 'state': account_state(user),
             'role': ROLE_LABELS.get(get_assigned_role(user), 'Chưa phân quyền'), 'phone': phone_for(user),
             'can_edit': not user.is_superuser or request.user.is_superuser} for user in page]
    return render(request, 'admin/system/accounts.html', {'rows': rows, 'pagination': page, 'query': query,
        'role_filter': role_filter, 'status_filter': status, 'role_options': ROLE_LABELS.items(), 'admin_page': 'accounts'})


@role_required('ADMIN')
def account_edit(request, user_id):
    from django.contrib.auth.models import User
    from django.core.exceptions import ValidationError
    from .account_forms import AccountManagementForm
    from .account_service import update_account
    from .rbac import get_assigned_role
    target = get_object_or_404(User, pk=user_id)
    if target.is_superuser and not request.user.is_superuser:
        raise PermissionDenied('Chỉ quản trị viên cấp cao được quản lý tài khoản này.')
    form = AccountManagementForm(request.POST if request.method == 'POST' else None, target=target)
    if request.method == 'POST' and form.is_valid():
        try:
            update_account(request.user, target.pk, form.cleaned_data['role'], form.cleaned_data['is_active'],
                           details=None if form.legacy_role_only else form.cleaned_data)
        except (ValidationError, IntegrityError) as exc:
            if isinstance(exc, ValidationError) and hasattr(exc, 'error_dict'):
                for field, errors in exc.message_dict.items():
                    form.add_error(field if field in form.fields else None, errors)
            else:
                form.add_error(None, exc if isinstance(exc, ValidationError) else 'Thông tin định danh đã được sử dụng.')
        else:
            messages.success(request, 'Đã cập nhật thông tin tài khoản.')
            return redirect('admin_accounts')
    return render(request, 'admin/system/account-edit.html', {'form': form, 'target': target, 'admin_page': 'accounts'})


@role_required('ADMIN')
def account_add(request):
    from .account_forms import AccountManagementForm
    from .account_service import create_account
    form = AccountManagementForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        try:
            target = create_account(request.user, form.cleaned_data)
        except (ValidationError, IntegrityError) as error:
            form.add_error(None, error if isinstance(error, ValidationError) and not hasattr(error, 'error_dict')
                           else 'Thông tin định danh bị trùng hoặc không hợp lệ. Vui lòng kiểm tra lại.')
        else:
            messages.success(request, 'Đã tạo tài khoản.')
            return redirect('admin_account_detail', user_id=target.pk)
    return render(request, 'admin/system/account-edit.html', {'form': form, 'admin_page': 'accounts'})


def account_target(actor, user_id):
    from django.contrib.auth import get_user_model
    target = get_object_or_404(get_user_model().objects.select_related('account_contact', 'employee').prefetch_related('groups'), pk=user_id)
    if target.is_superuser and not actor.is_superuser:
        raise PermissionDenied('Chỉ quản trị viên cấp cao được quản lý tài khoản này.')
    return target


@role_required('ADMIN')
def account_detail(request, user_id):
    from .account_identity import ROLE_LABELS, phone_for, account_name, account_state
    from .rbac import get_assigned_role
    target = account_target(request.user, user_id)
    return render(request, 'admin/system/account-detail.html', {'target': target,
        'role_label': ROLE_LABELS.get(get_assigned_role(target), 'Chưa phân quyền'),
        'phone': phone_for(target), 'account_name': account_name(target), 'account_state': account_state(target),
        'admin_page': 'accounts'})


@role_required('ADMIN')
def account_activate(request, user_id):
    from .account_forms import AccountManagementForm
    from .account_service import activate_account
    target = account_target(request.user, user_id)
    if target.has_usable_password():
        messages.info(request, 'Tài khoản đã được kích hoạt.')
        return redirect('admin_account_detail', user_id=target.pk)
    form = AccountManagementForm(request.POST if request.method == 'POST' else None,
                                 target=target, activate=True)
    if request.method == 'POST' and form.is_valid():
        try:
            activate_account(request.user, target.pk, form.cleaned_data)
        except (ValidationError, IntegrityError):
            form.add_error(None, 'Không thể kích hoạt: thông tin định danh bị trùng, dữ liệu đã thay đổi hoặc chưa hợp lệ.')
        else:
            messages.success(request, 'Đã kích hoạt tài khoản trên hồ sơ hiện có; lịch sử được giữ nguyên.')
            return redirect('admin_account_detail', user_id=target.pk)
    return render(request, 'admin/system/account-edit.html', {'target': target, 'form': form,
        'activation': True, 'admin_page': 'accounts'})


@role_required('ADMIN')
def account_password_reset(request, user_id):
    from .account_forms import AccountPasswordForm
    from .account_service import reset_account_password
    from django.contrib.auth import update_session_auth_hash
    target = account_target(request.user, user_id)
    if not target.has_usable_password():
        return redirect('admin_account_activate', user_id=target.pk)
    form = AccountPasswordForm(target, request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        target = reset_account_password(request.user, target.pk, form.cleaned_data['new_password1'])
        if target.pk == request.user.pk:
            update_session_auth_hash(request, target)
        messages.success(request, 'Đã đặt lại mật khẩu. Các phiên cũ của tài khoản sẽ hết hiệu lực.')
        return redirect('admin_account_detail', user_id=target.pk)
    return render(request, 'admin/system/account-edit.html', {'target': target, 'form': form,
        'password_reset': True, 'admin_page': 'accounts'})


@role_required('ADMIN')
@require_POST
def account_delete(request, user_id):
    from .account_service import delete_account
    account_target(request.user, user_id)
    try:
        removed = delete_account(request.user, user_id)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    else:
        messages.success(request, 'Đã xóa tài khoản chưa có nghiệp vụ.' if removed else
                         'Tài khoản có dữ liệu liên quan đã được ngừng hoạt động; lịch sử được giữ nguyên.')
    return redirect('admin_accounts')
