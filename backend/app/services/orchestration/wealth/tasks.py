"""理财任务图、控制请求、生命周期与调度。

由原 orchestration 下的 wealth_task.py, wealth_lifecycle.py, wealth_requirement_task.py, wealth_task_worker.py, wealth_subtask.py, wealth_actions.py 合并而来。
"""
from ...audit.spans import audited
import hashlib
import json
import os
from uuid import uuid4
from sqlalchemy import select, update
from ....domain.time import utc_now, utc_iso
from ....domain.wealth_task import validate_graph
from ....models.wealth import WealthTaskORM as Task, WealthTaskNodeORM as Node, WealthTaskControlORM as Control, WealthAuthorizationORM as Authorization, WealthPlanORM
from ....integrations.wealth_authorization import lock_profile, WealthPolicyError


TERMINAL = {'COMPLETED', 'PARTIAL_COMPLETED', 'CANCELLED', 'FAILED'}


def current_workspace_task(task):
    """Historical execution recovery does not lock a new manual workspace."""
    return not task.data.get('workspace_detached')


async def _nova_protected_plans(db, user_id, context_id):
    """NOVA 对话仍在使用的执行计划及其操作号；工作区重置不能动它们。"""
    # Browser bootstrap resets the manual workbench. NOVA conversations have
    # their own explicit close/delete lifecycle and must survive that reset.
    # Derive this exception solely from owned persisted links, never a client
    # preserve flag or a claimed plan ID.
    from ....models.wealth import WealthConversationORM
    from ....models.nova_conversation import NovaConversationORM
    protected_plans = set()
    protected_operations = set()
    for card in await db.scalars(select(WealthConversationORM).where(WealthConversationORM.user_id == user_id)):
        data = card.data
        if data.get('closed') or data.get('context_id') != context_id or not data.get('nova_session_id'):
            continue
        conversation = await db.get(NovaConversationORM, data['nova_session_id'])
        if not conversation or conversation.user_id != user_id:
            continue
        pending = [data.get('execution_plan_id'), *data.get('committed_stage_ids', [])]
        while pending:
            plan_id = pending.pop()
            if not plan_id or plan_id in protected_plans:
                continue
            plan = await db.get(WealthPlanORM, plan_id)
            if not plan or plan.user_id != user_id:
                continue
            protected_plans.add(plan_id)
            protected_operations.update(i.get('command', {}).get('operation_id') for i in plan.data.get('items', []))
            continuation = (plan.data.get('incremental_continuation') or {}).get('prepared', {})
            pending.append(continuation.get('execution_plan_id'))
    return protected_plans, protected_operations


async def _detach_task(db, user_id, task):
    """把工作区任务移出当前工作区：未提交节点作废，已提交或结果未知的保留核对。"""
    from ....models.wealth import WealthOrderORM as Order
    nodes = list(await db.scalars(select(Node).where(Node.task_id == task.task_id)))
    recovering = False
    for node in nodes:
        if node.kind == 'SUBMIT':
            order = await db.get(Order, node.operation_id) if node.operation_id else None
            if order and order.user_id == user_id:
                recovering = True
                node.status = 'COMPLETED'
                continue
            consumed = await db.scalar(select(Authorization.authorization_id).where(
                Authorization.user_id == user_id, Authorization.operation_id == node.operation_id,
                Authorization.status == 'CONSUMED'))
            if consumed or node.status in {'RUNNING', 'UNKNOWN', 'COMPLETED'}:
                recovering = True
                if consumed and node.status not in {'RUNNING', 'UNKNOWN', 'COMPLETED'}:
                    node.status = 'UNKNOWN'
                continue
            await db.execute(update(Authorization).where(
                Authorization.user_id == user_id, Authorization.operation_id == node.operation_id,
                Authorization.status.in_(['AWAITING_CONFIRMATION', 'AWAITING_MFA', 'VALID'])).values(status='EXPIRED'))
        if node.status not in {'COMPLETED', 'RUNNING', 'UNKNOWN'} and node.kind != 'SETTLEMENT':
            node.status = 'CANCELLED'
    task.version += 1
    task.data = {**task.data, 'workspace_detached': True, 'session_closed': True,
                 'stop_new_submissions': True, 'workspace_closed_at': utc_iso(utc_now())}
    task.status = 'RECONCILING' if recovering else 'CANCELLED'
    task.waiting_reason = 'SUBMITTED_RESULTS_PRESERVED' if recovering else 'WORKSPACE_RESET'
    # Keep the graph and control receipts for audit; never cancel a bank order.
    plan = await db.get(WealthPlanORM, task.data.get('plan_id')) if task.data.get('plan_id') else None
    if plan and plan.user_id == user_id and not recovering:
        plan.status = 'CANCELLED'


