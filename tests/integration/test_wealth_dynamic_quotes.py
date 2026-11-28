"""Isolated quote changes, order-date pricing and no ledger drift (SQLite/PG).

Synthetic observations below are explicitly test data, NOT real market evidence.
"""
import json
from copy import deepcopy
from datetime import datetime,timezone,timedelta
from functools import lru_cache
from pathlib import Path
import pytest
from sqlalchemy import select
from tests.integration.test_wealth_bank import NOW, store, http_store, assess, authorize, command, quoted
from backend.app.services.bank import wealth_service as bank,wealth_quotes as quotes
from backend.app.services.bank.wealth_research import import_dataset,initialize,select_context
from backend.app.models import AccountORM
from backend.app.models.wealth import WealthLotORM, WealthOrderORM
from backend.app.schemas.wealth import InvestmentCommand
from backend.app.services.bank.transfer_service import BankError

@lru_cache(maxsize=1)
def material():
    payload=json.loads((Path(__file__).resolve().parents[2]/'config/wealth/paper_products.json').read_bytes())
    payload['products']=[next(p for p in payload['products'] if p['product_id']=='000003')]
    return payload

async def setup(db):
    data=deepcopy(material());result=await import_dataset(db,data);assert result['ok']
    ctx=await initialize(db,'U1','normal',dataset_key=result['dataset_key']);await select_context(db,'U1',ctx['context_id'],1)
    await assess(db)
    await db.commit()
    p=data['products'][0]
    cmd=InvestmentCommand(operation_id='quote-isolated-purchase',direction='purchase',product_id=p['product_id'],
        product_version=p['product_version'],disclosure_version=p['disclosure_version'],account_id=ctx['account_id'],amount_fen=100000)
    return ctx, cmd


def fixture_quote(points, observed_at):
    return {
        'ok': True, 'code': '000003', 'source': 'ISOLATED_TEST_QUOTE_NOT_REAL',
        'observed_at': observed_at, 'response_sha256': 'f' * 64,
        'points': [{'date': day, 'nav': price, 'available_at': observed_at} for day, price in points],
    }


@pytest.mark.asyncio
async def test_published_quote_changes_valuation_but_not_paid_fill(store, http_store, monkeypatch):
    current = datetime(2026, 10, 13, 6, tzinfo=timezone.utc)

    async def clock(db, account_id=None):
        return current

    async def only_latest(code):
        assert code == '000003'
        return fixture_quote([('2026-10-14', '1.10000000')], '2026-10-15T00:00:00+00:00')

    monkeypatch.setattr(bank, 'business_now', clock)
    monkeypatch.setenv('WEALTH_MARKET_CACHE_ENABLED', 'false')
    monkeypatch.setattr(quotes, 'observation', only_latest)
    async with store() as db:
        ctx, draft = await setup(db)
        version_id = f'{draft.product_id}:{draft.product_version}'
        await quotes.refresh(db, [version_id], current)
        with pytest.raises(BankError) as stale:
            await bank.precheck(db, 'U1', draft)
        assert stale.value.code == 'NAV_UPDATE_REQUIRED'
        assert not list(await db.scalars(select(WealthLotORM)))
        assert not list(await db.scalars(select(WealthOrderORM)))

        current = datetime(2026, 10, 15, 2, tzinfo=timezone.utc)
        await quotes.refresh(db, [version_id], current)
        await db.commit()
        cmd = await quoted(db, draft)
        aid = await authorize(db, cmd)
        result = (await bank.accept_many(db, 'U1', [(cmd, aid)]))[0]
        assert result['status'] == 'SETTLED'
        assert result['details']['source_nav_date'] == '2026-10-14'
        before = await bank.assets(db, 'U1')
        lot = before['lots'][0]
        assert lot['nav_date'] == '2026-10-14' and lot['nav'] == '1.10000000'
        from backend.app.services.orchestration.wealth_portfolio_joint import JointPortfolio
        from backend.app.services.orchestration.wealth_portfolio import build_snapshot
        _,http_bank,_=http_store
        provider=JointPortfolio(Path(__file__).resolve().parents[2],bank_factory=lambda:http_bank)
        reads, _ = provider.bind(db, 'U1', http_bank)
        prior_snapshot = build_snapshot(await reads.read('U1'))
        assert prior_snapshot.context_id == ctx['context_id']
        cash=before['cash'];units=lot['units'];cost=lot['cost_fen'];fill=deepcopy((await db.get(WealthOrderORM,cmd.operation_id)).details['actual'])
        async def changed(code):
            assert code == '000003'
            return fixture_quote([('2026-10-15','1.20000000')], '2026-10-16T00:00:00+00:00')
        monkeypatch.setattr(quotes, 'observation', changed)
        current = datetime(2026, 10, 16, 6, tzinfo=timezone.utc)
        await quotes.refresh(db, [version_id], current)
        await db.commit()
        after=await bank.assets(db,'U1');new=after['lots'][0]
        assert after['cash']==cash and (new['units'],new['cost_fen'])==(units,cost)
        assert new['market_value_fen']>lot['market_value_fen'] and new['unrealized_pnl_fen']>lot['unrealized_pnl_fen']
        assert after['asset_summary']['total_assets_fen']>before['asset_summary']['total_assets_fen']
        assert (await db.get(WealthOrderORM,cmd.operation_id)).details['actual']==fill
        await bank.settle(db,cmd.operation_id);assert (await db.get(WealthOrderORM,cmd.operation_id)).details['actual']==fill
        assert (await bank.latest_nav(db,lot['version_id'],datetime(2026,10,16,tzinfo=timezone.utc))).price=='1.20000000'
        reads, _ = provider.bind(db, 'U1', http_bank)
        next_snapshot = build_snapshot(await reads.read('U1'))
        assert next_snapshot.basis_fen == after['asset_summary']['total_assets_fen'] > prior_snapshot.basis_fen
        from backend.app.models.wealth import WealthProductVersionORM
        version = await db.get(WealthProductVersionORM, lot['version_id'])
        version.rules = {**version.rules, 'purchase_paused': True}
        await db.commit()
        assert (await bank.products(db, 'U1', product_ids=[cmd.product_id]))[0]['rules']['purchase_paused']
        with pytest.raises(BankError) as paused:
            await bank.precheck(db, 'U1', draft.model_copy(update={'operation_id':'paused-product'}))
        assert paused.value.code == 'PRODUCT_UNAVAILABLE'



