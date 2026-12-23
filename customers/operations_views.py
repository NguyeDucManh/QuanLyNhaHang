"""Small server-rendered additions to the approved management/customer shells."""
import uuid
from datetime import timedelta
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Sum, Q, F
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST, require_GET
from django.utils.dateparse import parse_date as parse_date_value
from django.utils import timezone
from django.conf import settings
from .models import PurchaseOrder, PurchaseOrderItem, Supplier, Ingredient, AuditLog, CustomerLoyalty, LoyaltyTransaction, BookingWaitlist, Booking, Order, RestaurantTable, Category, Invoice, StockReceiptItem
from .rbac import capability_required, get_role, has_capability
from . import purchasing_service as purchasing
from . import booking_advanced_service as advanced


def parse_date(value):
    try: return parse_date_value(value)
    except (ValueError,TypeError): return None


def paginate(request, rows): return Paginator(rows,25).get_page(request.GET.get('page'))


def page(request, title, **context):
    section=context.pop('section',{'form':'purchase-orders','prices':'transactions','booking-ops':'bookings','table-history':'tables'}.get(context.get('kind'),'operations'))
    return render(request,'admin/operations/workspace.html',dict(title=title,admin_page=section,**context))


class POForm(forms.Form):
    supplier = forms.ModelChoiceField(Supplier.objects.filter(is_active=True), label='Nhà cung cấp', empty_label='Chọn nhà cung cấp')
    expected_date = forms.DateField(required=False,label='Ngày dự kiến',widget=forms.DateInput(attrs={'type':'date'}))
    note = forms.CharField(required=False,max_length=1000,label='Ghi chú',widget=forms.Textarea(attrs={'rows':2}))
    request_key = forms.UUIDField(widget=forms.HiddenInput)


class POLineForm(forms.Form):
    ingredient = forms.ModelChoiceField(Ingredient.objects.filter(is_active=True),label='Nguyên liệu',empty_label='Chọn nguyên liệu')
    quantity = forms.DecimalField(min_value=.001,max_digits=12,decimal_places=3,label='Số đặt (đơn vị kho)')
    unit_price = forms.DecimalField(min_value=0,max_digits=12,decimal_places=2,label='Đơn giá / đơn vị kho')


@capability_required('customers.view_purchaseorder')
def purchase_orders(request):
    rows=PurchaseOrder.objects.select_related('supplier','created_by').annotate(ordered_lines=Count('items'),received_lines=Count('items',filter=Q(items__quantity_received=F('items__quantity_ordered')))).order_by('-created_at','-pk')
    if request.GET.get('status') in PurchaseOrder.Status.values: rows=rows.filter(status=request.GET['status'])
    if request.GET.get('q'): rows=rows.filter(code__icontains=request.GET['q'])
    return page(request,'Đơn mua hàng',section='purchase-orders',kind='po-list',pagination=paginate(request,rows),statuses=PurchaseOrder.Status.choices,can_add=has_capability(request.user,'customers.add_purchaseorder'))


@capability_required('customers.add_purchaseorder')
def purchase_add(request):
    return purchase_form(request)


@capability_required('customers.change_purchaseorder')
def purchase_edit(request, pk):
    po = get_object_or_404(PurchaseOrder, pk=pk)
    if po.status != PurchaseOrder.Status.DRAFT:
        messages.error(request, 'Chỉ sửa được đơn mua đang soạn.')
        return redirect('purchase_order_detail', pk=pk)
    return purchase_form(request, po=po)


