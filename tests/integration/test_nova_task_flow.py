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
async def test_deleting_chat_removes_task_flow_cache(store):
    from backend.app.models.nova_task_flow import NovaTaskFlowORM
    async with store() as db:
        await seed(db);ctx=context(db)
        await flow.save(ctx,None,{'active':{'type':'wealth','id':'NW-holdings'}})
        await chats.remove(db,ctx.user_id,ctx.session_id)
        assert await db.get(NovaTaskFlowORM,ctx.session_id) is None
