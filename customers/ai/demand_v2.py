"""Offline rolling-origin evaluation and dated forecast snapshots from settled sales."""
from datetime import timedelta
from math import isclose
from statistics import mean, pstdev

from .artifacts import latest, new_version, publish, read_json
from .demand_models import BASELINE, fingerprint, scores

SEASONAL = 'Seasonal Naive'
CALENDAR = 'Random Forest theo thứ'
TARGETS = ('revenue', 'order_count', 'portion_count')
CALENDAR_FEATURES = ('Thứ Hai', 'Thứ Ba', 'Thứ Tư', 'Thứ Năm', 'Thứ Sáu', 'Thứ Bảy', 'Chủ Nhật')
HISTORY_FEATURES = ('Cuối tuần', 'Ngày trước', 'Cùng thứ tuần trước', 'Cùng thứ hai tuần trước',
                    'Bình quân 7 ngày', 'Bình quân 14 ngày', 'Biến động 7 ngày', 'Xu hướng 7 ngày gần đây')
FEATURES = CALENDAR_FEATURES + HISTORY_FEATURES


def features(day, values):
    week = values[-7:]
    fortnight = values[-14:]
    return [float(day.weekday() == i) for i in range(7)] + [
        float(day.weekday() >= 5), values[-1], values[-7], values[-14],
        mean(week), mean(fortnight), pstdev(week), mean(week) - mean(fortnight[:7]),
    ]


def fit(method, days, values):
    names = CALENDAR_FEATURES if method == CALENDAR else FEATURES
    if method == BASELINE:
        averages = [mean(value for day, value in zip(days, values, strict=True) if day.weekday() == i)
                    for i in range(7)]
        return averages, None, ()
    if method == SEASONAL:
        return None, None, ()
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.linear_model import LinearRegression, Ridge
    from xgboost import XGBRegressor
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    if method == 'Linear Regression':
        estimator = make_pipeline(StandardScaler(), LinearRegression())
    elif method == 'Ridge Regression':
        estimator = make_pipeline(StandardScaler(), Ridge(alpha=8))
    elif method == 'XGBoost':
        estimator = XGBRegressor(n_estimators=36, max_depth=2, learning_rate=.12, random_state=42, n_jobs=1)
    else:
        estimator = RandomForestRegressor(n_estimators=36, min_samples_leaf=4, max_depth=5,
                                          random_state=42, n_jobs=1)
    x = [features(day, values[i-14:i])[:len(names)] for i, day in enumerate(days) if i >= 14]
    estimator.fit(x, values[14:])
    reference = [mean(column) for column in zip(*x, strict=True)]
    # Use a valid calendar row and an observed reference rather than fractional weekday indicators.
    reference[:7] = x[-1][:7]
    reference[7:8] = x[-1][7:8]
    return estimator, reference, names


def predict(method, fitted, future, observed, *, explain=False):
    estimator, reference, names = fitted
    history = list(observed)
    results = []
    for step, day in enumerate(future):
        impacts = []
        if method == BASELINE:
            base = mean(estimator)
            raw = estimator[day.weekday()]
            impacts = [{'name': 'Mức lịch sử của ngày cùng thứ', 'amount': raw - base}]
        elif method == SEASONAL:
            base = mean(history[-7:])
            raw = history[-7]
            impacts = [{'name': 'Cùng thứ tuần trước', 'amount': raw - base}]
        else:
            x = features(day, history)[:len(names)]
            if explain:
                variants = [list(reference)]
                # Calendar is one conceptual factor. Replace its one-hot columns and weekend together.
                calendar_end = min(8, len(names))
                variants.append(x[:calendar_end] + list(reference[calendar_end:]))
                for index in range(calendar_end, len(names)):
                    variants.append(x[:index+1] + list(reference[index+1:]))
                predictions = estimator.predict(variants)
                base, raw = float(predictions[0]), float(predictions[-1])
                labels = ('Thứ trong tuần',) + names[calendar_end:]
                impacts = [{'name': label, 'amount': float(right)-float(left)}
                           for label, left, right in zip(labels, predictions[:-1], predictions[1:], strict=True)]
            else:
                raw = float(estimator.predict([x])[0])
                base = raw
        value = max(0., raw)
        results.append({'date': day.isoformat(), 'predicted': value, 'raw': raw, 'base': base,
                        'impacts': impacts, 'floor_adjustment': value-raw,
                        'recursive_lags': [lag for lag in (1,7,14) if step >= lag]
                        if method not in (BASELINE, CALENDAR) else []})
        history.append(value)
    return results


def evaluate(actual, predicted):
    metric = scores(actual, predicted)
    total = sum(abs(value) for value in actual)
    return {**metric, 'wape': 100 * sum(abs(a-b) for a,b in zip(actual, predicted, strict=True))/total if total else None}


