import json
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from customers.ai.demand_v2 import train as train_source


class Command(BaseCommand):
    help = 'Evaluate or publish demand models offline from PostgreSQL.'

    def add_arguments(self, parser):
        parser.add_argument('--source', choices=('real', 'demo', 'combined'), default='real')
        parser.add_argument('--evaluate-only', action='store_true')
        parser.add_argument('--as-of', type=date.fromisoformat)

    def handle(self, *args, **options):
        source, evaluate_only, as_of = (options[k] for k in ('source', 'evaluate_only', 'as_of'))
        if source != 'real' and not evaluate_only:
            raise CommandError('Dữ liệu mô phỏng chỉ dùng để đánh giá riêng với --evaluate-only.')
        if as_of and (not evaluate_only or as_of > timezone.localdate()):
            raise CommandError('Ngày đối chiếu phải là ngày hiện tại hoặc trong quá khứ, ở chế độ đánh giá.')

        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(53001947)')
            if not cursor.fetchone()[0]:
                raise CommandError('Đang có tác vụ đánh giá hoặc huấn luyện dự báo.')
            try:
                trained = train_source(source, as_of=as_of, publish_model=not evaluate_only)
            except ValueError as error:
                raise CommandError(str(error)) from error
            finally:
                cursor.execute('SELECT pg_advisory_unlock(53001947)')
        keys = ('source', 'history_days', 'methods', 'splits', 'evaluation', 'served_portions_test', 'version')
        self.stdout.write(json.dumps({key: trained[key] for key in keys if key in trained}, ensure_ascii=True))