@audited("wealth")
async def reset_workspace(db, user_id, context_id):
    """Discard unsubmitted drafts, preserving bank receipts and uncertain submissions."""
    from ....models.wealth import WealthOrderORM as Order
    await lock_profile(db, user_id)
    protected_plans, protected_operations = await _nova_protected_plans(db, user_id, context_id)
    rows = list(await db.scalars(select(Task).where(Task.user_id == user_id,
                                                    Task.context_id == context_id, Task.status.not_in(TERMINAL))))
    detached = []
    for task in rows:
        if not current_workspace_task(task) or task.data.get('plan_id') in protected_plans:
            continue
        await _detach_task(db, user_id, task)
        detached.append(task.task_id)
    # Detail/redemption previews may precede graph creation. They are drafts too.
    for auth in await db.scalars(select(Authorization).where(
            Authorization.user_id == user_id,
            Authorization.status.in_(['AWAITING_CONFIRMATION', 'AWAITING_MFA', 'VALID']))):
        if auth.operation_id in protected_operations:
            continue
        if await db.get(Order, auth.operation_id) is None:
            auth.status = 'EXPIRED'
    await db.commit()
    return {'reset': True, 'detached_task_ids': detached}


def operator_allowed(user_id: str) -> bool:
    return user_id in {value.strip() for value in os.getenv('WEALTH_OPERATOR_USER_IDS', '').split(',') if value.strip()}


async def owned(db, user_id, task_id):
    task = await db.get(Task, task_id, populate_existing=True)
    if not task or task.user_id != user_id:
        from ....models.wealth_research import WealthDemoReceiptORM
        receipts=(await db.scalars(select(WealthDemoReceiptORM).where(WealthDemoReceiptORM.user_id==user_id,
            WealthDemoReceiptORM.action=='delete'))).all()
        if any(task_id in receipt.result.get('deleted_task_ids',[]) for receipt in receipts):
            raise WealthPolicyError('旧归档任务已物理删除','GONE',410)
        raise WealthPolicyError('任务不存在', 'NOT_FOUND', 404)
    return task


async def view(db, task):
    nodes = (await db.scalars(select(Node).where(Node.task_id == task.task_id).order_by(Node.node_id))).all()
    return {'task_id':task.task_id, 'session_id':task.session_id, 'context_id':task.context_id,
        'account_id':task.account_id, 'version':task.version, 'status':task.status,
        'plan_id':task.data.get('plan_id'),
        'control_mode':task.control_mode, 'owner_id':task.owner_id, 'waiting_reason':task.waiting_reason,
        'goal':task.data.get('goal'), 'notes':task.data.get('notes', []),
        'schema_version':task.data.get('schema_version','wealth-subtask-v1'),
        'requirement_version':task.data.get('requirement_version'),
        'requirements':task.data.get('requirements'), 'parent_task_id':task.data.get('parent_task_id'),
        'nodes':[{'node_id':n.node_id, 'kind':n.kind, 'depends_on':n.depends_on, 'status':n.status,
            'operation_id':n.operation_id, 'attempts':n.attempts, **n.data} for n in nodes]}


