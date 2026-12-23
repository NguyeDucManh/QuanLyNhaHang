"""Ground preferences in published dish names, descriptions, and recipe ingredients."""
import re

from customers.models import Ingredient, MenuItem
from .chatbot.normalization import normalize, price_entities


FLAVORS = {'cay': 'cay', 'ngot': 'ngọt', 'chua': 'chua',
           'thanh dam': 'thanh đạm', 'khong cay': 'không cay'}
SEAFOOD = ('hai san', 'tom', 'cua', 'oc', 'so diep', 'bach tuoc',
           'bao ngu', 'hai sam', 'hau', 'tu hai', 'vi ca')
HEAT = ('ot', 'tuong ot', 'sa te', 'tieu', 'wasabi', 'sot cay')
ALTERNATIVE = re.compile(r'\b(?:con (?:mon )?khac|mon nao khac|mon khac|doi mon)\b')
EXCLUSION = re.compile(r'\bkhong\s+(?:an|dung|co|lay|muon)\s+([^,;.!?]+)')


def has_term(text, term):
    return bool(re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', text))


def preference_intent(text, memory):
    return bool(ALTERNATIVE.search(text) or EXCLUSION.search(text)
                or re.search(r'\b(?:khong cay|thanh dam|(?:an|thich|vi|mon) (?:cay|ngot|chua)|ngan sach)\b', text)
                or text.strip(' .?!') in {*FLAVORS, 'hai san', 'bo', 'rau cu'}
                or (memory.get('recommendation') and (price_entities(text) or re.search(r'\b(hai san|rau cu)\b', text))))


def preferences(query, previous=None):
    cleaned = re.sub(r'^(?:toi|tui)\s+(?=muon|thich|can|an|khong)', '', normalize(query))
    filters = dict(previous or {})
    exclusions = set(filters.get('exclude', []))
    catalog = {normalize(name) for name in Ingredient.objects.filter(is_active=True).values_list('name', flat=True)}
    catalog.update(('tom', 'bo', 'ga', 'heo', 'ca', 'hai san', 'trung', 'sua'))
    excluded_phrases = EXCLUSION.findall(cleaned)
    unresolved = []
    for fragment in excluded_phrases:
        matches = {term for term in catalog if has_term(fragment, term)}
        if matches:
            exclusions.update(matches)
        else:
            unresolved.append(fragment)
    cleaned = EXCLUSION.sub('', cleaned)
    if exclusions:
        filters['exclude'] = sorted(exclusions)
    for flavor in ('khong cay', 'thanh dam', 'cay', 'ngot', 'chua'):
        if has_term(cleaned, flavor):
            filters['flavor'] = flavor
            break
    seafood = has_term(cleaned, 'hai san')
    terms = {term for term in catalog if has_term(cleaned, term) and term not in ('hai san', 'bo', 'ca')}
    if seafood:
        filters['seafood'] = True
    elif has_term(cleaned, 'bo'):
        terms.add('bơ' if has_term(query.lower(), 'bơ') else 'bò')
    if terms:
        filters['include'] = sorted(terms)
    prices = price_entities(query)
    if 'max_price' in prices:
        filters['max_exclusive'] = bool(re.search(r'\bduoi\s*\d', normalize(query)))
    filters.update(prices)
    return filters, unresolved


def verified_recommendations(filters, user, *, skip=(), limit=12, budget_plan=False, **context):
    from .hybrid_service import operational_recommend
    menu = MenuItem.objects.filter(is_available=True, category__is_active=True, price__isnull=False)
    upper_lookup = 'price__lt' if filters.get('max_exclusive') else 'price__lte'
    for key, lookup in (('min_price', 'price__gte'), ('max_price', upper_lookup)):
        if key in filters:
            menu = menu.filter(**{lookup: filters[key]})
    menu = menu.exclude(pk__in=skip).select_related('category').prefetch_related('recipe_lines__ingredient')
    reasons = {}
    matching = []
    for item in menu:
        name = normalize(item.name)
        description = normalize(item.description)
        category = normalize(item.category.name)
        original = [item.name, item.description, item.category.name,
                    *(line.ingredient.name for line in item.recipe_lines.all())]
        ingredients = [normalize(value) for value in original[3:]]
        dish = ' '.join([name, description, category, *ingredients])
        is_seafood = any(has_term(dish, term) for term in SEAFOOD) or any(
            has_term(text.lower(), 'cá') for text in original
        )
        # Exclusion/non-spicy claims need a recorded recipe. Seasoning mixtures are
        # not a reliable basis for claiming that an ingredient is absent.
        if filters.get('exclude'):
            if not ingredients or any(has_term(dish, term) for term in filters['exclude']):
                continue
            if 'hai san' in filters['exclude'] and is_seafood:
                continue
            if any(has_term(dish, term) for term in ('sot xo', 'mam tom', 'tom kho')):
                continue
        if filters.get('seafood') and not is_seafood:
            continue
        if any(not has_term(' '.join(original).lower() if term in ('bò', 'bơ') else dish, term)
               for term in filters.get('include', [])):
            continue
        hot = any(has_term(dish, term) for term in HEAT) or has_term(name, 'cay')
        flavor = filters.get('flavor')
        evidence = {
            'cay': ('Tên món hoặc công thức có gia vị cay', hot),
            'khong cay': ('Công thức ghi nhận không có gia vị cay rõ ràng', ingredients and not hot and not has_term(dish, 'sot xo')),
            'ngot': ('Món tráng miệng hoặc có vị ngọt ghi trong tên/mô tả', category == 'trang mieng' or
                     any(has_term(name + ' ' + description, term) for term in ('vi ngot', 'mat ong', 'sot caramel'))),
            'chua': ('Công thức có thành phần tạo vị chua', any(
                has_term(ingredient, term) for ingredient in ingredients for term in ('chanh', 'chanh day', 'giam', 'me chua')
            ) or has_term(name + ' ' + description, 'vi chua')),
            'thanh dam': ('Tên món ghi chế biến hấp hoặc luộc, công thức không có gia vị cay rõ ràng',
                          ingredients and not hot and any(has_term(name, term) for term in ('hap', 'luoc'))),
        }
        if flavor and not evidence[flavor][1]:
            continue
        reason = evidence[flavor][0] if flavor else 'Phù hợp với bộ lọc thực đơn'
        reasons[item.pk] = reason
        matching.append(item)
    if budget_plan:
        from collections import defaultdict
        from customers.menu_service import recipe_stock

        recipes, pending = recipe_stock()
        reserved = defaultdict(int, pending)
        for dish_id, quantity in (context.get('cart') or {}).items():
            for line in recipes.get(dish_id, ()):
                reserved[line.ingredient_id] += quantity * line.quantity_required
        remaining = filters['max_price']
        plan = []
        for item in sorted(matching, key=lambda item: (item.price, item.pk)):
            lines = list(item.recipe_lines.all())
            if item.price > remaining or not lines or any(
                not line.ingredient.is_active or line.quantity_required <= 0 or
                line.ingredient.current_stock - reserved[line.ingredient_id] < line.quantity_required
                for line in lines
            ):
                continue
            plan.append({'item': item, 'reason': reasons[item.pk]})
            remaining -= item.price
            for line in lines:
                reserved[line.ingredient_id] += line.quantity_required
            if len(plan) >= limit:
                break
        return plan
    rows = operational_recommend(user, n=limit, allowed=reasons, **context)['recommendations']
    for row in rows:
        if filters:
            row['reason'] = f"{reasons[row['item'].pk]}. {row['reason']}"
    return rows
