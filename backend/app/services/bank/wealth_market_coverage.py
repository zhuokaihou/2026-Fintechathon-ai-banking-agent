"""Trading dates the portfolio needs for current and historical valuations."""
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select

from ...domain.time import BEIJING
from ...domain.wealth import business_day
from ...domain.wealth_paper_policy import PRICING_MODE
from ...models.wealth import WealthLotORM, WealthNavORM, WealthOrderORM, WealthProductVersionORM, WealthSettlementORM


def public_nav_version(version):
    rules = version.rules
    return (rules.get('pricing_mode') == PRICING_MODE and
            (rules.get('execution_policy') or {}).get('product_id') == version.product_id)


async def holding_ranges(db, versions, lots, end):
    from .wealth_returns import moment

    closed = {lot.lot_id for lot in lots if lot.units_scaled == 0}
    closed_at = {}
    if closed:
        events = await db.execute(select(WealthSettlementORM.kind, WealthSettlementORM.data, WealthOrderORM.details)
            .join(WealthOrderORM, WealthOrderORM.operation_id == WealthSettlementORM.operation_id)
            .where(WealthOrderORM.version_id.in_(versions), WealthOrderORM.direction == 'redeem',
                   WealthSettlementORM.kind.in_(('pricing', 'quick_cash'))))
        for kind, data, details in events:
            try:
                day = moment((details if kind == 'quick_cash' else data).get('business_at')).date()
            except (TypeError, ValueError):
                continue
            for item in data.get('lots') or []:
                lot_id = item.get('lot_id')
                if lot_id in closed and (lot_id not in closed_at or closed_at[lot_id] < day):
                    closed_at[lot_id] = day

    dates = defaultdict(set)
    for lot in lots:
        calendar = versions[lot.version_id].rules['calendar_version']
        start = lot.acquired_date
        finish = min(end, closed_at[lot.lot_id] - timedelta(days=1)) if lot.lot_id in closed_at else end
        if start > finish:
            continue
        # Non-trading days are valued at the preceding trading day's NAV.
        while not business_day(start, calendar):
            start -= timedelta(days=1)
        while start <= finish:
            if business_day(start, calendar):
                dates[lot.version_id].add(start)
            start += timedelta(days=1)
    return dates


async def holding_coverage(db, now, target):
    """Return dates supplied by public history and dates still missing, by fund code."""
    from .wealth_market import HISTORY, data_for
    from .wealth_service import nav_available_at

    end = min(target, now.astimezone(BEIJING).date() - timedelta(days=1))
    rows = await db.execute(select(WealthLotORM, WealthProductVersionORM)
        .join(WealthProductVersionORM, WealthProductVersionORM.version_id == WealthLotORM.version_id)
        .where(WealthLotORM.acquired_date <= end))
    lots = []
    versions = {}
    for lot, version in rows:
        if public_nav_version(version):
            lots.append(lot)
            versions[version.version_id] = version
    dates = await holding_ranges(db, versions, lots, end)
    if not dates:
        return {}, {}

    bank_dates = defaultdict(dict)
    for nav in await db.scalars(select(WealthNavORM).where(
            WealthNavORM.version_id.in_(dates), WealthNavORM.nav_date <= end,
            WealthNavORM.nav_date >= min(min(required) for required in dates.values()))):
        bank_dates[nav.version_id][nav.nav_date] = nav_available_at(nav) <= now

    history = await data_for(db, {versions[vid].product_id for vid in dates}, HISTORY)
    visible = {code: {point['date'] for point in row['observations']
                      if datetime.fromisoformat(point['available_at']) <= now}
               for code, row in history.items()}
    required_history = defaultdict(set)
    missing = defaultdict(set)
    for version_id, required in dates.items():
        code = versions[version_id].product_id
        ledger = bank_dates[version_id]
        for day in required:
            if day not in ledger:
                required_history[code].add(day)
                if day.isoformat() not in visible.get(code, ()):
                    missing[code].add(day)
            elif not ledger[day]:
                # The overview keeps the recorded bank NAV and its visibility deadline.
                missing[code].add(day)
    return required_history, missing


def coverage_status(missing):
    return {'ready': not missing, 'fund_count': len(missing),
            'date_count': sum(len(dates) for dates in missing.values()),
            'examples': [{'code': code, 'date': day.isoformat()} for code, dates in sorted(missing.items())
                         for day in sorted(dates)[:1]][:5]}