def purchase_form(request, *, po=None):
    LineSet=forms.formset_factory(POLineForm,extra=0 if po is None else 1,max_num=50,validate_max=True,min_num=1,validate_min=True,can_delete=po is not None)
    initial = {'request_key': uuid.uuid4()}
    suggested = []
    if po is not None:
        initial.update(supplier=po.supplier_id, expected_date=po.expected_date, note=po.note)
        suggested = [{'ingredient': line.ingredient_id, 'quantity': line.quantity_ordered, 'unit_price': line.unit_price}
                     for line in po.items.all()]
    ingredient_id = request.GET.get('ingredient', '')
    if po is None and request.method == 'GET' and ingredient_id.isascii() and ingredient_id.isdecimal() and len(ingredient_id) <= 18:
        from .ai.inventory_ai_service import warehouse_forecast

        from .report_service import management_report_source

        rows, _, _ = warehouse_forecast(source=management_report_source(request))
        row = next((row for row in rows if row['ingredient'].pk == int(ingredient_id)
                    and row['ingredient'].is_active and row['recommended_purchase']), None)
        if row:
            suggested = [{'ingredient': row['ingredient'], 'quantity': row['recommended_purchase'],
                          'unit_price': row['ingredient'].default_purchase_price}]
            if row['supplier'] and row['supplier'].is_active:
                initial['supplier'] = row['supplier']
    form=POForm(request.POST or None,initial=initial)
    lines=LineSet(request.POST or None,initial=suggested)
    if request.method=='POST' and form.is_valid() and lines.is_valid():
        values = form.cleaned_data.copy()
        items = [line.cleaned_data for line in lines if line.cleaned_data and not line.cleaned_data.get('DELETE')]
        try:
            if po is None:
                po = purchasing.create_purchase_order(actor=request.user, items=items, **values)
            else:
                values.pop('request_key')
                po = purchasing.revise_purchase_order(po.pk, actor=request.user, items=items, **values)
        except ValidationError as exc: form.add_error(None,exc)
        else: return redirect('purchase_order_detail',pk=po.pk)
    catalog = {item.pk: {'price': item.default_purchase_price, 'unit': item.get_unit_display()}
               for item in Ingredient.objects.filter(is_active=True)}
    return page(request,'Sửa đơn mua hàng' if po else 'Tạo đơn mua hàng',kind='form',form=form,
                formset=lines,purchase_price_catalog=catalog)


@capability_required('customers.view_purchaseorder')
def purchase_detail(request,pk):
    po=get_object_or_404(PurchaseOrder.objects.select_related('supplier','created_by','approved_by'),pk=pk)
    rows=list(po.items.select_related('ingredient'))
    return page(request,po.code,section='purchase-orders',kind='po-detail',po=po,lines=rows,receivings=po.receivings.select_related('receipt','created_by').prefetch_related('receipt__items__ingredient'),request_key=uuid.uuid4(),can_change=has_capability(request.user,'customers.change_purchaseorder'),can_approve=has_capability(request.user,'customers.approve_purchaseorder'),can_receive=all(has_capability(request.user,'customers.'+p) for p in ['receive_purchaseorder','add_stockreceipt','change_stockreceipt']))


@require_POST
@capability_required('customers.view_purchaseorder')
def purchase_action(request,pk):
    get_object_or_404(PurchaseOrder,pk=pk)
    try:
        if request.POST.get('action')=='receive':
            date=parse_date(request.POST.get('date',''))
            if date is None: raise ValidationError('Ngày nhận không hợp lệ.')
            items=[]
            for row in PurchaseOrderItem.objects.filter(purchase_order_id=pk):
                quantity=request.POST.get(f'quantity_{row.pk}','').strip()
                if quantity and quantity!='0': items.append({'item_id':row.pk,'quantity':quantity,'unit_price':request.POST.get(f'price_{row.pk}') or None})
            purchasing.receive_purchase_order(pk,actor=request.user,items=items,date=date,request_key=request.POST.get('request_key'),note=request.POST.get('note',''))
        else: purchasing.transition_purchase_order(pk,request.POST.get('action'),actor=request.user)
    except ValidationError as exc: messages.error(request,'; '.join(exc.messages))
    else: messages.success(request,'Đã cập nhật đơn mua hàng.')
    return redirect('purchase_order_detail',pk=pk)


@capability_required('customers.view_stockreceipt')
def prices(request):
    return page(request,'Lịch sử giá mua theo nhà cung cấp',kind='prices',pagination=paginate(request,purchasing.supplier_prices()),history=paginate(request,StockReceiptItem.objects.filter(receipt__status='CONFIRMED').select_related('receipt__supplier','ingredient').order_by('-receipt__date','-pk')))


@capability_required('customers.view_recipeingredient')
def food_cost(request):
    from .food_cost_service import food_cost_report
    from .settled_sales import sales_source
    category=request.GET.get('category','')
    if category and not category.isdigit(): category=''
    rows=food_cost_report(request.GET.get('q',''),category)
    sorting=request.GET.get('sort','name')
    if sorting in ('cost','percentage','profit'): rows.sort(key=lambda i:(i[sorting] is None,i[sorting] or 0))
    else: rows.sort(key=lambda i:i['menu'].name)
    return page(request,'Giá vốn món',section='food-cost',kind='food-cost',pagination=paginate(request,rows),
                categories=Category.objects.filter(is_active=True), sales_source=sales_source(),
                can_edit_menu=has_capability(request.user, 'customers.change_menuitem'))


