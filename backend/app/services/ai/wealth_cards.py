"""NOVA 理财任务卡：归属校验、卡片读取与状态保存、回退提议、草稿放弃与续接。"""
from ..audit.spans import audited
from copy import deepcopy
from sqlalchemy import select
from sqlalchemy import update
from ...models.wealth import WealthConversationORM
from ...models.wealth import WealthPlanORM
from ...models.nova_conversation import NovaConversationORM
from ...integrations.wealth_authorization import WealthPolicyError
from ...integrations.wealth_authorization import lock_profile
from . import wealth_steps


def reject(message, code='WEALTH_AGENT_CONFLICT', status=409):
    raise WealthPolicyError(message, code, status)


async def owner(db, user, session):
    row = await db.get(NovaConversationORM, session)
    if row is None or row.user_id != user:
        reject('理财对话不存在', 'NOT_FOUND', 404)


async def cards(db, user, session):
    await owner(db, user, session)
    rows = (await db.scalars(select(WealthConversationORM).where(
        WealthConversationORM.user_id == user,
        WealthConversationORM.session_id.like('NW%')))).all()
    return [view(row) for row in rows if row.data.get('nova_session_id') == session]


async def task_records(context) -> list[dict]:
    """Project wealth cards into the common conversation task shape."""
    from .wealth_steps import sequence, effective_kind
    from .execution_queue import wealth_state
    current = await cards(context.db, context.user_id, context.session_id)
    active_kinds = {'planning', 'recommend', 'purchase', 'positions', 'redeem', 'assessment', 'clarify'}
    records = []
    for card in current:
        if card.get('parent_task_id') or (card.get('command') or {}).get('kind') not in active_kinds:
            continue
        completed = bool(card.get('closed'))
        if not completed and (card.get('execution_plan_id') or card['command']['kind'] == 'assessment'):
            completed = await wealth_state(context, card['task_id'], 'settled') == 'completed'
        view_context = card.get('view_context') or {}
        completed_stages = view_context.get('completed_stages', [])
        stage = next((item for item in sequence(effective_kind(card)) if item not in completed_stages), 'trade')
        records.append({'id': card['task_id'], 'type': 'wealth',
                        'status': 'PAUSED' if card.get('paused') else 'COMPLETED' if completed else 'OPEN',
                        'completed': completed,
                        'description': {'kind': card['command']['kind'],
                                        'stage': stage,
                                        'completed_stages': completed_stages,
                                        'visible_products': view_context.get('visible_products', [])[:60],
                                        'selected_products': view_context.get('selected_products', [])[:160],
                                        'cash_field': view_context.get('cash_field'),
                                        'cash_yuan': view_context.get('cash_yuan'),
                                        'amounts_yuan': view_context.get('amounts_yuan', {}),
                                        'risk_answered_questions': list((view_context.get('risk_answers') or {}).keys()),
                                        'assessment_pending': bool(card.get('assessment_pending')),
                                        'paused': bool(card.get('paused'))}})
    return records


async def require_card(db, user, task_id):
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    if not row or row.user_id != user or not row.data.get('nova_session_id'):
        reject('理财任务不存在', 'NOT_FOUND', 404)
    await owner(db, user, row.data['nova_session_id'])
    if row.data.get('closed'):
        reject('草稿已放弃，请重新描述需求')
    if row.data.get('paused'):
        reject('理财任务已暂停，请先恢复并重新核对', 'TASK_WRITE_BLOCKED')
    return row


async def link_plan(db, user, task_id, plan_id):
    if not task_id or not plan_id:
        return
    row = await require_card(db, user, task_id)
    plan = await db.get(WealthPlanORM, plan_id)
    if not plan or plan.user_id != user:
        reject('交易方案不属于本人', 'NOT_FOUND', 404)
    if plan.data.get('context_id') != row.data.get('context_id'):
        reject('理财卡片与交易资金范围不一致', 'STALE_CONTEXT')
    if row.data.get('execution_plan_id') == plan_id:
        return
    row.data = {**row.data, 'execution_plan_id':plan_id}
    row.version += 1
    await db.commit()


