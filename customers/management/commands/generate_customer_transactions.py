import random
import re
from collections import Counter
from datetime import datetime, time, timedelta
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, connections, transaction
from django.test.utils import override_settings
from django.utils import timezone

from customers import booking_service, deposit_service, kitchen_service, membership_service, order_service, payment_service
from customers.models import (
    Booking, Ingredient, MenuItem, Order, Payment, RecipeIngredient, RestaurantTable,
    StockMovement, StripeCheckoutAttempt, TableOrderSubmission,
)
from customers.rbac import get_role


DEMO_DB = 'smart_restaurant_demo_transactions'
MAIN_DB = 'smart_restaurant'
LOCAL_TZ = ZoneInfo('Asia/Ho_Chi_Minh')


class Command(BaseCommand):
    help = 'Generate paid orders and reservations on the dedicated local PostgreSQL demo clone.'

    def add_arguments(self, parser):
        parser.add_argument('--customer', action='append', required=True)
        parser.add_argument('--batch-id', required=True)
        parser.add_argument('--past-orders', type=int, default=5)
        parser.add_argument('--future-bookings', type=int, default=2)
        parser.add_argument('--paid-orders', type=int, default=3)
        parser.add_argument('--seed', type=int, default=42)
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--replay-demo-into-main', action='store_true')

    def handle(self, *args, **options):
        database = connection.settings_dict
        replay = options['replay_demo_into_main']
        target = MAIN_DB if replay else DEMO_DB
        if (connection.vendor != 'postgresql' or database['NAME'] != target
                or database['HOST'] not in {'localhost', '127.0.0.1', '::1'}):
            raise CommandError(f'Expected local PostgreSQL database {target}.')
        batch = options['batch_id']
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', batch):
            raise CommandError('Invalid batch ID.')
        counts = {kind: options[kind] for kind in ('past_orders', 'paid_orders', 'future_bookings')}
        if any(not 0 <= count <= 30 for count in counts.values()) or not sum(counts.values()):
            raise CommandError('Each count must be between 0 and 30, with at least one transaction.')
        users = get_user_model().objects
        customers = list(users.filter(username__in=options['customer']).order_by('pk'))
        if len(customers) != len(set(options['customer'])) or any(get_role(user) != 'CUSTOMER' for user in customers):
            raise CommandError('Every selected username must be an active CUSTOMER.')
        actor = next((user for user in users.filter(is_active=True) if get_role(user) == 'ADMIN'), None)
        if not actor:
            raise CommandError('An active administrative actor is required to execute staff services.')
        marker = f'[DEMO customer transactions {batch}]'
        now = timezone.now().astimezone(LOCAL_TZ)
        rng = random.Random(options['seed'])
        source = None
        if replay:
            connections.databases['demo_replay_source'] = {**database, 'NAME': DEMO_DB}
            source = self.batch_signature('demo_replay_source', marker)
            if not source[0]:
                raise CommandError('The demo batch does not exist.')
        self.stdout.write(f'{target}: {len(customers)} customers, {counts} per customer')
        try:
            with transaction.atomic(), override_settings(
                BOOKING_DEPOSIT_REQUIRED=True, MEMBERSHIP_DISCOUNTS_ENABLED=True,
                KITCHEN_AUTO_COMPLETE=False,
            ):
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_advisory_xact_lock(%s)', [715526184])
                if Order.objects.filter(note=marker).exists() or Booking.objects.filter(note=marker).exists():
                    raise CommandError(f'Batch {batch} already exists.')
                before = {user.pk: membership_service.status(user.pk) for user in customers}
                tasks = []
                for user in customers:
                    days = self.past_days(user, now)
                    count = counts['past_orders'] + counts['paid_orders']
                    if len(days) < count:
                        raise ValidationError(f'{user.username}: only {len(days)} eligible historical days for {count} orders.')
                    dates = sorted(rng.sample(days, count))
                    for index, stamp in enumerate(dates):
                        kind = 'past_orders' if index < counts['past_orders'] else 'paid_orders'
                        tasks.append((stamp, user, kind, index))
                totals = Counter()
                for stamp, user, kind, index in sorted(tasks, key=lambda task: (task[0], task[1].pk)):
                    key = uuid5(NAMESPACE_URL, f'{marker}/{user.pk}/{kind}/{index}')
                    with patch('django.utils.timezone.now', return_value=stamp):
                        invoice = self.paid_order(user, actor, key, marker, rng, index)
                    # Append to today's stock ledger while the linked service remains historical.
                    StockMovement.objects.filter(order_id=invoice.order_id).update(created_at=timezone.now())
                    if invoice.status != 'PAID':
                        raise ValidationError(f'{user.username}: invoice {invoice.pk} is not paid.')
                    totals[user.pk, kind] += 1
                    totals[user.pk, 'invoice_vnd'] += invoice.total_amount
                for offset, user in enumerate(customers):
                    for index in range(counts['future_bookings']):
                        key = uuid5(NAMESPACE_URL, f'{marker}/{user.pk}/booking/{index}')
                        booking = self.future_booking(user, now, key, marker, offset + index * 13)
                        totals[user.pk, 'future_bookings'] += 1
                        totals[user.pk, 'deposit_vnd'] += booking.deposit.amount
                for user in customers:
                    self.stdout.write(f'{user.username}: {dict((kind, totals[user.pk, kind]) for kind in (*counts, "invoice_vnd", "deposit_vnd"))}')
                    self.stdout.write(f'  Membership before: {before[user.pk]}; after: {membership_service.status(user.pk)}')
                if Ingredient.objects.filter(current_stock__lt=0).exists():
                    raise ValidationError('Negative stock detected.')
                if source is not None and self.batch_signature('default', marker) != source:
                    raise ValidationError('Replay differs from the source batch. No records were imported.')
                if options['dry_run']:
                    transaction.set_rollback(True)
        except ValidationError as exc:
            raise CommandError(f'Batch rolled back: {"; ".join(exc.messages)}') from exc
        self.stdout.write(self.style.SUCCESS('Dry run rolled back.' if options['dry_run'] else f'Batch {batch} committed.'))

    @staticmethod
    def batch_signature(alias, marker):
        orders = Order.objects.using(alias).filter(note=marker).select_related('customer', 'table', 'invoice', 'booking')
        order_rows = []
        for order in orders.order_by('customer__username', 'created_at'):
            invoice = order.invoice
            order_rows.append((
                order.customer.username, order.table.code, order.created_at, order.status,
                bool(order.booking_id), order.subtotal, order.discount_amount,
                invoice.total_amount, invoice.deposit_applied_amount, invoice.status,
                list(order.items.order_by('menu_item__name').values_list(
                    'menu_item__name', 'quantity', 'unit_price', 'kitchen_status', 'inventory_status',
                )),
                list(invoice.payments.order_by('pk').values_list('amount', 'status', 'payment_method')),
                list(StockMovement.objects.using(alias).filter(order=order).order_by(
                    'order_item__menu_item__name', 'ingredient__code',
                ).values_list('order_item__menu_item__name', 'ingredient__code', 'quantity')),
                TableOrderSubmission.objects.using(alias).filter(order=order).exists(),
            ))
        bookings = Booking.objects.using(alias).filter(note=marker).order_by('user__username', 'start_time')
        booking_rows = list(bookings.values_list(
            'user__username', 'table__code', 'start_time', 'end_time', 'status', 'deposit__amount', 'deposit__status',
        ))
        return order_rows, booking_rows

    def past_days(self, user, now):
        dates = []
        for days_ago in range(1, 183):
            day = now.date() - timedelta(days=days_ago)
            stamp = datetime.combine(day, time(18, 0), LOCAL_TZ)
            if stamp >= user.date_joined:
                dates.append(stamp)
        return dates

    def paid_order(self, user, actor, key, marker, rng, index):
        stamp = timezone.now()
        tables = RestaurantTable.objects.filter(
            is_active=True, area__is_active=True, status=RestaurantTable.Status.AVAILABLE, capacity__gte=2,
        ).exclude(order__status__in=order_service.ACTIVE_ORDER_STATUSES)
        reserved = booking_service.overlapping_bookings(
            stamp, stamp + timedelta(minutes=settings.DEFAULT_BOOKING_DURATION_MINUTES),
        ).values('table_id')
        candidates = list(tables.exclude(pk__in=reserved).order_by('pk'))
        if not candidates:
            raise ValidationError(f'{user.username}: no eligible table at {stamp.isoformat()}.')
        table = rng.choice(candidates)
        with patch('django.utils.timezone.now', return_value=stamp - timedelta(hours=1)):
            booking_service.booking_window(stamp.date(), stamp.time())
        menus = list(MenuItem.objects.filter(
            is_available=True, category__is_active=True, price__gt=0, created_at__lte=stamp,
        ).order_by('pk'))
        rng.shuffle(menus)
        stock = {}
        choices = []
        for menu in menus:
            recipe = list(RecipeIngredient.objects.filter(menu_item=menu).select_related('ingredient'))
            if not recipe or any(stock.get(line.ingredient_id, line.ingredient.current_stock) < line.quantity_required for line in recipe):
                continue
            for line in recipe:
                stock[line.ingredient_id] = stock.get(line.ingredient_id, line.ingredient.current_stock) - line.quantity_required
            choices.append({'menu_item': menu, 'quantity': 1})
            if len(choices) == 2 + index % 5:
                break
        if len(choices) < 2:
            raise ValidationError(f'{user.username}: fewer than two dishes have sufficient recipe stock.')
        if index % 3 == 1 and table.qr_token:
            order = order_service.create_order(actor=actor, items=[], request_key=key, customer=user,
                                               table=table, order_type=Order.Type.DINE_IN, note=marker,
                                               open_qr_session=True)
            for choice in choices:
                line = order_service.append_order_item(order, menu_item_id=choice['menu_item'].pk, quantity=1)
                line.extras = {**line.extras, 'qr_submission': str(key)}
                line.save(update_fields=['extras'])
            order_service.confirm_qr_order(order, table)
            order_service.recalculate_totals(order)
            TableOrderSubmission.objects.create(request_key=key, order=order)
        elif index % 3 == 2:
            booking_key = uuid5(key, 'historical-booking')
            with patch('django.utils.timezone.now', return_value=stamp - timedelta(hours=1)):
                booking = self.book(user, stamp.date(), stamp.time(), booking_key, marker, table=table)
            order = order_service.open_order_from_booking(booking.pk, actor=actor)
            for choice in choices:
                order_service.add_order_item(order.pk, actor=actor, menu_item_id=choice['menu_item'].pk, quantity=1)
            order_service.transition_order(order.pk, Order.Status.CONFIRMED, actor=actor)
        else:
            order = order_service.create_order(actor=actor, items=choices, request_key=key, customer=user,
                                               table=table, order_type=Order.Type.DINE_IN, note=marker)
            order_service.transition_order(order.pk, Order.Status.CONFIRMED, actor=actor)
        for line in order.items.order_by('pk'):
            kitchen_service.transition_kitchen_item(order.pk, line.pk, 'PREPARING', actor=actor)
            kitchen_service.transition_kitchen_item(order.pk, line.pk, 'READY', actor=actor)
            kitchen_service.mark_served(order.pk, line.pk, actor=actor)
        order_service.transition_order(order.pk, Order.Status.COMPLETED, actor=actor)
        invoice = payment_service.issue_invoice(order.pk, actor=actor)
        if invoice.balance_due:
            payment = payment_service.create_payment(
                invoice_id=invoice.pk, actor=actor, payment_method=Payment.Method.CASH,
                request_key=key, transaction_reference=f'DEMO-{key.hex}',
            )
            payment_service.confirm_payment(payment.pk, actor=actor)
        invoice.refresh_from_db()
        return invoice

    def future_booking(self, user, now, key, marker, offset):
        day = now.date() + timedelta(days=1 + offset % 30)
        requested_time = time(12 if offset % 2 else 18)
        return self.book(user, day, requested_time, key, marker)

    def book(self, user, day, requested_time, key, marker, *, table=None):
        booking = booking_service.create_booking(
            user=user, name=user.get_full_name() or user.username, phone='0000000000',
            date=day, time=requested_time, guests=2, online=True, note=marker, online_request_key=key,
            selected_table=table,
        )
        deposit = booking.deposit
        # Simulated provider evidence stays in the dedicated demo database.
        attempt = StripeCheckoutAttempt.objects.create(
            deposit=deposit, request_key=key, session_id=f'cs_test_demo_{key.hex}',
            stripe_expires_at=deposit.expires_at, status='OPEN',
        )
        outcome = deposit_service.settle_paid_deposit(booking, booking.table, deposit, attempt, f'pi_demo_{key.hex}')
        if outcome != 'CONFIRMED':
            raise ValidationError(f'{user.username}: deposit simulation returned {outcome}.')
        return booking

