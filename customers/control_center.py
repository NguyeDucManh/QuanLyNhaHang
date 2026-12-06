"""Permission-scoped, read-only projections for the existing management dashboard."""
from datetime import timedelta
from functools import lru_cache
from django.db.models import Count, Sum, F, Q
from django.urls import reverse
from django.utils import timezone
from .rbac import has_capability, get_role, management_access
from .models import (Booking, BookingDeposit, RestaurantTable, Order, OrderItem,
                     Payment, Ingredient, AuditLog, WorkSchedule)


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


@lru_cache(maxsize=4)
def real_forecast(version):
    from .ai.forecast_service import predict
    result=predict(7)
    provenance=result['metadata'].get('data_provenance',{})
    if result.get('version')!=version or provenance.get('synthetic_days')!=0 or not provenance.get('real_days'):
        raise ValueError('Forecast artifact changed or provenance is not verified')
    return result


def forecast_data():
    from .ai.artifacts import latest,read_json
    try:
        meta=read_json(latest('forecast')/'metadata.json')
        provenance=meta.get('data_provenance',{})
        base={'model':meta.get('series',{}).get('revenue',{}).get('best_model','Chưa xác định'),
              'version':meta.get('version'),'trained_at':meta.get('trained_at'),'points':[],'metrics':None}
        # Unknown or mixed provenance cannot be presented as real restaurant data.
        if provenance.get('synthetic_days')!=0 or not provenance.get('real_days'):
            return {**base,'message':'Artifact hiện có chứa dữ liệu mô phỏng hoặc chưa xác minh nguồn. Không dùng làm dự báo vận hành.','verified':False}
        result=real_forecast(meta['version'])
        summary=meta['series']['revenue']
        metrics=summary.get('metrics',{}).get(summary['best_model'])
        return {**base,'verified':True,'points':result['series']['revenue'],'metrics':metrics,
                'message':'Kết quả từ mô hình hiện có; ngày trên biểu đồ giữ đúng mốc dự báo của artifact.',
                'stale':bool(result['series']['revenue'] and result['series']['revenue'][-1]['date']<str(timezone.localdate()))}
    except (ValueError,FileNotFoundError,KeyError,TypeError,OSError):
        return {'verified':False,'points':[],'metrics':None,'message':'Chưa có mô hình hoặc kết quả dự báo hợp lệ. Mở trang AI để kiểm tra.'}


def snapshot(request):
    access=capabilities(request.user)
    now=timezone.now();today=timezone.localdate();first=today-timedelta(days=13)
    data={'access':access,'updated_at':timezone.localtime(now).isoformat(),'date':today.strftime('%d/%m/%Y')}
    if access['finance']:
        paid=Payment.objects.filter(status='SUCCEEDED',paid_at__date__gte=first,paid_at__date__lte=today).exclude(
            invoice__order__note__startswith=Order.DEMO_TRANSACTION_PREFIX)
        totals=dict(paid.values('paid_at__date').annotate(total=Sum('amount')).values_list('paid_at__date','total'))
        data['finance']={'today':str(totals.get(today,0)),
                         'pending':Payment.objects.filter(status='PENDING').count(),
                         'failed':Payment.objects.filter(status='FAILED').count(),
                         'series':[{'date':str(first+timedelta(days=i)),'value':str(totals.get(first+timedelta(days=i),0))} for i in range(14)]}
    if access['orders']:
        data['orders']={'today':Order.objects.filter(created_at__date=today).count(),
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
            reserved=set(Booking.objects.filter(table__in=tables,start_time__lte=now,end_time__gt=now).filter(Q(status__in=['CONFIRMED','PENDING'])|Q(status='PENDING_DEPOSIT',deposit__expires_at__gt=now,deposit__status__in=['PENDING','FAILED'])).values_list('table_id',flat=True))
        maintenance=set(tables.filter(status='MAINTENANCE').values_list('pk',flat=True))
        occupied-=maintenance;reserved-=occupied|maintenance
        total=tables.count()
        data['tables']={'total':total,'occupied':len(occupied),'reserved':len(reserved) if access['bookings'] else None,
                        'available':total-len(maintenance|occupied|reserved) if access['bookings'] and access['orders'] else None,
                        'maintenance':len(maintenance)}
    if access['menu']:
        actual_items = OrderItem.objects.filter(
            order__invoice__status='PAID',
            order__invoice__paid_at__date__range=(today - timedelta(days=29), today),
        ).exclude(order__note__startswith=Order.DEMO_TRANSACTION_PREFIX).exclude(kitchen_status='CANCELLED')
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
                          'pending':deposits.filter(status__in=['PENDING','FAILED'],expires_at__gt=now,booking__status='PENDING_DEPOSIT').count()}
    if access['bookings']:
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
            data['inventory_prediction']={'rows':[],'message':'Chưa có dự báo từ dữ liệu thực tế được xác minh.'}
            if data['forecast']['verified']:
                from .ai.inventory_ai_service import calculate
                from .ai.artifacts import latest,read_json
                try:
                    version=read_json(latest('forecast')/'metadata.json')['version']
                    rows=calculate(real_forecast(version))
                    data['inventory_prediction']={'rows':[{'name':r['ingredient'].name,'risk':r['risk'],'purchase':str(r['recommended_purchase']),'unit':r['ingredient'].unit} for r in rows if r['covered'] and r['risk']!='NORMAL'][:6],'message':'Dùng công thức và mô hình hiện có, không tự động nhập kho.'}
                except (ValueError,FileNotFoundError,KeyError): pass
    if access['ga']:
        proposal=request.session.get('ga_proposal')
        data['ga']={'saved_ai':WorkSchedule.objects.filter(source='AI').count(),
                    'approved_ai':WorkSchedule.objects.filter(source='AI',status='APPROVED').count(),
                    'proposal':{key:proposal.get(key) for key in ['metrics','best_fitness','start_date','end_date','generations_run']} if isinstance(proposal,dict) else None}
    return data
