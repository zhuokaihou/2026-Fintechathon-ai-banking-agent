"""B4 conversion through real internal HTTP, isolated holdings and cash."""
from decimal import Decimal
from datetime import date, timedelta
import pytest
from sqlalchemy import select, update, delete, func
from backend.app.models import AccountORM
from backend.app.models.wealth import (WealthLotORM, WealthNavORM, WealthOrderORM,
    WealthProductVersionORM, WealthUnitHoldORM, WealthAuthorizationORM)
from backend.app.middleware.auth import get_current_user,create_access_token
from backend.app.models.wealth_research import WealthResearchProductORM
from tests.integration.test_wealth_bank import NOW, store, http_store, authorize, command, quoted
from tests.integration.test_wealth_instant import setup
from backend.app.services.bank import wealth_research as research
from backend.app.services.bank import wealth_service as bank


async def setup_holding(store, monkeypatch):
    async with store() as db:
        product = await setup(db, monkeypatch, 'MF001', business_at=NOW + timedelta(days=12))
        db.add(WealthResearchProductORM(record_id='shared-test:v1:MF001', dataset_key='shared-test:v1',
            product_id='MF001', data={'product_id': 'MF001', 'product_version': 1, 'name': product.name, 'category': product.category,
                                    'risk_level': product.risk_level, 'source': 'fixture', 'rules': product.rules}, history=[]))
        await db.execute(update(WealthNavORM).where(WealthNavORM.version_id == 'MF001:1').values(price='2.00000000'))
        second = await db.get(WealthProductVersionORM, 'MF002:1')
        second.rules = {**second.rules, 'dataset_id': 'shared-test', 'dataset_version': 'v1'}
        await db.commit()
        cmd = await quoted(db, command('redemption-input-opening', product='MF001', amount=200_000))
        assert (await bank.accept_many(db, 'U1', [(cmd, await authorize(db, cmd))]))[0]['status'] == 'SETTLED'
        return (await research.selected(db, 'U1')).context_id


@pytest.mark.asyncio
async def test_historical_lot_after_catalogue_upgrade_uses_current_preview(store,http_store,monkeypatch):
    from copy import deepcopy
    from backend.app.models.wealth import WealthProductORM,WealthProductVersionORM
    context = await setup_holding(store, monkeypatch)
    async with store() as db:
        old=await db.get(WealthProductVersionORM,'MF001:1')
        original_rules=deepcopy(old.rules)
        db.add(WealthProductVersionORM(version_id='MF001:2',product_id='MF001',version=2,name=old.name,
            kind=old.kind,category=old.category,risk_level=old.risk_level,rules=deepcopy(old.rules),
            disclosure={**old.disclosure,'version':2},created_at=old.created_at))
        (await db.get(WealthProductORM,'MF001')).current_version=2
        price=await bank.latest_nav(db,'MF001:1',await bank.business_now(db,'A1'))
        db.add(WealthNavORM(nav_id='MF001:2:'+price.nav_date.isoformat(),version_id='MF001:2',nav_date=price.nav_date,price=price.price,available_at=price.available_at))
        await db.commit()
    client,_,_=http_store
    response=await client.post('/api/v1/wealth/redemptions/preview',json=request(context, 'units',units='100.0000'))
    assert response.status_code==200,response.text
    assert response.json()['preview']['command']['product_version']==2
    async with store() as db:
        lot=await db.scalar(select(WealthLotORM));assert lot.version_id=='MF001:1' and lot.cost_fen==200000
        assert (await db.get(WealthProductVersionORM,'MF001:1')).rules==original_rules
        assert (await db.get(AccountORM,'A1')).balance_fen==1800000


def request(context_id, mode='market_value', **fields):
    return dict(context_id=context_id, position_key='A1:MF001:1', input_mode=mode, **fields)


@pytest.mark.asyncio
async def test_f06_f07_three_expressions_same_preview_no_holds(store,http_store,monkeypatch):
    context = await setup_holding(store, monkeypatch)
    client,_,_=http_store
    results=[]
    for payload in [request(context, market_value_fen=100_000),request(context, 'units',units='500.0000'),request(context, 'holding_ratio',holding_ratio='0.5')]:
        result=await client.post('/api/v1/wealth/redemptions/preview',json=payload)
        assert result.status_code==200,result.text
        dto=result.json();results.append(dto)
        assert dto['resolved_units']=='500.0000'
        assert dto['holding_ratio']=='0.50000000'
        assert dto['estimated_market_value_fen']==100_000
        assert '不代表实际到账金额' in dto['notice']
        assert dto['preview']['command']['amount_fen']==0 and dto['preview']['command']['direction']=='redeem'
        assert dto['preview']['authorization_status']=='AWAITING_CONFIRMATION'
        assert dto['estimated_net_cash_fen']<100_000
    small=await client.post('/api/v1/wealth/redemptions/preview',json=request(context, 'units',units='200.0000'))
    assert small.json()['estimated_market_value_fen']==40_000
    assert small.json()['holding_ratio']=='0.20000000'
    async with store() as db:
        assert (await db.get(AccountORM,'A1')).balance_fen==1_800_000
        assert (await db.scalar(select(WealthLotORM))).units_scaled==10_000_000
        assert await db.scalar(select(func.count()).select_from(WealthUnitHoldORM))==0
        assert (await client.post(f"/api/v1/wealth/previews/{results[0]['preview']['authorization_id']}/execute",json={})).status_code==403


