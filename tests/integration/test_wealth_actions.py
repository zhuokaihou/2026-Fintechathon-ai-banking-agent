"""B5 actions use real HTTP handlers and disposable bank data, never NLP."""
import pytest
from sqlalchemy import select,func
from tests.integration.test_wealth_bank import store,http_store
from tests.integration.test_wealth_redemption_input import setup_holding
from backend.app.models.wealth import WealthAuthorizationORM,WealthUnitHoldORM,WealthTaskORM
from backend.app.middleware.auth import get_current_user,create_access_token

def action(name='list_positions',params=None,**extra):
    return dict(schema_version='wealth-action-v1',request_id='actions-request-0001',context_id='legacy-v1',
                action=name,params=params if params is not None else {'page':1,'page_size':5},**extra)


@pytest.mark.asyncio
async def test_clarify_three_filters_and_injected_A_adapter(store,http_store):
    client,_,app=http_store
    for i,(name,params) in enumerate([
        ('plan_portfolio',{}),('recommend_products',{'filter':{'mode':'general'}}),
        ('recommend_products',{'filter':{'mode':'category','category':'bond_fund'}}),
        ('recommend_products',{'filter':{'mode':'theme','theme_key':'high_dividend'}}),
    ]):
        result=await client.post('/api/v1/wealth/actions',json={**action(name,params),'request_id':f'actions-shortcut-{i}'})
        assert result.status_code==200,result.text
        assert result.json()['status']=='blocked' and result.json()['data']['code']=='PORTFOLIO_PROVIDER_UNAVAILABLE'
    missing=await client.post('/api/v1/wealth/actions',json={**action('preview_redemption',{}),'request_id':'actions-no-object'})
    assert missing.json()['status']=='clarify'
    assert {r['field'] for r in missing.json()['required_fields']}=={'redemption.position_key','redemption.input'}
    bad=action('recommend_products',{'filter':{'mode':'general','category':'bond_fund'}})
    assert (await client.post('/api/v1/wealth/actions',json=bad)).status_code==422
    calls=[]
    async def adapter(**kwargs):
        calls.append(kwargs['params']['filter'])
        return {'status':'no_theme_match','items':[],'filter':kwargs['params']['filter']}
    app.state.wealth_action_handlers={'recommend_products':adapter}
    for i,category in enumerate(['bond_fund','equity_fund']):
        reply=await client.post('/api/v1/wealth/actions',json={**action('recommend_products',{'filter':{'mode':'category','category':category}}),'request_id':f'actions-adapter-{i}'})
        assert reply.json()['status']=='ok'
        assert reply.json()['data']['filter']['category']==category
    assert len(calls)==2

@pytest.mark.asyncio
async def test_revision_preserves_optional_growth_preference_for_A(store,http_store):
    client,_,app=http_store
    calls=[]
    async def adapter(**kwargs):
        calls.append(kwargs['params']['selection'])
        return {'selection':kwargs['params']['selection']}
    app.state.wealth_action_handlers={'revise_portfolio':adapter}
    selection={'portfolio_id':'portfolio-contract','snapshot_id':'snapshot-contract','context_id':'legacy-v1',
               'expected_version':1,'items':[{'product_id':'MF001','product_version':1,'share_class':None,'target_ratio_total':'1'}]}
    for i,preference in enumerate(['0.625',None,'0','1']):
        payload={**action('revise_portfolio',{'selection':{**selection,'growth_ratio_ex_cash':preference}}),
                 'request_id':f'actions-growth-valid-{i}'}
        response=await client.post('/api/v1/wealth/actions',json=payload)
        assert response.status_code==200,response.text
        assert response.json()['status']=='ok',response.text
        assert calls[-1]['growth_ratio_ex_cash']==preference
    for i,preference in enumerate([True,0.625,'-0.1','1.01','nan']):
        payload={**action('revise_portfolio',{'selection':{**selection,'growth_ratio_ex_cash':preference}}),
                 'request_id':f'actions-growth-invalid-{i}'}
        assert (await client.post('/api/v1/wealth/actions',json=payload)).status_code==422
    assert len(calls)==4

