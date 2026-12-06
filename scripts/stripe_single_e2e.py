"""One explicitly authorized real Stripe Test checkout for CUSTOMER CongDat.

No payment execution, fabricated events, or manual payment state changes.
"""
import argparse,json,os,re,shutil,subprocess,sys,time as clock,urllib.request,urllib.error
from pathlib import Path
from datetime import time,timedelta
from decimal import Decimal
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT));os.environ.setdefault('DJANGO_SETTINGS_MODULE','restaurant_system.settings')
import django;django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction,connection
from django.utils import timezone
from customers.rbac import get_role
from customers.models import Booking,MenuItem,AuditLog,StripeWebhookEvent
from customers.booking_service import booking_window,lock_areas,find_available_table,create_booking
from customers.deposit_service import deposit_amount,checkout,stripe_client,as_dict
from customers.stripe_configuration import configuration_errors
OUT=ROOT/'artifacts/stripe-single-e2e-2026-11-09.json'


def inspect(emit=True):
    result=json.loads(OUT.read_text(encoding='utf-8'))
    b=Booking.objects.select_related('deposit').get(pk=result['booking_id'],user__username='CongDat')
    d=b.deposit
    attempts=list(d.attempts.order_by('pk').values('id','status','session_id','payment_intent_id'))
    audits=list(AuditLog.objects.filter(entity_type='BookingDeposit',entity_id=str(d.pk)).order_by('pk').values('action','after_data'))
    ids=[r['after_data'].get('event_id') for r in audits if r['action']=='STRIPE_WEBHOOK_PROCESSED']
    events=list(StripeWebhookEvent.objects.filter(event_id__in=ids).values('event_id','event_type','outcome','processed_at'))
    state={'observed_at':timezone.localtime().isoformat(),'booking_id':b.pk,'booking_status':b.status,'deposit_id':d.pk,'deposit_status':d.status,'deposit_amount':str(d.amount),'paid_at':d.paid_at,'reconciliation_required':d.reconciliation_required,'attempts':attempts,'audits':audits,'webhook_events':events}
    OUT.with_name(OUT.stem+'-verification.json').write_text(json.dumps(state,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    if emit:print(json.dumps(state,ensure_ascii=False,indent=2,default=str))
    return state


def provider_evidence():
    plan=json.loads(OUT.read_text(encoding='utf-8'))
    b=Booking.objects.select_related('deposit').get(pk=plan['booking_id'],user__username='CongDat')
    attempt=b.deposit.attempts.exclude(session_id=None).order_by('-pk').first()
    if not attempt:raise ValueError('No linked Checkout session')
    session=as_dict(stripe_client().v1.checkout.sessions.retrieve(attempt.session_id))
    evidence={key:session.get(key) for key in ['id','livemode','status','payment_status','amount_total','currency','payment_intent','metadata']}
    expected={'booking_id':str(b.pk),'deposit_id':str(b.deposit.pk),'customer_id':str(b.user_id),'attempt_key':str(attempt.request_key)}
    if evidence['livemode'] is not False or evidence['amount_total']!=200000 or evidence['currency']!='vnd' or evidence['metadata']!=expected:
        raise ValueError('Provider evidence does not match authorized booking')
    OUT.with_name(OUT.stem+'-provider.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(evidence,ensure_ascii=False,indent=2))
    return evidence


def finalize_invoice():
    evidence=provider_evidence()
    if evidence['status']!='complete' or evidence['payment_status']!='paid':raise ValueError('Awaiting actual customer payment; no invoice workflow executed')
    from customers.models import BookingDeposit,Invoice,StockMovement,Order
    from customers.deposit_service import locked_booking
    from customers.order_service import open_order_from_booking,transition_order
    from customers.kitchen_service import transition_kitchen_item
    from customers.payment_service import issue_invoice
    plan=json.loads(OUT.read_text(encoding='utf-8'))
    actor=get_user_model().objects.get(username='Manh0508',is_active=True)
    if get_role(actor)!='ADMIN':raise ValueError('Verified existing admin operator required')
    with transaction.atomic():
        b,_=locked_booking(plan['booking_id'])
        d=BookingDeposit.objects.select_for_update().get(booking=b)
        if b.user.username!='CongDat' or b.status!='CONFIRMED' or d.status!='SUCCEEDED' or d.reconciliation_required:raise ValueError('Verified, confirmed deposit required; webhook cannot be bypassed')
        if not d.attempts.filter(status='PAID',session_id=evidence['id'],payment_intent_id=evidence['payment_intent']).exists():raise ValueError('Webhook has not linked paid attempt')
        linked=AuditLog.objects.filter(entity_type='BookingDeposit',entity_id=str(d.pk),action='STRIPE_WEBHOOK_PROCESSED',after_data__outcome='CONFIRMED').first()
        if not linked or not StripeWebhookEvent.objects.filter(event_id=linked.after_data['event_id'],outcome='CONFIRMED').exists():raise ValueError('Missing verified webhook evidence')
        order=open_order_from_booking(b.pk,actor=actor)
        if order.status=='PENDING':order=transition_order(order.pk,'CONFIRMED',actor=actor)
        if order.status in ['CONFIRMED','PREPARING']:
            for item in order.items.order_by('pk'):
                if item.kitchen_status=='QUEUED':transition_kitchen_item(order.pk,item.pk,'PREPARING',actor=actor);item.refresh_from_db()
                if item.kitchen_status=='PREPARING':transition_kitchen_item(order.pk,item.pk,'READY',actor=actor)
            order=transition_order(order.pk,'COMPLETED',actor=actor)
        invoice=issue_invoice(order.pk,actor=actor)
        same=issue_invoice(order.pk,actor=actor)
        count=Invoice.objects.filter(order=order).count()
        applied=AuditLog.objects.filter(entity_type='Invoice',entity_id=str(invoice.pk),action='DEPOSIT_APPLIED_TO_INVOICE').count()
        expected=Decimal(plan['food_subtotal'])
        if not (invoice.pk==same.pk and count==1 and applied==1 and invoice.booking_deposit_id==d.pk and invoice.total_amount==expected and invoice.deposit_applied_amount==200000 and invoice.balance_due==expected-200000):
            raise ValueError('Invoice invariant failed; entire invoice/order/kitchen transaction rolled back')
        result={'booking_id':b.pk,'order_id':order.pk,'order_status':order.status,'invoice_id':invoice.pk,'invoice_number':invoice.invoice_number,'invoice_status':invoice.status,'total_amount':str(invoice.total_amount),'deposit_applied_amount':str(invoice.deposit_applied_amount),'balance_due':str(invoice.balance_due),'retry_same_invoice':invoice.pk==same.pk,'invoice_count':count,'deposit_application_audit_count':applied,'stock_movements':list(StockMovement.objects.filter(order=order).values('ingredient_id','quantity','movement_type')),'remaining_payments_created':invoice.payments.count()}
        transaction.on_commit(lambda:OUT.with_name(OUT.stem+'-invoice.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str),encoding='utf-8'))
    print(json.dumps(result,ensure_ascii=False,indent=2,default=str))


def watch():
    from django.db import close_old_connections
    end=clock.monotonic()+1800;previous=None
    while clock.monotonic()<end:
        close_old_connections();state=inspect(False)
        signature=(state['booking_status'],state['deposit_status'],str(state['attempts']),str(state['webhook_events']))
        if signature!=previous:
            print(json.dumps(state,ensure_ascii=False,default=str),flush=True);previous=signature
        if state['deposit_status'] in ['SUCCEEDED','EXPIRED','CANCELLED']:return
        clock.sleep(3)
    print('WATCH_TIMEOUT: no payment success inferred',flush=True)


def prepare(create=False):
    errors=configuration_errors()
    if errors:raise ValueError(' '.join(errors))
    assert connection.vendor=='postgresql'
    user=get_user_model().objects.get(username='CongDat',is_active=True)
    assert get_role(user)=='CUSTOMER'
    contact=Booking.objects.filter(user=user).order_by('-pk').first()
    if not contact:raise ValueError('Verified contact not found')
    if OUT.exists():raise ValueError('Existing E2E manifest found; inspect it instead of creating duplicates')
    day=timezone.localdate();arrival=time(18,30)
    start,end=booking_window(day,arrival)
    with transaction.atomic():
        areas=lock_areas()
        menus=list(MenuItem.objects.select_for_update(of=('self',)).select_related('category').filter(pk__in=[2,3],is_available=True,category__is_active=True,price__isnull=False).order_by('pk'))
        if len(menus)!=2:raise ValueError('Selected current dishes unavailable')
        total=sum((m.price for m in menus),Decimal(0))
        if not settings.BOOKING_DEPOSIT_REQUIRED or deposit_amount(total)!=200000:raise ValueError('Expected deposit configuration mismatch')
        table=find_available_table(start,end,2,areas)
        plan={'username':user.username,'customer_id':user.pk,'date':str(day),'time':str(arrival),'guests':2,'table_id':table.pk,'items':[{'id':m.pk,'name':m.name,'price':str(m.price),'quantity':1} for m in menus],'food_subtotal':str(total),'deposit':'200000'}
        print(json.dumps(plan,ensure_ascii=False,indent=2))
        if not create:return
        note='[STRIPE-E2E-2026-11-09] Kiểm thử end-to-end được khách hàng yêu cầu; khách tự thanh toán Stripe Test.'
        if Booking.objects.filter(user=user,note=note).exists():raise ValueError('Existing labeled booking; refuse duplicates')
        b=create_booking(user=user,name=contact.name,phone=contact.phone,date=day,time=arrival,guests=2,note=note,food_cart={str(m.pk):1 for m in menus},online=True)
        assert b.table_id==table.pk and b.food_subtotal==total
        plan.update(booking_id=b.pk,deposit_id=b.deposit.pk,expires_at=timezone.localtime(b.deposit.expires_at).isoformat(),booking_url=settings.STRIPE_PUBLIC_BASE_URL+f'/booking/{b.pk}/deposit/')
        transaction.on_commit(lambda:OUT.write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8'))
    try:url=checkout(b.pk,actor=user)
    except Exception as error:
        from customers.deposit_views import log_checkout_error
        log_checkout_error(error,b.pk)
        raise SystemExit('Checkout failed; booking saved in manifest. Inspect before retrying.') from None
    plan['checkout_url']=url
    OUT.write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
    print('CHECKOUT_URL',url)
    print('DEADLINE',plan['expires_at'])


def preflight():
    errors=configuration_errors()
    if errors:raise ValueError(' '.join(errors))
    stripe_client().v1.checkout.sessions.list({'limit':1})
    result=subprocess.run([shutil.which('stripe'),'listen','--print-secret'],capture_output=True,text=True,timeout=25,env={**os.environ,'STRIPE_API_KEY':settings.STRIPE_SECRET_KEY})
    secret=re.search(r'whsec_[A-Za-z0-9]+',result.stdout+result.stderr)
    if result.returncode or not secret:raise ValueError('Could not verify CLI signing secret; secret output suppressed')
    match=secret.group(0)==settings.STRIPE_WEBHOOK_SECRET
    print('STRIPE_READ_OK',True,'CLI_SIGNING_SECRET_MATCH',match)
    if not match:raise ValueError('CLI signing secret differs from Django configuration; no booking created')
    # Invalid empty payload must be rejected before event handling. No event is fabricated/stored.
    req=urllib.request.Request(settings.STRIPE_PUBLIC_BASE_URL+'/stripe/webhook/',data=b'{}',headers={'Content-Type':'application/json','Stripe-Signature':'invalid'})
    try:urllib.request.urlopen(req,timeout=10);raise ValueError('Webhook unexpectedly accepted invalid signature')
    except urllib.error.HTTPError as error:
        if error.code!=400:raise ValueError('Webhook endpoint returned unexpected status') from None
        print('WEBHOOK_REJECTS_INVALID_SIGNATURE',400)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['preflight','preview','create','inspect','watch','provider','invoice']);p.add_argument('--booking-id',type=int);args=p.parse_args()
    if args.booking_id:
        if args.mode in ['preview','create']:raise ValueError('Existing booking selection is read-only until verified payment/invoice workflow')
        target=Booking.objects.select_related('deposit').get(pk=args.booking_id,user__username='CongDat')
        OUT=ROOT/f'artifacts/stripe-e2e-booking-{target.pk}.json'
        if not OUT.exists():
            OUT.write_text(json.dumps({'booking_id':target.pk,'customer_id':target.user_id,'username':'CongDat','food_subtotal':str(target.food_subtotal),'deposit_id':target.deposit.pk,'note':'Existing booking associated with actual customer Test Mode payment; no booking data changed'},ensure_ascii=False,indent=2),encoding='utf-8')
    if args.mode=='preflight':preflight()
    elif args.mode=='inspect':inspect()
    elif args.mode=='watch':watch()
    elif args.mode=='provider':provider_evidence()
    elif args.mode=='invoice':finalize_invoice()
    else:prepare(args.mode=='create')
