"""Published table metadata follows the settled bank order and owned asset scope."""
from copy import deepcopy
from datetime import datetime, timezone
import pytest
from sqlalchemy import select
from tests.integration.test_wealth_bank import store, http_store, command, authorize, quoted
from tests.integration.test_wealth_instant import setup as bind_bank
from backend.app.models import AccountORM
from backend.app.models.wealth import WealthProductORM,WealthProductVersionORM,WealthNavORM
from backend.app.models.wealth_research import WealthContextORM, WealthResearchProductORM
from backend.app.middleware.auth import get_current_user
from backend.app.services.bank.wealth_research import select_context
from backend.app.services.bank import wealth_service as bank


async def settled(store, key='table-order', product='MF002'):
    async with store() as db:
        cmd = await quoted(db, command(key, product=product))
        auth = await authorize(db, cmd)
        result = (await bank.accept_many(db, 'U1', [(cmd, auth)]))[0]
        assert result['status'] == 'SETTLED'
        return result


@pytest.mark.asyncio
async def test_http_assets_include_full_accounts_orders_and_bound_metadata(store,http_store,monkeypatch):
    client,_,_=http_store
    async with store() as db:
        await bind_bank(db, monkeypatch)
        db.add(AccountORM(account_id='A3',user_id='U1',account_type='savings',card_number='mock',balance_fen=100000,daily_transfer_limit_fen=5000000))
        await db.commit()
    await settled(store, 'first-lot')
    await settled(store, 'second-lot')
    facts=(await client.get('/api/v1/wealth/assets')).json()
    assert {a['account_id'] for a in facts['cash']}=={'A1','A3'}
    assert len(facts['orders'])==2 and len(facts['lots'])==2
    for row in [*facts['orders'],*facts['lots']]:
        assert row['product_id']=='MF002' and row['product_version']==1
        assert row['disclosure_version']==1 and row['daily_metric']['status']=='ok'
        assert row['daily_metric']['date']>row['daily_metric']['previous_date']
    assert all(row['version_id']=='MF002:1' for row in facts['lots'])
    assert not any(row['account_id']=='A2' for row in facts['orders'])
    response=await client.post('/api/v1/wealth/actions',json={
        'schema_version':'wealth-action-v1','request_id':'table-full-snapshot-request',
        'context_id':facts['context_id'],'action':'list_orders','params':{'page':1,'page_size':1}})
    assert response.status_code==200,response.text
    page=response.json()['data']
    assert len(page['rows'])==1 and len(page['table_data']['rows'])==2
    assert page['table_data']['scope_key']==facts['asset_summary']['asset_scope_id']
    assert page['snapshot_id']==facts['asset_summary']['snapshot_id']
    assert {row['operation_id'] for row in page['table_data']['rows']}=={'first-lot','second-lot'}
    assert all(row['object_type']=='orders' and row['account_id']=='A1' for row in page['table_data']['rows'])


@pytest.mark.asyncio
async def test_future_publications_and_money_products_do_not_fake_daily_change(store,http_store,monkeypatch):
    client,_,_=http_store
    async with store() as db:
        await bind_bank(db, monkeypatch)
        money = await db.get(WealthProductVersionORM, 'MF001:1')
        money.rules = {**money.rules, 'dataset_id': 'shared-test', 'dataset_version': 'v1'}
        await db.commit()
    await settled(store, 'nav-bond')
    await settled(store, 'nav-money', 'MF001')
    async with store() as db:
        rows=list(await db.scalars(select(WealthNavORM).where(WealthNavORM.version_id=='MF002:1')))
        for row in rows:
            row.available_at=datetime(2027,1,1,tzinfo=timezone.utc)
        # Exactly one published observation, regardless of future rows.
        row=min(rows,key=lambda row:row.nav_date);row.available_at=datetime(2026,1,1,tzinfo=timezone.utc)
        expected_date=row.nav_date.isoformat()
        await db.commit()
    facts=(await client.get('/api/v1/wealth/assets')).json()
    bond=next(o for o in facts['orders'] if o['product_id']=='MF002')['daily_metric']
    money=next(o for o in facts['orders'] if o['product_id']=='MF001')['daily_metric']
    assert bond['status']=='unavailable' and bond['value_percent'] is None
    assert bond['date']==expected_date
    assert money['status']=='not_applicable' and money['value_percent'] is None


@pytest.mark.asyncio
async def test_old_order_metadata_and_details_keep_original_product_version(store,http_store,monkeypatch):
    client,_,app=http_store
    async with store() as db:
        await bind_bank(db, monkeypatch)
    await settled(store)
    async with store() as db:
        old=await db.get(WealthProductVersionORM,'MF002:1')
        db.add(WealthProductVersionORM(version_id='MF002:2',product_id=old.product_id,version=2,name='New C share metadata',kind=old.kind,
            category=old.category,risk_level=old.risk_level,rules={**deepcopy(old.rules),'share_class':'C'},disclosure={**deepcopy(old.disclosure),'version':2},created_at=old.created_at))
        product = await db.get(WealthProductORM, 'MF002')
        product.current_version = 2
        db.add(WealthResearchProductORM(record_id='shared-test:v1:MF002', dataset_key='shared-test:v1',
            product_id='MF002', data={'product_id':'MF002','name':'New C share metadata','product_version':2,
                'rules':old.rules}, history=[]))
        db.add(AccountORM(account_id='ISOLATED', user_id='U1', account_type='savings', card_number='mock',
            balance_fen=100000, daily_transfer_limit_fen=5000000))
        await db.flush()
        db.add(WealthContextORM(context_id='separate-run', user_id='U1', account_id='ISOLATED',
            dataset_key='shared-test:v1', data={'disposable':True, 'run_id':'separate-run'}))
        await db.commit()
    facts=(await client.get('/api/v1/wealth/assets')).json();row=facts['orders'][0]
    assert row['product_version']==1 and row['disclosure_version']==1 and row['share_class'] is None
    endpoint = '/api/v1/wealth/products/MF002/detail'
    current = await client.get(endpoint)
    assert current.status_code == 200 and current.json()['name'] == 'New C share metadata'
    detail=await client.get(endpoint, params={'product_version':1})
    assert detail.status_code==200,detail.text
    assert detail.json()['product_version']==1 and detail.json()['name']==row['product_name']
    assert detail.json()['latest_nav']['date'] == row['daily_metric']['date']
    assert (await client.get(endpoint, params={'product_version':99})).status_code == 409

    action = await client.post('/api/v1/wealth/actions', json={
        'schema_version':'wealth-action-v1', 'request_id':'table-archived-order-detail',
        'context_id':facts['context_id'], 'action':'show_product_detail', 'params':{},
        'selection_context':{'object_type':'orders','ids':[row['operation_id']]},
    })
    assert action.status_code == 200, action.text
    assert action.json()['data']['product_version'] == 1

    async with store() as db:
        await select_context(db, 'U1', 'separate-run', 1)
        await db.commit()
    assert (await client.get(endpoint, params={'product_version':1})).status_code == 409
    async with store() as db:
        await select_context(db, 'U1', 'legacy-v1', 2)
        await db.commit()
    assert (await client.get(endpoint, params={'product_version':1})).json()['name'] == row['product_name']
    app.dependency_overrides[get_current_user] = lambda: {'user_id':'U2'}
    assert (await client.get(endpoint, params={'product_version':1})).status_code == 404