@audited("wealth")
async def create_command(db, user_id, session_id, context_id, command, *, sell_then_buy=False, requirements=None, holding_redemption=False, commit=True):
    await lock_profile(db, user_id)
    pending = (await db.scalars(select(Task).where(Task.user_id == user_id,
        Task.context_id == context_id, Task.status.not_in(TERMINAL)))).all()
    active = next((t for t in pending if current_workspace_task(t) and not t.data.get('read_only')),None)
    if holding_redemption and (command.direction!='redeem' or sell_then_buy):
        raise WealthPolicyError('持仓入口仅支持独立赎回','INVALID_COMMAND',422)
    if active and not holding_redemption:
        raise WealthPolicyError('已有进行中的交易任务，请先选择继续、暂停或取消未提交任务', 'ACTIVE_TASK_SELECTION_REQUIRED', 409)
    key = 'WT'+uuid4().hex
    task = Task(task_id=key, user_id=user_id, session_id=session_id, context_id=context_id,
        account_id=command.account_id, version=1, status='WAITING', control_mode='AGENT',
        waiting_reason='PERSONAL_CONFIRMATION', data={'goal':'sell_then_buy' if sell_then_buy else command.direction,
            'requirements':requirements,'requirement_version':(requirements or {}).get('version')})
    db.add(task); await db.flush()
    sequence = ['READ_FACTS', 'CONFIRM', 'VERIFY', 'SUBMIT', 'SETTLEMENT']
    if sell_then_buy: sequence += ['REREAD_CASH', 'BUY_PLAN']
    else: sequence += ['RESULT']
    graph = []
    for index, kind in enumerate(sequence):
        nid = f'{key}:{index:02}'
        graph.append({'node_id':nid, 'kind':kind, 'depends_on':[] if index == 0 else [f'{key}:{index-1:02}'],
            'completion_condition': 'BANK_SETTLED' if kind == 'SETTLEMENT' else 'TRUSTED_FACT_OR_USER_ACTION'})
    validate_graph(graph)
    for item in graph:
        db.add(Node(node_id=item['node_id'], task_id=key, kind=item['kind'], depends_on=item['depends_on'],
            status='COMPLETED' if item['kind']=='READ_FACTS' else 'READY',
            operation_id=command.operation_id if item['kind']=='SUBMIT' else None,
            attempts=0, data={'completion_condition':item['completion_condition'],
                'operation_ref':command.operation_id,
                'command':command.model_dump() if item['kind']=='SUBMIT' else None}))
    if commit:
        await db.commit()
    else:
        await db.flush()
    return await view(db, task)


_SUBMITTED = {'RUNNING', 'COMPLETED', 'UNKNOWN'}
_UNSUBMITTED_AUTH = ['AWAITING_CONFIRMATION', 'AWAITING_MFA', 'VALID']


def _apply_operator_action(task, action, actor):
    """claim / note / release：只能由服务端操作员执行。"""
    if action == 'claim':
        if task.control_mode != 'HANDOFF_PENDING' or task.owner_id:
            raise WealthPolicyError('任务已被领取或未申请接管', 'HANDOFF_CONFLICT', 409)
        task.control_mode, task.owner_id = 'HUMAN', actor
        return
    if task.control_mode != 'HUMAN' or task.owner_id != actor:
        raise WealthPolicyError('仅领取操作员可处理或交还', 'HANDOFF_CONFLICT', 409)
    if action == 'release':
        task.control_mode, task.owner_id = 'AGENT', None
        if task.status not in TERMINAL:
            task.status, task.waiting_reason = 'PAUSED', 'REVALIDATION_REQUIRED'