@pytest.mark.asyncio
async def test_four_decimal_floor_maximum_missing_nav_and_scope(store,http_store,monkeypatch):
    context = await setup_holding(store, monkeypatch)
    client,_,app=http_store
    for payload,status in [
        (request(context, market_value_fen=200_001),409),
        (request(context, 'holding_ratio',holding_ratio='1.00000001'),422),
        (request(context, 'units',units='0.00001'),422),
        (request(context, market_value_fen=100,units='1'),422),
        ({**request(context, market_value_fen=100_000),'position_key':'A2:MF001:1'},404),
        ({**request(context, market_value_fen=100_000),'context_id':'other-scope'},409),
        ({**request(context, market_value_fen=100_000),'user_id':'U2'},422),
        ({**request(context, market_value_fen=100_000),'redemption_mode':'quick'},409),
    ]:
        response=await client.post('/api/v1/wealth/redemptions/preview',json=payload)
        assert response.status_code==status,response.text
    async with store() as db:
        await db.execute(update(WealthNavORM).where(WealthNavORM.version_id=='MF001:1').values(price='3.00000000'))
        await db.commit()
    value=(await client.post('/api/v1/wealth/redemptions/preview',json=request(context, market_value_fen=100_000))).json()
    assert value['resolved_units']=='333.3333'
    assert Decimal(value['resolved_units'])*Decimal(value['nav'])<=Decimal('1000')
    tiny=await client.post('/api/v1/wealth/redemptions/preview',json=request(context, 'holding_ratio',holding_ratio='0.00000001'))
    assert tiny.status_code==422
    app.dependency_overrides.pop(get_current_user)
    client.headers['Authorization']='Bearer '+create_access_token({'sub':'U2'})
    stale_context = await client.post('/api/v1/wealth/redemptions/preview', json=request(context, market_value_fen=100_000))
    assert stale_context.status_code == 409 and stale_context.json()['detail']['code'] == 'STALE_CONTEXT'
    inaccessible = await client.post('/api/v1/wealth/redemptions/preview', json=request('legacy-v1', market_value_fen=100_000))
    assert inaccessible.status_code == 404
    client.headers['Authorization']='Bearer '+create_access_token({'sub':'U1'})
    async with store() as db:
        await db.execute(delete(WealthNavORM).where(WealthNavORM.version_id=='MF001:1'))
        await db.commit()
    assert (await client.post('/api/v1/wealth/redemptions/preview',json=request(context, market_value_fen=100_000))).status_code==409


@pytest.mark.asyncio
async def test_locked_and_pending_units_do_not_expand_limit(store,http_store,monkeypatch):
    context = await setup_holding(store, monkeypatch)
    client,_,_=http_store
    async with store() as db:
        # Restore a still-pending legacy reservation. Current orders settle immediately.
        draft = command('pending-hold-for-input', product='MF001', direction='redeem', amount=0, quantity='600.0000')
        cmd = await quoted(db, draft)
        authorization = await db.get(WealthAuthorizationORM, await authorize(db, cmd))
        authorization.status = 'CONSUMED'
        lot = await db.scalar(select(WealthLotORM))
        now = await bank.business_now(db, 'A1')
        units = bank.scaled(cmd.units)
        db.add(WealthOrderORM(
            operation_id=cmd.operation_id, user_id='U1', account_id='A1', version_id=lot.version_id,
            direction='redeem', amount_fen=0, units_scaled=units, param_digest=authorization.param_digest,
            authorization_id=authorization.authorization_id, plan_id=cmd.plan_id, plan_version=cmd.plan_version,
            status='ACCEPTED', accepted_at=now, pricing_date=now.date(), confirm_date=now.date(),
            cash_date=now.date(), details={'business_at': now.isoformat()},
        ))
        await db.flush()
        db.add(WealthUnitHoldORM(hold_id=cmd.operation_id, operation_id=cmd.operation_id, lot_id=lot.lot_id,
                                 units_scaled=units, status='HELD'))
        await db.commit()
    result=await client.post('/api/v1/wealth/redemptions/preview',json=request(context, 'holding_ratio',holding_ratio='1'))
    assert result.status_code==409
    allowed=await client.post('/api/v1/wealth/redemptions/preview',json=request(context, market_value_fen=80_000))
    assert allowed.status_code==200,allowed.text
    assert allowed.json()['redeemable_units']=='400.0000'
    async with store() as db:
        lot=await db.scalar(select(WealthLotORM));lot.unlock_date=date(2027,1,1)
        await db.commit()
    assert (await client.post('/api/v1/wealth/redemptions/preview',json=request(context, 'units',units='1'))).status_code==409
