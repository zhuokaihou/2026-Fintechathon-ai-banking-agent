"""Actual bank settlements, isolated database only; no live account seeding."""
from dataclasses import asdict
from datetime import date, datetime, time, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select, update, delete, func

from backend.app.models import AccountORM, TransactionORM
from backend.app.domain.time import utc_now
from backend.app.domain.wealth import redeem
from backend.app.models.wealth import (
    WealthAuthorizationORM, WealthClockORM, WealthLotORM, WealthNavORM, WealthOrderORM, WealthProductORM,
    WealthProductVersionORM, WealthProfileORM, WealthSettlementORM,
)
from backend.app.models.wealth_research import WealthContextORM
from backend.app.middleware.auth import get_current_user, create_access_token
from backend.app.schemas.wealth import InvestmentCommand
from backend.app.schemas.wealth_returns import ReturnsQuery, WealthReturns
from backend.app.services.bank import wealth_research as research
from backend.app.services.bank import wealth_service as bank
from backend.app.services.bank.audit_service import record_bank_event
from backend.app.services.bank.wealth_reconciliation import reconcile
from backend.app.services.bank.wealth_returns import read
from tests.integration.test_wealth_bank import REAL_BUSINESS_NOW, assess, authorize, command, http_store, move
from tests.integration.test_wealth_bank import store as bank_store
from tests.integration.test_wealth_shared_accounts import seed_dataset, seed_legacy_purchase_hold


@pytest_asyncio.fixture
async def store(bank_store, monkeypatch):
    async def returns_clock(db, account_id=None):
        if account_id:
            context = await db.scalar(select(WealthContextORM).where(WealthContextORM.account_id == account_id))
            if context and context.data.get('disposable'):
                return await REAL_BUSINESS_NOW(db, account_id)
        row = await db.get(WealthClockORM, 'mock')
        return row.business_at.replace(tzinfo=timezone.utc) if row.business_at.tzinfo is None else row.business_at

    monkeypatch.setattr(bank, 'business_now', returns_clock)
    return bank_store


async def execute_trade(db, cmd):
    preview = await bank.precheck(db, 'U1', cmd)
    bound = InvestmentCommand.model_validate(preview['command'])
    result = (await bank.accept_many(db, 'U1', [(bound, await authorize(db, bound))]))[0]
    assert result['status'] == 'SETTLED'
    return result


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    from backend.app.services.ai.llm.client import LLMService
    async def forbidden(*args, **kwargs):
        pytest.fail('Actual returns may not invoke LLM')
    monkeypatch.setattr(LLMService, '_generate', forbidden)


async def returns(store, **query):
    async with store() as db:
        result = await read(db, 'U1', ReturnsQuery(**query))
        return WealthReturns.model_validate(result).model_dump(mode='json')


async def buy(store, key='actual-buy', amount=100_000, price='1.00000000'):
    async with store() as db:
        await assess(db)
        await db.execute(update(WealthNavORM).where(WealthNavORM.version_id == 'MF001:1').values(price=price))
        for nav in await db.scalars(select(WealthNavORM).where(WealthNavORM.version_id == 'MF001:1')):
            nav.available_at = datetime.combine(nav.nav_date, time(5), timezone.utc)
        version = await db.get(WealthProductVersionORM, 'MF001:1')
        version.rules = {**version.rules, 'dataset_id': 'shared-test', 'dataset_version': 'v1'}
        await seed_dataset(db)
        context = await research.bind_shared_account(db, 'U1', 'A1', 'shared-test:v1')
        await research.select_context(db, 'U1', context['context_id'], 1)
        await move(db, 12)
        await execute_trade(db, command(key, product='MF001', amount=amount))


@pytest.mark.asyncio
async def test_f20_principal_and_unsettled_holds_not_profit(store):
    await buy(store)
    result = await returns(store, period='cumulative')
    assert result['status'] == 'complete', result
    assert result['summary']['period_pnl_fen'] == result['summary']['cumulative_pnl_fen'] == 0
    async with store() as db:
        await seed_legacy_purchase_hold(db, 'additional-principal', 50_000, product_id='MF001')
        assert (await bank.assets(db, 'U1'))['asset_summary']['held_fen'] == 50_000
    assert (await returns(store, period='cumulative'))['summary']['period_pnl_fen'] == 0
    async with store() as db:
        await move(db, 13)
        retired = await bank.settle(db, 'additional-principal')
        assert retired['status'] == 'CANCELLED'
        assert (await bank.assets(db, 'U1'))['asset_summary']['held_fen'] == 0
        await execute_trade(db, command('new-principal', product='MF001', amount=50_000))
    assert (await returns(store, period='cumulative'))['summary']['cumulative_pnl_fen'] == 0