@pytest.mark.asyncio
async def test_real_observation_enters_bank_valuation_when_evidence_supplied(store,monkeypatch):
    import os
    filename=os.getenv('WEALTH_REAL_QUOTE_EVIDENCE')
    if not filename:pytest.skip('No actual exact-code observation supplied; never substitute a fixture')
    actual=json.loads(Path(filename).read_text(encoding='utf8'))
    assert actual['ok'] and actual['source']=='akshare_exact_code_unit_nav' and actual['code']=='000003'
    async def observed(code):
        assert code == actual['code']
        return actual

    current = datetime(2026, 10, 16, 6, tzinfo=timezone.utc)

    async def clock(db, account_id=None):
        return current

    monkeypatch.setattr(bank, 'business_now', clock)
    monkeypatch.setenv('WEALTH_MARKET_CACHE_ENABLED', 'false')
    monkeypatch.setattr(quotes, 'observation', observed)
    async with store() as db:
        _, draft = await setup(db)
        await quotes.refresh(db, [f'{draft.product_id}:{draft.product_version}'], current)
        await db.commit()
        cmd = await quoted(db, draft)
        done = (await bank.accept_many(db, 'U1', [(cmd, await authorize(db, cmd))]))[0]
        assert done['status'] == 'SETTLED'
        facts = await bank.assets(db, 'U1')
        lot = facts['lots'][0]
        assert lot['nav_date'] == '2026-10-14' and lot['nav'] == '0.94700000'
        assert done['details']['source_nav_date'] == lot['nav_date']
        assert lot['market_value_fen'] and facts['asset_summary']['valuation_complete']


@pytest.mark.asyncio
async def test_MW002_existing_thirty_day_rule_full_purchase_exit(store, monkeypatch):
    from tests.integration.test_wealth_instant import setup as bind_bank

    current = NOW

    async def clock(db, account_id=None):
        return current

    async with store() as db:
        await bind_bank(db, monkeypatch, 'MW002')
        monkeypatch.setattr(bank, 'business_now', clock)
        buy = await quoted(db, command('mw002-native-purchase', product='MW002'))
        bought = (await bank.accept_many(db, 'U1', [(buy, await authorize(db, buy))]))[0]
        assert bought['status'] == 'SETTLED'
        lot = (await bank.assets(db, 'U1'))['lots'][0]
        assert lot['locked_units'] == lot['units']
        assert lot['unlock_date'] == (NOW + timedelta(days=30)).date().isoformat()
        draft = command('mw002-native-redeem', product='MW002', direction='redeem', amount=0, quantity=lot['units'])
        current = NOW + timedelta(days=29)
        with pytest.raises(BankError) as locked:
            await bank.precheck(db, 'U1', draft)
        assert locked.value.code == 'INSUFFICIENT_REDEEMABLE_UNITS'
        assert (await bank.assets(db, 'U1'))['lots'][0]['units'] == lot['units']

        current = NOW + timedelta(days=30)
        sell = await quoted(db, draft)
        balance = (await db.get(AccountORM, 'A1')).balance_fen
        done = (await bank.accept_many(db, 'U1', [(sell, await authorize(db, sell))]))[0]
        assert done['status'] == 'SETTLED'
        assert done['cash_date'] == current.date().isoformat()
        assert (await db.get(AccountORM, 'A1')).balance_fen == balance + done['details']['actual']['cash_fen']
        assert (await bank.assets(db, 'U1'))['lots'] == []
        assert await bank.settle(db, sell.operation_id) == done
