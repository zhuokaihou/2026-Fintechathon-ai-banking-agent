from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from tests.integration.test_wealth_bank import store
from tests.integration.test_nova_wealth import conversation,context
from backend.app.models.wealth import WealthConversationORM,WealthOrderORM,WealthCashHoldORM
from backend.app.services.ai import wealth_agent as agent,execution_queue as queue,nova
from backend.app.schemas import wealth_agent as wealth_schemas
from backend.app.services.bank import nova_conversations as chats
from tests.support.wealth_bank import patch_wealth_bank


async def seed(db,selected=True):
    await conversation(db)
    products=[{'product_id':'P1','product_version':1,'name':'甲债券A'},{'product_id':'P2','product_version':1,'name':'乙债券A'}]
    db.add(WealthConversationORM(session_id='NW-holdings',user_id='U1',version=1,data={
        'nova_session_id':'NOVA-test-session','request_id':'old-read','context_id':'test','command':{'kind':'positions','products':[]},
        'closed':False,'view_context':{'selection_kind':'positions','visible_products':products,'selected_products':products if selected else []}}))
    await db.commit()
    return products


def fake(monkeypatch,products,held=True):
    monkeypatch.setattr(agent.llm,'generate_structured',AsyncMock(return_value=SimpleNamespace(data=wealth_schemas.IntentBatch(intents=[wealth_schemas.WealthIntent(kind='redeem',task_id='NW-holdings')]))))
    patch_wealth_bank(monkeypatch, lambda:SimpleNamespace(assets=AsyncMock(return_value={
        'context_id':'test','lots':[{'product_id':p['product_id'],'version_id':f"{p['product_id']}:1"} for p in products] if held else []}),
        call=AsyncMock(return_value=[{'product_id':p['product_id'],'version':1,'name':p['name']} for p in products])))


@pytest.mark.asyncio
async def test_redemption_is_subtask_of_focused_holdings_not_a_new_task(store,monkeypatch):
    async with store() as db:
        products=await seed(db);fake(monkeypatch,products)
        other=await chats.create(db,'U1')
        db.add(WealthConversationORM(session_id='NW-old-planning',user_id='U1',version=1,data={
            'nova_session_id':other['session_id'],'context_id':'test','command':{'kind':'planning','products':[]},'closed':False}))
        await db.commit()
        result=await agent.manage(wealth_schemas.EmptyArguments(),replace(context(db,'redeem-selected-one'),
            original_message='赎回已选持仓'))
        assert not result.get('error'),result
        assert len(result['wealth_cards'])==1
        card=result['wealth_cards'][0]
        assert card['task_id']=='NW-holdings' and card['origin_kind']=='positions'
        assert card['command']['kind']=='redeem' and card['command']['products']==products
        assert card['command']['redemption_value'] is None and not card['command']['auto_prepare']
        assert '已有相同' not in result['reply']
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==0
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM))==0


@pytest.mark.asyncio
async def test_new_model_plan_does_not_modify_existing_holdings_without_task_id(store,monkeypatch):
    async with store() as db:
        products=await seed(db);fake(monkeypatch,products)
        monkeypatch.setattr(agent.llm,'generate_structured',AsyncMock(return_value=SimpleNamespace(data=wealth_schemas.IntentBatch(intents=[wealth_schemas.WealthIntent(kind='planning')]))))
        result=await agent.manage(wealth_schemas.EmptyArguments(),replace(context(db),original_message='赎回已选持仓'))
        assert not result.get('error'),result
        assert (await db.get(WealthConversationORM,'NW-holdings')).data['command']['kind']=='positions'
        assert await db.scalar(select(func.count()).select_from(WealthConversationORM))==2


@pytest.mark.asyncio
@pytest.mark.parametrize('selected,held',[(False,True),(True,False)])
async def test_empty_or_stale_holdings_never_switch_to_other_task(store,monkeypatch,selected,held):
    async with store() as db:
        products=await seed(db,selected);fake(monkeypatch,products,held)
        ctx=replace(context(db),original_message='赎回这些')
        if selected:
            from backend.app.integrations.wealth_authorization import WealthPolicyError
            with pytest.raises(WealthPolicyError):await agent.manage(wealth_schemas.EmptyArguments(),ctx)
        else:
            result=await agent.manage(wealth_schemas.EmptyArguments(),ctx)
            assert '当前持仓卡勾选' in result['reply'] and result['wealth_cards'][0]['command']['kind']=='positions'
        assert await db.scalar(select(func.count()).select_from(WealthConversationORM))==1