@require_GET
@capability_required('customers.view_auditlog')
def audit_logs(request):
    rows=AuditLog.objects.select_related('actor')
    for key in ('entity_type','action','entity_id'):
        if request.GET.get(key): rows=rows.filter(**{key:request.GET[key]})
    if request.GET.get('actor'): rows=rows.filter(actor__username__icontains=request.GET['actor'])
    for field,lookup in [('from','created_at__date__gte'),('to','created_at__date__lte')]:
        value=parse_date(request.GET.get(field,''))
        if value: rows=rows.filter(**{lookup:value})
    return page(request,'Nhật ký hệ thống',section='audit-log',kind='audit',pagination=paginate(request,rows))


@capability_required('customers.view_customerloyalty')
def loyalty_management(request):
    accounts=CustomerLoyalty.objects.select_related('customer').order_by('-lifetime_points','pk')
    if request.GET.get('q'): accounts=accounts.filter(customer__username__icontains=request.GET['q'])
    # Separate aggregation avoids multiplying invoices by loyalty ledger rows.
    pagination=paginate(request,accounts)
    customers=[account.customer_id for account in pagination]
    spend={i['order__customer_id']:i for i in Invoice.objects.filter(status='PAID',order__status='COMPLETED',order__customer_id__in=customers).values('order__customer_id').annotate(spend=Sum('total_amount'),orders=Count('pk'))}
    for account in pagination: account.summary=spend.get(account.customer_id,{})
    return page(request,'Thành viên khách hàng',section='loyalty',kind='loyalty',pagination=pagination,can_adjust=has_capability(request.user,'customers.adjust_customerloyalty'),request_key=uuid.uuid4())


@require_POST
@capability_required('customers.adjust_customerloyalty')
def loyalty_adjust(request,pk):
    from .loyalty_service import adjust_points
    from django.contrib.auth import get_user_model
    get_object_or_404(get_user_model(),pk=pk)
    try:
        try: points=int(request.POST.get('points',''))
        except ValueError: raise ValidationError('Điểm phải là số nguyên.')
        adjust_points(pk,actor=request.user,points=points,reason=request.POST.get('reason',''),request_key=request.POST.get('request_key'))
    except ValidationError as exc: messages.error(request,'; '.join(exc.messages))
    else: messages.success(request,'Đã điều chỉnh điểm và lưu nhật ký.')
    return redirect('loyalty_management')


def loyalty_customer(request):
    from decimal import Decimal
    from .membership_service import policy, status, tier_name
    from .models import Invoice

    tiers, _ = policy()
    tiers = [{**tier, 'name': tier.get('name') or tier_name(tier['tier'])}
             for tier in tiers if tier.get('active', True)]
    if not request.user.is_authenticated or get_role(request.user) != 'CUSTOMER':
        levels = [{**tier, 'minimum': Decimal(tier['minimum']), 'percent': Decimal(tier['percent'])} for tier in tiers]
        return render(request, 'customer/membership.html', {'page': 'membership', 'levels': levels})
    member = status(request.user.pk, tiers=tiers)
    levels = [{**tier, 'minimum': Decimal(tier['minimum']), 'percent': Decimal(tier['percent']),
               'current': tier['tier'] == member['tier'], 'reached': member['spend'] >= Decimal(tier['minimum'])}
              for tier in tiers]
    account = CustomerLoyalty.objects.filter(customer=request.user).first()
    pagination = paginate(request, LoyaltyTransaction.objects.filter(customer=request.user))
    invoice_ids = [row.source_id for row in pagination if row.source_type == 'INVOICE'
                   and row.source_id.isascii() and row.source_id.isdecimal() and len(row.source_id) <= 18]
    invoices = Invoice.objects.filter(pk__in=invoice_ids, order__customer=request.user).in_bulk()
    history = [(row, invoices.get(int(row.source_id)) if row.source_id in invoice_ids else None)
               for row in pagination]
    response = render(request, 'customer/membership.html', {'page': 'membership', 'member': member,
                  'account': account, 'levels': levels, 'pagination': pagination, 'history': history})
    response['Cache-Control'] = 'private, no-store'
    return response