def view(row):
    data = deepcopy(row.data)
    command = data.get('command')
    if isinstance(command, dict):
        for key in ('name_query_quote', 'cash_quote', 'amount_quotes', 'redemption_quote', 'advance_quote'):
            command.pop(key, None)
    return dict(task_id=row.session_id, version=row.version, **data)


@audited("wealth")
async def save_state(db, user, session, task_id, version, state):
    await lock_profile(db,user)
    await owner(db, user, session)
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    if not row or row.user_id != user or row.data.get('nova_session_id') != session:
        reject('理财任务不存在', 'NOT_FOUND', 404)
    if state.execution_plan_id and state.execution_plan_id == row.data.get('execution_plan_id') and not state.closed and state.paused is None:
        return await cards(db, user, session)
    if row.version != version:
        reject('理财任务已更新，请重新读取', 'STALE_WEALTH_CARD')
    data = deepcopy(row.data)
    if data.get('closed'):
        reject('草稿已放弃，请重新描述需求')
    if state.backtrack_stage:
        await propose_backtrack(db,user,row,state.backtrack_stage)
        await db.commit()
        return await cards(db,user,session)
    if state.backtrack_token:
        pending=data.get('pending_backtrack')
        if not pending or pending['token']!=state.backtrack_token:
            reject('回退请求已变化，请重新核对','STALE_WEALTH_CARD')
        if state.accept_backtrack:
            await assert_reversible(db,user,data)
            await discard_prepared(db,user,data.get('execution_plan_id'))
            row.data=wealth_steps.reset_data(data,pending['stage'],pending.get('command'))
        else:
            data.pop('pending_backtrack',None)
            row.data=data
        row.version+=1
        await db.commit()
        return await cards(db,user,session)
    if state.reset_draft:
        await propose_backtrack(db,user,row,'match' if data['command']['kind']!='redeem' else 'redemption_input')
        await db.commit()
        return await cards(db,user,session)
    # Only references and non-authorizing display inputs. Never accept proof/consent.
    if state.execution_plan_id:
        plan = await db.get(WealthPlanORM, state.execution_plan_id)
        if not plan or plan.user_id != user:
            reject('交易方案不属于本人', 'NOT_FOUND', 404)
        data['execution_plan_id'] = plan.plan_id
    if state.closed:
        if data.get('execution_plan_id'):
            reject('已有交易方案，请保留原号查询；可暂停后续步骤')
        data['closed'] = True
    if state.paused is not None:
        from uuid import uuid4
        from ...models.wealth import WealthTaskORM
        from ..orchestration.wealth import tasks as wealth_tasks
        plan_id=data.get('execution_plan_id')
        if plan_id:
            tasks=(await db.scalars(select(WealthTaskORM).where(WealthTaskORM.user_id==user,
                WealthTaskORM.status.not_in(wealth_tasks.TERMINAL)))).all()
            for task in tasks:
                if task.data.get('plan_id')==plan_id or task.session_id==plan_id:
                    await wealth_tasks.control(db,user,task.task_id,'pause' if state.paused else 'resume',
                        {'request_id':uuid4().hex,'expected_version':task.version,'reason':'本人在NOVA控制理财后续步骤'})
        data['paused']=state.paused
    result = await db.execute(update(WealthConversationORM).where(
        WealthConversationORM.session_id == task_id,
        WealthConversationORM.version == version).values(data=data, version=version+1))
    if result.rowcount != 1:
        reject('理财任务已更新，请重新读取', 'STALE_WEALTH_CARD')
    await db.commit()
    return await cards(db, user, session)


async def assert_reversible(db,user,data):
    plan_ids=[*data.get('committed_stage_ids',[]),data.get('execution_plan_id')]
    # Older cards may not carry the new barrier list. The original SELL keeps
    # the idempotent continuation response, which also proves the BUY ancestry.
    if data.get('execution_plan_id'):
        parents=await db.scalars(select(WealthPlanORM).where(WealthPlanORM.user_id==user,
            WealthPlanORM.data['incremental_continuation']['prepared']['execution_plan_id'].as_string()==data['execution_plan_id']))
        plan_ids.extend(p.plan_id for p in parents)
    for plan_id in plan_ids:
        if not plan_id:continue
        plan=await db.get(WealthPlanORM,plan_id,populate_existing=True)
        if not plan or plan.user_id!=user:reject('交易方案不存在','NOT_FOUND',404)
        if plan.status!='AWAITING_CONFIRMATION' or any(i['status']!='AWAITING_CONFIRMATION' for i in plan.data.get('items',[])):
            reject('已有成交、到账或待核实结果，不能回退或改写此前步骤。请保留原号核对；需要新的调整请新建任务。','RECONCILIATION_REQUIRED')


