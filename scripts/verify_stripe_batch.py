"""Observe real PostgreSQL deposit/webhook outcomes. Never changes payment state."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE','restaurant_system.settings')
import django
django.setup()
from django.utils import timezone
from django.db import close_old_connections
from customers.models import Booking,AuditLog


def snapshot(manifest):
    expected={row['booking_id'] for row in manifest['rows']}
    rows=[]
    for b in Booking.objects.filter(pk__in=expected,user_id=manifest['customer_id']).select_related('deposit').order_by('pk'):
        d=b.deposit
        paid=d.attempts.filter(status='PAID',payment_intent_id__isnull=False).exists()
        audit=AuditLog.objects.filter(entity_type='BookingDeposit',entity_id=str(d.pk),action__in=['DEPOSIT_SUCCEEDED','DEPOSIT_SUCCEEDED_REVIEW']).exists()
        rows.append({'id':b.pk,'booking_status':b.status,'deposit_status':d.status,'amount':str(d.amount),'paid_at':d.paid_at.isoformat() if d.paid_at else None,'reconciliation_required':d.reconciliation_required,'paid_attempt':paid,'webhook_payment_audit':audit,'consistent':d.status!='SUCCEEDED' or (paid and audit and d.paid_at is not None)})
    if len(rows)!=10: raise ValueError('Expected exactly ten owned bookings')
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    parser.add_argument('--watch-minutes',type=int,default=0)
    args=parser.parse_args()
    manifest=json.loads(args.manifest.read_text(encoding='utf-8'))
    output=args.manifest.with_name(args.manifest.stem+'-verification.json')
    end=time.monotonic()+args.watch_minutes*60
    previous=None
    while True:
        close_old_connections()
        rows=snapshot(manifest)
        if rows!=previous:
            result={'observed_at':timezone.localtime().isoformat(),'username':manifest['username'],'rows':rows}
            output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps(result,ensure_ascii=False),flush=True)
            previous=rows
        if time.monotonic()>=end: break
        time.sleep(2)


if __name__=='__main__': main()
