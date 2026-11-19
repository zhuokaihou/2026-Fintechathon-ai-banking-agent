from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from tests.integration.test_wealth_bank import store
from tests.integration.test_nova_holdings_continuation import seed
from tests.integration.test_nova_wealth import context
from backend.app.services.ai import task_flow as flow,nova
from backend.app.models.wealth import WealthConversationORM
from backend.app.models.nova_task import NovaSessionORM
from backend.app.services.bank import nova_conversations as chats
from datetime import datetime,timezone,timedelta
from backend.app.domain.time import utc_now



def preview_call(operation_id):
    """统一任务卡为卡片操作生成确认信息后的工具结果。"""
    return {'name':'manage_task_card','result':{'changed':['生成确认信息'],
            'card':{'card_type':'card_operation','operation':{'operation_id':operation_id}}}}

@pytest.mark.asyncio
async def test_auto_focus_without_supplement_button_and_child_step(store):
    async with store() as db:
        await seed(db)
        ctx=await flow.focus(context(db))
        assert ctx.active_entry_type=='wealth' and ctx.active_entry_id=='NW-holdings'


@pytest.mark.asyncio
@pytest.mark.parametrize('action',['new','read','continue'])
async def test_router_distinguishes_new_read_and_continuation(store,monkeypatch,action):
    async with store() as db:
        await seed(db)
        ctx=await flow.focus(context(db))
        monkeypatch.setattr(nova,'get_mode',lambda:'model')
        monkeypatch.setattr(nova,'route_request',AsyncMock(return_value=nova.RequestRoute(
            mode='direct_react',domains=['wealth' if action!='read' else 'time'],has_dependencies=False,
            task_action=action,target_label='理财规划' if action=='new' else None)))
        tool=AsyncMock(return_value={'reply':'原任务补充','wealth_cards':[]})
        monkeypatch.setattr(nova,'execute_tool',tool)
        monkeypatch.setattr(nova.llm,'generate_with_tools',AsyncMock(return_value=SimpleNamespace(data={
            'role':'assistant','content':None,'tool_calls':[{'id':'call-one','type':'function','function':{
                'name':'manage_task_card','arguments':'{"action":"create","card_type":"wealth_planning"}'}}]})))
        # For read, return final structured response so no mutation can run.
        if action=='read':
            nova.llm.generate_with_tools.return_value=SimpleNamespace(data={'role':'assistant','content':'{}','tool_calls':[]})
        result=await nova._chat('另做规划' if action=='new' else '补充',[],context=ctx)
        if action=='new':
            assert tool.await_count==1 and tool.await_args.args[1].active_entry_id is None
        elif action=='continue':assert tool.await_count==1
        else:assert tool.await_count==0
        assert not (await db.get(WealthConversationORM,'NW-holdings')).data.get('closed')


@pytest.mark.asyncio
async def test_card_preview_can_be_continued(store):
    from backend.app.models.card import CardOperationORM
    from tests.integration.test_nova_wealth import conversation
    async with store() as db:
        await conversation(db)
        op=CardOperationORM(operation_id='card-preview',user_id='U1',action='card_set_transaction_limits',
            card_id='card-one',params={},preview={},param_digest='original',permission_level='yellow',
            status='AWAITING_CONFIRMATION',expires_at=datetime.now(timezone.utc)+timedelta(minutes=5))
        db.add(op);await db.commit()
        ctx=context(db)
        await flow.observe(ctx,{'tool_calls':[preview_call(op.operation_id)]})
        focused=await flow.focus(ctx)
        assert focused.page.cards.selected_card_id=='card-one'



@pytest.mark.asyncio
async def test_multiple_legacy_tasks_require_model_clarification(store):
    async with store() as db:
        await seed(db)
        db.add(WealthConversationORM(session_id='NW-other',user_id='U1',version=1,data={
            'nova_session_id':'NOVA-test-session','command':{'kind':'planning'},'closed':False}))
        await db.commit();ctx=context(db)
        assert (await flow.active(ctx))['type']=='ambiguous'
        assert (await flow.focus(ctx)).active_entry_id is None


@pytest.mark.asyncio
async def test_transfer_submodel_new_intent_keeps_existing_draft(store):
    from tests.integration.test_nova_wealth import conversation
    from backend.app.services.ai.transfer_manager import process_message
    from backend.app.services.ai.nlu import TransferTurnExtraction,TransferTaskExtraction
    async with store() as db:
        await conversation(db)
        db.add(NovaSessionORM(session_id='NOVA-test-session',user_id='U1',version=1,state={
            'tasks':[{'chat_task_id':'one','status':'COLLECTING','slots':{'recipient':'李四'},
                'missing_fields':['amount'],'candidates':[]}]}))
        await db.commit()
        ctx=replace(context(db),original_message='另给王五转200元')
        nlu=SimpleNamespace(mode='model',extract_tasks=AsyncMock(return_value=TransferTurnExtraction(tasks=[
            TransferTaskExtraction(intent='transfer',task_action='create',recipient='王五',amount_text='200元')])))
        result=await process_message(db,None,nlu,user_id='U1',message=ctx.original_message,request_id=ctx.request_id,
            session_id=ctx.session_id,session_version=1,context=ctx)
        row=await db.get(NovaSessionORM,ctx.session_id)
        assert row.version==2 and len(row.state['tasks'])==2
        assert row.state['tasks'][0]['status']=='COLLECTING'


@pytest.mark.asyncio
async def test_replacing_card_preview_invalidates_previous_and_keeps_manual_confirmation(store):
    from backend.app.models.card import CardOperationORM
    from tests.integration.test_nova_wealth import conversation
    async with store() as db:
        await conversation(db);ctx=context(db)
        for key in ['original','updated']:
            db.add(CardOperationORM(operation_id=key,user_id='U1',action='card_set_transaction_limits',
                params={},preview={},param_digest=key,permission_level='red',status='AWAITING_CONFIRMATION',
                expires_at=utc_now()+timedelta(minutes=5)))
        await db.commit()
        def result(key):return {'tool_calls':[preview_call(key)]}
        await flow.observe(ctx,result('original'));await flow.observe(ctx,result('updated'))
        assert (await db.get(CardOperationORM,'original')).status=='CANCELLED'
        updated=await db.get(CardOperationORM,'updated')
        assert updated.status=='AWAITING_CONFIRMATION' and updated.confirmed_at is None


@pytest.mark.asyncio
async def test_deleting_chat_removes_task_flow_cache(store):
    from backend.app.models.nova_task_flow import NovaTaskFlowORM
    async with store() as db:
        await seed(db);ctx=context(db)
        await flow.save(ctx,None,{'active':{'type':'wealth','id':'NW-holdings'}})
        await chats.remove(db,ctx.user_id,ctx.session_id)
        assert await db.get(NovaTaskFlowORM,ctx.session_id) is None
