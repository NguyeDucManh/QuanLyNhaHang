"""Permission-scoped, read-only projections for the existing management dashboard."""
from datetime import timedelta
from django.db.models import Count, Sum, F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from .ai.operational_forecast import operational_forecast
from .settled_sales import eligible_invoices, recognized_revenue, scope
from .rbac import has_capability, get_role, management_access
from .models import (Booking, BookingDeposit, RestaurantTable, Order, OrderItem,
                     Payment, Ingredient, AuditLog, WorkSchedule, BookingVisit)


PERIOD_CHOICES = (('today', 'Hôm nay'), ('yesterday', 'Hôm qua'), ('7', '7 ngày'),
                  ('30', '30 ngày'), ('month', 'Tháng này'), ('year', 'Năm nay'),
                  ('day', 'Chọn một ngày'), ('custom', 'Khoảng tùy chọn'))


def selected_period(params, *, default='today'):
    today = timezone.localdate()
    selected = params.get('period', default)
    explicit_day = params.get('report_date')
    legacy_day = selected == 'today' and params.get('from') not in (None, '', today.isoformat())
    if selected in ('day', 'custom') or explicit_day or legacy_day:
        single = selected != 'custom' and not (legacy_day and params.get('to') not in (None, '', today.isoformat()))
        try:
            start = parse_date((explicit_day if single else None) or params.get('from', ''))
            end = start if single else parse_date(params.get('to', ''))
        except ValueError:
            start = end = None
        if start and end and start <= end <= today and (end - start).days <= 366:
            return start, end, 'day' if single else 'custom', False
        return today, today, 'today', True
    if selected == 'yesterday':
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday, selected, False
    if selected in ('7', '30'):
        return today - timedelta(days=int(selected)-1), today, selected, False
    if selected == 'month':
        return today.replace(day=1), today, selected, False
    if selected == 'year':
        return today.replace(month=1, day=1), today, selected, False
    return today, today, 'today', False


def capabilities(user):
    can=lambda name: has_capability(user,'customers.'+name)
    return {'finance':can('view_invoice') and can('view_payment'),
            'orders':can('view_order'),'tables':can('view_restauranttable'),
            'bookings':can('view_booking'),'deposits':can('view_bookingdeposit') and can('view_booking'),
            'webhooks':can('view_auditlog') and can('view_bookingdeposit') and can('view_booking'),
            'menu':can('view_order') and can('view_orderitem') and can('view_menuitem') and can('view_invoice'),
            'inventory':can('view_ingredient'),
            'forecast':get_role(user) in ('ADMIN','MANAGER') and can('view_invoice') and can('view_payment'),
            'ga':management_access(user)['ai-schedule']}


def forecast_data():
    report = operational_forecast(7, observations=True)
    model = report.get('model') or {}
    points = report['series'].get('revenue', [])
    method = model.get('method')
    metrics = model.get('test', {}).get(method)
    return {
        'model': method or ('Trung bình theo thứ' if points else None),
        'version': model.get('version'), 'trained_at': model.get('trained_at'),
        'points': points, 'metrics': {key.upper(): metrics[key] for key in ('mae', 'rmse', 'mape')} if metrics else None,
        'verified': bool(points), 'stale': model.get('needs_retraining', False),
        'message': ('Chế độ trình diễn · có dữ liệu mô phỏng.' if report['source'] == 'combined'
                    else 'Dự báo từ giao dịch PostgreSQL đã đối soát.'),
    }


