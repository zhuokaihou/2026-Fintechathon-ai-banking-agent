"""Serial queue: real persisted states, isolated SQLite/PostgreSQL; no live bank."""
from dataclasses import replace
from unittest.mock import AsyncMock
import asyncio
import pytest
from sqlalchemy import select,func
from backend.app.models.wealth import WealthConversationORM,WealthPlanORM,WealthOrderORM,WealthCashHoldORM
from backend.app.models.nova_execution import NovaExecutionORM
from backend.app.services.ai import execution_queue as queue,nova
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.schemas.nova import PageContext
from backend.app.services.bank import nova_conversations as chats
from tests.integration.test_wealth_bank import store,http_store
from tests.support.wealth_bank import patch_wealth_bank


def plan(first='申购B017，100元',second='查看我的持仓',completion='settled'):
    return {'execution_mode':'sequential','goals':[
        {'goal_id':'buy','objective':first,'depends_on':[],
         'completion_condition':'成功','completion':completion},
        {'goal_id':'read','objective':second,'depends_on':['buy'],
         'completion_condition':'查询完成','completion':'result'}]}


async def setup(db,message):
    chat=await chats.create(db,'U1')
    return ToolContext('U1',db,PageContext(page='wealth'),original_message=message,
                       session_id=chat['session_id'],request_id='queue-start-request')


async def fake_buy(context,kind='purchase',status='AWAITING_CONFIRMATION'):
    db=context.db
    db.add(WealthPlanORM(plan_id='plan-one',user_id='U1',status=status,data={'stage':'BUY'}))
    data={'nova_session_id':context.session_id,'request_id':context.request_id,'command':{'kind':kind},
          'closed':False,'execution_plan_id':'plan-one'}
    db.add(WealthConversationORM(session_id='NW-first',user_id='U1',version=1,data=data))
    await db.commit()
    return {'reply':'请在卡片确认与MFA','mode':'model','tool_calls':[{'name':'plan_wealth','result':{'reply':'请核对'}}],
            'wealth_cards':[{'task_id':'NW-first',**data}]}


def read_reply(name='get_financial_overview'):
    return {'reply':'查询完成','mode':'model','tool_calls':[{'name':name,'result':{'data':{'ok':True}}}]}


@pytest.mark.asyncio
async def test_serial_name_normalization_and_clarification_can_be_filled_without_new_task(store,monkeypatch):
    from types import SimpleNamespace
    from backend.app.services.ai import wealth_agent as agent
    from backend.app.schemas import wealth_agent as wealth_schemas
    async with store() as db:
        ctx=await setup(db,'申购模拟远山·现金快取01，100元')
        from tests.integration.test_nova_wealth import add_assessment
        add_assessment(db);await db.commit()
        patch_wealth_bank(monkeypatch, lambda:SimpleNamespace(
            assets=AsyncMock(return_value={'context_id':'test'}),call=AsyncMock(return_value=[
                {'product_id':'B017','version':1,'name':'模拟远山·现金快取01'}])))
        result=await agent.manage(wealth_schemas.WealthPlanningArguments(
            kind='purchase',product_queries=['模拟远山现金快取01'],amounts_yuan=['100']),
            replace(ctx,execution_step=True))
        assert not result.get('error'),result
        card=result['wealth_cards'][0]
        assert card['command']['kind']=='purchase' and card['command']['products'][0]['product_id']=='B017'
        row=await db.get(WealthConversationORM,card['task_id'])
        row.data={**row.data,'command':{**row.data['command'],'kind':'clarify','products':[]},
                  'view_context':{'visible_products':[],'selected_products':[],'completed_stages':[]}};await db.commit()
        result=await agent.manage(wealth_schemas.WealthPlanningArguments(kind='purchase',
            product_queries=['B017'],amounts_yuan=['100']),replace(ctx,original_message='产品是B017，100元',
            request_id='clarification-request',serial_focus_only=True,
            active_entry_type='wealth',active_entry_id=card['task_id']))
        assert len(result['wealth_cards'])==1 and result['wealth_cards'][0]['task_id']==card['task_id']
        assert result['wealth_cards'][0]['command']['kind']=='purchase'
