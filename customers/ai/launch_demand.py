"""LOCAL planning estimates for recently added dishes without settled sales."""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from customers.models import MenuItem, RecipeIngredient

MAIN_COMPONENT_MINIMUM = {'kg': Decimal('.02'), 'l': Decimal('.02'), 'g': 20, 'ml': 20, 'piece': 1, 'portion': 1}


def launch_demand(*, source, today, history, samples, predictions):
    if not getattr(settings, 'LOCAL_DEMO_SALES', False) or source == 'real' or len(history) < 14:
        return {}

    dishes = list(MenuItem.objects.filter(is_available=True, category__is_active=True, price__gt=0))
    recipes = {}
    for line in RecipeIngredient.objects.filter(menu_item__in=dishes, ingredient__is_active=True).select_related('ingredient'):
        # Compare main components, avoiding matches based solely on small amounts of seasoning.
        if line.quantity_required >= MAIN_COMPONENT_MINIMUM[line.ingredient.unit]:
            recipes.setdefault(line.menu_item_id, set()).add(line.ingredient_id)

    peers = []
    for menu in dishes:
        key = f'menu_{menu.pk}'
        if key in predictions and sum(count > 0 for count in samples[key][-90:]) >= 5 and menu.pk in recipes:
            peers.append(menu)

    estimates = {}
    for menu in dishes:
        key = f'menu_{menu.pk}'
        if key in samples or not today - timedelta(days=30) <= timezone.localdate(menu.created_at) <= today or menu.pk not in recipes:
            continue
        candidates = []
        for peer in peers:
            if peer.category_id != menu.category_id or max(menu.price, peer.price) > 2 * min(menu.price, peer.price):
                continue
            base, match = recipes[menu.pk], recipes[peer.pk]
            overlap = len(base & match)
            if overlap:
                weight = float(min(menu.price, peer.price) / max(menu.price, peer.price)) * overlap / len(base | match)
                candidates.append((weight, peer.pk, peer.name))
        candidates = sorted(candidates, reverse=True)[:3]
        record = {'name': menu.name, 'peers': [name for _, _, name in candidates], 'curve': []}
        if len(candidates) >= 2:
            curves = [predictions[f'menu_{pk}'] for _, pk, _ in candidates]
            total_weight = sum(weight for weight, _, _ in candidates)
            for points in zip(*curves, strict=True):
                portions = sum(weight * point['predicted'] for (weight, _, _), point in zip(candidates, points)) / total_weight
                record['curve'].append({'date': points[0]['date'], 'predicted': portions})
        estimates[menu.pk] = record
    return estimates
