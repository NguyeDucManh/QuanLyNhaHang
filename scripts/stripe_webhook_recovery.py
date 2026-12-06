"""Read-only Stripe account/endpoint diagnostics and guarded real-event resend.

Never signs payloads, calls the event handler, or changes API-key permissions.
CLI credentials are kept separate from the application's restricted key.
"""
import argparse,json,os,re,shutil,subprocess,sys
from pathlib import Path
from urllib.parse import urlparse,urlunparse
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT));os.environ.setdefault('DJANGO_SETTINGS_MODULE','restaurant_system.settings')
import django;django.setup()
from django.conf import settings
from django.utils import timezone
import stripe
from customers.deposit_service import stripe_client,as_dict
EVENT='evt_1UZiesJJgWY8hIHmu9MYPJQZ'
SESSION='cs_test_a173EP3aqNeVfC7u7tr7Byog2Y1eskQb9quxP59zbblrdF8ix5scBzetk9'
INTENT='pi_3UZiepJJgWY8hIHm0KYlS9Dl'
ACCOUNT='acct_1UXYz1JJgWY8hIHm'


def cli(args,app_key=False,timeout=25):
    env={k:v for k,v in os.environ.items() if k!='STRIPE_API_KEY'}
    if app_key:env['STRIPE_API_KEY']=settings.STRIPE_SECRET_KEY
    return subprocess.run([shutil.which('stripe'),*args],capture_output=True,text=True,encoding='utf-8',env=env,timeout=timeout)


def json_output(result):
    try:return json.loads(result.stdout)
    except ValueError:return {}


def account_ids(value,path=''):
    rows=[]
    if isinstance(value,dict):
        for key,item in value.items():rows.extend(account_ids(item,path+'.'+key))
    elif isinstance(value,list):
        for i,item in enumerate(value):rows.extend(account_ids(item,path+'.'+str(i)))
    elif isinstance(value,str) and re.fullmatch(r'acct_[A-Za-z0-9]+',value):rows.append({'path':path,'account_id':value})
    return rows


def audit():
    client=stripe_client();result={'observed_at':timezone.localtime().isoformat()}
    session=as_dict(client.v1.checkout.sessions.retrieve(SESSION))
    event=as_dict(client.v1.events.retrieve(EVENT))
    intent=as_dict(client.v1.payment_intents.retrieve(INTENT))
    assert session['livemode'] is False and event['livemode'] is False and intent['livemode'] is False
    assert event['data']['object']['id']==SESSION and session['payment_intent']==INTENT
    assert session['metadata']['booking_id']=='26' and session['metadata']['customer_id']=='7'
    result['provider']={'event_id':event['id'],'event_type':event['type'],'event_api_version':event.get('api_version'),'session_id':session['id'],'payment_status':session['payment_status'],'payment_intent_id':intent['id'],'intent_status':intent['status'],'amount_received':intent['amount_received'],'currency':intent['currency']}
    try:
        response=client.raw_request('get','/v1/account')
        account=as_dict(response) if hasattr(response,'to_dict') else response.data
        result['application_account_id']=account['id']
    except stripe.StripeError as error:
        result['application_account_read_error']={'type':type(error).__name__,'code':error.code,'request_id':error.request_id}
    who=cli(['whoami','--format','json']);data=json_output(who)
    result['cli_accounts']=account_ids(data);result['cli_whoami_fields']=list(data) if isinstance(data,dict) else [];result['cli_whoami_exit']=who.returncode
    check=cli(['checkout','sessions','retrieve',SESSION]);doc=json_output(check)
    result['cli_reads_exact_session']=doc.get('id')==SESSION
    result['cli_session_read_error']=doc.get('error',{}).get('code')
    probe=cli(['listen','--print-secret'],app_key=True)
    secret=re.search(r'whsec_[A-Za-z0-9]+',probe.stdout+probe.stderr)
    result['application_key_listener_allowed']=bool(secret)
    result['application_key_missing_stripecli_session_write']='stripecli_session_write' in probe.stdout+probe.stderr
    result['application_key_listener_secret_matches_config']=bool(secret and secret.group(0)==settings.STRIPE_WEBHOOK_SECRET)
    try:
        endpoints=client.v1.webhook_endpoints.list({'limit':50})
        rows=[]
        for endpoint in endpoints.data:
            d=as_dict(endpoint);url=urlparse(d['url'])
            rows.append({'id':d['id'],'url':urlunparse((url.scheme,url.hostname or '',url.path,'','','')),'status':d['status'],'livemode':d['livemode'],'enabled_events':d['enabled_events']})
        result['application_webhook_endpoints']=rows
    except stripe.StripeError as error:
        result['webhook_endpoint_read_error']={'type':type(error).__name__,'code':error.code,'request_id':error.request_id}
    path=ROOT/'artifacts/stripe-webhook-recovery-26.json'
    path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))


