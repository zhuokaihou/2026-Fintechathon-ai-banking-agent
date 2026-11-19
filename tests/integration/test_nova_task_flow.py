from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from tests.integration.test_wealth_bank import store
from tests.integration.test_nova_holdings_continuation import seed
from tests.integration.test_nova_wealth import context
from backend.app.services.ai import task_flow as flow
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
async def test_deleting_chat_removes_task_flow_cache(store):
    from backend.app.models.nova_task_flow import NovaTaskFlowORM
    async with store() as db:
        await seed(db);ctx=context(db)
        await flow.save(ctx,None,{'active':{'type':'wealth','id':'NW-holdings'}})
        await chats.remove(db,ctx.user_id,ctx.session_id)
        assert await db.get(NovaTaskFlowORM,ctx.session_id) is None
