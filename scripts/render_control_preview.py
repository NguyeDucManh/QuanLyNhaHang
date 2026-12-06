"""Render a read-only dashboard snapshot with a real admin's permissions, no login/session writes."""
import os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT));os.environ.setdefault('DJANGO_SETTINGS_MODULE','restaurant_system.settings')
import django;django.setup()
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from customers.rbac import get_role
from customers.views import management
user=next(u for u in get_user_model().objects.filter(is_active=True).order_by('pk') if get_role(u)=='ADMIN')
request=RequestFactory().get('/management/');request.user=user;request.session={}
response=management(request)
text=response.content.decode('utf-8').replace('<head>','<head><base href="http://127.0.0.1:8000/">',1)
text=text.replace('data-control-center','data-preview="true" data-control-center',1)
folder=ROOT/'artifacts'/'control-center';folder.mkdir(exist_ok=True)
target=folder/(sys.argv[1]+'.html');target.write_text(text,encoding='utf-8')
print('READ_ONLY_SNAPSHOT',target)
