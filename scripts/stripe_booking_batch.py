"""Preview/create an explicitly identified customer's real test bookings via services.

No Stripe payment calls. Creation requires the digest of a reviewed preview.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from datetime import timedelta, time
from decimal import Decimal

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE','restaurant_system.settings')
import django
django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection,transaction
from django.utils import timezone
from customers.models import Booking,MenuItem
from customers.rbac import get_role
from customers.booking_service import booking_window,lock_areas,find_available_table,create_booking
from customers.deposit_service import deposit_amount


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--username',required=True)
    parser.add_argument('--create',action='store_true')
    parser.add_argument('--expected-digest')
    args=parser.parse_args()
    if connection.vendor!='postgresql': raise ValueError('PostgreSQL required')
    user=get_user_model().objects.get(username=args.username)
    if get_role(user)!='CUSTOMER' or not user.is_active: raise ValueError('Active CUSTOMER required')
    source=Booking.objects.filter(user=user).order_by('-created_at').first()
    if not source: raise ValueError('No verified booking contact; do not invent customer details')
    batch='STRIPE-TEST-10-'+timezone.localdate().isoformat()
    note=f'[{batch}] Kiểm thử Stripe Test Mode; khách hàng tự thanh toán.'
    path=ROOT/'artifacts'/f'{batch}-{user.pk}.json'
    if Booking.objects.filter(user=user,note=note).exists(): raise ValueError('Batch already exists; refusing duplicates')
    if not settings.BOOKING_DEPOSIT_REQUIRED: raise ValueError('Deposit must be required')
    with transaction.atomic():
        areas=lock_areas()
        menus=list(MenuItem.objects.select_for_update(of=('self',)).select_related('category').filter(is_available=True,category__is_active=True,price__isnull=False).order_by('pk')[:15])
        if len(menus)<4: raise ValueError('At least four available dishes required')
        rows=[]
        for i in range(10):
            day=timezone.localdate()+timedelta(days=i+1)
            arrival=time(18+(i%3), (i%2)*30)
            guests=[2,4,6,4,2,6,4,2,6,4][i]
            start,end=booking_window(day,arrival)
            table=find_available_table(start,end,guests,areas)
            dishes=[menus[(i+j)%len(menus)] for j in range(1+i%4)]
            subtotal=sum((m.price for m in dishes),Decimal('0'))
            if deposit_amount(subtotal)!=Decimal('200000'): raise ValueError('Configured deposit differs from requested 200000 VND')
            rows.append({'date':str(day),'time':arrival.isoformat(),'guests':guests,'table_id':table.pk,'items':[{'id':m.pk,'name':m.name,'quantity':1,'price':str(m.price)} for m in dishes],'food_subtotal':str(subtotal),'deposit':'200000','note':note})
        preview={'username':user.username,'customer_id':user.pk,'rows':rows}
        digest=hashlib.sha256(json.dumps(preview,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        print(json.dumps({'preview':preview,'digest':digest},ensure_ascii=False,indent=2))
        if not args.create: return
        if args.expected_digest!=digest: raise ValueError('Preview changed; review new plan before creation')
        for row in rows:
            from datetime import date
            b=create_booking(user=user,name=source.name,phone=source.phone,date=date.fromisoformat(row['date']),time=time.fromisoformat(row['time']),guests=row['guests'],note=note,food_cart={str(m['id']):m['quantity'] for m in row['items']},online=True)
            if b.table_id!=row['table_id'] or str(b.food_subtotal)!=row['food_subtotal'] or b.deposit.amount!=Decimal('200000'):
                raise ValueError('Allocation or price changed; rolling back entire batch')
            row.update(booking_id=b.pk,url=f'/booking/{b.pk}/deposit/',booking_status=b.status,deposit_status=b.deposit.status,expires_at=timezone.localtime(b.deposit.expires_at).isoformat())
        result={'username':user.username,'customer_id':user.pk,'digest':digest,'rows':rows}
        # Write only after successful commit; reruns refuse existing labeled batches.
        transaction.on_commit(lambda: path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8'))
    print('CREATED',str(path))


if __name__=='__main__': main()
