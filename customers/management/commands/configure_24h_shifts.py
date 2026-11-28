from datetime import time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from customers.models import Shift


SHIFT_TEMPLATES = (
    ('Ca đêm (24/24)', time(0), time(8)),
    ('Ca sáng (24/24)', time(8), time(16)),
    ('Ca chiều (24/24)', time(16), time(0)),
)


class Command(BaseCommand):
    help = 'Preview or create the three 24-hour shift templates.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Create missing shift templates.')

    @transaction.atomic
    def handle(self, *args, **options):
        for name, start, end in SHIFT_TEMPLATES:
            shifts = Shift.objects.select_for_update()
            if options['apply']:
                shift, created = shifts.get_or_create(
                    name=name, defaults={'start_time': start, 'end_time': end}
                )
                status = 'created' if created else 'exists'
            else:
                shift = shifts.filter(name=name).first()
                status = 'exists' if shift else 'would create'
            if shift and ((shift.start_time, shift.end_time) != (start, end) or not shift.is_active):
                raise CommandError(f'{name}: existing template differs or is inactive.')
            self.stdout.write(f'{name} {start:%H:%M}–{end:%H:%M} ({status})')
