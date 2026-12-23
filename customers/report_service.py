"""PostgreSQL facts; financial data is restricted independently of the dashboard."""
from decimal import Decimal
from django.db.models import Count,Sum,Avg,F
from django.db.models.functions import TruncDate,TruncMonth
from .models import Order,OrderItem,Invoice,Payment,Booking,RestaurantTable,Ingredient,StockMovement,Employee,WorkSchedule,Attendance,Payroll,Review,MenuItem,RecipeIngredient,Topping,Combo,Position,Shift
from .rbac import has_capability
from .settled_sales import eligible_invoices, recognized_revenue

def report_data(user, *, start=None, end=None):
    sections=[]
    order_queryset = Order.objects.all()
    booking_queryset = Booking.objects.all()
    invoice_queryset = eligible_invoices(require_customer=False, source="combined")
    settled = Payment.objects.filter(status='SUCCEEDED')
    for bound, suffix in ((start, 'gte'), (end, 'lte')):
        if bound:
            order_queryset = order_queryset.filter(**{f'created_at__date__{suffix}': bound})
            invoice_queryset = invoice_queryset.filter(**{f'paid_at__date__{suffix}': bound})
            booking_queryset = booking_queryset.filter(**{f'date__{suffix}': bound})
            settled = settled.filter(**{f'paid_at__date__{suffix}': bound})
    paid_invoices = invoice_queryset
    settled = settled.filter(invoice__in=paid_invoices)
    real_invoices = paid_invoices.exclude(order__note__startswith=Order.DEMO_TRANSACTION_PREFIX)
    linked_items = OrderItem.objects.filter(order__invoice__in=eligible_invoices(require_customer=False, source="real").filter(pk__in=paid_invoices.values("pk"))).exclude(kitchen_status='CANCELLED')
    if has_capability(user,'customers.view_order'):
        sections.append(('Đơn / Khách / Đặt bàn', [('Order',order_queryset.count()),('Customer có Order',order_queryset.exclude(customer=None).values('customer').distinct().count()),('Booking',booking_queryset.count()),*[(f'Order {x["status"]}',x['n']) for x in order_queryset.values('status').annotate(n=Count('id')).order_by('status')],*[(f'Booking {x["date"]}',x['n']) for x in booking_queryset.values('date').annotate(n=Count('id')).order_by('-date')[:31]]]))
        best=linked_items.values('menu_item__name').annotate(n=Sum('quantity')).order_by('-n')[:10]
        sections.append(('Món bán chạy (đơn đã thanh toán)',[(r['menu_item__name'],r['n']) for r in best]))
    if has_capability(user,'customers.view_invoice') and has_capability(user,'customers.view_payment'):
        demo = settled.filter(invoice__order__note__startswith=Order.DEMO_TRANSACTION_PREFIX)
        paid = settled.exclude(pk__in=demo.values('pk'))
        demo_invoices = paid_invoices.filter(order__note__startswith=Order.DEMO_TRANSACTION_PREFIX)
        if demo_invoices.exists():
            sections.append(('Giao dịch mô phỏng', [
                ('Hóa đơn đã thanh toán mô phỏng', demo_invoices.count()),
                ('Giá trị hóa đơn mô phỏng', demo_invoices.aggregate(n=Sum('total_amount'))['n']),
                ('Tiền cọc mô phỏng đã áp dụng', demo_invoices.aggregate(n=Sum('deposit_applied_amount'))['n']),
                *[(f'Tháng {row["month"]:%m/%Y}', row['n']) for row in
                  demo.annotate(month=TruncMonth('paid_at')).values('month').annotate(n=Sum('amount')).order_by('-month')[:12]],
            ]))
        unpaid_count = Invoice.objects.filter(status='UNPAID').exclude(
            order__note__startswith=Order.DEMO_TRANSACTION_PREFIX).count()
        rows=[('Thực thu',paid.aggregate(n=Sum('amount'))['n'] or Decimal(0)),('Invoice PAID',real_invoices.count()),('Hóa đơn chưa trả hiện tại',unpaid_count)]
        from .membership_models import InvoiceRefund
        from .membership_service import readable
        if readable():
            completed = real_invoices.filter(order__status='COMPLETED')
            gross = completed.aggregate(n=Sum('total_amount'))['n'] or Decimal(0)
            refunds = InvoiceRefund.objects.filter(invoice__in=completed).aggregate(n=Sum('amount'))['n'] or Decimal(0)
            applied = completed.aggregate(n=Sum('deposit_applied_amount'))['n'] or Decimal(0)
            sections.append(('Tổng hợp hóa đơn đã thanh toán', [('Giá trị hóa đơn sau giảm giá', gross),
                ('Tiền cọc đã khấu trừ trong hóa đơn', applied), ('Hoàn tiền đã đối soát', refunds),
                ('Doanh thu ròng theo hóa đơn', gross - refunds)]))
        rows.extend((f'Ngày {r["day"]}',r['n']) for r in paid.annotate(day=TruncDate('paid_at')).values('day').annotate(n=Sum('amount')).order_by('-day')[:31])
        rows.extend((f'Tháng {r["month"].strftime("%m/%Y")}',r['n']) for r in paid.annotate(month=TruncMonth('paid_at')).values('month').annotate(n=Sum('amount')).order_by('-month')[:12])
        sections.append(('Doanh thu Payment SUCCEEDED',rows))
        sections.append(('Thực thu theo phương thức thanh toán',[(Payment.Method(r['payment_method']).label,r['n']) for r in paid.values('payment_method').annotate(n=Sum('amount')).order_by('payment_method')]))
        if has_capability(user,'customers.view_order'):
            category_sales=linked_items.values('menu_item__category__name').annotate(n=Sum('line_total')).order_by('-n')
            sections.append(('Doanh số món theo danh mục — trước giảm giá, gồm topping và giá combo phân bổ',[(r['menu_item__category__name'] or 'Không có danh mục',r['n']) for r in category_sales]))
    if has_capability(user,'customers.view_restauranttable'):
        sections.append(('Bàn',[('Tổng bàn',RestaurantTable.objects.count()),('Bàn active',RestaurantTable.objects.filter(is_active=True,area__is_active=True).count())]))
    if has_capability(user,'customers.view_ingredient'):
        active=Ingredient.objects.filter(is_active=True)
        rows=[('Tổng nguyên liệu',Ingredient.objects.count()),('Tồn thấp',active.filter(current_stock__lte=F('minimum_stock')).count()),('Hết hàng',active.filter(current_stock=0).count())]
        if has_capability(user,'customers.view_stockmovement'):
            rows.extend((f'{r["ingredient__name"]} ({r["ingredient__unit"]}) / {r["movement_type"]}',r['n']) for r in StockMovement.objects.values('ingredient__name','ingredient__unit','movement_type').annotate(n=Sum('quantity')).order_by('ingredient__name'))
        sections.append(('Kho — không cộng lẫn đơn vị',rows))
    if has_capability(user,'customers.view_employee'):
        sections.append(('Nhân sự',[('Employee active',Employee.objects.filter(is_active=True).count()),*[(r['position__name'],r['n']) for r in Employee.objects.values('position__name').annotate(n=Count('id'))]]))
    if has_capability(user,'customers.view_position'):
        sections.append(('Chức vụ',[('Position',Position.objects.count()),('Position active',Position.objects.filter(is_active=True).count())]))
    if has_capability(user,'customers.view_shift'):
        sections.append(('Ca làm việc',[('Shift active',Shift.objects.filter(is_active=True).count()),*[(s.name,f'{s.start_time:%H:%M}–{s.end_time:%H:%M} / yêu cầu {s.required_staff}') for s in Shift.objects.filter(is_active=True).order_by('pk')]]))
    if has_capability(user,'customers.view_recipeingredient'):
        sections.append(('Công thức',[('Món có recipe',MenuItem.objects.filter(recipe_lines__isnull=False).distinct().count()),('RecipeIngredient',RecipeIngredient.objects.count())]))
    for model,permission,title,active_field in [(Topping,'view_topping','Topping','is_available'),(Combo,'view_combo','Combo','is_active')]:
        if has_capability(user,'customers.'+permission):
            sections.append((title,[('Tổng',model.objects.count()),('Đang bật',model.objects.filter(**{active_field:True}).count())]))
    if has_capability(user,'customers.view_workschedule'):
        sections.append(('Lịch làm việc',[(r['status'],r['n']) for r in WorkSchedule.objects.values('status').annotate(n=Count('id'))]))
    if has_capability(user,'customers.view_attendance'):
        rows=list(Attendance.objects.filter(confirmed_at__isnull=False))
        sections.append(('Chấm công',[('Bản ghi',Attendance.objects.count()),('Đã xác nhận',len(rows)),('Giờ thực tế xác nhận',sum((r.working_hours for r in rows),Decimal(0)).quantize(Decimal('.01')))]))
    if has_capability(user,'customers.view_payroll'):
        sections.append(('Payroll',[(r['status'],f'{r["n"]} bảng / {r["money"]} VND') for r in Payroll.objects.values('status').annotate(n=Count('id'),money=Sum('net_salary'))]))
    if has_capability(user,'customers.view_review'):
        sections.append(('Đánh giá',[('Số review',Review.objects.count()),('Rating hiển thị',Review.objects.filter(is_visible=True).aggregate(n=Avg('rating'))['n'] or 0)]))
    return sections