def login_start():
    # Browser approval belongs to the user. Do not paste keys or force a new
    # session/logout; normal login can authorize an additional account.
    result=cli(['login','--non-interactive'])
    data=json_output(result)
    if not data:raise SystemExit('CLI login did not return structured output; credential output suppressed')
    # Output only the official browser pairing flow, never CLI credentials.
    print(json.dumps({k:v for k,v in data.items() if k in ['browser_url','verification_code','next_step','message']},ensure_ascii=False))


def login_complete():
    result=cli(['login','--complete-reauth'],timeout=300)
    print('LOGIN_COMPLETION_EXIT',result.returncode,flush=True)
    who=cli(['whoami','--format','json'])
    print(json.dumps({'cli_accounts':account_ids(json_output(who))},indent=2),flush=True)


def resend(endpoint_id=None):
    identity=json_output(cli(['whoami','--format','json']))
    if identity.get('account_id')!=ACCOUNT or identity.get('mode')=='live':
        raise SystemExit('Resend blocked: CLI must select the verified owning Test account')
    original=json_output(cli(['events','retrieve',EVENT]))
    if original.get('id')!=EVENT or original.get('livemode') is not False or original.get('data',{}).get('object',{}).get('id')!=SESSION:
        raise SystemExit('Resend blocked: CLI could not verify the exact original Test event')
    command=['events','resend',EVENT,'--confirm']
    if endpoint_id:
        if not re.fullmatch(r'we_[A-Za-z0-9]+',endpoint_id):raise ValueError('Invalid endpoint ID')
        endpoint=json_output(cli(['webhook_endpoints','retrieve',endpoint_id]))
        url=urlparse(endpoint.get('url',''))
        if endpoint.get('id')!=endpoint_id or endpoint.get('livemode') is not False or endpoint.get('status')!='enabled' or url.scheme!='https' or url.username or url.password or not url.hostname:
            raise SystemExit('Resend blocked: endpoint must be verified, enabled, HTTPS and Test Mode in the same account')
        if not any(kind in endpoint.get('enabled_events',[]) for kind in ['*','checkout.session.completed']):raise SystemExit('Endpoint does not subscribe to the required event')
        print('VERIFIED_ENDPOINT_ID',endpoint_id,'HOST',url.hostname,flush=True)
        command.append('--webhook-endpoint='+endpoint_id)
    response=cli(command)
    doc=json_output(response)
    # Preserve evidence without retaining raw payload, customer or credential data.
    result={'event_id':doc.get('id'),'type':doc.get('type'),'livemode':doc.get('livemode'),'cli_exit':response.returncode,
            'endpoint_id':endpoint_id,'error_type':doc.get('error',{}).get('type'),'error_code':doc.get('error',{}).get('code')}
    if doc.get('id')!=EVENT or doc.get('livemode') is not False:result['confirmed_resend']=False
    else:result['confirmed_resend']=True
    print(json.dumps(result,ensure_ascii=False,indent=2))
    path=ROOT/'artifacts/stripe-real-event-resend-26.jsonl'
    with path.open('a',encoding='utf-8') as output:output.write(json.dumps({'observed_at':timezone.localtime().isoformat(),**result})+'\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('mode',choices=['audit','login-start','login-complete','resend']);parser.add_argument('--endpoint-id');args=parser.parse_args()
    if args.mode=='audit':audit()
    elif args.mode=='login-start':login_start()
    elif args.mode=='login-complete':login_complete()
    else:resend(args.endpoint_id)
