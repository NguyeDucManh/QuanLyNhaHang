"""Run local Stripe CLI forwarding and Django without persisting CLI secrets.

Only signed, real Stripe events are forwarded. No events or payments are created.
The CLI signing secret is passed to the child server in memory; .env is untouched.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from restaurant_system.environment import load_environment
load_environment(ROOT/'.env')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--credential-source',choices=['application-key','cli-login'],default='application-key')
    parser.add_argument('--expected-account')
    args=parser.parse_args()
    cli=shutil.which('stripe')
    if not cli: raise SystemExit('Stripe CLI not found')
    key=os.environ.get('STRIPE_SECRET_KEY','')
    if not key.startswith(('sk_test_','rk_test_')):raise SystemExit('A configured Test Mode application key is required')
    # The CLI login can belong to a different Stripe account. Use the exact
    # application credential in the child environment, never in arguments.
    cli_env={k:v for k,v in os.environ.items() if k!='STRIPE_API_KEY'}
    if args.credential_source=='application-key':
        cli_env['STRIPE_API_KEY']=key
    else:
        if not args.expected_account:raise SystemExit('An explicit expected Stripe account is required')
        who=subprocess.run([cli,'whoami','--format','json'],env=cli_env,capture_output=True,text=True,encoding='utf-8',timeout=25)
        try:identity=json.loads(who.stdout)
        except ValueError:raise SystemExit('Cannot verify CLI account; authentication output suppressed') from None
        if who.returncode or identity.get('account_id')!=args.expected_account or identity.get('mode')=='live':
            raise SystemExit('CLI account or mode does not match the requested Test account; listener not started')
        print('CLI_ACCOUNT_VERIFIED '+args.expected_account,flush=True)
    listener=subprocess.Popen([cli,'listen','--forward-to','http://127.0.0.1:8000/stripe/webhook/',
        '--events','checkout.session.completed,checkout.session.async_payment_succeeded,checkout.session.async_payment_failed,checkout.session.expired,payment_intent.payment_failed'],
        stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace',cwd=ROOT,env=cli_env)
    server=None
    try:
        for line in listener.stdout:
            match=re.search(r'whsec_[A-Za-z0-9]+',line)
            if match and server is None:
                env={**os.environ,'PYTHONIOENCODING':'utf-8','STRIPE_WEBHOOK_SECRET':match.group(0)}
                print('CLI_READY signing_secret_matches_dotenv='+str(match.group(0)==os.environ.get('STRIPE_WEBHOOK_SECRET')),flush=True)
                server=subprocess.Popen([sys.executable,'manage.py','runserver','127.0.0.1:8000','--noreload'],cwd=ROOT,env=env)
                print('LOCAL_SERVER_STARTED port=8000; CLI secret passed in memory; .env unchanged',flush=True)
            elif 'evt_' in line:
                # Event IDs, event types, HTTP status only. Drop all other CLI output.
                ids=re.findall(r'evt_[A-Za-z0-9]+',line)
                kinds=re.findall(r'(?:checkout\.session|payment_intent)\.[a-z_]+',line)
                statuses=re.findall(r'\[(\d{3})\]',line)
                print('STRIPE_EVENT',ids,kinds,statuses,flush=True)
            elif 'stripecli_session_write' in line:
                print('CLI_PERMISSION_REQUIRED Debugging Tools Write (stripecli_session_write)',flush=True)
        raise SystemExit('Stripe listener stopped, exit='+str(listener.wait()))
    finally:
        listener.terminate()
        if server is not None: server.terminate()


if __name__=='__main__': main()
