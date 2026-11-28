"""Handoff uses original task/identity and never reuses pre-handoff authorization."""
import pytest
from sqlalchemy import select,func
from tests.integration.test_wealth_bank import store, http_store, command, authorize, quoted
from tests.integration.test_wealth_instant import setup as bind_bank
from backend.app.services.bank import wealth_research as research
from backend.app.services.orchestration.wealth import tasks
from backend.app.services.bank import wealth_service as bank
from backend.app.models.wealth import WealthAuthorizationORM,WealthOrderORM,WealthCashHoldORM,WealthPlanORM
from backend.app.integrations.wealth_authorization import WealthPolicyError

@pytest.mark.asyncio
async def test_prepared_portfolio_handoff_preserves_snapshot_and_personal_authority(store,http_store,monkeypatch):
    from tests.integration.test_wealth_portfolio_prepare import setup,SEVEN,prepare
    from backend.app.middleware.auth import get_current_user
    from backend.app.models.wealth import WealthTaskORM
    client,local,source,_=await setup(store,http_store,monkeypatch)
    await source.record(local,SEVEN)
    response=await prepare(client,source)
    assert response.status_code==200,response.text
    execution_id=response.json()['execution_plan_id']
    async with store() as db:
        row=await db.scalar(select(WealthTaskORM).where(WealthTaskORM.user_id=='U1'))
        task_id,version=row.task_id,row.version
        execution=await db.get(WealthPlanORM,execution_id)
        original_snapshot=execution.data['portfolio_snapshot']
    handoff = await client.post(f'/api/v1/wealth/tasks/{task_id}/handoff',
        json={'request_id': 'allocation-handoff', 'expected_version': version})
    assert handoff.status_code == 200, handoff.text
    controlled = handoff.json()
    async with store() as db:
        with pytest.raises(WealthPolicyError) as denied:
            await tasks.control(db, 'U1', task_id, 'claim',
                {'request_id': 'allocation-denied', 'expected_version': controlled['version']}, actor_id='U2')
        assert denied.value.code == 'OPERATOR_REQUIRED'
        await db.rollback()
    monkeypatch.setenv('WEALTH_OPERATOR_USER_IDS', 'U2')
    async with store() as db:
        claimed = await tasks.control(db, 'U1', task_id, 'claim',
            {'request_id': 'allocation-claim', 'expected_version': controlled['version']}, actor_id='U2')
        assert claimed['control_mode'] == 'HUMAN'
        execution = await db.get(WealthPlanORM, execution_id)
        assert execution.data['portfolio_snapshot'] == original_snapshot
        assert execution.data['portfolio_version'] == source.plan['version']
        assert len(execution.data['items']) == 7
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM)) == 0
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM)) == 0
    http_store[2].dependency_overrides[get_current_user] = lambda: {'user_id': 'U2'}
    assert (await client.get(f'/api/v1/wealth/tasks/{task_id}')).status_code == 404
    assert (await client.get(f'/api/v1/wealth/operator/tasks/{task_id}/context')).status_code == 404

@pytest.mark.asyncio
async def test_task_redemption_repreview_returns_bank_holding_ratio_without_submission(store, http_store, monkeypatch):
    client, _, _ = http_store
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        buy = await quoted(db, command('review-holding-buy'))
        assert (await bank.accept_many(db, 'U1', [(buy, await authorize(db, buy))]))[0]['status'] == 'SETTLED'
        sell = command('review-holding-sell', direction='redeem', amount=0, quantity='10.0000')
        task = await tasks.create_command(db, 'U1', 'review-holding-session', context, sell)
    response=await client.post(f"/api/v1/wealth/tasks/{task['task_id']}/repreview",
        json={'request_id':'review-holding-repreview','expected_version':1})
    assert response.status_code==200,response.text
    result=response.json();quote=result['redemption']
    assert quote['resolved_units']=='10.0000'
    assert 0<float(quote['holding_ratio'])<=1
    assert quote['estimated_market_value_fen']>0 and '不代表实际到账金额' in quote['notice']
    assert result['preview']['authorization_status']=='AWAITING_CONFIRMATION'
    async with store() as db:
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==1
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM).where(WealthCashHoldORM.operation_id==sell.operation_id))==0

