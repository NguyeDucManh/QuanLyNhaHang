from collections import defaultdict
from decimal import Decimal
from .models import Topping,Combo
from .menu_service import format_money, recipe_stock, stock_warning

def enrich_preview(request,rows):
    total=Decimal(0); errors=[]; combos=[];combo_parts=0
    selected=request.session.get('topping_cart',{})
    for row in rows:
        ids=selected.get(str(row['id']),[]) if isinstance(selected,dict) else []
        tops=list(Topping.objects.filter(pk__in=ids,is_available=True,menu_items__pk=row['id']).distinct())
        if len(tops)!=len(ids): errors.append(f'{row["name"]}: topping không còn phục vụ; chọn lại topping.')
        row['selected_toppings']=tops
        price=(row['price'] or Decimal(0))+sum((t.price for t in tops),Decimal(0))
        row['subtotal']=format_money(price*row['quantity'])+' ₫'; total+=price*row['quantity']
    portions = defaultdict(int)
    for row in rows:
        portions[row['id']] += row['quantity']
    cart=request.session.get('combo_cart',{})
    if not isinstance(cart,dict): cart={}; errors.append('Giỏ combo không hợp lệ.')
    for combo in Combo.objects.filter(pk__in=[int(k) for k in cart if str(k).isdigit()]):
        qty=cart.get(str(combo.pk),0)
        if not isinstance(qty,int) or isinstance(qty,bool) or not 1<=qty<=20: errors.append('Số lượng combo không hợp lệ.'); continue
        if not combo.is_active: errors.append(f'{combo.name} đã ngừng phục vụ.')
        combos.append({'combo':combo,'quantity':qty,'total':combo.price*qty}); total+=combo.price*qty
        for menu_id, count in combo.items.values_list('menu_item_id', 'quantity'):
            portions[menu_id] += count * qty
            combo_parts += count * qty
    if portions:
        recipes, pending = recipe_stock()
        requested = defaultdict(Decimal)
        for menu_id, count in portions.items():
            for line in recipes.get(menu_id, ()):
                requested[line.ingredient_id] += line.quantity_required * count
        for row in rows:
            row['stock_warning'] = stock_warning(recipes.get(row['id'], ()), pending, requested)
            row['stock_capacity'] = min(
                (int(max(0, line.ingredient.current_stock - pending.get(line.ingredient_id, 0) -
                         requested[line.ingredient_id] + line.quantity_required * row['quantity']) //
                     line.quantity_required) if line.ingredient.is_active else 0
                 for line in recipes.get(row['id'], ())),
                default=None,
            )
        for row in combos:
            row['stock_warning'] = stock_warning(
                (line for menu_id in row['combo'].items.values_list('menu_item_id', flat=True)
                 for line in recipes.get(menu_id, ())), pending, requested,
            )
    return {'rows':rows,'total':total,'combo_rows':combos,'errors':errors,'combo_parts':combo_parts}