@pytest.mark.asyncio
async def test_f21_receivable_arrival_closed_position_and_fee_once(store):
    await buy(store)
    async with store() as db:
        lot = await db.scalar(select(WealthLotORM))
        cmd = command('actual-sell', product='MF001', direction='redeem', amount=0,
                      quantity=bank.quantity(lot.units_scaled))
        await db.execute(update(WealthNavORM).where(
            WealthNavORM.version_id == 'MF001:1', WealthNavORM.nav_date >= date(2026, 10, 13),
        ).values(price='1.10000000'))
        await move(db, 13)
        preview = await bank.precheck(db, 'U1', cmd)
        bound = InvestmentCommand.model_validate(preview['command'])
        authorization = await db.get(WealthAuthorizationORM, await authorize(db, bound))
        authorization.status = 'CONSUMED'

        # Restore a historical snapshot from the same bank pricing contract.
        # The pricing record exists, with no cash entry or cash audit yet.
        version = await db.get(WealthProductVersionORM, lot.version_id)
        priced_at = await bank.business_now(db, lot.account_id)
        rate = bank.redemption_rate(version.rules, (priced_at.date() - lot.acquired_date).days)
        value = redeem(bound.units, preview['estimated_nav'], rate,
                       lot_units=bound.units, lot_cost_fen=lot.cost_fen)
        actual = asdict(value)
        expected, fee = actual['realized_pnl_fen'], actual['fee_fen']
        assert expected > 0 and fee > 0
        actual['lots'] = [{'lot_id': lot.lot_id, 'units_scaled': lot.units_scaled,
                           'units': bound.units, **asdict(value)}]
        op = bound.operation_id
        accepted = utc_now()
        db.add(WealthOrderORM(
            operation_id=op, user_id='U1', account_id=lot.account_id, version_id=lot.version_id,
            direction='redeem', amount_fen=0, units_scaled=lot.units_scaled,
            param_digest=authorization.param_digest, authorization_id=authorization.authorization_id,
            plan_id=bound.plan_id, plan_version=bound.plan_version, status='PENDING_CASH',
            accepted_at=accepted, pricing_date=priced_at.date(), confirm_date=priced_at.date(),
            cash_date=date(2026, 10, 14), details={'actual': actual, 'business_at': priced_at.isoformat()},
        ))
        lot.units_scaled = 0
        lot.cost_fen = 0
        await db.flush()
        db.add(WealthSettlementORM(event_id=op + ':pricing', operation_id=op, kind='pricing',
            data={**actual, 'business_at': priced_at.isoformat()}, created_at=accepted))
        record_bank_event(db, event_key=op + ':pricing', subject_user_id='U1',
            action='investment_pricing', result='success', facts={'operation_id': op, 'actual': actual},
            decision_chain=['historical_redemption_fixture'])
        await db.commit()
    pending = await returns(store, period='cumulative')
    assert pending['summary']['cumulative_pnl_fen'] == expected, pending
    assert pending['summary']['realized_pnl_fen'] == expected
    assert pending['summary']['unrealized_pnl_fen'] == 0
    assert pending['summary']['fees_fen'] == fee
    async with store() as db:
        await move(db, 14)
        account = await db.get(AccountORM, 'A1')
        pending_balance = account.balance_fen
        assert (await bank.settle(db, 'actual-sell'))['status'] == 'SETTLED'
        assert account.balance_fen == pending_balance + actual['cash_fen']
        assert (await db.scalar(select(WealthLotORM))).units_scaled == 0
        payout = await db.get(WealthSettlementORM, 'actual-sell:cash')
        assert payout.data['business_at'].startswith('2026-10-14')
        balance = (await db.get(AccountORM, 'A1')).balance_fen
        assert (await bank.settle(db, 'actual-sell'))['status'] == 'SETTLED'
        assert (await db.get(AccountORM, 'A1')).balance_fen == balance
        assert await db.scalar(select(func.count()).select_from(TransactionORM).where(
            TransactionORM.operation_id == 'actual-sell',
        )) == 1
        assert (await reconcile(db))['rows'] == []
    arrived = await returns(store, period='day')
    assert arrived['summary']['period_pnl_fen'] == 0, arrived
    assert arrived['summary']['cumulative_pnl_fen'] == expected
    assert arrived['products'][0]['product_id'] == 'MF001'