def display_report(sections):
    from .menu_service import format_vnd
    from .templatetags.ui_vi import ui_vi

    labels = {
        'Order': 'Đơn hàng', 'Customer có Order': 'Khách có đơn hàng',
        'Booking': 'Đặt bàn', 'Invoice PAID': 'Hóa đơn đã thanh toán',
        'Bàn active': 'Bàn đang hoạt động', 'Employee active': 'Nhân viên đang làm',
        'Position': 'Chức vụ', 'Position active': 'Chức vụ đang dùng',
        'Shift active': 'Ca đang áp dụng', 'Món có recipe': 'Món có công thức',
        'RecipeIngredient': 'Dòng định lượng', 'Số review': 'Số đánh giá',
        'Rating hiển thị': 'Điểm đánh giá hiển thị',
    }
    titles = {'Doanh thu Payment SUCCEEDED': 'Doanh thu đã xác nhận',
              'Payroll': 'Bảng lương', 'Topping': 'Món thêm', 'Combo': 'Phần ăn kết hợp'}
    monetary_sections = {'Doanh thu Payment SUCCEEDED', 'Giao dịch mô phỏng',
                         'Tổng hợp hóa đơn đã thanh toán', 'Thực thu theo phương thức thanh toán'}
    result = []
    for title, rows in sections:
        formatted = []
        for label, value in rows:
            label = str(label)
            money = (title in monetary_sections or title.startswith('Doanh số món theo danh mục')) and label not in {
                'Invoice PAID', 'Hóa đơn chưa trả hiện tại', 'Hóa đơn đã thanh toán mô phỏng',
            }
            shown = format_vnd(value) if money and value is not None else value
            display_label = labels.get(label, label)
            if label.startswith('Order '):
                display_label = f'Đơn hàng · {ui_vi(label[6:])}'
            elif label.startswith('Booking '):
                from django.utils.dateparse import parse_date

                day = parse_date(label[8:])
                display_label = f'Đặt bàn · {day:%d/%m/%Y}' if day else 'Đặt bàn'
            elif label.startswith('Ngày '):
                from django.utils.dateparse import parse_date

                day = parse_date(label[5:])
                if day:
                    display_label = f'Ngày {day:%d/%m/%Y}'
            formatted.append((ui_vi(display_label), value, shown))
        result.append((titles.get(title, title.replace('topping', 'món thêm').replace('combo', 'phần ăn kết hợp')), formatted))
    return result