@pytest.mark.asyncio
@pytest.mark.parametrize('control',['pause','handoff'])
async def test_control_expires_unsubmitted_authorization_and_fresh_personal_flow_required(store,monkeypatch,control):
    monkeypatch.setenv('WEALTH_OPERATOR_USER_IDS','OP1')
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        cmd = await quoted(db, command('handoff-unsubmitted-original'))
        task = await tasks.create_command(db, 'U1', 'handoff-fresh-session', context, cmd)
        aid=await authorize(db,cmd)
        controlled=await tasks.control(db,'U1',task['task_id'],control,{'request_id':'handoff-control-initial','expected_version':1})
        assert (await db.get(WealthAuthorizationORM,aid)).status=='EXPIRED'
        if control=='handoff':
            claimed=await tasks.control(db,'U1',task['task_id'],'claim',{'request_id':'handoff-owner-claim','expected_version':controlled['version']},actor_id='OP1')
            noted=await tasks.control(db,'U1',task['task_id'],'note',{'request_id':'handoff-owner-note','expected_version':claimed['version'],'reason':'核对完成，请本人重新预览'},actor_id='OP1')
            controlled=await tasks.control(db,'U1',task['task_id'],'release',{'request_id':'handoff-owner-release','expected_version':noted['version'],'reason':'交还本人核验'},actor_id='OP1')
            assert controlled['control_mode']=='AGENT' and controlled['status']=='PAUSED'
        resumed=await tasks.control(db,'U1',task['task_id'],'resume',{'request_id':'handoff-personal-resume','expected_version':controlled['version']})
        with pytest.raises(WealthPolicyError) as expired:await bank.accept_many(db,'U1',[(cmd,aid)])
        assert expired.value.code=='AUTHORIZATION_EXPIRED';await db.rollback()
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==0
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM))==0
        # An unsubmitted replacement uses a fresh operation identity and personal confirmation.
        fresh = await quoted(db, command('handoff-fresh-operation'))
        revised=await tasks.revise_command(db,'U1',task['task_id'],resumed['version'],fresh)
        assert revised['control_mode']=='AGENT'
        assert (await bank.accept_many(db,'U1',[(fresh,await authorize(db,fresh))]))[0]['status']=='SETTLED'
        assert (await db.get(WealthAuthorizationORM,aid)).status=='EXPIRED'

@pytest.mark.asyncio
async def test_handoff_preserves_settled_original_order_without_new_cash_hold(store,monkeypatch):
    monkeypatch.setenv('WEALTH_OPERATOR_USER_IDS','OP1')
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        cmd = await quoted(db, command('handoff-already-accepted'))
        task = await tasks.create_command(db, 'U1', 'handoff-accepted-session', context, cmd)
        aid = await authorize(db, cmd)
        accepted = (await bank.accept_many(db, 'U1', [(cmd, aid)]))[0]
        before=await tasks.view(db,await tasks.owned(db,'U1',task['task_id']))
        assert next(n for n in before['nodes'] if n['kind']=='SUBMIT')['status']=='READY'
        # Real bank receipt arrived, but the worker has not observed SUBMIT yet.
        handoff=await tasks.control(db,'U1',task['task_id'],'handoff',{'request_id':'accepted-handoff','expected_version':1})
        claimed=await tasks.control(db,'U1',task['task_id'],'claim',{'request_id':'accepted-claim','expected_version':handoff['version']},actor_id='OP1')
        assert [n['status'] for n in claimed['nodes'] if n['kind'] in {'CONFIRM','VERIFY'}]==[n['status'] for n in before['nodes'] if n['kind'] in {'CONFIRM','VERIFY'}]
        assert (await db.get(WealthAuthorizationORM,aid)).status=='CONSUMED'
        order = await bank.owned_order(db, 'U1', cmd.operation_id)
        assert bank.order_view(order) == accepted and order.status == 'SETTLED'
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM)) == 0