@pytest.mark.asyncio
async def test_f24_missing_nav_and_cost_are_unknown_not_zero(store):
    await buy(store)
    async with store() as db:
        await db.execute(delete(WealthNavORM).where(WealthNavORM.version_id == 'MF001:1', WealthNavORM.nav_date == date(2026,10,12)))
        await db.commit()
    missing = await returns(store)
    assert missing['summary']['period_pnl_fen'] is None and missing['status'] == 'partial'
    assert missing['points'][0]['pnl_fen'] is None
    async with store() as db:
        await move(db,14)
    middle_gap=await returns(store,period='month')
    assert middle_gap['status']=='partial'
    assert middle_gap['summary']['period_pnl_fen'] is None
    assert middle_gap['points'][11]['pnl_fen'] is None
    async with store() as db:
        await db.execute(delete(WealthSettlementORM))
        await db.commit()
    missing_cost = await returns(store, period='cumulative')
    assert missing_cost['coverage_start'] is None
    assert missing_cost['summary']['cumulative_pnl_fen'] is None
    assert missing_cost['missing_fields']


@pytest.mark.asyncio
async def test_unpublished_nav_calendar_and_partial_period(store):
    await buy(store)
    async with store() as db:
        await db.execute(update(WealthNavORM).where(WealthNavORM.version_id == 'MF001:1', WealthNavORM.nav_date == date(2026,10,12)).values(available_at=datetime(2026,10,12,12,tzinfo=timezone.utc)))
        await db.commit()
    result = await returns(store)
    assert result['summary']['period_pnl_fen'] is None
    month = await returns(store, period='month')
    assert len(month['points']) == 31
    assert month['points'][0]['status'] == 'unavailable'
    assert month['points'][-1]['pnl_fen'] is None
    assert (await returns(store, period='year'))['status'] == 'partial'
    assert (await returns(store, anchor_date=date(2027,1,1)))['summary']['period_pnl_fen'] is None


@pytest.mark.asyncio
async def test_public_boundary_scope_validation_and_read_only(store, http_store):
    await buy(store)
    client, internal, app = http_store
    assert (await client.post('/api/v1/internal/bank/wealth/returns',json={'subject_user_id':'U1'})).status_code==403
    result = await client.get('/api/v1/wealth/returns?period=cumulative')
    assert result.status_code == 200, result.text
    assert result.json()['data_source'] == 'simulated_bank_actual_settlements'
    assert (await client.get('/api/v1/wealth/returns?scope=product&product_id=MF001&period=cumulative')).json()['summary'] == result.json()['summary']
    assert (await client.get('/api/v1/wealth/returns?scope=product&product_id=MF002')).status_code == 404
    for suffix in ('?scope=product', '?period=cumulative&anchor_date=2026-10-12', '?user_id=U2', '?account_id=A2'):
        assert (await client.get('/api/v1/wealth/returns'+suffix)).status_code == 422
    app.dependency_overrides.pop(get_current_user)
    assert (await client.get('/api/v1/wealth/returns')).status_code == 401
    client.headers['Authorization'] = 'Bearer '+create_access_token({'sub':'U2'})
    assert (await client.get('/api/v1/wealth/returns')).json()['products'] == []
    assert (await client.get('/api/v1/wealth/returns?scope=product&product_id=MF001')).status_code == 404
    async with store() as db:
        assert (await db.get(AccountORM, 'A1')).balance_fen == 1_900_000
        assert await db.scalar(select(func.count()).select_from(WealthSettlementORM)) == 1
        assert await db.scalar(select(func.count()).select_from(WealthProfileORM)) == 1


@pytest.mark.asyncio
async def test_f22_purchase_fee_already_in_actual_input_not_deducted_twice(store):
    async with store() as db:
        version = await db.get(WealthProductVersionORM, 'MF001:1')
        version.rules = {**version.rules, 'purchase_fee_rate': '0.003'}
        await db.commit()
    await buy(store)
    result = await returns(store, period='cumulative')
    fee = result['summary']['fees_fen']
    assert fee > 0
    assert result['summary']['cumulative_pnl_fen'] == -fee
    assert result['summary']['period_pnl_fen'] == result['products'][0]['period_pnl_fen'] == -fee


