from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from customers.kitchen_automation import run_due
from .verify_local_database import require_main_local_database


class Command(BaseCommand):
    help = 'Run the LOCAL demo kitchen worker.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true')
        parser.add_argument('--check-database', action='store_true')

    def handle(self, *args, **options):
        require_main_local_database()
        if options['check_database']:
            self.stdout.write('Kitchen worker database verified: smart_restaurant / public')
            return
        if not settings.KITCHEN_AUTO_COMPLETE:
            raise CommandError('Kitchen automation requires an enabled LOCAL PostgreSQL configuration.')
        while True:
            close_old_connections()
            run_due()
            if options['once']:
                return
            sleep(1)
