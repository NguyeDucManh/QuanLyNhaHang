"""Preview by default; explicit apply is restricted to a local PostgreSQL database."""
from datetime import date
import json
from django.conf import settings
from django.core.management.base import BaseCommand,CommandError
from django.contrib.auth import get_user_model
from customers.staff_week_assignment import preview_round_clock_week,apply_round_clock_week


class Command(BaseCommand):
    help='Preview/apply future 24-hour shifts without altering historical shifts or Attendance.'

    def add_arguments(self,parser):
        parser.add_argument('--start',required=True,type=date.fromisoformat)
        parser.add_argument('--apply',action='store_true')
        parser.add_argument('--actor')

    def handle(self,*args,**options):
        if options['apply']:
            database=settings.DATABASES['default']
            if settings.ON_RENDER or database['HOST'] not in ('localhost','127.0.0.1','::1') or not options['actor']:
                raise CommandError('Apply chỉ hỗ trợ PostgreSQL local với --actor; cần backup trước.')
            actor=get_user_model().objects.get(username=options['actor'])
            plan,created=apply_round_clock_week(options['start'],actor=actor)
        else:
            plan=preview_round_clock_week(options['start']);created=[]
        self.stdout.write(json.dumps({'start':str(plan['start']),'end':str(plan['end']),'new_schedules':len(plan['rows']),
            'created':len(created),'missing':plan['missing'],'skipped':plan['skipped'],'staff':plan['staff'],'rows':plan['rows']},default=str,ensure_ascii=True))