@pytest.mark.asyncio
async def test_f23_all_debit_accounts_exact_codes_and_unknown_evidence(store):
    await buy(store)
    async with store() as db:
        db.add(AccountORM(account_id='A3',user_id='U1',account_type='checking',card_number='mock3',balance_fen=200_000))
        version = await db.get(WealthProductVersionORM, 'MF001:1')
        db.add(WealthProductORM(product_id='MF001-C',current_version=1,status='on_sale'))
        await db.flush()
        db.add(WealthProductVersionORM(version_id='MF001-C:1',product_id='MF001-C',version=1,
            name='隔离C类',kind=version.kind,category=version.category,risk_level=version.risk_level,
            rules=version.rules,disclosure=version.disclosure,created_at=version.created_at))
        await db.flush()
        for nav in await db.scalars(select(WealthNavORM).where(WealthNavORM.version_id=='MF001:1')):
            db.add(WealthNavORM(nav_id='MF001-C:1:'+nav.nav_date.isoformat(),version_id='MF001-C:1',
                nav_date=nav.nav_date,price=nav.price,available_at=nav.available_at))
        context = await research.bind_shared_account(db, 'U1', 'A3', 'shared-test:v1')
        await research.select_context(db, 'U1', context['context_id'], 2)
        cmd = command('second-account-C', product='MF001-C', amount=50_000).model_copy(update={'account_id': 'A3'})
        await move(db, 13)
        await execute_trade(db, cmd)
    result=await returns(store,period='cumulative')
    assert [p['product_id'] for p in result['products']]==['MF001','MF001-C']
    assert result['summary']['cumulative_pnl_fen']==sum(p['cumulative_pnl_fen'] for p in result['products'])==0
    single=await returns(store,scope='product',product_id='MF001-C',period='cumulative')
    assert len(single['products'])==1 and single['asset_scope_id']==result['asset_scope_id']
    async with store() as db:
        event=await db.get(WealthSettlementORM,'second-account-C:pricing')
        event.kind='unsupported_distribution'
        await db.commit()
    missing=await returns(store,period='cumulative')
    assert missing['summary']['cumulative_pnl_fen'] is None
    assert missing['products'][0]['cumulative_pnl_fen']==0
    assert missing['products'][1]['cumulative_pnl_fen'] is None


@pytest.mark.asyncio
async def test_quick_redemption_effective_timestamp_and_context_isolation(store):
    from backend.app.services.bank.wealth_preload import bank_products
    async with store() as db:
        payload={'schema_version':1,'dataset_id':'mixed-preload-v12','dataset_version':'returns-quick',
                 'mode':'snapshot','products':bank_products()}
        for product in payload['products']:
            product['rules']['dataset_version']='returns-quick'
        assert (await research.import_dataset(db,payload))['ok']
        context=await research.initialize(db,'U1',dataset_key='mixed-preload-v12:returns-quick')
        ctx=await db.get(WealthContextORM,context['context_id'])
        ctx.data={**ctx.data,'business_at':'2026-09-29T14:00:00+08:00'}
        await db.commit()
        await research.select_context(db,'U1',ctx.context_id,1)
        await assess(db)
        cmd=InvestmentCommand(operation_id='returns-quick-buy',direction='purchase',product_id='B017',
            product_version=1,disclosure_version=1,account_id=ctx.account_id,amount_fen=200_000)
        await execute_trade(db, cmd)
        ctx=await db.get(WealthContextORM,ctx.context_id)
        ctx.data={**ctx.data,'business_at':'2026-09-30T10:00:00+08:00'}
        await db.commit()
        assert (await bank.settle(db,cmd.operation_id))['status']=='SETTLED'
        lot=await db.scalar(select(WealthLotORM).where(WealthLotORM.account_id==ctx.account_id))
        sell=InvestmentCommand(operation_id='returns-quick-sell',direction='redeem',product_id='B017',
            product_version=1,disclosure_version=1,account_id=ctx.account_id,units=bank.quantity(lot.units_scaled),
            command_version=2,redemption_mode='quick')
        done = await execute_trade(db, sell)
        expected=done['details']['actual']['realized_pnl_fen']
    result=await returns(store,period='cumulative')
    assert result['summary']['cumulative_pnl_fen']==result['summary']['realized_pnl_fen']==expected, result
    assert result['summary']['unrealized_pnl_fen']==0
    assert [p['product_id'] for p in result['products']]==['B017']
    async with store() as db:
        event=await db.get(WealthSettlementORM,'returns-quick-buy:pricing')
        event.data={k:v for k,v in event.data.items() if k!='business_at'}
        await db.commit()
    assert (await returns(store,period='cumulative'))['summary']['cumulative_pnl_fen'] is None
