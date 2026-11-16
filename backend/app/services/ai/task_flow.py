"""Track current tasks and conversation references for NOVA."""
import json
from dataclasses import replace
from sqlalchemy import select, update
from ...models.nova_task_flow import NovaTaskFlowORM
from ...models.nova_conversation import NovaConversationORM
from ...models.wealth import WealthConversationORM
from ...models.nova_task import NovaSessionORM
from ...models.card import CardOperationORM
from ..bank import nova_conversations as chats
from ...domain.time import utc_now
from ...integrations.card_authorization import aware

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


async def active(ctx):
    """Resolve references against owned server records, never a model task id."""
    row,data=await load(ctx)
    from .task_presentation import inventory
    inventory_items = await inventory(ctx)
    items = [item for item in inventory_items if not item['finished'] and not item['released']]
    generic = [item for item in items if item['type'] not in {'wealth', 'transfer'}]
    if generic:
        if len(items) > 1:
            return {'type': 'ambiguous', 'id': '', 'label': '多个未结束任务'}
        item = generic[0]
        session = await ctx.db.get(NovaSessionORM, ctx.session_id, populate_existing=True)
        draft=data.get('input_drafts',{}).get(item['key'],{})
        draft={key:value for key,value in draft.items() if key not in {'phone','card'}}
        return {'type': item['type'], 'id': item['id'], 'label': item['label'],
                'entry': True, 'version': session.version if session else 0,
                'status':item.get('status'),'card_id':item.get('card_id'),'request_id':item.get('request_id'),
                'unsubmitted_form':draft}
    saved=data.get('active') or {}
    wealth=saved.get('id') if saved.get('type')=='wealth' else None
    transfer=saved.get('id') if not wealth and saved.get('type')=='transfer' else None
    cards=(await ctx.db.scalars(select(WealthConversationORM).where(WealthConversationORM.user_id==ctx.user_id,
        WealthConversationORM.session_id.like('NW%')))).all()
    finished_wealth={item['id'] for item in inventory_items if item['type']=='wealth' and item['finished']}
    cards=[c for c in cards if c.data.get('nova_session_id')==ctx.session_id and not c.data.get('closed')
           and c.session_id not in finished_wealth
           and 'wealth:'+c.session_id not in data.get('released', {})
           and c.data.get('command',{}).get('kind') in TITLES]
    transfers=await ctx.db.get(NovaSessionORM,ctx.session_id,populate_existing=True)
    transfer_tasks=transfers.state.get('tasks',[]) if transfers and transfers.user_id==ctx.user_id else []
    if transfer_tasks:
        from .nova_session_view import get_session
        fresh=await get_session(ctx.db,ctx.user_id,ctx.session_id)
        statuses={t['chat_task_id']:t['status'] for t in fresh['transfer_tasks']}
        scheduled_confirmed={t['chat_task_id'] for t in fresh['transfer_tasks']
            if t.get('task') and t['task'].get('phase')=='WAITING_EXECUTION'
            and t['task'].get('scheduled_at')}
        transfer_tasks=[{**t,'status':statuses.get(t['chat_task_id'],t['status'])} for t in transfer_tasks
               if t['chat_task_id'] not in scheduled_confirmed]
    transfer_tasks=[t for t in transfer_tasks if t.get('status') not in {'SUCCEEDED','CANCELLED','FAILED'}
           and 'transfer:'+t['chat_task_id'] not in data.get('released', {})]
    if not wealth and not transfer and not saved:
        if len(cards)+len(transfer_tasks)==1:
            wealth=cards[0].session_id if cards else None
            transfer=transfer_tasks[0]['chat_task_id'] if transfer_tasks else None
        elif len(cards)+len(transfer_tasks)>1:
            return {'type':'ambiguous','id':'','label':'多个未结束任务'}
    if wealth:
        c=next((c for c in cards if c.session_id==wealth),None)
        if c and c.data.get('execution_plan_id'):
            from .execution_queue import wealth_state
            if await wealth_state(ctx,wealth,'settled')=='completed':return None
        if c:
            from .wealth_steps import effective_kind
            kind=effective_kind(c.data)
            return {'type':'wealth','id':wealth,'version':c.version,'label':TITLES[kind],
                     'kind':kind}
    if transfer:
        t=next((t for t in transfer_tasks if t['chat_task_id']==transfer),None)
        if t:return {'type':'transfer','id':transfer,'version':transfers.version,
                     'label':'转账：'+str(t.get('slots',{}).get('recipient') or t.get('recipient') or '待补充收款人')}
    if saved.get('type')=='card':
        operation=await ctx.db.get(CardOperationORM,saved['id'],populate_existing=True)
        if operation and operation.user_id==ctx.user_id and operation.status in {'AWAITING_CONFIRMATION','AWAITING_MFA','AUTHORIZED'} and aware(operation.expires_at)>utc_now():
            from ..card_operations import ACTION_LABELS
            return {'type':'card','id':operation.operation_id,'status':operation.status,'label':ACTION_LABELS[operation.action]}
    return None