@pytest.mark.asyncio
async def test_manual_http_repreview_after_handoff_needs_fresh_personal_authority(store,http_store,monkeypatch):
    client,_,app=http_store
    from backend.app.middleware.auth import get_current_user
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        cmd = await quoted(db, command('http-renew-original'))
        task = await tasks.create_command(db, 'U1', 'http-renew-session', context, cmd)
        aid=await authorize(db,cmd)
    base=f"/api/v1/wealth/tasks/{task['task_id']}"
    handoff=(await client.post(base+'/handoff',json={'request_id':'renew-handoff','expected_version':1})).json()
    assert (await client.post(base+'/repreview',json={'request_id':'renew-blocked','expected_version':handoff['version']})).status_code==409
    monkeypatch.setenv('WEALTH_OPERATOR_USER_IDS','U2')
    app.dependency_overrides[get_current_user]=lambda:{'user_id':'U2'}
    async with store() as db:
        claimed = await tasks.control(db, 'U1', task['task_id'], 'claim',
            {'request_id': 'renew-claim', 'expected_version': handoff['version']}, actor_id='U2')
    assert (await client.post(base + '/repreview', json={
        'request_id': 'renew-forged', 'expected_version': claimed['version'],
    })).status_code == 404
    assert (await client.post(f'/api/v1/wealth/previews/{aid}/confirm',
        json={'digest': '0' * 64, 'disclosure_version': 1, 'accepted': True})).status_code == 404
    async with store() as db:
        released = await tasks.control(db, 'U1', task['task_id'], 'release',
            {'request_id': 'renew-release', 'expected_version': claimed['version'],
             'reason': '请本人重新核对'}, actor_id='U2')
    assert released['status']=='PAUSED'
    app.dependency_overrides[get_current_user]=lambda:{'user_id':'U1'}
    resumed=(await client.post(base+'/resume',json={'request_id':'renew-resume','expected_version':released['version']})).json()
    payload={'request_id':'renew-personal-preview','expected_version':resumed['version']}
    response=await client.post(base+'/repreview',json=payload)
    assert response.status_code==200,response.text
    result=response.json();preview=result['preview'];fresh=preview['command']
    assert preview['authorization_status']=='AWAITING_CONFIRMATION'
    assert fresh['operation_id']!=cmd.operation_id and fresh['amount_fen']==cmd.amount_fen
    assert fresh['product_id']==cmd.product_id and fresh['account_id']==cmd.account_id
    assert result['task']['version']==resumed['version']+1
    assert (await client.post(base+'/repreview',json=payload)).status_code==409
    async with store() as db:
        assert (await db.get(WealthAuthorizationORM,aid)).status=='EXPIRED'
        assert (await db.get(WealthAuthorizationORM,preview['authorization_id'])).confirmed_at is None
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==0
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM))==0
    assert (await client.post(f"/api/v1/wealth/previews/{preview['authorization_id']}/execute",json={})).status_code==403

@pytest.mark.asyncio
async def test_manual_repreview_rejects_unknown_or_existing_original_and_whole_plan(store, http_store, monkeypatch):
    client,_,_=http_store
    from backend.app.models.wealth import WealthTaskNodeORM
    async with store() as db:
        await bind_bank(db, monkeypatch)
        context = (await research.selected(db, 'U1')).context_id
        cmd = await quoted(db, command('no-replacement-unknown'))
        task = await tasks.create_command(db, 'U1', 'no-replacement-session', context, cmd)
        node=await db.scalar(select(WealthTaskNodeORM).where(WealthTaskNodeORM.task_id==task['task_id'],WealthTaskNodeORM.kind=='SUBMIT'))
        node.status='UNKNOWN';await db.commit()
    path=f"/api/v1/wealth/tasks/{task['task_id']}/repreview"
    body={'request_id':'no-replacement-preview','expected_version':1}
    assert (await client.post(path,json=body)).json()['detail']['code']=='RECONCILIATION_REQUIRED'
    async with store() as db:
        node=await db.scalar(select(WealthTaskNodeORM).where(WealthTaskNodeORM.task_id==task['task_id'],WealthTaskNodeORM.kind=='SUBMIT'))
        node.status='READY';await db.commit()
        await bank.accept_many(db,'U1',[(cmd,await authorize(db,cmd))])
    assert (await client.post(path,json=body)).json()['detail']['code']=='RECONCILIATION_REQUIRED'
    async with store() as db:
        row=await tasks.owned(db,'U1',task['task_id']);row.data={**row.data,'plan_id':'whole-plan'};await db.commit()
    assert (await client.post(path,json=body)).json()['detail']['code']=='PLAN_REVIEW_REQUIRED'
