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
from ...domain.wealth_card_form import form_options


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
    result = [view(row) for row in rows if row.data.get('nova_session_id') == session]
    for card in result:
        if card.get('execution_plan_id'):
            card['execution_submitted'] = await execution_submitted(db, user, card)
        if card.get('action_session_id'):
            # 前端后续步骤（核对、准备交易）沿用卡片的银行动作会话，需要它的当前版本。
            session_row = await db.get(WealthConversationORM, card['action_session_id'])
            if session_row is not None and session_row.user_id == user:
                card['action_session'] = {'session_id': session_row.session_id, 'version': session_row.version}
        if card.get('command', {}).get('kind') == 'planning':
            from .wealth_form import card_extras
            card['form_extras'] = card_extras(card)
        # 卡上下拉框的可选项与模型读卡时 options 中的相同（唯一定义在 domain.wealth_card_form）。
        card['form_options'] = form_options(card.get('command', {}).get('kind'))
    return result


async def execution_submitted(db, user, data):
    """交易方案是否已有任何一笔离开待确认（已提交、成交或待核实）；此后不能再修改方案或回退。
    与 assert_reversible 的判断一致，卡片据此不再提供“修改未提交方案”。"""
    if data.get('committed_stage_ids'):
        return True
    plan = await db.get(WealthPlanORM, data['execution_plan_id'])
    if plan is None or plan.user_id != user:
        return False
    return plan.status != 'AWAITING_CONFIRMATION' or any(
        item['status'] != 'AWAITING_CONFIRMATION' for item in plan.data.get('items', []))


async def task_records(context) -> list[dict]:
    """Project wealth cards into the common conversation task shape."""
    from .wealth_steps import sequence
    from .execution_queue import wealth_state
    from .task_cards.wealth import _candidates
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
        stage = next((item for item in sequence(card['command']['kind']) if item not in completed_stages), 'trade')
        records.append({'id': card['task_id'], 'type': 'wealth',
                        'status': 'PAUSED' if card.get('paused') else 'COMPLETED' if completed else 'OPEN',
                        'completed': completed,
                        'description': {'kind': card['command']['kind'],
                                        'stage': stage,
                                        'completed_stages': completed_stages,
                                        # 与卡片视图一致：一张候选卡片一项，带 candidate_index、bucket_index 与可切换份额。
                                        'visible_products': _candidates(view_context.get('visible_products') or [],
                                                                        view_context.get('selected_products') or [])[:60],
                                        'selection_hint': view_context.get('selection_hint'),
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
    # 旧版卡片曾在视图里记录“同卡切换流程”，现已改为两张独立卡；不再下发，前端也就不会把它回写到视图接口。
    if isinstance(data.get('view_context'), dict):
        for key in ('workflow', 'workflow_request_id'):
            data['view_context'].pop(key, None)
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
    if state.switch_to:
        await switch_workflow(db,user,row,data,state.switch_to)
        await db.commit()
        return await cards(db,user,session)
    if state.reset_draft:
        await propose_backtrack(db,user,row,'match' if data['command']['kind']!='redeem' else 'holdings')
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


# 整体规划与目标产品推荐是两张独立的卡，步骤互不相同。本人改变办理方式时关闭当前卡、新开另一种卡，
# 不在同一张卡上切换流程；模型对应的做法是 cancel 当前卡后 create 另一种 card_type。
SWITCH_FROM = {'planning': {'recommend', 'purchase', 'clarify'}, 'recommend': {'planning'}}


@audited("wealth")
async def switch_workflow(db, user, row, data, target):
    import hashlib
    from ...schemas.wealth_agent import WealthIntent
    if data['command']['kind'] not in SWITCH_FROM[target] or data.get('parent_task_id'):
        reject('这张卡不能改为该办理方式')
    if data.get('execution_plan_id'):
        reject('已有交易方案，不能改为其他办理方式；如需重新办理请先放弃草稿')
    if data.get('pending_backtrack'):
        reject('请先在卡片确认或取消待处理的回退')
    new_id = 'NW' + hashlib.sha256(f'{user}:{data["nova_session_id"]}:switch:{row.session_id}:{row.version}'.encode()).hexdigest()[:40]
    command = WealthIntent(kind=target).model_dump(mode='json')
    command.update(products=[], auto_prepare=False)
    row.data = {**data, 'closed': True, 'switched_to': new_id}
    row.version += 1
    # 新卡沿用原卡的 request_id，在聊天中显示在原卡所在的回复下。
    db.add(WealthConversationORM(session_id=new_id, user_id=user, version=1, data={
        'nova_session_id': data['nova_session_id'], 'request_id': data.get('request_id'),
        'context_id': data.get('context_id'), 'command': command, 'closed': False,
        'switched_from': row.session_id}))
    await db.flush()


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
    kind=row.data['command']['kind']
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
