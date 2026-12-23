from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth import get_user_model
from django.db import transaction

from customers.loyalty_service import earn_invoice
from customers.membership_service import eligible_invoices, policy, status
from customers.models import CustomerLoyalty, LoyaltyTransaction, Order
from customers.settled_sales import sales_source
from customers.rbac import get_assigned_role


class Command(BaseCommand):
    help = 'Preview or reconcile membership from eligible invoices. Defaults to dry-run.'

    def add_arguments(self, parser):
        parser.add_argument('--username')
        parser.add_argument('--forecast-research-only', action='store_true')
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        if options['apply'] and options['dry_run']:
            raise CommandError('Choose --apply or --dry-run.')
        invoices = eligible_invoices()
        if options['forecast_research_only']:
            if sales_source() != 'combined':
                raise CommandError('LOCAL_DEMO_SALES must be enabled.')
            invoices = invoices.filter(order__note=Order.FORECAST_RESEARCH_MARKER)
        users = get_user_model().objects.exclude(is_superuser=True)
        if options['username']:
            users = users.filter(username__iexact=options['username'])
        else:
            users = users.filter(pk__in=invoices.values('order__customer_id'))
        tiers, revision = policy()
        self.stdout.write(f"Mode={'apply' if options['apply'] else 'dry-run'} policy={revision}")
        total = 0
        for user in users.iterator():
            if get_assigned_role(user) != 'CUSTOMER':
                continue
            with transaction.atomic():
                if options['apply']:
                    get_user_model().objects.select_for_update().get(pk=user.pk)
                member = status(user.pk, tiers=tiers)
                account = CustomerLoyalty.objects.filter(customer=user).first()
                ids = list(invoices.filter(order__customer=user).values_list('pk', flat=True))
                posted = set(LoyaltyTransaction.objects.filter(customer=user, source_type='INVOICE').values_list('source_id', flat=True))
                missing = [pk for pk in ids if str(pk) not in posted]
                self.stdout.write(f"{user.username}: stored={account.tier if account else '-'} points={account.points_balance if account else 0} "
                                  f"eligible={member['orders']} spend={member['spend']} calculated={member['tier']} missing={len(missing)}")
                total += len(missing)
                if options['apply']:
                    for pk in missing:
                        earn_invoice(pk)
                    if member['orders']:
                        CustomerLoyalty.objects.filter(customer=user).update(tier=member['tier'])
        self.stdout.write(f'Invoices without ledger entries: {total}')
