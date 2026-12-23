from collections import defaultdict
from datetime import datetime
import numpy as np
from sklearn.metrics.pairwise import cosine_similarity
from customers.recommendation_service import item_vectors, valid, cold_start
from .collaborative_service import CollaborativeService, ranking_metrics, temporal_split
from .research_data import dataset
from .artifacts import new_version, latest, publish, read_json, write_json

def content_scores(service,key,content):
    if key not in service.users: return np.zeros(len(service.ids))
    history=service.matrix[service.users.index(key)]
    if not history.sum(): return np.zeros(len(service.ids))
    profile=np.asarray(content.T.dot(history)).ravel()/history.sum()
    result=cosine_similarity(profile.reshape(1,-1),content).ravel()
    return result/max(float(result.max()),1e-12)

def rank(items,scores,history,n=5,*,allowed=None):
    candidates=[i for i,m in enumerate(items) if valid(m) and (allowed is None or m.pk in allowed)]
    selected=[]; categories=defaultdict(int)
    # Greedy diversity penalty; prefer unseen items first.
    while candidates and len(selected)<n:
        unseen=[i for i in candidates if items[i].pk not in history]
        pool=unseen or candidates
        i=max(pool,key=lambda j:(scores[j]-.12*categories[items[j].category_id],-items[j].pk))
        selected.append(i); categories[items[i].category_id]+=1; candidates.remove(i)
    return selected

def peer_scores(rows, service, key, reference):
    peers = CollaborativeService().fit(
        [row for row in rows if row['customer_key'] != key], service.ids, reference,
    )
    scores = service.matrix[service.users.index(key)] @ peers.similarity
    return scores / max(float(scores.max()), 1e-12)


def stock_capacity(item):
    from customers.menu_service import recipe_capacity, recipe_stock

    recipes, pending = recipe_stock()
    return recipe_capacity(recipes.get(item.pk, ()), pending)


def collaborative_weight(service, key, signal):
    history = service.matrix[service.users.index(key)] > 0
    peers = sum(np.count_nonzero(vector) >= 2 and np.any((vector > 0) & history)
                for peer, vector in zip(service.users, service.matrix) if peer != key)
    return min(.5, .15 * peers) if signal.any() else 0


def evaluate(train,held,items,content,alpha,*,peer_only=False):
    service=CollaborativeService().fit(train,[m.pk for m in items])
    relevant=defaultdict(set)
    for row in held:
        if row['customer_key'] in service.users and row['menu_item_id'] in service.ids:
            relevant[row['customer_key']].add(row['menu_item_id'])
    metrics=[]; evaluated_keys=[]; recommended=set()
    for key,truth in relevant.items():
        collaborative = peer_scores(train, service, key, None) if peer_only else service.scores(key)
        weight = collaborative_weight(service, key, collaborative) if peer_only and 0 < alpha < 1 else alpha
        scores=weight*collaborative+(1-weight)*content_scores(service,key,content)
        history={service.ids[i] for i in np.flatnonzero(service.matrix[service.users.index(key)])}
        truth={pk for pk in truth if any(m.pk==pk and valid(m) for m in items)}
        if not truth or (peer_only and alpha == 1 and not collaborative.any()): continue
        indexes=rank(items,scores,history)
        predicted=[items[i].pk for i in indexes]
        recommended.update(predicted)
        metrics.append({**ranking_metrics(predicted,truth),
                        'hit_rate': float(bool(set(predicted) & truth)),
                        'diversity': len({items[i].category_id for i in indexes}) / len(indexes) if indexes else 0})
        evaluated_keys.append(key)
    return {'users':len(metrics),'real_users':sum(key.startswith('real:') for key in evaluated_keys),'synthetic_users':sum(key.startswith('simulated:') for key in evaluated_keys),
            'coverage': len(recommended) / sum(valid(item) for item in items) if metrics else None,
            **{name:float(np.mean([m[name] for m in metrics])) if metrics else None for name in
               ['precision_at_5','recall_at_5','f1_at_5','ndcg_at_5','hit_rate','diversity']}}