def snapshot(request):
    access=capabilities(request.user)
    now=timezone.now();today=timezone.localdate()
    first, last, selected, invalid = selected_period(request.GET)
    period = (first, last)
    data={'access':access,'updated_at':timezone.localtime(now).isoformat(),'date':today.strftime('%d/%m/%Y')}
    data['period'] = {'selected': selected, 'choices': PERIOD_CHOICES, 'first': first.isoformat(),
                      'last': last.isoformat(), 'today': today.isoformat(),
                      'label': f'{first:%d/%m/%Y}' if first == last else f'{first:%d/%m/%Y} – {last:%d/%m/%Y}',
                      'date_fields': [(key, label, day.isoformat(), day.strftime('%d/%m/%Y'))
                                      for key, label, day in (('report_date', 'Ngày báo cáo', first),
                                                              ('from', 'Từ ngày', first), ('to', 'Đến ngày', last))],
                      'invalid': invalid}
    if access['finance']:
        from .report_service import confirmed_invoice_receipts, management_report_source
        paid = confirmed_invoice_receipts(period)
        totals=dict(paid.values('paid_at__date').annotate(total=Sum('amount')).values_list('paid_at__date','total'))
        data['finance']={'today':str(totals.get(today,0)), 'total': str(sum(totals.values())),
                         'recognized_revenue': str(recognized_revenue(period, source=management_report_source(request))),
                         'invoice_count': paid.values('invoice_id').distinct().count(),
                         'pending':Payment.objects.filter(status='PENDING').count(),
                         'failed':Payment.objects.filter(status='FAILED').count(),
                         'series':[{'date': day.isoformat(), 'date_label': day.strftime('%d/%m/%Y'),
                                    'value': str(totals.get(day, 0))}
                                   for i in range((last-first).days+1) for day in [first+timedelta(days=i)]]}
    if access['orders']:
        from .report_service import management_report_source
        historical_orders = scope(Order.objects.all(), path='note', source=management_report_source(request))
        data['orders']={'today':historical_orders.filter(created_at__date=today).count(),
                        'period':historical_orders.filter(created_at__date__range=period).count(),
                        'active':Order.objects.filter(status__in=['PENDING','CONFIRMED','PREPARING']).count(),
                        'recent':[{'id': order.pk, 'order_number': order.display_number, 'status': order.status,
                                   'total_amount': order.total_amount} for order in Order.objects.order_by('-created_at')[:5]]}
    if access['tables']:
        tables=RestaurantTable.objects.filter(is_active=True,area__is_active=True)
        occupied=set(tables.filter(status='OCCUPIED').values_list('pk',flat=True))
        if access['orders']:
            occupied.update(Order.objects.filter(status__in=['PENDING','CONFIRMED','PREPARING'],table__in=tables).values_list('table_id',flat=True))
        reserved=set()
        if access['bookings']:
            from .booking_service import held_table_ids, overlapping_bookings

            holds = overlapping_bookings(now, now + timezone.timedelta(microseconds=1))
            reserved = held_table_ids(holds).intersection(tables.values_list('pk', flat=True))
        maintenance=set(tables.filter(status='MAINTENANCE').values_list('pk',flat=True))
        occupied-=maintenance;reserved-=occupied|maintenance
        total=tables.count()
        data['tables']={'total':total,'occupied':len(occupied),'reserved':len(reserved) if access['bookings'] else None,
                        'available':total-len(maintenance|occupied|reserved) if access['bookings'] and access['orders'] else None,
                        'maintenance':len(maintenance)}
    if access['menu']:
        invoices = eligible_invoices(require_customer=False, source='real').filter(
            paid_at__date__range=period, total_amount__gt=F('refunded_total'),
        )
        actual_items = OrderItem.objects.filter(order__invoice__in=invoices).exclude(kitchen_status='CANCELLED')
        data['top_items'] = list(actual_items.values('item_name').annotate(
            quantity=Sum('quantity')).order_by('-quantity', 'item_name')[:5])
    if access['inventory']:
        low=Ingredient.objects.filter(is_active=True,current_stock__lte=F('minimum_stock')).order_by('code')
        data['stock']={'count':low.count(),'rows':list(low.values('name','current_stock','minimum_stock','unit')[:6])}
    if access['deposits']:
        deposits=BookingDeposit.objects.all()
        data['deposits']={'statuses':list(deposits.values('status').annotate(count=Count('pk'))),
                          'collected_today':str(deposits.filter(status='SUCCEEDED',paid_at__date=today).exclude(
                              booking__note__startswith=Order.DEMO_TRANSACTION_PREFIX).aggregate(total=Sum('amount'))['total'] or 0),
                          'collected_period': str(deposits.filter(status='SUCCEEDED', paid_at__date__range=period)
                                                .exclude(booking__note__startswith=Order.DEMO_TRANSACTION_PREFIX)
                                                .aggregate(total=Sum('amount'))['total'] or 0),
                          'pending':deposits.filter(status__in=['PENDING','FAILED'],expires_at__gt=now,booking__status='PENDING_DEPOSIT').count()}
    if access['bookings']:
        data['recorded_visits'] = BookingVisit.objects.filter(state='CHECKED_IN', occurred_at__date__range=period).exclude(
            booking__note__startswith=Order.DEMO_TRANSACTION_PREFIX).aggregate(guests=Sum('booking__guests'))['guests']
        bookings=Booking.objects.filter(pk__range=(15,24)).select_related('table')
        if access['deposits']: bookings=bookings.select_related('deposit')
        bookings=list(bookings.order_by('pk'))
        audits={}
        if access['deposits'] and access['webhooks']:
            deposit_ids=[str(d.pk) for b in bookings if (d:=getattr(b,'deposit',None)) is not None]
            logs=AuditLog.objects.filter(entity_type='BookingDeposit',entity_id__in=deposit_ids,
                action__in=['DEPOSIT_SUCCEEDED','DEPOSIT_SUCCEEDED_REVIEW','DEPOSIT_FAILED',
                            'STRIPE_WEBHOOK_PROCESSED','DEPOSIT_FORFEITED']).only(
                                'entity_id','action','after_data').order_by('-pk')
            for log in logs:
                entry=audits.setdefault(log.entity_id,{'audit':None,'linked':None,'forfeited':False})
                if log.action=='STRIPE_WEBHOOK_PROCESSED' and entry['linked'] is None:entry['linked']=log
                elif log.action=='DEPOSIT_FORFEITED':entry['forfeited']=True
                elif log.action in ('DEPOSIT_SUCCEEDED','DEPOSIT_SUCCEEDED_REVIEW','DEPOSIT_FAILED') and entry['audit'] is None:entry['audit']=log
        rows=[]
        for b in bookings:
            row={'id':b.pk,'status':b.status,'label':b.get_status_display(),'date':str(b.date),'time':b.time.strftime('%H:%M'),
                 'table':b.table.code if b.table else 'Chưa gán','guests':b.guests,'url':reverse('admin_booking_detail',args=[b.pk])}
            if access['deposits']:
                d=getattr(b,'deposit',None)
                row.update(deposit_status=d.status if d else None,deposit_amount=str(d.amount) if d else None,
                           deadline=timezone.localtime(d.expires_at).isoformat() if d else None,
                           deadline_label=timezone.localtime(d.expires_at).strftime('%H:%M · %d/%m/%Y') if d else None,
                           deadline_passed=bool(d and d.expires_at<=now and d.status in ['PENDING','FAILED']),
                           review=bool(d and d.reconciliation_required))
                if access['webhooks'] and d:
                    entry=audits.get(str(d.pk),{})
                    audit=entry.get('audit')
                    linked=entry.get('linked')
                    row['webhook']=linked.after_data.get('outcome','Đã nhận') if linked else audit.action if audit else 'Chưa ghi nhận webhook cho đơn'
                    row['webhook_event']=linked.after_data.get('event_id') if linked else None
                    row['forfeited']=entry.get('forfeited',False)
            rows.append(row)
        data['bookings']=rows
        data['missing_bookings']=[pk for pk in range(15,25) if pk not in {r['id'] for r in rows}]
    if access['forecast']:
        data['forecast']=forecast_data()
        if access['inventory']:
            from .ai.inventory_ai_service import warehouse_forecast

            rows, _, _ = warehouse_forecast()
            data['inventory_prediction'] = {
                'rows': [{'name': row['ingredient'].name, 'risk': row['risk'],
                          'purchase': str(row['recommended_purchase']), 'unit': row['ingredient'].unit}
                         for row in rows if row['recommended_purchase']][:6],
                'message': 'Đề xuất dựa trên tồn khả dụng, nhu cầu và tồn an toàn.',
            }
    if access['ga']:
        proposal=request.session.get('ga_proposal')
        data['ga']={'saved_ai':WorkSchedule.objects.filter(source='AI').count(),
                    'approved_ai':WorkSchedule.objects.filter(source='AI',status='APPROVED').count(),
                    'proposal':{key:proposal.get(key) for key in ['metrics','best_fitness','start_date','end_date','generations_run']} if isinstance(proposal,dict) else None}
    return data
