"""Persistent public-market snapshots and the single local collector."""
import asyncio
import json
import logging
import math
import os
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ...domain.time import BEIJING, utc_iso, utc_now
from ...domain.wealth import business_day
from ...domain.wealth_calendar import CALENDAR_VERSION
from ...domain.wealth_chart import window_start
from ...models.wealth_research import WealthFundCacheORM as Cache, WealthSyncJobORM
from . import wealth_market_source as source
from .wealth_compact_upgrade import pool
from .wealth_market_coverage import coverage_status, holding_coverage
from .wealth_quotes import required_trade_nav_date

CONTROL = 'competition-market-maintenance'
HISTORY, QUOTE, SHARPE = 'market_history', 'market_quote', 'market_sharpe'
RETENTION_DAYS = 14
RETRY = timedelta(minutes=20)
logger = logging.getLogger(__name__)


class MarketCoverageIncomplete(Exception):
    def __init__(self, coverage):
        self.coverage = coverage


def enabled():
    return os.getenv('WEALTH_MARKET_CACHE_ENABLED', 'false').lower() == 'true'


def key(code, kind):
    return f'{code}:{kind}'


def schedule(now):
    target = required_trade_nav_date(now, CALENDAR_VERSION)
    return target, next_cutoff(target)


def next_cutoff(latest):
    following = latest + timedelta(days=1)
    while not business_day(following, CALENDAR_VERSION):
        following += timedelta(days=1)
    return datetime.combine(following, time(18), BEIJING).astimezone(timezone.utc)


def nav_expiry(latest, target, observed):
    day = date.fromisoformat(latest)
    return next_cutoff(day) if day >= target else observed + RETRY


async def paused(db):
    return await db.scalar(select(WealthSyncJobORM.status).where(WealthSyncJobORM.job_id == CONTROL)) == 'PAUSED'


async def data_for(db, codes, kind):
    if not codes:
        return {}
    rows = await db.execute(select(Cache.code, Cache.data).where(
        Cache.cache_key.in_([key(code, kind) for code in codes]), Cache.fetched_at.is_not(None)))
    return dict(rows.all())


def merge_history(old, observed, start):
    by_date = {row['date']: row for row in old + observed if row['date'] >= start.isoformat()}
    # Re-observing an unchanged point must not hide its original observation time.
    for row in old:
        new = by_date.get(row['date'])
        if new is not None and new['nav'] == row['nav']:
            by_date[row['date']] = row
    return [by_date[day] for day in sorted(by_date)]


def batch_covers_gap(existing, points, target):
    if not existing:
        return False
    gap = date.fromisoformat(existing[-1]['date']) + timedelta(days=1)
    if (target - gap).days > 7:
        return False
    available = {row['date'] for row in points}
    while gap <= target:
        if business_day(gap, CALENDAR_VERSION) and gap.isoformat() not in available:
            return False
        gap += timedelta(days=1)
    return True


async def _save(db, code, kind, data, observed, expected, error=None):
    now = utc_now()
    status = 'FAILED' if error else 'READY'
    values = dict(cache_key=key(code, kind), code=code, data_type=kind, data=data or {},
                  status=status, fetched_at=observed, expires_at=expected, lease_until=now, error_code=error)
    updates = {name: values[name] for name in ('status', 'expires_at', 'lease_until', 'error_code')}
    if data is not None:
        updates.update(data=data, fetched_at=observed)
    insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
    await db.execute(insert(Cache).values(**values).on_conflict_do_update(
        index_elements=[Cache.cache_key], set_=updates))


def _quote(code, points, observed, fingerprint, name):
    return dict(ok=True, code=code, points=points, latest_nav_date=points[-1]['date'],
                observed_at=utc_iso(observed), response_sha256=fingerprint, source=name)