def train():
    rows,meta=dataset('interactions'); training,validation,test=temporal_split(rows)
    items,_,content,_=item_vectors()
    grid={str(a):evaluate(training,validation,items,content,a) for a in [.25,.5,.75]}
    if not any(m['users'] for m in grid.values()): raise ValueError('Không đủ user validation để chọn alpha.')
    alpha=max([.25,.5,.75],key=lambda a:((grid[str(a)]['ndcg_at_5'] or 0),-abs(a-.5)))
    final_train=training+validation
    metrics={name:evaluate(final_train,test,items,content,a) for name,a in [('Content-Based',0),('Collaborative',1),('Hybrid',alpha)]}
    folder=new_version('recommendation')
    # JSON sufficient to refit small item-item matrix safely; no pickle.
    write_json(folder/'interactions.json',rows)
    return publish(folder,{'dataset_version':meta['version'],'model_name':'item-item cosine + content hybrid','best_alpha':alpha,'features':['category','price_band','recipe_ingredients','quantity','rating','90-day half-life'],'hyperparameters':{'diversity_penalty':.12,'alpha_grid':[.25,.5,.75]},'validation':grid,'metrics':metrics,'train_range':[training[0]['at'],training[-1]['at']],'validation_range':[validation[0]['at'],validation[-1]['at']],'test_range':[test[0]['at'],test[-1]['at']],'data_provenance':meta,'interaction_formula':'(1 + ln(1 + quantity)) × (1 + 0.125 × (rating - 3)) × exp(-ln(2) × age_days/90)'})

def recommend(user=None,*,n=4,**kwargs):
    from customers.recommendation_service import recommend as existing
    try: folder=latest('recommendation'); meta=read_json(folder/'metadata.json')
    except (ValueError,FileNotFoundError): return existing(user,n=n,**kwargs)
    items,_,content,_=item_vectors()
    if not items: return {'mode':'cold_start','recommendations':[]}
    rows=read_json(folder/'interactions.json')
    # Refresh real purchase history without changing research simulation.
    from customers.models import OrderItem
    rows=[r for r in rows if r['source']=='SYNTHETIC']
    for line in OrderItem.objects.filter(order__status='COMPLETED',order__customer__isnull=False).exclude(kitchen_status='CANCELLED').select_related('order'):
        rows.append({'customer_key':f'real:{line.order.customer_id}','menu_item_id':line.menu_item_id,'quantity':line.quantity,'at':line.order.created_at.isoformat(),'rating':3})
    service=CollaborativeService().fit(rows,[m.pk for m in items],datetime.now().astimezone())
    key=f'real:{user.pk}' if user and user.is_authenticated and user.is_active else ''
    if key not in service.users: return {'mode':'cold_start','recommendations':cold_start(items,n)}
    history={service.ids[i] for i in np.flatnonzero(service.matrix[service.users.index(key)])}
    alpha=meta['best_alpha'] if len(history)>=2 else 0
    scores=alpha*service.scores(key)+(1-alpha)*content_scores(service,key,content)
    return {'mode':'hybrid' if alpha else 'content','recommendations':[{'item':items[i],'score':float(scores[i]),'reason':'Phù hợp với các món bạn từng lựa chọn.' if alpha else 'Phù hợp với nhóm món bạn đã chọn.'} for i in rank(items,scores,history,max(1,min(n,20)))]}

def operational_interactions(source=None):
    """Use settled, non-simulated purchases; keep partially refunded orders."""
    from django.db.models import F
    from customers.settled_sales import eligible_invoices
    from customers.models import Order, OrderItem

    invoices = eligible_invoices(source=source).filter(
        paid_at__isnull=False, total_amount__gt=F('refunded_total'),
    )
    lines = OrderItem.objects.filter(order__invoice__in=invoices).exclude(
        kitchen_status='CANCELLED',
    ).select_related('order__invoice', 'menu_item__category').order_by('-order__invoice__paid_at', '-pk')
    rows = []
    for line in lines:
        rows.append({'customer_key': f'real:{line.order.customer_id}', 'menu_item_id': line.menu_item_id,
                     'quantity': line.quantity, 'at': line.order.invoice.paid_at.isoformat(), 'line': line})
    return rows


