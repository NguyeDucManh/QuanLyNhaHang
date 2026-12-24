"""Generate a reproducible LOCAL sales research cohort without changing live stock."""
from collections import Counter
from datetime import datetime, time, timedelta
from decimal import Decimal
from random import Random
from uuid import NAMESPACE_URL, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from customers.business_service import lock_request
from customers.commerce_service import combo_values
from customers.membership_service import money_discount, policy, status
from customers.models import Combo, Invoice, MenuItem, Order, OrderItem, Payment
from customers.rbac import assign_role, get_role
from .verify_local_database import require_main_local_database

MARKER = Order.FORECAST_RESEARCH_MARKER
EXISTING = ('VanTeo', 'VanB', 'VanC')
NEW = (
    ('vannam', 'Nguyễn Văn Nam'), ('thiloan', 'Định Thị Loan'),
    ('minhtuan', 'Trần Minh Tuấn'), ('ngochan', 'Lê Ngọc Hân'),
    ('quochuy', 'Phạm Quốc Huy'), ('thimai', 'Nguyễn Thị Mai'),
    ('hoangphuc', 'Võ Hoàng Phúc'), ('thanhtruc', 'Trần Thanh Trúc'),
    ('ducthanh', 'Lê Đức Thành'), ('baongoc', 'Phạm Bảo Ngọc'),
)


class Command(BaseCommand):
    help = 'Build the last 90 closed LOCAL days with 13 customers and 7–13 paid demo orders/day.'

    @transaction.atomic
    def handle(self, *args, **options):
        require_main_local_database()
        lock_request('forecast-research', uuid5(NAMESPACE_URL, MARKER))
        existing = Order.objects.filter(note=MARKER)
        if existing.exists():
            self.stdout.write(f'Existing research batch retained: {existing.count()} orders.')
            return
        users = get_user_model().objects
        cohort = [users.get(username=name, is_active=True) for name in EXISTING]
        if any(get_role(user) != 'CUSTOMER' for user in cohort):
            raise CommandError('The three existing participants must be active customers.')
        for username, full_name in NEW:
            email = username + '0508@gmail.com'
            matches = users.filter(email__iexact=email).exclude(username=username)
            if matches.exists():
                raise CommandError(f'Email conflict for {username}.')
            user = users.filter(username=username).first()
            if user is None:
                user = users.create_user(username, email=email, first_name=full_name, password='manh0508')
                assign_role(user, 'CUSTOMER')
            elif not user.is_active or get_role(user) != 'CUSTOMER' or user.email.casefold() != email:
                raise CommandError(f'Conflicting existing account: {username}.')
            cohort.append(user)
        actor = next(user for user in users.filter(is_active=True) if get_role(user) == 'ADMIN')
        menus = list(MenuItem.objects.filter(is_available=True, category__is_active=True, price__gt=0)
                     .prefetch_related('recipe_lines__ingredient', 'toppings').order_by('pk'))
        by_id = {item.pk: item for item in menus}
        if len(menus) < 6:
            raise CommandError('At least six active priced dishes are required.')
        combos = list(Combo.objects.filter(is_active=True, price__gt=0).prefetch_related('items'))
        combos = [combo for combo in combos if 0 < len(combo.items.all()) <= 5
                  and all(part.menu_item_id in by_id for part in combo.items.all())]
        random = Random(20261209)
        favorites = {user.pk: set(random.sample([item.pk for item in menus], 8)) for user in cohort}
        budgets = {user.pk: random.choice((220000, 350000, 550000)) for user in cohort}
        tiers, _ = policy()
        spend = Counter()
        end = timezone.localdate() - timedelta(days=1)
        orders = 0
        for offset in range(90):
            day = end - timedelta(days=89 - offset)
            count = random.randint(11, 13) if day.weekday() >= 5 else random.randint(7, 11)
            for position, user in enumerate(random.sample(cohort, count)):
                stamp = timezone.make_aware(datetime.combine(day, time(11 + position % 10, position * 4 % 60)))
                key = uuid5(NAMESPACE_URL, f'{MARKER}/{day}/{user.pk}')
                target = random.randint(2, 6)
                selected = {}
                suitable_combos = [combo for combo in combos if combo.items.count() <= target]
                if suitable_combos and random.random() < .17:
                    for part in combo_values(random.choice(suitable_combos).pk, 1):
                        selected.setdefault(part['menu_item'].pk, []).append(part)
                while len(selected) < target:
                    available = [item for item in menus if item.pk not in selected]
                    weights = [(7 if item.pk in favorites[user.pk] else 1)
                               * (2 if item.price <= budgets[user.pk] else .6) for item in available]
                    item = random.choices(available, weights=weights)[0]
                    quantity = random.choices((1, 2, 3), (75, 21, 4))[0]
                    extras = {}
                    price = item.price
                    toppings = [topping for topping in item.toppings.all() if topping.is_available]
                    if toppings and random.random() < .2:
                        topping = random.choice(toppings)
                        price += topping.price
                        extras['toppings'] = [{'id': topping.pk, 'name': topping.name, 'price': str(topping.price)}]
                    selected[item.pk] = [dict(menu_item=item, item_name=item.name, quantity=quantity,
                                             unit_price=price, line_total=price * quantity, extras=extras)]
                lines = [part for parts in selected.values() for part in parts]
                subtotal = sum(line['line_total'] for line in lines)
                member = status(user.pk, summary={'spend': spend[user.pk]}, tiers=tiers)
                discount = money_discount(subtotal, member['percent'])
                amounts = dict(subtotal=subtotal, discount_amount=discount, total_amount=subtotal-discount)
                order = Order.objects.create(customer=user, created_by=actor, status='COMPLETED',
                                             request_key=key, note=MARKER, **amounts)
                Order.objects.filter(pk=order.pk).update(created_at=stamp-timedelta(minutes=35), updated_at=stamp)
                items = []
                for line in lines:
                    item = by_id[line['menu_item'].pk]
                    line['extras'].update(research_recipe=[
                        {'ingredient_id': recipe.ingredient_id, 'unit': recipe.ingredient.unit,
                         'quantity': str(recipe.quantity_required * line['quantity'])}
                        for recipe in item.recipe_lines.all()])
                    items.append(OrderItem(order=order, **line, kitchen_status='READY', inventory_status='LEGACY',
                                           queued_at=stamp-timedelta(minutes=30), preparing_at=stamp-timedelta(minutes=25),
                                           ready_at=stamp-timedelta(minutes=10)))
                OrderItem.objects.bulk_create(items)
                OrderItem.objects.filter(order=order).update(created_at=stamp-timedelta(minutes=30), updated_at=stamp)
                invoice = Invoice.objects.create(order=order, invoice_number=f'HD-{order.pk:08d}',
                                                 status='PAID', issued_at=stamp, paid_at=stamp, **amounts)
                Invoice.objects.filter(pk=invoice.pk).update(created_at=stamp)
                payment = Payment.objects.create(invoice=invoice, status='SUCCEEDED', payment_method='CASH',
                                                 created_by=actor, confirmed_by=actor, amount=invoice.total_amount,
                                                 paid_at=stamp, processed_at=stamp, request_key=key,
                                                 transaction_reference=f'DEMO-FORECAST-{key.hex}')
                Payment.objects.filter(pk=payment.pk).update(created_at=stamp)
                spend[user.pk] += invoice.total_amount
                orders += 1
        self.stdout.write(f'Created {orders} paid research orders for {len(cohort)} customers over 90 closed days.')
