from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from customers.membership_models import MembershipPolicy, default_tiers


class Command(BaseCommand):
    help = 'Activate the current built-in membership rates in local PostgreSQL after backup.'

    @transaction.atomic
    def handle(self, *args, **options):
        db = settings.DATABASES['default']
        if settings.ON_RENDER or db['ENGINE'] != 'django.db.backends.postgresql' or db['HOST'] not in ('localhost', '127.0.0.1', '::1'):
            raise CommandError('This command requires local PostgreSQL.')
        defaults = default_tiers()
        rates = {tier['tier']: tier['percent'] for tier in defaults}
        policy, created = MembershipPolicy.objects.select_for_update().get_or_create(pk=1, defaults={'tiers': defaults})
        tiers = [{**tier, 'percent': rates[tier['tier']]} for tier in policy.tiers]
        if not created and tiers != policy.tiers:
            policy.tiers = tiers
            policy.revision += 1
            policy.full_clean()
            policy.save(update_fields=['tiers', 'revision', 'updated_at'])
        self.stdout.write(f'Revision {policy.revision} effective {policy.updated_at.isoformat()} · ' + ', '.join(
            f'{tier["tier"]} {tier["percent"]}%' for tier in policy.tiers
        ))