class MarketUpdates:
    def __init__(self, sessions):
        self.sessions = sessions
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self.active = None
        self.requests = 0
        self.last_error = None

    async def change_mode(self, freeze):
        async with self.lock:
            if freeze:
                now = utc_now()
                async with self.sessions() as db:
                    if not await paused(db):
                        _, missing = await holding_coverage(db, now, schedule(now)[0])
                        if missing:
                            self.wake.set()
                            raise MarketCoverageIncomplete(coverage_status(missing))
            if freeze and self.active is not None:
                self.active.cancel()
                await asyncio.gather(self.active, return_exceptions=True)
            async with self.sessions() as db:
                now = utc_now()
                row = await db.get(WealthSyncJobORM, CONTROL)
                if row is None:
                    row = WealthSyncJobORM(job_id=CONTROL, started_at=now, lease_until=now, result={})
                    db.add(row)
                row.status = 'PAUSED' if freeze else 'ACTIVE'
                await db.commit()
            self.wake.set()

    async def status(self, db):
        codes = pool()['codes']
        now = utc_now()
        target, deadline = schedule(now)
        _, missing = await holding_coverage(db, now, target)
        figures = {}
        for kind in (HISTORY, QUOTE, SHARPE):
            scoped = select(Cache).where(Cache.data_type == kind, Cache.code.in_(codes))
            checked = scoped.where(Cache.fetched_at.is_not(None))
            count = await db.scalar(checked.with_only_columns(func.count()))
            if kind == SHARPE:
                current = await db.scalar(checked.where(
                    Cache.status == 'READY', Cache.expires_at >= deadline).with_only_columns(func.count()))
                recent = await db.scalar(checked.with_only_columns(func.max(Cache.fetched_at)))
                date_fields = {'last_observed': utc_iso(recent, legacy_utc=True) if recent else None}
            else:
                field = 'latest_date' if kind == HISTORY else 'latest_nav_date'
                latest = Cache.data[field].as_string()
                current = await db.scalar(checked.where(latest >= target.isoformat()).with_only_columns(func.count()))
                date_fields = {'latest_date': await db.scalar(checked.with_only_columns(func.max(latest)))}
            figures[kind] = {'saved': count, 'current': current, **date_fields}
        freeze = await paused(db)
        return {'finals_mode': freeze, 'collector_enabled': enabled(),
                'running': not freeze and self.active is not None and not self.active.done(),
                'required_nav_date': target.isoformat(), 'total': len(codes), 'feeds': figures,
                'returns_coverage': coverage_status(missing), 'upstream_requests': self.requests,
                'last_error': self.last_error}

    async def run(self):
        async with httpx.AsyncClient(timeout=httpx.Timeout(10, connect=5), trust_env=True,
                                     limits=httpx.Limits(max_connections=8)) as client:
            while True:
                self.wake.clear()
                async with self.lock:
                    async with self.sessions() as db:
                        freeze = await paused(db)
                    self.active = None if freeze else asyncio.create_task(self.refresh(client))
                if self.active is not None:
                    result, = await asyncio.gather(self.active, return_exceptions=True)
                    if isinstance(result, Exception):
                        self.last_error = type(result).__name__
                        logger.exception('Market refresh pass failed', exc_info=result)
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=60)
                except TimeoutError:
                    pass

    async def refresh(self, client):
        now = utc_now()
        target, deadline = schedule(now)
        codes = sorted(pool()['codes'])
        async with self.sessions() as db:
            required, missing = await holding_coverage(db, now, target)
            rows = await db.execute(select(Cache.cache_key, Cache.status).where(
                Cache.data_type.in_((HISTORY, QUOTE, SHARPE)), Cache.expires_at > now))
            completed = dict(rows.all())
        need_quote = [code for code in codes if key(code, QUOTE) not in completed]
        gaps = {code: dates & required.get(code, set()) for code, dates in missing.items()}
        need_history = []
        for code in sorted(set(codes) | set(required), key=lambda code: (not gaps.get(code), code)):
            status = completed.get(key(code, HISTORY))
            if status is None or (status == 'READY' and gaps.get(code)):
                need_history.append(code)
        need_sharpe = [code for code in codes if key(code, SHARPE) not in completed]
        if not (need_quote or need_history or need_sharpe):
            return
        self.last_error = None
        batch = {}
        if need_quote:
            batch = await self.refresh_quotes(client, need_quote, target)
        start = window_start(target, '1y') - timedelta(days=RETENTION_DAYS)
        # Group both feeds under the same cancellable pass. Each chunk bounds
        # concurrent HTTP work, even for first-time population of the whole pool.
        async with asyncio.TaskGroup() as group:
            group.create_task(self.each(need_history, 4,
                lambda code: self.refresh_history(client, code, batch.get(code, []), target,
                    min(start, min(required.get(code, {start}))), gaps.get(code, ()))))
            group.create_task(self.each(need_sharpe, 4,
                lambda code: self.refresh_sharpe(client, code, deadline)))

    @staticmethod
    async def each(codes, width, operation):
        remaining = iter(codes)

        async def worker():
            for code in remaining:
                await operation(code)

        async with asyncio.TaskGroup() as group:
            for _ in range(min(width, len(codes))):
                group.create_task(worker())

    async def refresh_quotes(self, client, codes, target):
        try:
            self.requests += 1
            result, observed, fingerprint = await source.batch(client, set(codes))
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, IndexError) as error:
            self.last_error = type(error).__name__
            result, observed = {}, utc_now()
            fingerprint = None
        for index in range(0, len(codes), 48):
            chunk = codes[index:index + 48]
            async with self.sessions() as db:
                existing = await data_for(db, chunk, QUOTE)
                for code in chunk:
                    points = result.get(code) or []
                    previous = existing.get(code)
                    if not points or previous and previous['latest_nav_date'] > points[-1]['date']:
                        await _save(db, code, QUOTE, None, None, observed + RETRY, 'QUOTE_NOT_UPDATED')
                        continue
                    quote = _quote(code, points, observed, fingerprint, 'eastmoney_batch_unit_nav')
                    expiry = nav_expiry(points[-1]['date'], target, observed)
                    await _save(db, code, QUOTE, quote, observed, expiry)
                await db.commit()
        return result

    async def refresh_history(self, client, code, batch, target, start, missing=()):
        async with self.sessions() as db:
            existing = (await data_for(db, [code], HISTORY)).get(code)
            if existing and not batch:
                quote = (await data_for(db, [code], QUOTE)).get(code)
                batch = quote['points'] if quote else []
        old = existing['observations'] if existing else []
        try:
            batch_dates = {row['date'] for row in batch}
            from_batch = all(day.isoformat() in batch_dates for day in missing) and batch_covers_gap(old, batch, target)
            if from_batch:
                points = batch
                observed = utc_now()
            else:
                self.requests += 1
                points, observed, fingerprint = await source.history(client, code, start)
            series = merge_history(old, points, start)
            latest = series[-1]['date']
            dates = {point['date'] for point in series}
            unrepaired = any(day.isoformat() not in dates for day in missing)
            expiry = observed + RETRY if unrepaired else nav_expiry(latest, target, observed)
            async with self.sessions() as db:
                await _save(db, code, HISTORY, {
                    'observations': series, 'latest_date': latest,
                }, observed, expiry, 'HISTORY_COVERAGE_GAP' if unrepaired else None)
                if not from_batch:
                    previous = (await data_for(db, [code], QUOTE)).get(code)
                    if not previous or previous['latest_nav_date'] < points[-1]['date']:
                        quote = _quote(code, points[-2:], observed, fingerprint, 'eastmoney_exact_code_unit_nav')
                        await _save(db, code, QUOTE, quote, observed, nav_expiry(points[-1]['date'], target, observed))
                await db.commit()
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, IndexError, ArithmeticError) as error:
            await self.record_failure(code, HISTORY, error)

    async def refresh_sharpe(self, client, code, deadline):
        try:
            self.requests += 1
            result, observed = await source.sharpe(client, code)
            async with self.sessions() as db:
                await _save(db, code, SHARPE, result, observed, deadline)
                await db.commit()
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, IndexError, ArithmeticError) as error:
            await self.record_failure(code, SHARPE, error)

    async def record_failure(self, code, kind, error):
        self.last_error = type(error).__name__
        async with self.sessions() as db:
            await _save(db, code, kind, None, None, utc_now() + RETRY, self.last_error)
            await db.commit()