def train(source, *, as_of=None, publish_model=True):
    import joblib
    from .operational_forecast import operational_forecast
    from threadpoolctl import threadpool_limits

    report = operational_forecast(30, source, observations=True, training=True, as_of=as_of)
    dates, samples = report.get('dates', []), report.get('samples', {})
    if len(dates) < 70:
        raise ValueError('Cần ít nhất 70 ngày để giữ tập kiểm thử 14 ngày.')
    test_start = len(dates) - 14
    val_start = test_start - 21
    if sum(value > 0 for value in samples['order_count'][:val_start]) < 28:
        raise ValueError('Cần ít nhất 28 ngày có đơn trong tập huấn luyện ban đầu.')
    methods = (BASELINE, SEASONAL, CALENDAR, 'Linear Regression', 'Ridge Regression', 'Random Forest', 'XGBoost')
    future = [dates[-1] + timedelta(days=i) for i in range(1, 32)]
    evaluation, winners, curves, fitted_models = {}, {}, {}, {}
    with threadpool_limits(limits=1):
        for target in TARGETS:
            values = samples[target]
            evaluation[target] = {}
            for method in methods:
                val_predictions = []
                for origin in range(val_start, test_start, 7):
                    fitted = fit(method, dates[:origin], values[:origin])
                    val_predictions += [p['predicted'] for p in predict(method, fitted, dates[origin:origin+7], values[:origin])]
                final_test = fit(method, dates[:test_start], values[:test_start])
                predicted = [p['predicted'] for p in predict(method, final_test, dates[test_start:], values[:test_start])]
                evaluation[target][method] = {
                    'validation_rolling_7': evaluate(values[val_start:test_start], val_predictions),
                    'test_7': evaluate(values[test_start:test_start+7], predicted[:7]),
                    'test_14': evaluate(values[test_start:], predicted),
                }
            winners[target] = min(methods, key=lambda method:evaluation[target][method]['validation_rolling_7']['mae'])
        for key, values in samples.items():
            if key not in TARGETS and not key.startswith('menu_'):
                continue
            method = winners[key] if key in TARGETS else winners['portion_count']
            fitted = fit(method, dates, values)
            fitted_models[key] = (method, fitted)
            curves[key] = predict(method, fitted, future, values, explain=True)
        # Evaluate the sum of dish predictions separately from the aggregate selector.
        from customers.models import MenuItem
        active = set(MenuItem.objects.filter(is_available=True, category__is_active=True).values_list('pk', flat=True))
        served = [0.] * (len(dates)-test_start)
        method = winners['portion_count']
        for key, values in samples.items():
            if not key.startswith('menu_') or int(key[5:]) not in active:
                continue
            fitted = fit(method, dates[:test_start], values[:test_start])
            for i, point in enumerate(predict(method, fitted, dates[test_start:], values[:test_start])):
                served[i] += point['predicted']
        actual = samples['portion_count'][test_start:]
        served_portions_test = {'test_7': evaluate(actual[:7], served[:7]), 'test_14': evaluate(actual, served)}
        for points in curves.values():
            for point in points:
                if not isclose(point['base'] + sum(i['amount'] for i in point['impacts']), point['raw'], abs_tol=1e-6):
                    raise ValueError('Giải thích không khớp dự báo.')
    metadata = {
        'source': source, 'method': winners['revenue'], 'methods': winners,
        'fingerprint': fingerprint(dates, samples), 'history_days': len(dates), 'feature_schema': FEATURES,
        'curves': curves, 'evaluation': evaluation, 'offline_model_file': 'offline-models.joblib',
        'served_portions_test': served_portions_test,
        'validation': {m:r['validation_rolling_7'] for m,r in evaluation['revenue'].items()},
        'test': {m:r['test_14'] for m,r in evaluation['revenue'].items()},
        'splits': {'Huấn luyện ban đầu':[str(dates[0]),str(dates[val_start-1])],
                   'Xác thực cuốn chiếu':[str(dates[val_start]),str(dates[test_start-1])],
                   'Kiểm thử':[str(dates[test_start]),str(dates[-1])]},
    }
    if not publish_model:
        return metadata
    folder = new_version('demand-v2-' + source)
    joblib.dump(fitted_models, folder / 'offline-models.joblib', compress=3)
    return publish(folder, metadata)


def load_snapshot(source, history, samples, dates):
    try:
        artifact = read_json(latest('demand-v2-' + source)/'metadata.json')
        if artifact['source'] != source or artifact['fingerprint'] != fingerprint(history, samples):
            return None
        required = [date.isoformat() for date in dates]
        # The first day bridges the current unclosed day for recursive features.
        return artifact if [p['date'] for p in artifact['curves']['revenue'][1:1+len(dates)]] == required else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
