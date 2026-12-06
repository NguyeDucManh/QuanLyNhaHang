"""Browser/WebSocket/polling QA on a disposable, uniquely named PostgreSQL DB.

Fixtures are isolated QA data. Presentation screenshots use the read-only real DB snapshots instead.
"""
import json,os,sys,subprocess,tempfile,time,urllib.request,urllib.parse,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT));os.environ.setdefault('DJANGO_SETTINGS_MODULE','restaurant_system.settings')
import django;django.setup()
from django.conf import settings
import psycopg
from psycopg import sql


def main():
    original=settings.DATABASES['default']['NAME']
    name='qa_control_'+uuid.uuid4().hex[:12]
    assert name.startswith('qa_control_') and name!=original
    db=settings.DATABASES['default']
    admin_connection=psycopg.connect(host=db['HOST'],port=db['PORT'],user=db['USER'],password=db['PASSWORD'],dbname='postgres',autocommit=True)
    server=browser=ws=None;created=False
    out=ROOT/'artifacts/control-center';out.mkdir(parents=True,exist_ok=True)
    result={'label':'ISOLATED_POSTGRESQL_QA_FIXTURES_NOT_OPERATIONAL_DATA','checks':[]}
    try:
        admin_connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)));created=True
        from django.db import connections
        connections.close_all();settings.DATABASES['default']['NAME']=name
        from django.core.management import call_command
        from io import StringIO
        call_command('migrate',interactive=False,stdout=StringIO())
        from django.contrib.auth.models import User
        from django.test import Client
        from django.utils import timezone
        from datetime import timedelta
        from customers.models import Area,RestaurantTable,Booking,BookingDeposit,Order
        from customers.rbac import assign_role
        manager=User.objects.create_superuser('qa-control-admin',password=None)
        customer=User.objects.create_user('qa-control-customer');assign_role(customer,'CUSTOMER')
        area=Area.objects.create(name='ISOLATED QA');table=RestaurantTable.objects.create(area=area,code='QA01',capacity=4)
        future=timezone.localtime()+timedelta(days=1)
        booking=Booking.objects.create(pk=15,user=customer,name='ISOLATED QA',phone='0912345678',date=future.date(),time=future.time(),guests=2,table=table,status='PENDING_DEPOSIT',start_time=future,end_time=future+timedelta(hours=2))
        BookingDeposit.objects.create(booking=booking,customer=customer,amount=200000,expires_at=timezone.now()+timedelta(minutes=20))
        admin_client=Client();admin_client.force_login(manager)
        customer_client=Client();customer_client.force_login(customer)
        admin_session=admin_client.cookies['sessionid'].value
        customer_session=customer_client.cookies['sessionid'].value
        base='http://127.0.0.1:8799'
        env={**os.environ,'DB_NAME':name,'PYTHONIOENCODING':'utf-8','HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1'}
        with (out/'live-qa-server.log').open('w',encoding='utf-8') as server_log,tempfile.TemporaryDirectory(prefix='sr-control-browser-') as profile:
            server=subprocess.Popen([sys.executable,'manage.py','runserver','127.0.0.1:8799','--noreload'],cwd=ROOT,env=env,stdout=server_log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(80):
                try:urllib.request.urlopen(base,timeout=2);break
                except OSError:time.sleep(.25)
            else:raise RuntimeError('Isolated server did not start')
            browser=subprocess.Popen([r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe','--headless=new','--disable-gpu','--no-first-run','--remote-debugging-port=9351','--user-data-dir='+profile,'about:blank'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(60):
                try:
                    target=next(t for t in json.load(urllib.request.urlopen('http://127.0.0.1:9351/json',timeout=2)) if t['type']=='page');break
                except (OSError,StopIteration):time.sleep(.25)
            else:raise RuntimeError('Browser unavailable')
            import websocket
            ws=websocket.create_connection(target['webSocketDebuggerUrl'],timeout=25,suppress_origin=True)
            serial=0;frames=[];errors=[]
            def call(method,params=None):
                nonlocal serial
                serial+=1;ws.send(json.dumps({'id':serial,'method':method,'params':params or {}}))
                while True:
                    response=json.loads(ws.recv())
                    if response.get('method')=='Network.webSocketFrameReceived':frames.append(response['params']['response'].get('payloadData'))
                    if response.get('method')=='Runtime.exceptionThrown':errors.append(response['params']['exceptionDetails'].get('text'))
                    if response.get('id')==serial:
                        if 'error' in response:raise RuntimeError(response['error'])
                        return response.get('result',{})
            def evaluate(expression):return call('Runtime.evaluate',{'expression':expression,'returnByValue':True})['result'].get('value')
            def wait_for(expression,seconds=25):
                end=time.monotonic()+seconds
                while time.monotonic()<end:
                    if evaluate(expression):return
                    time.sleep(.3)
                raise AssertionError('Browser condition timed out: '+expression)
            call('Page.enable');call('Runtime.enable');call('Network.enable')
            call('Network.setCookie',{'name':'sessionid','value':admin_session,'url':base,'httpOnly':True,'sameSite':'Lax'})
            call('Page.navigate',{'url':base+'/management/'})
            wait_for("document.querySelector('[data-connection]')?.dataset.mode==='ws'")
            result['checks'].append('Authenticated browser connected to actual ASGI WebSocket')
            csrf=uuid.uuid4().hex
            body=urllib.parse.urlencode({'csrfmiddlewaretoken':csrf}).encode()
            request=urllib.request.Request(base+'/booking/15/cancel/',data=body,headers={'Cookie':f'sessionid={customer_session}; csrftoken={csrf}','Referer':base+'/booking/'})
            urllib.request.urlopen(request,timeout=20).read()
            wait_for("JSON.parse(document.querySelector('#control-center-data').textContent).bookings[0].status==='CANCELLED'")
            assert any('control.updated' in (f or '') for f in frames),'No actual WebSocket invalidation observed'
            booking.refresh_from_db();assert booking.status=='CANCELLED'
            result['checks'].append('Actual cancellation committed in QA database and appeared through WebSocket invalidation + HTTP refresh')
            call('Page.addScriptToEvaluateOnNewDocument',{'source':"window.WebSocket=class{constructor(){throw new Error('QA intentional socket outage')}}"})
            call('Page.navigate',{'url':base+'/management/'})
            wait_for("document.querySelector('[data-connection]')?.dataset.mode==='poll'")
            Order.objects.create(created_by=manager)
            wait_for("JSON.parse(document.querySelector('#control-center-data').textContent).orders.today===1",seconds=24)
            result['checks'].append('With WebSocket unavailable, 15-second HTTP polling displayed actual new QA order')
            assert not errors,errors
            result['javascript_errors']=errors;result['passed']=True
            ws.close();ws=None
            browser.terminate();browser.wait(timeout=20);browser=None
            server.terminate();server.wait(timeout=20);server=None
    finally:
        if ws:ws.close()
        for process in [browser,server]:
            if process is not None:process.terminate();process.wait(timeout=20)
        from django.db import connections
        connections.close_all()
        if created:
            assert name.startswith('qa_control_') and name!=original
            admin_connection.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
        admin_connection.close()
        (out/'live-browser-results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
