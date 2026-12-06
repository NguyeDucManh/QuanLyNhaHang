from datetime import date
from pathlib import Path
import json
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone
from customers.staff_week_assignment import preview_staff_weeks,apply_staff_weeks

class Command(BaseCommand):
    help='Preview/apply approved schedules for previous/current Vietnam weeks; never create Attendance.'
    def add_arguments(self,p):
        p.add_argument('--reference-date',type=date.fromisoformat,default=None);p.add_argument('--actor',default='Manh0508');p.add_argument('--apply',action='store_true');p.add_argument('--output')
    def handle(self,*args,**options):
        day=options['reference_date'] or timezone.localdate();created=[]
        if options['apply']:plan,created=apply_staff_weeks(day,actor=get_user_model().objects.get(username=options['actor']))
        else:plan=preview_staff_weeks(day)
        result={**plan,'created_ids':created,'applied':options['apply'],'attendance_created':False}
        if options['output']:Path(options['output']).write_text(json.dumps(result,ensure_ascii=False,default=str,indent=2),encoding='utf-8')
        self.stdout.write(json.dumps({k:v for k,v in result.items() if k!='rows'},default=str,ensure_ascii=True))