def management_report_source(request):
    from urllib.parse import urlsplit
    from django.conf import settings
    from .settled_sales import sales_source

    if settings.TUNNEL_HOST:
        host = urlsplit('//' + request.get_host()).hostname
        local = host in ('localhost', '127.0.0.1', '::1')
        return 'combined' if local and settings.LOCAL_DEMO_PRIVATE_REPORTS else 'real'
    return sales_source()


def sales_report(user, start, end, *, source=None):
    """Data shared by the management page and its CSV export."""
    from django.db.models import Q
    from .settled_sales import sales_source, scope

    days = (start, end)
    source = source or sales_source()
    can = lambda resource: has_capability(user, f'customers.view_{resource}')
    tables = []
    indicators = []
    if can('invoice') and can('payment'):
        series = recognized_revenue(days, source=source, by_day=True)
        total = sum((value for _, _, value in series), Decimal(0))
        indicators.append(('Tổng doanh thu', total, True))
        rows = [(index, day.strftime('%d/%m/%Y'), count, value)
                for index, (day, count, value) in enumerate(series, 1)]
        rows.append(('', 'Tổng cộng', sum(count for _, count, _ in series), total))
        tables.append(('Thống kê doanh thu', ('STT', 'Ngày', 'Số hóa đơn đã thanh toán', 'Doanh thu (VND)'),
                       rows, (True, False, True, True), (False, False, False, True)))
    if can('order'):
        orders = scope(Order.objects.filter(created_at__date__range=days), path='note', source=source)
        counts = orders.aggregate(total=Count('pk'), customers=Count('customer', distinct=True),
                                  completed=Count('pk', filter=Q(status='COMPLETED')),
                                  serving=Count('pk', filter=Q(status__in=('CONFIRMED', 'PREPARING'))),
                                  pending=Count('pk', filter=Q(status='PENDING')),
                                  cancelled=Count('pk', filter=Q(status='CANCELLED')))
        indicators.extend([('Tổng đơn hàng', counts['total'], False), ('Khách có đơn hàng', counts['customers'], False)])
        rows = [(i, label, counts[key]) for i, (key, label) in enumerate(
            (('completed', 'Đã hoàn tất'), ('serving', 'Đang phục vụ'), ('pending', 'Chờ xác nhận'), ('cancelled', 'Đã hủy')), 1)]
        tables.append(('Thống kê đơn hàng', ('STT', 'Trạng thái', 'Số lượng'), rows,
                       (False, False, True), (False, False, False)))
    if can('booking'):
        bookings = scope(Booking.objects.filter(date__range=days), path='note', source=source)
        rows = list(bookings.order_by('date').values('date').annotate(
            total=Count('pk'), arrived=Count('pk', filter=Q(visit__state='CHECKED_IN')),
            cancelled=Count('pk', filter=Q(status='CANCELLED'))))
        indicators.append(('Đơn đặt bàn', sum(row['total'] for row in rows), False))
        tables.append(('Thống kê đặt bàn', ('Ngày', 'Đặt bàn', 'Đã đến', 'Đã hủy'),
                       [(row['date'].strftime('%d/%m/%Y'), row['total'], row['arrived'], row['cancelled']) for row in rows],
                       (False, True, True, True), (False, False, False, False)))
    return indicators, tables


def confirmed_invoice_receipts(days=None):
    from .settled_sales import scope

    receipts = Payment.objects.filter(status='SUCCEEDED', paid_at__isnull=False).exclude(invoice__status='CANCELLED')
    if days is not None:
        receipts = receipts.filter(paid_at__date__range=days)
    return scope(receipts, path='invoice__order__note', source='real')