async def focus(ctx):
    if not ctx or not ctx.session_id or ctx.execution_step:return ctx
    current=await active(ctx)
    if not current:
        return replace(ctx, active_entry_type=None,active_entry_id=None)
    if current['type']=='ambiguous':return ctx
    if current.get('entry'):
        if current['type']=='card' and current.get('card_id'):
            from ...schemas.nova import CardContext
            return replace(ctx,active_entry_type=current['type'],active_entry_id=current['id'],
                page=ctx.page.model_copy(update={'cards':CardContext(selected_card_id=current['card_id'])}))
        return replace(ctx,active_entry_type=current['type'],active_entry_id=current['id'])
    if current['type']=='wealth':
        return replace(ctx,active_entry_type='wealth',active_entry_id=current['id'])
    if current['type']=='card':
        from ...schemas.nova import CardContext
        operation=await ctx.db.get(CardOperationORM,current['id'])
        return replace(ctx,page=ctx.page.model_copy(update={'cards':CardContext(selected_card_id=operation.card_id)}))
    return replace(ctx,active_entry_type='transfer',active_entry_id=current['id'])


def reply(text):
    return {'reply':text,'mode':'model','tool_calls':[], '_execution_grounded':True}


async def observe(ctx,result):
    if not ctx or not ctx.session_id or ctx.execution_step:return
    found=[]
    for c in result.get('wealth_cards',[]):
        if c.get('request_id')==ctx.request_id and not c.get('closed') and not c.get('parent_task_id') and c.get('command',{}).get('kind') in TITLES:
            found.append({'type':'wealth','id':c['task_id']})
    for t in result.get('transfer_tasks',[]):
        continuing=t.get('chat_task_id')==ctx.active_entry_id and any(
            t['name']=='manage_transfer_task' and not t.get('result',{}).get('error') for t in result.get('tool_calls',[]))
        if (t.get('origin_request_id')==ctx.request_id or continuing) and t.get('status') not in {'CANCELLED','SUCCEEDED','FAILED'}:
            found.append({'type':'transfer','id':t['chat_task_id']})
    for tool in result.get('tool_calls',[]):
        if tool['name']=='preview_card_operation' and not tool.get('result',{}).get('error'):
            key=tool['result'].get('data',{}).get('operation_id')
            if key:found.append({'type':'card','id':key})
    if len(found)==1:
        row,data=await load(ctx)
        previous=data.get('active',{})
        if previous.get('type')==found[0]['type']=='card' and previous['id']!=found[0]['id']:
            from ...integrations.card_authorization import cancel
            old=await ctx.db.get(CardOperationORM,previous['id'],with_for_update=True,populate_existing=True)
            if old and old.user_id==ctx.user_id:
                if old.status=='AWAITING_CONFIRMATION' and aware(old.expires_at)>utc_now():cancel(ctx.db,old)
                elif old.status in {'AWAITING_MFA','AUTHORIZED'}:
                    new=await ctx.db.get(CardOperationORM,found[0]['id'],populate_existing=True)
                    cancel(ctx.db,new)
                    result.update(reply='原卡片操作已确认，本次新预览已取消。请保留原操作号核对结果。')
                    for tool in result.get('tool_calls',[]):
                        if tool['name']=='preview_card_operation':
                            tool['result'].update(error='TASK_WRITE_BLOCKED',message=result['reply'])
                    await ctx.db.commit()
                    return
        data['active']=found[0];await save(ctx,row,data)
