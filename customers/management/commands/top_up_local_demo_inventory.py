"""Apply one explicitly simulated top-up through the inventory receipt service."""
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from customers.business_service import lock_request
from customers.inventory_service import confirm_document, create_document
from customers.models import Ingredient, StockMovement, StockReceipt, Supplier
from customers.rbac import get_role
from .verify_local_database import require_main_local_database


KEY = uuid5(NAMESPACE_URL, 'smart-restaurant/local-demo-inventory-topup/v1')
MARKER = '[DEMO KHO LOCAL V1] Nhap bo sung mo phong de trinh dien; khong mua hang thuc te.'


class Command(BaseCommand):
    help = 'Apply and verify the one-time top-up for the 91 existing LOCAL ingredients.'

    @transaction.atomic
    def handle(self, *args, **options):
        require_main_local_database()
        lock_request('receipt', KEY)
        receipt = StockReceipt.objects.filter(request_key=KEY).first()
        created = receipt is None
        if created:
            actor = next((user for user in get_user_model().objects.filter(is_active=True).order_by('pk')
                          if get_role(user) == 'ADMIN'), None)
            supplier = Supplier.objects.filter(is_active=True).order_by('pk').first()
            if actor is None or supplier is None:
                raise CommandError('An active ADMIN and supplier are required.')
            ingredients = list(Ingredient.objects.select_for_update().order_by('pk'))
            if len(ingredients) != 91 or any(not item.is_active for item in ingredients):
                raise CommandError('Expected the 91 existing active ingredients.')
            items = [{'ingredient': item, 'quantity': Decimal(100 + index * 37 % 101), 'unit_price': Decimal(0)}
                     for index, item in enumerate(ingredients)]
            prior = {item.pk: item.current_stock for item in ingredients}
            receipt = create_document(actor=actor, kind='receipt', date=timezone.localdate(),
                                      items=items, supplier=supplier, request_key=KEY, note=MARKER)
            confirm_document(receipt.pk, kind='receipt', actor=actor)
            receipt.refresh_from_db()

        if receipt.note != MARKER or receipt.status != StockReceipt.Status.CONFIRMED:
            raise CommandError('The existing receipt does not match the confirmed demo batch.')
        quantities = dict(receipt.items.values_list('ingredient_id', 'quantity'))
        ledger = list(StockMovement.objects.filter(receipt=receipt).select_related('ingredient'))
        if len(quantities) != 91 or len(ledger) != 91 or any(
            row.movement_type != StockMovement.Type.IMPORT or quantities.get(row.ingredient_id) != row.quantity
            or not 100 <= row.quantity <= 200 or row.stock_after != row.stock_before + row.quantity
            or (created and (prior[row.ingredient_id] != row.stock_before
                             or row.ingredient.current_stock != row.stock_after))
            for row in ledger
        ):
            raise CommandError('Receipt and stock movements failed verification.')
        self.stdout.write(f'{receipt.code}: {len(ledger)} verified imports; '
                          f'{"created" if created else "already applied"}; '
                          f'quantity range {min(quantities.values())}–{max(quantities.values())}.')