async def _rollback_or_cancel(db, user_id, task, action, nodes):
    submitted = any(n.kind == 'SUBMIT' and n.status in _SUBMITTED for n in nodes)
    if submitted and action == 'rollback':
        raise WealthPolicyError('银行提交或未知结果须按原号核对，不能回退账务', 'RECONCILIATION_REQUIRED', 409)
    submitted_refs = {n.operation_id for n in nodes if n.kind == 'SUBMIT' and n.status in _SUBMITTED}
    for n in nodes:
        if n.kind == 'SETTLEMENT' and n.data.get('operation_ref') in submitted_refs:
            continue
        if n.status not in _SUBMITTED:
            n.status = 'CANCELLED' if action == 'cancel' else 'WAITING'
    operations = [n.operation_id for n in nodes if n.operation_id]
    await db.execute(update(Authorization).where(
        Authorization.user_id == user_id, Authorization.operation_id.in_(operations),
        Authorization.status.in_(_UNSUBMITTED_AUTH)).values(status='EXPIRED'))
    if action == 'cancel':
        task.status = 'RECONCILING' if submitted else 'CANCELLED'
    else:
        task.status = 'PAUSED'
    if action == 'cancel' and submitted:
        task.data = {**task.data, 'stop_new_submissions': True}
    task.waiting_reason = 'SUBMITTED_RESULTS_PRESERVED' if submitted else 'NEW_PREVIEW_REQUIRED'
    if action == 'cancel' and not submitted and task.data.get('plan_id'):
        plan = await db.get(WealthPlanORM, task.data['plan_id'])
        if plan and plan.user_id == user_id:
            plan.status = 'CANCELLED'


async def _apply_owner_action(db, user_id, task, action, nodes):
    """handoff / pause / resume / rollback / cancel：本人在智能体控制下执行。"""
    if task.control_mode == 'HUMAN':
        raise WealthPolicyError('操作员接管中，请等待交还', 'HUMAN_CONTROLLED', 409)
    if action == 'handoff':
        task.control_mode = 'HANDOFF_PENDING'
    elif task.status in TERMINAL:
        raise WealthPolicyError('已完成任务不能回退账务', 'TASK_TERMINAL', 409)
    elif action == 'pause':
        task.status = 'PAUSED'
    elif action == 'resume':
        if task.control_mode != 'AGENT':
            raise WealthPolicyError('等待人工接管', 'HANDOFF_PENDING', 409)
        task.status, task.waiting_reason = 'WAITING', 'REVALIDATION_REQUIRED'
    elif action in {'rollback', 'cancel'}:
        await _rollback_or_cancel(db, user_id, task, action, nodes)
    else:
        raise WealthPolicyError('控制动作不支持', 'INVALID_REQUEST', 422)


async def _expire_unsubmitted_authorizations(db, user_id, nodes):
    # Changing control invalidates only unsubmitted authorization. Keep accepted/unknown
    # operations and their settlement observation intact; never undo bank accounting.
    submitted_refs = {n.operation_id for n in nodes if n.kind == 'SUBMIT' and n.status in _SUBMITTED}
    pending_refs = {n.operation_id for n in nodes if n.kind == 'SUBMIT'
                    and n.operation_id and n.operation_id not in submitted_refs}
    # Bank acceptance can precede the worker's SUBMIT observation. CONSUMED is
    # the trusted receipt here; don't reset its already-confirmed dependency nodes.
    consumed_refs = set(await db.scalars(select(Authorization.operation_id).where(
        Authorization.user_id == user_id, Authorization.operation_id.in_(pending_refs),
        Authorization.status == 'CONSUMED')))
    pending_refs -= consumed_refs
    await db.execute(update(Authorization).where(
        Authorization.user_id == user_id, Authorization.operation_id.in_(pending_refs),
        Authorization.status.in_(_UNSUBMITTED_AUTH)).values(status='EXPIRED'))
    for node in nodes:
        if (node.kind in {'CONFIRM', 'VERIFY'} and node.data.get('operation_ref') in pending_refs
                and node.status != 'CANCELLED'):
            node.status = 'READY'
            node.lease_version = None
            node.lease_until = None


