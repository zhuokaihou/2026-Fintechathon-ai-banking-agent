from datetime import date, timedelta
from decimal import Decimal

from backend.app.services.bank.bill_spending_model import fit_spending


def fit(amounts, horizon=7):
    start = date(2026, 7, 6)
    samples = [(start + timedelta(days=i), 'dining', v) for i, v in enumerate(amounts) if v]
    return fit_spending(samples, start + timedelta(days=len(amounts)), horizon)


def test_weekday_pattern_and_smoothing():
    profiles, bounds, model = fit([100, 100, 100, 100, 100, 900, 900] * 15, 5)
    assert model['method'] == 'weekday' and model['test_periods'] == 18
    assert profiles['dining'][5] > profiles['dining'][0]
    assert model['model_mae_fen'] < model['mean_mae_fen']
    assert bounds[0] == bounds[1]


def test_recent_shift_and_simple_model_on_constant_series():
    _, _, flat = fit([1000] * 98)
    assert flat['method'] == 'mean'
    assert flat['model_mae_fen'] == flat['mean_mae_fen'] == 0
    profiles, _, changed = fit([1000] * 56 + [5000] * 49)
    assert changed['method'] == 'recent'
    assert profiles['dining'] == [Decimal(5000)] * 7


def test_last_holdout_shock_cannot_change_its_prediction():
    # With one 30-day holdout both methods can only have seen the constant prefix.
    _, _, model = fit([1000] * 29 + [2000] * 30, 30)
    assert model['test_periods'] == 1
    assert model['model_mae_fen'] == model['mean_mae_fen'] == 30000


def test_empty_short_and_stale_histories_abstain():
    for values in ([], [1000] * 5, [1000] * 21 + [0] * 56):
        profiles, bounds, model = fit(values, 30)
        assert not profiles and bounds is None
        assert model['method'] == 'insufficient' and model['model_mae_fen'] is None


def test_current_month_can_predict_before_it_can_be_backtested():
    profiles, bounds, model = fit([1000, 0] * 8, 30)
    assert profiles['dining'] == [Decimal(500)] * 7
    assert model['method'] == 'mean' and model['history_days'] == 16
    assert model['test_periods'] == 0 and model['mean_mae_fen'] is None and bounds is None
