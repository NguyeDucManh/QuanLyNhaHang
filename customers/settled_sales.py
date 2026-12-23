"""Shared PostgreSQL settlement and transaction provenance rules."""
from decimal import Decimal

from django.conf import settings
from django.db.models import Q, Sum

from .models import Invoice, InvoiceRefund, Order


def sales_source():
    return 'combined' if getattr(settings, 'LOCAL_DEMO_SALES', False) else 'real'


def scope(queryset, *, path='order__note', source=None):
    source = source or sales_source()
    marker = {path + '__startswith': Order.DEMO_TRANSACTION_PREFIX}
    if source == 'real':
        return queryset.exclude(**marker)
    if source == 'demo':
        return queryset.filter(**marker)
    if source == 'combined':
        return queryset
    raise ValueError('Invalid transaction source.')


def eligible_invoices(*, require_customer=True, source=None):
    from .membership_service import readable
    from django.db.models import OuterRef,Subquery,Value,DecimalField,Case,When,F
    from django.db.models.functions import Coalesce
    from .models import Payment
    money=DecimalField(max_digits=24,decimal_places=2)
    zero=Value(Decimal(0),output_field=money)
    receipts=Payment.objects.filter(invoice_id=OuterRef('pk'),status='SUCCEEDED').values('invoice_id').annotate(total=Sum('amount')).values('total')
    refunded=zero
    if readable():
        query=InvoiceRefund.objects.filter(invoice_id=OuterRef('pk')).values('invoice_id').annotate(total=Sum('amount')).values('total')
        refunded=Coalesce(Subquery(query,output_field=money),zero)
    invoices=scope(Invoice.objects.filter(paid_at__isnull=False), source=source).filter(status='PAID',order__status='COMPLETED')
    if require_customer:
        invoices = invoices.filter(order__customer_id__isnull=False)
    invoices=invoices.annotate(
        received_total=Coalesce(Subquery(receipts,output_field=money),zero),refunded_total=refunded,
        applied_total=Case(When(booking_deposit__status='SUCCEEDED',booking_deposit__reconciliation_required=False,
                               then=F('deposit_applied_amount')),default=zero,output_field=money))
    return invoices.filter(total_amount__lte=F('received_total')+F('applied_total')).filter(
        Q(received_total__gt=0) | Q(applied_total__gt=0))





def recognized_revenue(days=None, *, source='real', by_day=False):
    """Recognize a settled invoice once, on its paid day in the local timezone."""
    from django.db.models import Count
    from django.db.models.functions import TruncDate

    invoices = eligible_invoices(require_customer=False, source=source)
    if days is not None:
        invoices = invoices.filter(paid_at__date__range=days)
    totals = {'sales': Sum('total_amount', default=0), 'refunds': Sum('refunded_total', default=0)}
    if not by_day:
        result = invoices.aggregate(**totals)
        return result['sales'] - result['refunds']
    rows = invoices.annotate(day=TruncDate('paid_at')).values('day').annotate(
        count=Count('pk'), **totals,
    ).order_by('day')
    return [(row['day'], row['count'], row['sales'] - row['refunds']) for row in rows]