class WaitlistForm(forms.Form):
    name=forms.CharField(max_length=100,label='Họ tên')
    phone=forms.CharField(max_length=20,label='Điện thoại')
    date=forms.DateField(label='Ngày',widget=forms.DateInput(attrs={'type':'date'}))
    time=forms.TimeField(label='Giờ',widget=forms.TimeInput(attrs={'type':'time'}))
    guests=forms.IntegerField(min_value=1,max_value=20,label='Số khách')
    note=forms.CharField(max_length=500,required=False,label='Ghi chú')
    consent=forms.BooleanField(label='Tôi đồng ý tham gia danh sách chờ khi hết bàn')
    request_key=forms.UUIDField(widget=forms.HiddenInput)


@login_required
def waitlist_customer(request):
    form=WaitlistForm(request.POST or None,initial={'name':request.user.get_full_name(),'request_key':uuid.uuid4()})
    if request.method=='POST' and form.is_valid():
        try: advanced.join_waitlist(customer=request.user,**form.cleaned_data)
        except ValidationError as exc: form.add_error(None,exc)
        else: messages.success(request,'Đã ghi nhận yêu cầu chờ bàn.');return redirect('waitlist_customer')
    return render(request,'customer/operations.html',{'kind':'waitlist','form':form,'pagination':paginate(request,BookingWaitlist.objects.filter(customer=request.user).select_related('booking'))})


@capability_required('customers.view_bookingwaitlist')
def waitlist_management(request):
    from django.contrib.auth import get_user_model

    entries = BookingWaitlist.objects.select_related('customer', 'booking')
    counts = dict(entries.order_by().values('status').annotate(total=Count('pk')).values_list('status', 'total'))
    form = None
    if has_capability(request.user, 'customers.add_bookingwaitlist'):
        class DeskWaitlistForm(WaitlistForm):
            customer = forms.ModelChoiceField(get_user_model().objects.none(), label='Tài khoản khách',
                                              required=False, empty_label='Khách vãng lai')

        next_minute = (timezone.localtime()+timedelta(minutes=1)).replace(second=0, microsecond=0)
        form = DeskWaitlistForm(request.POST or None, initial={'request_key': uuid.uuid4(),
                                'date': next_minute.date(), 'time': next_minute.time()})
        form.fields['customer'].queryset = get_user_model().objects.filter(is_active=True, groups__name='CUSTOMER').distinct().order_by('username')
        if request.method == 'POST' and form.is_valid():
            try:
                advanced.join_waitlist(actor=request.user, **form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, 'Đã thêm khách vào danh sách chờ.')
                return redirect('waitlist_management')
    elif request.method == 'POST':
        raise PermissionDenied
    return page(request, 'Danh sách chờ bàn', section='waitlist', kind='waitlist',
                pagination=paginate(request, entries), waitlist_counts=counts, waitlist_form=form,
                can_convert=has_capability(request.user, 'customers.convert_bookingwaitlist'),
                can_cancel=has_capability(request.user, 'customers.change_bookingwaitlist'))


@require_POST
@login_required
def waitlist_action(request,pk):
    get_object_or_404(BookingWaitlist,pk=pk)
    try:
        if request.POST.get('action')=='convert': advanced.convert_waitlist(pk,actor=request.user)
        elif request.POST.get('action')=='offer': advanced.offer_waitlist(pk,actor=request.user)
        elif request.POST.get('action')=='cancel': advanced.cancel_waitlist(pk,actor=request.user)
        else: raise ValidationError('Thao tác không hợp lệ.')
    except ValidationError as exc: messages.error(request,'; '.join(exc.messages))
    else: messages.success(request,'Đã cập nhật danh sách chờ.')
    return redirect('waitlist_management' if has_capability(request.user,'customers.view_bookingwaitlist') else 'waitlist_customer')