def operational_recommend(user=None, *, n=5, audit=False, evaluate_models=True, allowed=None, skip=(), anchors=(), source=None,
                          strategy='personal', cart=None, dining_profile=False):
    from collections import Counter
    from django.utils import timezone
    from customers.menu_service import serialize_item
    from customers.recommendation_service import price_band

    items, _, vectors, _ = item_vectors()
    rows = operational_interactions(source)
    key = f'real:{user.pk}' if user and user.is_authenticated and user.is_active else ''
    history = [row for row in rows if row['customer_key'] == key]
    if strategy == 'popular':
        key = ''
    result = {'mode': 'cold_start', 'recommendations': []}
    if audit or dining_profile:
        categories = Counter()
        favorites = Counter()
        orders = {}
        frequency = defaultdict(set)
        last_order = {}
        for row in history:
            line = row['line']
            categories[line.menu_item.category.name] += row['quantity']
            favorites[line.item_name] += row['quantity']
            order = orders.setdefault(line.order_id, {'order': line.order, 'lines': []})
            order['lines'].append(line)
            frequency[line.menu_item_id].add(line.order_id)
            last_order.setdefault(line.menu_item_id, line.order_id)
        prices = [row['line'].unit_price for row in history]
        dishes = {}
        for row in history:
            line = row['line']
            dish = dishes.setdefault(line.menu_item_id, {'name': line.item_name, 'portions': 0,
                                                            'orders': len(frequency[line.menu_item_id])})
            dish['portions'] += line.quantity
        result.update(history=[row['line'] for row in history[:20]], portions=sum(categories.values()),
                      dining_orders=list(orders.values()),
                      frequent_dishes=sorted(dishes.values(), key=lambda dish: (-dish['orders'], -dish['portions'])),
                      categories=categories.most_common(), price_range=(min(prices), max(prices)) if prices else None,
                      favorites=favorites.most_common(5),
                      order_count=len({row['line'].order_id for row in history}),
                      top_categories=categories.most_common(5), extra_categories=categories.most_common()[5:],
                      category_max=max(categories.values(), default=1))
        if evaluate_models:
            try:
                training, validation, test = temporal_split(rows)
            except ValueError:
                result['evaluation'] = None
            else:
                result['evaluation_periods'] = {
                    label: (min(stamps), max(stamps))
                    for label, batch in [('Huấn luyện', training), ('Xác thực', validation), ('Kiểm thử', test)]
                    if (stamps := [datetime.fromisoformat(row['at']) for row in batch])
                }
                result['evaluation'] = {label: evaluate(training + validation, test, items, vectors, weight, peer_only=True)
                                        for label, weight in [('Content-Based', 0), ('Collaborative', 1), ('Hybrid', .5)]}
    if not items:
        return result
    reference = timezone.now()
    service = CollaborativeService().fit(rows, [item.pk for item in items], reference)
    from .inventory_ai_service import pending_ingredient_usage

    recipes = {item.pk: list(item.recipe_lines.all()) for item in items}
    demand, _ = pending_ingredient_usage(defaultdict(list, recipes), queued_only=True)
    cart = cart or {}
    for item in items:
        for line in recipes[item.pk]:
            demand[line.ingredient_id] += line.quantity_required * cart.get(item.pk, 0)
    details = {}
    capacities = {}
    for item in items:
        if not valid(item):
            continue
        lines = recipes[item.pk]
        limits = []
        for line in lines:
            available = max(0, line.ingredient.current_stock - demand[line.ingredient_id])
            if not line.ingredient.is_active:
                available = 0
            limits.append({'ingredient': line.ingredient, 'available': available,
                           'required': line.quantity_required,
                           'portions': int(available // line.quantity_required)})
        limiting = min(limits, key=lambda row: row['portions'], default=None)
        portions = limiting['portions'] if lines and limiting else None
        capacities[item.pk] = portions
        details[item.pk] = limiting
    skipped = set(skip)
    candidates = {pk for pk, capacity in capacities.items()
                  if capacity != 0 and pk not in skipped and (allowed is None or pk in allowed)}
    if dining_profile:
        candidates = {pk for pk in candidates if capacities[pk] is not None}
    owned = {row['menu_item_id'] for row in history} if key else set()
    content = content_scores(service, key, vectors)
    # Collaborative evidence must come from other customers.
    collaborative = peer_scores(rows, service, key, reference) if owned else np.zeros(len(items))
    alpha = collaborative_weight(service, key, collaborative) if owned else 0
    scores = (1 - alpha) * content + alpha * collaborative
    anchor_ids = set(anchors)
    indexes = [i for i, item in enumerate(items) if item.pk in anchor_ids]
    if indexes:
        likeness = cosine_similarity(vectors[indexes], vectors).mean(axis=0)
        if strategy == 'pairing':
            categories = {items[i].category_id for i in indexes}
            likeness *= [0.35 if item.category_id in categories else 1 for item in items]
        scores = .5 * scores + .5 * likeness
    popularity = Counter()
    for row in rows:
        popularity[row['menu_item_id']] += row['quantity']
    if dining_profile and owned:
        portions = Counter()
        for row in history:
            portions[row['menu_item_id']] += row['quantity']
        positions = {pk: index for index, pk in enumerate(last_order)}
        preferred = sorted(
            (i for i, item in enumerate(items) if item.pk in candidates and item.pk in frequency),
            key=lambda i: (-len(frequency[items[i].pk]), -portions[items[i].pk],
                           positions[items[i].pk], -scores[i]),
        )[:n]
    else:
        preferred = []
    selected = rank(items, scores, owned, n, allowed=candidates) if owned or indexes else sorted(
        (i for i, item in enumerate(items) if item.pk in candidates), key=lambda i: (-popularity[items[i].pk], items[i].pk),
    )[:n]
    selected = (preferred + [i for i in selected if i not in preferred])[:n]
    result.update(mode='hybrid' if alpha else 'content' if owned else 'cold_start', alpha=alpha)
    counts = Counter()
    bought = [item for item in items if item.pk in owned]
    for i in selected:
        item = items[i]
        matching_category = any(previous.category_id == item.category_id for previous in bought)
        common = sorted({line.ingredient.name for previous in bought for line in previous.recipe_lines.all()}
                        & {line.ingredient.name for line in item.recipe_lines.all()})
        reasons = []
        if matching_category:
            reasons.append(f'Cùng danh mục {item.category.name} với món từng mua.')
        if common:
            reasons.append(f'Nguyên liệu chung: {", ".join(common[:3])}.')
        if bought and any(price_band(previous.price) == price_band(item.price) for previous in bought):
            reasons.append('Cùng nhóm giá với món từng mua.')
        if alpha and collaborative[i] > 0:
            reasons.append('Có tín hiệu mua cùng nhóm món từ khách khác.')
        if indexes:
            reasons.append('Có liên quan đến món đang xem hoặc đang chọn.')
        if not reasons:
            reasons.append(f'{popularity[item.pk]} phần đã thanh toán.' if popularity[item.pk] else 'Món đang phục vụ trong thực đơn.')
        if dining_profile:
            if owned and item.pk in frequency:
                count = len(frequency[item.pk])
                reasons = [f'Khách đã gọi món này trong {count} đơn hàng.']
                if last_order[item.pk] == next(iter(orders)):
                    reasons.append('Có trong đơn gần nhất.')
            else:
                reasons = reasons[:1]
        adjusted = float(scores[i] - .12 * counts[item.category_id]) if owned else None
        counts[item.category_id] += 1
        capacity = capacities[item.pk]
        stock_label = 'Chưa xác minh tồn kho' if capacity is None else f'Số suất có thể chế biến: {capacity} phần'
        result['recommendations'].append({'item': item, 'dish': {
            **serialize_item(item, capacity=capacity), 'stock_label': stock_label,
        },
            'capacity': capacity, 'limiting': details[item.pk], 'reason': ' '.join(reasons),
            'score': float(scores[i]) if owned else None, 'content': float(content[i]) if owned else None,
            'collaborative': float(collaborative[i]) if alpha else None, 'rank_score': adjusted})
    return result