@audited("wealth")
async def propose_backtrack(db,user,row,stage,command=None):
    from uuid import uuid4
    await assert_reversible(db,user,row.data)
    kind=wealth_steps.effective_kind(row.data)
    if stage=='candidates' and kind in {'recommend','purchase'} and not row.data['command'].get('category') and not row.data['command'].get('name_query'):
        stage='match'
    if stage=='trade':stage='allocation' if kind=='planning' else 'redemption_input' if kind=='redeem' else 'purchase_review'
    if stage=='details' and kind=='planning':stage='allocation'
    try:invalid=wealth_steps.affected(kind,stage)
    except ValueError:reject('当前任务没有这个步骤')
    row.data={**row.data,'pending_backtrack':{'token':uuid4().hex,'stage':stage,
        'label':wealth_steps.LABELS[stage],'invalidated':invalid,'command':command}}
    row.version+=1


async def discard_prepared(db,user,plan_id):
    """Invalidate only entirely unsubmitted plans. Never cancel bank effects."""
    if not plan_id:return
    from uuid import uuid4
    from ...models.wealth import WealthAuthorizationORM,WealthTaskORM
    from ..orchestration.wealth import tasks as wealth_tasks
    await lock_profile(db,user)
    plan=await db.get(WealthPlanORM,plan_id,populate_existing=True)
    if not plan or plan.user_id!=user:
        reject('交易方案不存在','NOT_FOUND',404)
    if plan.status!='AWAITING_CONFIRMATION' or any(i['status']!='AWAITING_CONFIRMATION' for i in plan.data.get('items',[])):
        reject('已提交或未知结果须按原号核对，不能修改后重下','RECONCILIATION_REQUIRED')
    operations=[i['command']['operation_id'] for i in plan.data.get('items',[])]
    authorizations=(await db.scalars(select(WealthAuthorizationORM).where(
        WealthAuthorizationORM.user_id==user,WealthAuthorizationORM.operation_id.in_(operations)))).all()
    if any(a.status=='CONSUMED' for a in authorizations):
        reject('已有银行受理结果，请按原号核对','RECONCILIATION_REQUIRED')
    for a in authorizations:
        if a.status in {'AWAITING_CONFIRMATION','AWAITING_MFA','VALID'}:a.status='EXPIRED'
    plan.status='CANCELLED'
    await db.flush()
    tasks=(await db.scalars(select(WealthTaskORM).where(WealthTaskORM.user_id==user,
        WealthTaskORM.status.not_in(wealth_tasks.TERMINAL)))).all()
    for task in tasks:
        if task.data.get('plan_id')==plan_id or task.session_id==plan_id:
            await wealth_tasks.control(db,user,task.task_id,'cancel',{'request_id':uuid4().hex,
                'expected_version':task.version,'reason':'本人修改NOVA未提交方案，旧确认及验证失效'})


async def link_continuation(db,user,previous,next_id):
    if not next_id:return
    rows=(await db.scalars(select(WealthConversationORM).where(
        WealthConversationORM.user_id==user,WealthConversationORM.session_id.like('NW%')))).all()
    for row in rows:
        if row.data.get('nova_session_id') and row.data.get('execution_plan_id')==previous and not row.data.get('closed'):
            row.data={**row.data,'committed_stage_ids':list(dict.fromkeys([*row.data.get('committed_stage_ids',[]),previous]))}
            await db.flush()
            await link_plan(db,user,row.session_id,next_id)


async def continuation_allowed(db,user,plan_id):
    rows=(await db.scalars(select(WealthConversationORM).where(
        WealthConversationORM.user_id==user,WealthConversationORM.session_id.like('NW%')))).all()
    if any(r.data.get('execution_plan_id')==plan_id and (r.data.get('paused') or r.data.get('closed')) for r in rows):
        reject('NOVA理财后续步骤已暂停，已到账资金保留为现金', 'TASK_WRITE_BLOCKED')
