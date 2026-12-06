"""Read-only real-data HTML previews. No login writes or booking expiry services."""
import json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT));os.environ.setdefault('DJANGO_SETTINGS_MODULE','restaurant_system.settings')
import django;django.setup()
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.template.loader import render_to_string
from django.utils import timezone
from customers.rbac import get_role
from customers import views,ai_phase_views
from customers.models import Booking


def main():
    out=ROOT/'artifacts/project-continuation-2026-11-09';out.mkdir(parents=True,exist_ok=True)
    users=get_user_model()
    customer=users.objects.get(username='CongDat',is_active=True)
    admin=users.objects.get(username='Manh0508',is_active=True)
    staff=users.objects.get(username='KimAnh',is_active=True)
    assert get_role(customer)=='CUSTOMER' and get_role(admin)=='ADMIN' and get_role(staff)=='STAFF'
    def request(path,user):
        r=RequestFactory().get(path);r.user=user;r.session={};return r
    pages={}
    pages['booking-history']=views.booking(request('/booking/?view=mine&tab=cancelled',customer)).content.decode('utf-8')
    b=Booking.objects.select_related('deposit','table__area').prefetch_related('preorder_items__menu_item').get(pk=26,user=customer)
    before=(b.status,b.deposit.status,b.deposit.paid_at,b.deposit.reconciliation_required)
    # Render the existing saved state without invoking deposit_page's expiry hook.
    pages['booking-cancelled']=render_to_string('customer/deposit.html',{'page':'booking','booking':b,'deposit':b.deposit,'confirmed':False,'items':b.preorder_items.all(),'server_now':timezone.now(),'can_pay':False,'stripe_ready':False},request=request('/booking/26/deposit/',customer))
    pages['forecast']=ai_phase_views.forecast(request('/management/ai/forecast/?days=14',admin)).content.decode('utf-8')
    pages['staff-pos']=views.staff_home(request('/staff/',staff)).content.decode('utf-8')
    for name,html in pages.items():
        html=html.replace('<head>','<head><base href="http://127.0.0.1:8000/">',1)
        (out/(name+'.html')).write_text(html,encoding='utf-8')
    b.refresh_from_db();b.deposit.refresh_from_db()
    after=(b.status,b.deposit.status,b.deposit.paid_at,b.deposit.reconciliation_required)
    assert before==after
    (out/'read-only-verification.json').write_text(json.dumps({'observed_at':timezone.localtime().isoformat(),'booking_id':26,'before':before,'after':after,'unchanged':before==after,'pages':list(pages)},ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(json.dumps({'pages':list(pages),'booking_26_unchanged':before==after},ensure_ascii=False))


if __name__=='__main__':main()