@audited("wealth")
async def control(db, user_id, task_id, action, body, *, actor_id=None):
    """暂停、恢复、回退、取消、申请接管，以及操作员领取、备注与交还。"""
    actor = actor_id or user_id
    if action in {'claim', 'note', 'release'} and not actor_id:
        raise WealthPolicyError('需要服务端操作员角色', 'OPERATOR_REQUIRED', 403)
    await lock_profile(db, user_id)
    task = await owned(db, user_id, task_id)
    req_key = actor + ':' + body['request_id']
    if len(req_key) > 96:
        req_key = hashlib.sha256(req_key.encode()).hexdigest()
    digest = hashlib.sha256(json.dumps([task_id, action, body], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    previous = await db.get(Control, req_key)
    if previous:
        if previous.digest != digest:
            raise WealthPolicyError('控制请求编号冲突', 'IDEMPOTENCY_CONFLICT', 409)
        return previous.result
    if task.version != body['expected_version']:
        raise WealthPolicyError('任务已更新，请刷新', 'STALE_TASK', 409)
    if task.status in TERMINAL and action not in {'note', 'release'}:
        raise WealthPolicyError('已完成任务不能重新控制或恢复账务', 'TASK_TERMINAL', 409)
    if task.waiting_reason == 'ARCHIVED_RUN' and action in {'resume', 'rollback'}:
        raise WealthPolicyError('旧测试轮次已归档，不能恢复写入', 'ARCHIVED_RUN', 409)
    if actor_id and not operator_allowed(actor_id):
        raise WealthPolicyError('需要服务端操作员角色', 'OPERATOR_REQUIRED', 403)
    nodes = (await db.scalars(select(Node).where(Node.task_id == task_id))).all()
    if action in {'claim', 'note', 'release'}:
        _apply_operator_action(task, action, actor)
    else:
        await _apply_owner_action(db, user_id, task, action, nodes)
    if action in {'pause', 'handoff', 'claim', 'release'}:
        await _expire_unsubmitted_authorizations(db, user_id, nodes)
    task.version += 1
    note = {'actor_id': actor, 'action': action, 'reason': body.get('reason', ''), 'occurred_at': utc_iso(utc_now())}
    task.data = {**task.data, 'notes': [*task.data.get('notes', []), note]}
    result = await view(db, task)
    db.add(Control(request_key=req_key, task_id=task_id, actor_id=actor, action=action,
                   digest=digest, result=result, occurred_at=utc_now()))
    await db.commit()
    return result


@audited("wealth")
async def revise_command(db, user_id, task_id, expected_version, command):
    """只更新未提交子图；旧操作号与确认留在历史，不修改银行订单。"""
    await lock_profile(db, user_id)
    task=await owned(db,user_id,task_id)
    was_paused=task.status=='PAUSED'
    nodes=(await db.scalars(select(Node).where(Node.task_id==task_id))).all()
    if task.version!=expected_version or task.control_mode!='AGENT' or task.status in TERMINAL:
        raise WealthPolicyError('任务已变化或不归Agent处理', 'STALE_TASK', 409)
    submit=next(n for n in nodes if n.kind=='SUBMIT' and n.status!='CANCELLED')
    if submit.status in {'RUNNING','COMPLETED','UNKNOWN'}:
        raise WealthPolicyError('原笔已提交或结果未知，先按原号核对，不能直接改单', 'RECONCILIATION_REQUIRED', 409)
    old=submit.operation_id
    await db.execute(update(Authorization).where(Authorization.user_id==user_id,
        Authorization.operation_id==old,Authorization.status.in_(['AWAITING_CONFIRMATION','AWAITING_MFA','VALID'])).values(status='EXPIRED'))
    task.data={**task.data,'revision_history':[*task.data.get('revision_history',[]),
        {'version':task.version,'operation_id':old,'command':submit.data['command']}]}
    task.account_id=command.account_id; task.version+=1; task.status='PAUSED' if was_paused else 'WAITING'; task.waiting_reason='PERSONAL_CONFIRMATION'
    for node in nodes:
        if node.status not in {'COMPLETED','CANCELLED'}:
            node.status='CANCELLED'
            node.data={**node.data,'superseded_by_task_version':task.version}
    prefix=task_id+f':v{task.version:04}'
    previous=[]
    sequence=['READ_FACTS','CONFIRM','VERIFY','SUBMIT','SETTLEMENT']
    if task.data.get('goal')=='sell_then_buy':sequence+=['REREAD_CASH','BUY_PLAN']
    else:sequence+=['RESULT']
    for index,kind in enumerate(sequence):
        node_id=f'{prefix}:{index:02}'
        db.add(Node(node_id=node_id,task_id=task_id,kind=kind,depends_on=previous,
            status='COMPLETED' if kind=='READ_FACTS' else 'READY',attempts=0,
            operation_id=command.operation_id if kind=='SUBMIT' else None,
            data={'completion_condition':'BANK_SETTLED' if kind=='SETTLEMENT' else 'TRUSTED_FACT_OR_USER_ACTION',
                  'operation_ref':command.operation_id,'command':command.model_dump() if kind=='SUBMIT' else None}))
        previous=[node_id]
    await db.commit()
    return await view(db,task)


async def _plan_task(db, user_id, session_id, context_id, plan):
    """承接这份方案的现有任务；没有可承接的任务时返回 None。"""
    candidates = (await db.scalars(select(Task).where(Task.user_id == user_id, Task.context_id == context_id,
                                                      Task.status.not_in(TERMINAL)))).all()
    candidates = [t for t in candidates if current_workspace_task(t)]
    request = plan['request']
    # Selecting a new planning goal preserves unrelated pending orders and graphs.
    task = next((t for t in candidates if t.data.get('plan_id') == plan['plan_id']), None)
    if task is None:
        task = next((t for t in candidates if t.task_id == request.get('requirement_task_id')
                     and t.data.get('goal') == 'wealth_planning'), None)
    if task is None and request.get('requirement_task_id'):
        requested = await owned(db, user_id, request['requirement_task_id'])
        if (requested.session_id == session_id and requested.context_id == context_id and
                requested.data.get('read_only') and requested.status == 'COMPLETED' and not requested.data.get('plan_id')):
            task = requested
    if task is None:
        task = next((t for t in candidates if t.data.get('goal') == 'sell_then_buy' and not t.data.get('plan_id')
                     and t.task_id == request.get('parent_task_id')), None)
    return task


async def _retire_graph(db, task, plan):
    """作废旧任务图中未提交的节点；返回 (是否买入续接, 买入关口节点, 旧节点)。"""
    old_nodes = (await db.scalars(select(Node).where(Node.task_id == task.task_id))).all()
    continuation = False
    buy_gate = None
    if any(n.kind == 'SUBMIT' and n.status in _SUBMITTED for n in old_nodes):
        buy_gate = next((n for n in old_nodes if n.kind == 'BUY_PLAN' and n.status != 'CANCELLED'), None)
        reread = next((n for n in old_nodes if n.kind == 'REREAD_CASH' and n.status != 'CANCELLED'), None)
        settled = [n for n in old_nodes if n.kind == 'SETTLEMENT' and n.status != 'CANCELLED']
        continuation = bool(plan['stage'] == 'BUY' and buy_gate and reread and reread.status == 'COMPLETED'
                            and settled and all(n.status == 'COMPLETED' for n in settled))
        if not continuation:
            raise WealthPolicyError('须按原号确认实际到账并重读资金后，才能建立新买入子图', 'RECONCILIATION_REQUIRED', 409)
        buy_gate.status = 'COMPLETED'
    revision = {'version': task.version, 'plan_version': task.data.get('plan_version'),
                'commands': [n.data.get('command') for n in old_nodes if n.kind == 'SUBMIT']}
    task.data = {**task.data, 'revision_history': [*task.data.get('revision_history', []), revision]}
    task.version += 1
    if not continuation:
        for node in old_nodes:
            if node.kind == 'REQUIRE_INPUT':
                node.status = 'COMPLETED'
            elif node.status not in _SUBMITTED:
                node.status = 'CANCELLED'
    return continuation, buy_gate, old_nodes


def _plan_graph(prefix, plan, continuation, buy_gate, previous_nodes):
    """方案的逐笔节点：读事实 → 方案 → 每笔确认/验证/提交/到账 → 重读现金或汇总结果。"""
    if continuation:
        first_dependencies = [buy_gate.node_id]
    else:
        first_dependencies = [n.node_id for n in previous_nodes if n.kind == 'RESEARCH' and n.status == 'COMPLETED']
    graph = [{'node_id': prefix + ':00', 'kind': 'READ_FACTS', 'depends_on': first_dependencies,
              'completion_condition': 'CURRENT_BANK_FACTS'}]
    graph.append({'node_id': prefix + ':plan', 'kind': 'PLAN', 'depends_on': [prefix + ':00'],
                  'completion_condition': 'VALIDATED_RECOMMENDATION', 'input': plan['request'],
                  'output': {'plan_id': plan['plan_id'], 'version': plan['version'],
                             'configuration': plan.get('configuration')}})
    settles = []
    for index, item in enumerate(plan['items']):
        previous = prefix + ':plan'
        for step, kind in enumerate(['CONFIRM', 'VERIFY', 'SUBMIT', 'SETTLEMENT']):
            nid = f'{prefix}:{index + 1:02}:{step:02}'
            graph.append({'node_id': nid, 'kind': kind, 'depends_on': [previous],
                          'completion_condition': 'BANK_SETTLED' if kind == 'SETTLEMENT' else 'TRUSTED_FACT_OR_USER_ACTION',
                          'command': item['command'] if kind == 'SUBMIT' else None,
                          'operation_ref': item['command']['operation_id']})
            previous = nid
        settles.append(previous)
    if plan['stage'] == 'SELL':
        graph.append({'node_id': prefix + ':90', 'kind': 'REREAD_CASH', 'depends_on': settles,
                      'completion_condition': 'CURRENT_ACCOUNT_CASH'})
        graph.append({'node_id': prefix + ':91', 'kind': 'BUY_PLAN', 'depends_on': [prefix + ':90'],
                      'completion_condition': 'NEW_PLAN_AND_CONFIRMATION'})
    else:
        graph.append({'node_id': prefix + ':99', 'kind': 'RESULT', 'depends_on': settles,
                      'completion_condition': 'ALL_BANK_RESULTS'})
    return graph


@audited("wealth")
async def register_plan(db, user_id, session_id, context_id, plan, *, commit=True):
    """方案逐笔节点持久化；申购仍由可信整份方案原子执行入口提交。"""
    await lock_profile(db, user_id)
    task = await _plan_task(db, user_id, session_id, context_id, plan)
    if task and task.data.get('plan_id') == plan['plan_id'] and task.data.get('plan_version') == plan['version']:
        return await view(db, task)
    was_paused = bool(task and task.status == 'PAUSED')
    continuation, buy_gate, previous_nodes = False, None, []
    if task:
        continuation, buy_gate, previous_nodes = await _retire_graph(db, task, plan)
    else:
        task = Task(task_id='WT' + uuid4().hex, user_id=user_id, session_id=session_id, context_id=context_id,
                    account_id=plan['request']['account_id'], version=1, status='WAITING', control_mode='AGENT', data={})
        db.add(task)
        await db.flush()
    request = plan['request']
    task.data = {**task.data, 'goal': task.data.get('goal', request['kind']),
                 'session_closed': False,
                 'plan_id': plan['plan_id'], 'plan_version': plan['version'], 'stage': plan['stage'],
                 'requirements': {'fields': request.get('constraint_states', {}), 'version': request.get('requirement_version')},
                 'requirement_version': request.get('requirement_version')}
    task.status = 'PAUSED' if was_paused else 'WAITING'
    task.waiting_reason = 'PERSONAL_CONFIRMATION'
    prefix = task.task_id + f':v{task.version:04}'
    graph = _plan_graph(prefix, plan, continuation, buy_gate, previous_nodes)
    validate_graph([{'node_id': n.node_id, 'kind': n.kind, 'depends_on': n.depends_on,
                     'completion_condition': n.data['completion_condition']} for n in previous_nodes] + graph)
    for row in graph:
        db.add(Node(node_id=row['node_id'], task_id=task.task_id, kind=row['kind'], depends_on=row['depends_on'],
                    status='COMPLETED' if row['kind'] in {'READ_FACTS', 'PLAN'} else 'READY', attempts=0,
                    operation_id=row.get('operation_ref') if row['kind'] == 'SUBMIT' else None,
                    data={k: v for k, v in row.items() if k not in {'node_id', 'kind', 'depends_on'}}))
    if commit:
        await db.commit()
    else:
        await db.flush()
    return await view(db, task)


async def linked_plan_task(db,user_id,plan_id):
    rows=(await db.scalars(select(Task).where(Task.user_id==user_id,Task.status.not_in(TERMINAL)))).all()
    return next((row for row in rows if current_workspace_task(row) and row.data.get('plan_id')==plan_id),None)


async def require_plan_edit(db,user_id,plan_id):
    task=await linked_plan_task(db,user_id,plan_id)
    if task and task.control_mode!='AGENT':
        raise WealthPolicyError('方案正在等待或由人工接管，不能从旧接口修改','TASK_WRITE_BLOCKED',409)
    return task


async def require_write_control(db, user_id, command, authorization=None):
    """银行调用的控制策略；调用方持有与控制请求相同的用户锁。"""
    tasks = (await db.scalars(select(Task).where(Task.user_id==user_id,
        Task.account_id==command.account_id, Task.status.not_in(TERMINAL)))).all()
    linked=False
    has_transaction_task=False
    for task in tasks:
        if not current_workspace_task(task):
            nodes=list(await db.scalars(select(Node).where(Node.task_id==task.task_id)))
            if any(n.operation_id==command.operation_id for n in nodes):
                raise WealthPolicyError('旧操作轮次已结束，请重新生成预览并确认','WORKSPACE_CLOSED',409)
            continue
        if task.data.get('read_only') and not task.data.get('plan_id'):continue
        has_transaction_task=True
        nodes = (await db.scalars(select(Node).where(Node.task_id==task.task_id))).all()
        submit = next((n for n in nodes if n.operation_id==command.operation_id), None)
        if not submit:continue
        linked=True
        if task.control_mode != 'AGENT' or task.status == 'PAUSED' or task.data.get('stop_new_submissions') or task.data.get('session_closed'):
            raise WealthPolicyError('任务暂停或人工接管中，禁止新银行写入', 'TASK_WRITE_BLOCKED', 409)
        # 最终银行授权已核验后，允许同步可信确认/验证节点；不能凭模型文本推进。
        if authorization:
            completed = {n.node_id for n in nodes if n.status=='COMPLETED'}
            for node in sorted(nodes, key=lambda n:n.node_id):
                if (node.kind in {'CONFIRM','VERIFY'} and node.data.get('operation_ref')==command.operation_id
                        and set(node.depends_on)<=completed):
                    node.status='COMPLETED'; completed.add(node.node_id)
        completed = {n.node_id for n in nodes if n.status=='COMPLETED'}
        if not set(submit.depends_on) <= completed or submit.status=='CANCELLED':
            raise WealthPolicyError('任务依赖未完成，禁止提交', 'TASK_DEPENDENCY_PENDING', 409)
        if submit.lease_version is not None and submit.lease_version != task.version:
            raise WealthPolicyError('任务控制版本已变化', 'STALE_TASK', 409)
    if has_transaction_task and not linked:
        raise WealthPolicyError('交易操作尚未绑定本人任务图','ACTIVE_TASK_SELECTION_REQUIRED',409)