@pytest.mark.asyncio
async def test_redemption_and_cancellation_preview_never_execute(store,http_store,monkeypatch):
    context = await setup_holding(store, monkeypatch)
    client,_,_=http_store
    req=action('preview_redemption',{'redemption':{'context_id':context,'input_mode':'market_value','market_value_fen':100000}},
               selection_context={'object_type':'positions','ids':['A1:MF001:1']})
    req['context_id'] = context
    reply=await client.post('/api/v1/wealth/actions',json=req)
    assert reply.status_code==200,reply.text
    dto=reply.json();assert dto['status']=='ok' and dto['data']['resolved_units']=='500.0000'
    again=await client.post('/api/v1/wealth/actions',json=req);assert again.json()==dto
    async with store() as db:
        assert await db.scalar(select(func.count()).select_from(WealthAuthorizationORM).where(WealthAuthorizationORM.status=='AWAITING_CONFIRMATION'))==1
        assert await db.scalar(select(func.count()).select_from(WealthUnitHoldORM))==0
        task=await db.scalar(select(WealthTaskORM));assert task.session_id==dto['session_id']
    auth=dto['data']['preview']['authorization_id']
    assert (await client.post(f'/api/v1/wealth/previews/{auth}/execute',json={})).status_code==403
    detail=await client.post('/api/v1/wealth/actions',json={**action('show_product_detail',{}),'request_id':'actions-position-detail','context_id':context,'selection_context':{'object_type':'positions','ids':['A1:MF001:1']}})
    assert detail.status_code==200 and detail.json()['data']['product_id']=='MF001'
    mismatch={**req,'request_id':'actions-mismatch','params':{'redemption':{**req['params']['redemption'],'position_key':'A2:MF001:1'}}}
    assert (await client.post('/api/v1/wealth/actions',json=mismatch)).status_code==409
    cancel=await client.post('/api/v1/wealth/actions',json={**action('preview_order_cancellation',{'operation_ids':['redemption-input-opening']}),'request_id':'actions-cancel-query','context_id':context})
    assert cancel.status_code==200 and cancel.json()['status']=='ok'
    assert cancel.json()['data']['items'][0]['eligibility']!='ALLOWED'
    returns=await client.post('/api/v1/wealth/actions',json={**action('show_wealth_returns',{'scope':'all','period':'day','anchor_date':'2026-10-12'}),'request_id':'actions-returns-0001','context_id':context})
    assert returns.status_code==200,returns.text


@pytest.mark.asyncio
async def test_multi_position_amount_clarifies_and_human_task_blocks(store,http_store,monkeypatch):
    from tests.integration.test_wealth_bank import command, authorize, quoted
    from backend.app.services.bank import wealth_service as bank
    context = await setup_holding(store, monkeypatch)
    async with store() as db:
        buy = await quoted(db, command('actions-second-holding', product='MF002', amount=100000))
        assert (await bank.accept_many(db, 'U1', [(buy, await authorize(db, buy))]))[0]['status'] == 'SETTLED'
    client,_,_=http_store
    payload=action('preview_redemption',{'redemption':{'context_id':context,'input_mode':'market_value','market_value_fen':100000}},
        selection_context={'object_type':'positions','ids':['A1:MF001:1','A1:MF002:1']})
    payload['context_id'] = context
    response=await client.post('/api/v1/wealth/actions',json=payload)
    assert response.status_code==200,response.text
    assert response.json()['status']=='clarify'
    assert len(response.json()['required_fields'][0]['options'])==2
    single={**payload,'request_id':'actions-single-0001','selection_context':{'object_type':'positions','ids':['A1:MF001:1']}}
    first=await client.post('/api/v1/wealth/actions',json=single)
    assert first.json()['status']=='ok',first.text
    async with store() as db:
        task=await db.scalar(select(WealthTaskORM));task.control_mode='HUMAN';await db.commit()
    blocked=await client.post('/api/v1/wealth/actions',json={**single,'request_id':'actions-human-0001'})
    assert blocked.json()['status']=='blocked' and blocked.json()['data']['code']=='TASK_CONTROL_BLOCKED'


@pytest.mark.asyncio
async def test_remote_quote_write_is_not_blocked_by_action_session(store,http_store):
    """A separate bank transaction must be able to persist a NAV during reads."""
    import asyncio
    from datetime import date
    from backend.app.models.wealth import WealthNavORM,WealthConversationORM
    client,_,app=http_store
    writes=[]
    async def handler(**kwargs):
        session_id=kwargs['db'].info['wealth_portfolio_action_session']
        async with store() as bank_db:
            session=await bank_db.get(WealthConversationORM,session_id)
            assert session and session.user_id=='U1'
            # Existing seeds contain trading days only; this past weekend row
            # is an isolated observation to exercise the real DB writer boundary.
            bank_db.add(WealthNavORM(nav_id='isolated-action-quote',version_id='MF002:1',
                nav_date=date(2026,9,27),price='1.01000000'))
            await asyncio.wait_for(bank_db.commit(),timeout=2)
            writes.append(session_id)
        return {'quote_write_committed':True}
    app.state.wealth_action_handlers={'plan_portfolio':handler}
    req={**action('plan_portfolio',{}),'request_id':'action-remote-write'}
    response=await client.post('/api/v1/wealth/actions',json=req)
    assert response.status_code==200,response.text
    result=response.json();assert result['data']['quote_write_committed'] is True
    assert len(writes)==1
    assert (await client.post('/api/v1/wealth/actions',json=req)).json()==result
    assert len(writes)==1

@pytest.mark.asyncio
async def test_session_version_rechecked_after_remote_reads(store,http_store):
    from backend.app.models.wealth import WealthConversationORM
    client,_,app=http_store
    first=(await client.post('/api/v1/wealth/actions',json=action())).json()
    async def changed(**kwargs):
        async with store() as concurrent:
            row=await concurrent.get(WealthConversationORM,first['session_id'])
            row.version+=1
            await concurrent.commit()
        return {'not_accepted_as_current':True}
    app.state.wealth_action_handlers={'plan_portfolio':changed}
    request={**action('plan_portfolio',{},session_id=first['session_id'],expected_session_version=first['session_version']),
             'request_id':'action-concurrent-session'}
    result=await client.post('/api/v1/wealth/actions',json=request)
    assert result.status_code==409,result.text
    assert result.json()['detail']['code']=='STALE_SESSION'
