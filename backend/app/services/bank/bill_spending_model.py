"""Forecast recorded variable spending. Each historical origin sees only its prefix."""
from decimal import Decimal
from statistics import mean

from .bill_explanation import rounded

MODEL_VERSION = 'daily-spending-v2'
METHODS = ('mean', 'recent', 'weekday')
LABELS = {'mean': '历史日均', 'recent': '近14天日均', 'weekday': '按星期估计', 'insufficient': '消费样本不足'}


def profile(values, method):
    """Seven rates, starting on the day immediately after the training window."""
    if method == 'recent':
        values = values[-14:]
    average = Decimal(sum(values)) / len(values)
    if method != 'weekday':
        return [average] * 7
    # Pool two pseudo-observations towards the mean to temper sparse weekdays.
    recent = values[-56:]
    profile_rates = []
    for offset in range(7):
        same = recent[(len(recent) + offset) % 7::7]
        profile_rates.append((sum(same) + 2 * average) / (len(same) + 2))
    return profile_rates


def eligible(totals, counts):
    return (len(totals) >= 14 and sum(counts) >= 5 and
            sum(value > 0 for value in totals) >= 3 and any(totals[-56:]))


def method_at(scores):
    if len(scores['mean']) < 3:
        return 'mean'
    best = min(METHODS, key=lambda method: sum(scores[method]))
    return best if sum(scores[best]) < Decimal('0.90') * sum(scores['mean']) else 'mean'


def can_adapt(totals):
    return sum(value > 0 for value in totals[-56:]) >= 14 and any(totals[-14:])


def select_method(totals, counts, horizon):
    if not can_adapt(totals):
        return 'mean'
    scores = {method: [] for method in METHODS}
    # Disjoint windows at the requested horizon score both the ending balance
    # and the path taken to reach it.
    stride = max(7, horizon)
    for origin in range(len(totals) - horizon, 27, -stride)[:20]:
        train = totals[:origin]
        if not eligible(train, counts[:origin]):
            continue
        actual = totals[origin:origin + horizon]
        adaptive = can_adapt(train)
        for method in METHODS:
            rates = profile(train, method if adaptive else 'mean')
            gap = path_loss = Decimal(0)
            for day, observed in enumerate(actual):
                gap += rates[day % 7] - observed
                path_loss += abs(gap)
            scores[method].append(abs(gap) + path_loss / horizon)
    return method_at(scores)


def fit_spending(samples, today, horizon):
    """Samples are (local date, category, cents), excluding planned recurring bills."""
    dates = [day for day, _, _ in samples]
    start = min(dates, default=today)
    n = (today - start).days
    totals, counts, categories = [0] * n, [0] * n, {}
    for day, cat, amount in samples:
        i = (day - start).days
        if cat not in categories:
            categories[cat] = [0] * n
        categories[cat][i] += amount
        totals[i] += amount
        counts[i] += 1

    enough = eligible(totals, counts)
    method = select_method(totals, counts, horizon) if enough else 'insufficient'
    diagnostics = dict(method=method, label=LABELS[method], history_days=n, purchase_count=len(samples),
                       active_days=sum(value > 0 for value in totals), horizon_days=horizon,
                       test_periods=0, model_mae_fen=None, mean_mae_fen=None)
    if not enough:
        return {}, None, diagnostics

    # Outer, disjoint windows evaluate the entire selector at the requested horizon.
    # Re-select within the prefix at every origin; the scored period is never used to tune.
    errors, mean_errors = [], []
    for origin in range(n - horizon, 13, -horizon)[:20]:
        prefix = totals[:origin]
        if not eligible(prefix, counts[:origin]):
            continue
        selected = profile(prefix, select_method(prefix, counts[:origin], horizon))
        observed = sum(totals[origin:origin + horizon])
        errors.append(abs(sum(selected[i % 7] for i in range(horizon)) - observed))
        mean_errors.append(abs(Decimal(sum(prefix)) * horizon / origin - observed))
    if errors:
        diagnostics.update(test_periods=len(errors), model_mae_fen=rounded(mean(errors)),
                           mean_mae_fen=rounded(mean(mean_errors)))

    # Sensitivity cases reproduce low/high observed weekly spending levels.
    # They are not probability bounds on the future balance.
    weeks = sorted(Decimal(sum(totals[end-7:end])) / 7 for end in range(n, 6, -7))
    bounds = (weeks[0], weeks[-1]) if len(weeks) >= 4 else None
    return {cat: profile(values, method) for cat, values in categories.items()}, bounds, diagnostics