@capability_required('customers.view_booking')
def booking_operations(request,pk):
    booking=get_object_or_404(Booking.objects.select_related('table__area','visit','service_order'),pk=pk)
    if request.method=='POST':
        from django.urls import reverse

        action=request.POST.get('action')
        monitor = request.POST.get('monitor_table') is not None
        try:
            if monitor:
                table_id = request.POST.get('monitor_table', '')
                if action != 'CHECKED_IN' or not table_id.isascii() or not table_id.isdecimal() or len(table_id) > 18:
                    raise ValidationError('Thao tác xác nhận bàn không hợp lệ.')
                advanced.mark_arrival(pk, actor=request.user, state=action, expected_table_id=int(table_id))
            elif action=='transfer':
                try: destination=int(request.POST.get('destination',''))
                except ValueError: raise ValidationError('Chọn bàn đích.')
                advanced.transfer_table(actor=request.user,booking_id=pk,destination_id=destination)
            else: advanced.mark_arrival(pk,actor=request.user,state=action)
        except ValidationError as exc: messages.error(request,'; '.join(exc.messages))
        except PermissionDenied as exc:
            if not monitor or request.headers.get('X-Realtime-Partial') != '1':
                raise
            from django.http import JsonResponse
            return JsonResponse({'error': str(exc) or 'Bạn không có quyền xác nhận khách đến.'}, status=403)
        else: messages.success(request,'Đã cập nhật phục vụ.')
        if monitor:
            booking.refresh_from_db(fields=['table'])
            query = request.GET.copy()
            query = {field: query[field] for field in ('date', 'time', 'area') if field in query}
            from urllib.parse import urlencode
            suffix = '?' + urlencode(query) if query else ''
            return redirect(reverse('booking_monitor') + suffix + f'#monitor-table-{booking.table_id}')
        return redirect('booking_operations',pk=pk)
    visit=getattr(booking,'visit',None);order=getattr(booking,'service_order',None);now=timezone.now()
    pending_arrival=booking.status=='CONFIRMED' and not visit and booking.start_time and booking.end_time
    needs_activation = booking.status == 'CONFIRMED' and (
        not visit or (visit.state == 'CHECKED_IN' and (not order or order.status == 'PENDING'))
    ) and booking.start_time and booking.end_time
    preorder = list(booking.preorder_items.order_by('pk'))
    return page(request,'Phục vụ đặt bàn',kind='booking-ops',booking=booking,
        preorder=preorder, preorder_total=sum(item.quantity * item.unit_price for item in preorder),
        deposit=getattr(booking, 'deposit', None), tables=RestaurantTable.objects.filter(is_active=True,area__is_active=True).exclude(status='MAINTENANCE').exclude(pk=booking.table_id).select_related('area'),
        can_checkin=advanced.can_check_in(request.user) and needs_activation and booking.start_time<=now<booking.end_time,
        can_noshow=has_capability(request.user,'customers.noshow_booking') and pending_arrival and now>=booking.start_time+timedelta(minutes=settings.BOOKING_HOLD_MINUTES) and (not order or order.status=='CANCELLED'),
        can_transfer=has_capability(request.user,'customers.transfer_table') and booking.table_id and booking.status=='CONFIRMED'
        and not booking.additional_tables.exists() and (not order or order.status in ('PENDING','CONFIRMED','PREPARING')))


@capability_required('customers.transfer_table')
def order_transfer(request,pk):
    order=get_object_or_404(Order,pk=pk)
    class TransferForm(forms.Form):
        destination=forms.ModelChoiceField(RestaurantTable.objects.filter(is_active=True).exclude(status='MAINTENANCE'),label='Bàn đích')
        guests=forms.IntegerField(min_value=1,max_value=20,label='Số khách')
    form=TransferForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        try: advanced.transfer_table(actor=request.user,order_id=pk,destination_id=form.cleaned_data['destination'].pk,guests=form.cleaned_data['guests'])
        except ValidationError as exc: form.add_error(None,exc)
        else: return redirect('staff_home')
    return page(request,'Chuyển bàn · '+order.order_number,section='orders',kind='form',form=form)


@capability_required('customers.view_restauranttable')
def table_history(request,pk):
    table=get_object_or_404(RestaurantTable,pk=pk)
    from .booking_service import bookings_for_table
    return page(request,'Lịch sử bàn '+table.code,kind='table-history',table=table,
        bookings=bookings_for_table(Booking.objects.all(), table.pk).select_related('visit').order_by('-created_at')[:30] if has_capability(request.user,'customers.view_booking') else [],
        orders=Order.objects.filter(table=table).order_by('-created_at')[:30] if has_capability(request.user,'customers.view_order') else [],
        events=AuditLog.objects.filter(entity_type='RestaurantTable',entity_id=str(pk)).select_related('actor')[:30] if has_capability(request.user,'customers.view_auditlog') else [])