SHARPE_SNAPSHOT = Path(__file__).with_name('wealth_sharpe_snapshot.json')


@lru_cache(maxsize=1)
def _sharpe_snapshot() -> dict[str, float]:
    """随版本发布的近一年夏普比率快照（雪球基金），市场缓存没有数据时使用。"""
    data = json.loads(SHARPE_SNAPSHOT.read_text(encoding='utf-8'))['one_year_by_fund_code']
    return {code: float(value) for code, value in data.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)}


def one_year_sharpe(product_id: str, cached: dict | None = None) -> float | None:
    """展示用的近一年夏普比率：优先市场缓存，没有时用快照；都没有返回 None。"""
    value = cached.get('value') if isinstance(cached, dict) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return _sharpe_snapshot().get(product_id)


def _default_share(card):
    """未选份额时卡上显示的份额，与前端 displayedShare 的默认规则一致。"""
    valid = [s for s in card.share_classes if s.tradable and s.status in {'on_sale', 'purchase_eligible'}
             and s.product_risk_level is not None]
    default = ((card.evidence or {}).get('default_share') or {}).get('product_id')
    return next((s for s in valid if s.product_id == default), None) or (sorted(valid, key=lambda s: s.product_id) or [None])[0]


async def add_sharpe_to_groups(db, groups):
    """给候选附上近一年夏普比率，并按默认显示份额的夏普比率从高到低排序（没有数值的排在最后）。
    卡上的顺序与数值都以这里为准：前端按此顺序展示，模型读到的 candidate_index 也是同一顺序。"""
    cards = [card for group in groups for card in group.items if card.evidence.get('fixture_only') is False]
    metrics = (await data_for(db, {s.product_id for card in cards for s in card.share_classes}, SHARPE)
               if enabled() else {})
    for card in cards:
        matches = {s.product_id: metrics[s.product_id] for s in card.share_classes if s.product_id in metrics}
        if matches:
            card.evidence['cached_sharpe'] = matches
        values = {s.product_id: value for s in card.share_classes
                  if (value := one_year_sharpe(s.product_id, metrics.get(s.product_id))) is not None}
        if values:
            card.evidence['one_year_sharpe'] = values

    def rank(card):
        share = _default_share(card)
        value = (card.evidence.get('one_year_sharpe') or {}).get(share.product_id) if share else None
        return (value is None, -(value or 0.0))

    for group in groups:
        group.items = sorted(group.items, key=rank)