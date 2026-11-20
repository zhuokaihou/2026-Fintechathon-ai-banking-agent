"""Track current tasks and conversation references for NOVA."""
import json
from sqlalchemy import update
from ...models.nova_task_flow import NovaTaskFlowORM
from ...models.nova_conversation import NovaConversationORM
from ..bank import nova_conversations as chats

TITLES = {'planning':'理财规划','recommend':'目标产品推荐','purchase':'申购','positions':'查看持仓／赎回',
          'redeem':'赎回','assessment':'本人风险评估','clarify':'补充理财需求'}


async def load(ctx):
    owner = await ctx.db.get(NovaConversationORM,ctx.session_id)
    if not owner or owner.user_id != ctx.user_id:raise chats.ConversationError()
    row = await ctx.db.get(NovaTaskFlowORM,ctx.session_id,populate_existing=True)
    if row and row.user_id != ctx.user_id:raise chats.ConversationError()
    return row, json.loads(chats._decrypt(row.payload_ciphertext)) if row else {}


async def save(ctx,row,data):
    value=chats._encrypt(json.dumps(data,ensure_ascii=False))
    if row:
        version=row.version
        result=await ctx.db.execute(update(NovaTaskFlowORM).where(
            NovaTaskFlowORM.conversation_id==ctx.session_id,NovaTaskFlowORM.user_id==ctx.user_id,
            NovaTaskFlowORM.version==version).values(version=version+1,payload_ciphertext=value))
        if result.rowcount!=1:raise chats.ConversationError('当前操作已变化，请重新核对。',409)
    else:ctx.db.add(NovaTaskFlowORM(conversation_id=ctx.session_id,user_id=ctx.user_id,payload_ciphertext=value))
    await ctx.db.commit()


