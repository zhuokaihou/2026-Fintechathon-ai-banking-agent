import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.models import Base
from backend.app.services.bank import wealth_market as market, wealth_market_source as source
from backend.app.routers.wealth_market import require_maintenance_key
from fastapi import HTTPException


async def make_sessions(tmp_path):
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "market.db"}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_refresh_uses_batch_to_fill_daily_gap_and_skips_when_current(monkeypatch, tmp_path):
    engine, sessions = await make_sessions(tmp_path)
    now = datetime(2026, 11, 18, 13, tzinfo=timezone.utc)
    monkeypatch.setattr(market, 'utc_now', lambda: now)
    monkeypatch.setattr(market, 'pool', lambda: {'codes': ['000003']})
    calls = []
    first = date(2026, 11, 17)
    second = date(2026, 11, 18)

    async def batch(_, codes):
        calls.append('batch')
        return {'000003': [source.point(second, '1.03', now)]}, now, 'hash'

    async def unexpected_history(*_):
        pytest.fail('A one-day gap with a validated batch point must not download full history')

    async def sharpe(*_):
        calls.append('sharpe')
        return {'value': 0.75, 'observed_at': now.isoformat()}, now

    monkeypatch.setattr(source, 'batch', batch)
    monkeypatch.setattr(source, 'history', unexpected_history)
    monkeypatch.setattr(source, 'sharpe', sharpe)
    async with sessions() as db:
        seed = [source.point(first-timedelta(days=1), '1.01', now), source.point(first, '1.02', now)]
        await market._save(db, '000003', market.HISTORY, {'observations': seed, 'latest_date': first.isoformat()}, now, now)
        await db.commit()
    runtime = market.MarketUpdates(sessions)
    await runtime.refresh(None)
    await runtime.refresh(None)
    assert calls == ['batch', 'sharpe']
    async with sessions() as db:
        history = (await market.data_for(db, ['000003'], market.HISTORY))['000003']
        assert history['observations'] == seed + [source.point(second, '1.03', now)]
        assert (await runtime.status(db))['feeds'][market.QUOTE]['current'] == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_fresh_latest_date_cannot_hide_holding_gap_or_allow_freezing(monkeypatch, tmp_path):
    engine, sessions = await make_sessions(tmp_path)
    now = datetime(2026, 11, 18, 13, tzinfo=timezone.utc)
    day = date(2026, 11, 16)
    code = '000003'
    points = [source.point(day - timedelta(days=3), '1.00', now),
              source.point(day + timedelta(days=2), '1.04', now)]
    calls = []
    monkeypatch.setattr(market, 'utc_now', lambda: now)
    monkeypatch.setattr(market, 'pool', lambda: {'codes': [code]})

    async def coverage(db, *_):
        history = (await market.data_for(db, [code], market.HISTORY))[code]
        missing = {} if any(p['date'] == day.isoformat() for p in history['observations']) else {code: {day}}
        return {code: {day}}, missing

    async def history(_, requested_code, start):
        calls.append((requested_code, start))
        # First exact-code refresh still lacks the interior observation.
        repaired = [points[0], source.point(day, '1.02', now), points[1]]
        return (points if len(calls) == 1 else repaired), now, 'hash'

    monkeypatch.setattr(market, 'holding_coverage', coverage)
    monkeypatch.setattr(source, 'history', history)
    _, deadline = market.schedule(now)
    async with sessions() as db:
        await market._save(db, code, market.HISTORY, {'observations': points, 'latest_date': points[-1]['date']}, now, deadline)
        await market._save(db, code, market.QUOTE, {'points': points, 'latest_nav_date': points[-1]['date']}, now, deadline)
        await market._save(db, code, market.SHARPE, {'value': 1}, now, deadline)
        await db.commit()
    runtime = market.MarketUpdates(sessions)
    with pytest.raises(market.MarketCoverageIncomplete):
        await runtime.change_mode(True)
    await runtime.refresh(None)
    await runtime.refresh(None)
    assert len(calls) == 1  # Incomplete responses keep the normal retry interval.
    now += market.RETRY
    await runtime.refresh(None)
    await runtime.refresh(None)
    assert len(calls) == 2
    await runtime.change_mode(True)
    async with sessions() as db:
        assert await market.paused(db)
        assert (await runtime.status(db))['returns_coverage']['ready']
    await engine.dispose()


@pytest.mark.asyncio
async def test_finals_mode_cancels_active_refresh_and_survives_new_runtime(monkeypatch, tmp_path):
    engine, sessions = await make_sessions(tmp_path)
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def refresh(_, _client):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(market.MarketUpdates, 'refresh', refresh)
    runtime = market.MarketUpdates(sessions)
    task = asyncio.create_task(runtime.run())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await runtime.change_mode(True)
        assert cancelled.is_set()
        async with sessions() as db:
            assert await market.paused(db)
        second = market.MarketUpdates(sessions)
        await second.change_mode(False)
        async with sessions() as db:
            assert not await market.paused(db)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()


def test_only_maintenance_key_can_control_market_collection(monkeypatch):
    monkeypatch.setenv('WEALTH_MARKET_CACHE_ENABLED', 'true')
    monkeypatch.setenv('WEALTH_MARKET_MAINTENANCE_KEY', 'x' * 32)
    with pytest.raises(HTTPException) as denied:
        require_maintenance_key('other')
    assert denied.value.status_code == 403
    require_maintenance_key('x' * 32)
