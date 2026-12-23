"""Shared cart mutation adapter used by HTTP and restaurant AI tools."""
from django.core.exceptions import ValidationError
from .menu_service import session_cart,validated_cart_quantities


def combined_cart_quantities(request, *, food_cart=None, combo_cart=None):
    from collections import defaultdict
    from .models import ComboItem

    food = validated_cart_quantities(session_cart(request) if food_cart is None else food_cart)
    combos = request.session.get('combo_cart', {}) if combo_cart is None else combo_cart
    if not isinstance(combos, dict):
        raise ValidationError('Giỏ combo không hợp lệ.')
    try:
        combo_quantities = {int(key): quantity for key, quantity in combos.items()}
    except (ValueError, TypeError):
        raise ValidationError('Mã combo không hợp lệ.')
    if any(isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 20
           for quantity in combo_quantities.values()):
        raise ValidationError('Số lượng combo không hợp lệ.')
    totals = defaultdict(int, food)
    for combo_id, menu_id, portions in ComboItem.objects.filter(
            combo_id__in=combo_quantities).values_list('combo_id', 'menu_item_id', 'quantity'):
        totals[menu_id] += portions * combo_quantities[combo_id]
    return dict(totals)


def add_to_cart(request,item,quantity=1,*,cap=False):
    if not item.is_available or not item.category.is_active: raise ValidationError('Món đang ngừng phục vụ.')
    if isinstance(quantity,bool) or not isinstance(quantity,int) or not 1<=quantity<=99: raise ValidationError('Số lượng mỗi món phải từ 1 đến 99.')
    cart=validated_cart_quantities(session_cart(request)); value=cart.get(item.pk,0)+quantity
    if value>99 and not cap: raise ValidationError('Số lượng mỗi món phải từ 1 đến 99.')
    values={**cart,item.pk:min(99,value)}
    from .menu_service import validate_stock_quantities
    validate_stock_quantities(combined_cart_quantities(request, food_cart=values))
    values={str(pk):count for pk,count in values.items()}
    request.session['cart']=values
    return values
