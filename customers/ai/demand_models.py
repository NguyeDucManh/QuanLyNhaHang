"""Chronological model selection and compact serving artifacts for calendar-only features."""
from hashlib import sha256
import json
from math import sqrt
from statistics import mean

from .artifacts import latest, new_version, publish, read_json

BASELINE = 'Trung bình theo thứ'


def fingerprint(dates, samples):
    encoded = json.dumps([list(map(str, dates)), samples], sort_keys=True, separators=(',', ':'))
    return sha256(encoded.encode()).hexdigest()


def load_training(source, dates, samples):
    try:
        result = read_json(latest('demand-' + source) / 'metadata.json')
        if result['source'] == source and result['weekday_predictions']:
            return {**result, 'needs_retraining': result['fingerprint'] != fingerprint(dates, samples)}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def scores(actual, forecast):
    errors = [abs(a-b) for a,b in zip(actual, forecast, strict=True)]
    percentage = [100*error/a for a,error in zip(actual, errors, strict=True) if a > 0]
    return {'mae': mean(errors), 'rmse': sqrt(mean(value**2 for value in errors)),
            'mape': mean(percentage) if percentage else None, 'mape_samples': len(percentage)}


def train_source(source):
    from .operational_forecast import operational_forecast
    report = operational_forecast(30, source, observations=True, training=True)
    dates = report.get('dates', [])
    if len(dates) < 70:
        raise ValueError('Cần tối thiểu 70 ngày để chia đủ tập huấn luyện, xác thực và kiểm thử.')
    samples = report['samples']
    validation_at, test_at = int(len(dates)*.7), int(len(dates)*.85)
    if sum(value > 0 for value in samples['order_count'][:validation_at]) < 28:
        raise ValueError('Cần ít nhất 28 ngày có đơn trong tập huấn luyện.')
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.linear_model import LinearRegression
    from xgboost import XGBRegressor
    from threadpoolctl import threadpool_limits

    factories = {
        BASELINE: None, 'Linear Regression': LinearRegression,
        'Random Forest': lambda: RandomForestRegressor(n_estimators=48, min_samples_leaf=3, random_state=42, n_jobs=1),
        'XGBoost': lambda: XGBRegressor(n_estimators=48, max_depth=2, random_state=42, n_jobs=1),
    }
    weekday_inputs = [[int(i == j) for j in range(7)] for i in range(7)]
    weekdays = [day.weekday() for day in dates]
    features = [weekday_inputs[i] for i in weekdays]

    def fit_predictions(method, values, stop):
        if method == BASELINE:
            return [mean(value for i,value in enumerate(values[:stop]) if weekdays[i] == day) for day in range(7)]
        model = factories[method]()
        model.fit(features[:stop], values[:stop])
        return [max(float(value), 0.) for value in model.predict(weekday_inputs)]

    validation = {}
    test = {}
    revenues = samples['revenue']
    with threadpool_limits(limits=1):
        for name in factories:
            fitted = fit_predictions(name, revenues, validation_at)
            validation[name] = scores(revenues[validation_at:test_at], [fitted[day] for day in weekdays[validation_at:test_at]])
        winner = min(validation, key=lambda method: validation[method]['mae'])
        for name in factories:
            fitted = fit_predictions(name, revenues, test_at)
            test[name] = scores(revenues[test_at:], [fitted[day] for day in weekdays[test_at:]])
        predictions = {key: fit_predictions(winner, values, len(dates)) for key,values in samples.items()}
    # The seven outputs exhaust the model's feature space. Serve those exact
    # outputs from JSON without loading an estimator or native ML libraries.
    return publish(new_version('demand-' + source), {
        'source':source, 'method':winner, 'history_days':len(dates), 'weekday_predictions':predictions,
        'fingerprint':fingerprint(dates,samples), 'validation':validation, 'test':test,
        'splits':{'Huấn luyện':[str(dates[0]),str(dates[validation_at-1])],
                  'Xác thực':[str(dates[validation_at]),str(dates[test_at-1])],
                  'Kiểm thử':[str(dates[test_at]),str(dates[-1])]},
    })
