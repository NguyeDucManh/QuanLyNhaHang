from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection


def require_main_local_database():
    database = connection.settings_dict
    if (settings.ON_RENDER or connection.vendor != 'postgresql'
            or database['HOST'] not in ('localhost', '127.0.0.1', '::1')
            or database['NAME'] != 'smart_restaurant'):
        raise CommandError('Expected the main local PostgreSQL database smart_restaurant.')
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_database(), current_schema()')
            identity = cursor.fetchone()
    except DatabaseError as exc:
        raise CommandError('Main local PostgreSQL database is unavailable.') from exc
    if identity != ('smart_restaurant', 'public'):
        raise CommandError('Unexpected PostgreSQL database or schema.')


class Command(BaseCommand):
    help = 'Verify the application connects to the main local PostgreSQL database.'

    def handle(self, *args, **options):
        require_main_local_database()
        self.stdout.write('PostgreSQL verified: smart_restaurant / public')
