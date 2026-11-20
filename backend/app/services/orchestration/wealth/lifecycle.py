"""理财工作区生命周期与任务图调度：清理与关闭工作区、到期失效、逐节点执行与后台循环。"""
from ...audit.spans import audited
from sqlalchemy import select
from sqlalchemy import delete
from ....domain.time import utc_now
from ....domain.time import as_utc
from ....domain.wealth_task import ready
from ....models.wealth import WealthTaskORM as Task
from ....models.wealth import WealthTaskNodeORM as Node
from ....models.wealth import WealthTaskControlORM as Control
from ....models.wealth import WealthAuthorizationORM as Authorization
from ....models.wealth import WealthConversationORM as Conversation
from ....models.wealth import WealthPlanORM as Plan
from ....models.wealth import WealthExecutionORM as Execution
from ....models.wealth import WealthOrderORM as Order
from ....integrations.wealth_authorization import lock_profile
from ....integrations.wealth_authorization import WealthPolicyError
from datetime import datetime
from datetime import timedelta
from ....models.wealth_research import WealthChatRequestORM as ChatRequest
import asyncio
import logging
from ....schemas.wealth import InvestmentCommand
from ....integrations.bank_api import BankApiError
from ....integrations.bank_api import BankResponseUnknown
from ....integrations.wealth_bank_api import HttpWealthBankApi
from .tasks import TERMINAL


ACCEPTED = {'ACCEPTED','PENDING_PRICING','PENDING_CASH','SETTLED','CANCELLED'}


@audited("wealth")
async def prune_tasks(db, user_id=None):
    """Keep only execution structure for complex work; terminal receipts have no graph."""
    rows=list(await db.scalars(select(Task).where(Task.user_id==user_id) if user_id else select(Task)))
    removed=0
    for task in rows:
        if task.data.get('compacted'):continue
        nodes=list(await db.scalars(select(Node).where(Node.task_id==task.task_id)))
        submits=[n for n in nodes if n.kind=='SUBMIT']
        orders=[await db.get(Order,n.operation_id) for n in submits]
        known=bool(submits) and all(o and o.user_id==task.user_id and o.status in ACCEPTED for o in orders)
        unresolved=any(n.status in {'RUNNING','UNKNOWN'} for n in nodes)
        complex_work=task.data.get('goal')=='sell_then_buy' or len(submits)>1 or any(n.kind=='BUY_PLAN' for n in nodes)
        unsettled=any(o and o.status not in {'SETTLED','CANCELLED'} for o in orders)
        terminal=task.status in {'COMPLETED','CANCELLED','PARTIAL_COMPLETED','FAILED'} and not unresolved and not (complex_work and unsettled)
        disposable_single=known and not complex_work and not unresolved
        if terminal or disposable_single:
            refs=[n.operation_id for n in submits if n.operation_id]
            await db.execute(delete(Node).where(Node.task_id==task.task_id))
            task.data={'goal':task.data.get('goal'),'compacted':True,'operation_ids':refs,
                'parent_task_id':task.data.get('parent_task_id'),'child_task_id':task.data.get('child_task_id')}
            if disposable_single:task.status='COMPLETED';task.waiting_reason='BANK_ORDER_QUERY'
            for receipt in await db.scalars(select(Control).where(Control.task_id==task.task_id)):
                receipt.result={k:v for k,v in receipt.result.items() if k in {
                    'schema_version','child_task_id','task_id','session_id','parent_task_id','request_id',
                    'version','session_version','status','waiting_reason','error','code'}}
                receipt.result={**receipt.result,'operation_ids':refs,'compacted':True}
            removed+=len(nodes)
    await db.execute(delete(Execution).where(Execution.status.in_(ACCEPTED),
        *([Execution.user_id==user_id] if user_id else [])))
    return removed


_KEPT_NODE_FIELDS = {'command', 'operation_ref', 'output', 'completion_condition', 'waiting_reason',
                     'dependency_name', 'parent_task_id'}
_KEPT_TASK_FIELDS = {'goal', 'parent_task_id', 'child_task_id', 'requirements', 'requirement_version',
                     'stop_new_submissions', 'deferred_request', 'external_processing'}
_DROPPED_REQUIREMENT_FIELDS = {'quote', 'source_message', 'source_message_id', 'message_id', 'source_turn'}
_KEPT_RECEIPT_FIELDS = {'schema_version', 'child_task_id', 'task_id', 'session_id', 'parent_task_id', 'request_id',
                        'version', 'session_version', 'status', 'waiting_reason', 'error', 'code'}


async def _compact_task(db, user_id, task):
    """关闭窗口时压缩一个任务：只保留原号恢复所需的命令与银行事实。"""
    nodes = list(await db.scalars(select(Node).where(Node.task_id == task.task_id)))
    accepted = False
    unknown = False
    for node in nodes:
        if node.kind == 'SUBMIT':
            order = await db.get(Order, node.operation_id)
            if order and order.user_id == user_id:
                accepted = True
                node.status = 'COMPLETED'
            elif node.status in {'RUNNING', 'UNKNOWN'}:
                unknown = True
            else:
                node.status = 'CANCELLED'
        elif node.kind in {'CONFIRM', 'VERIFY', 'REQUIRE_INPUT', 'PLAN', 'RESEARCH', 'READ_FACTS'}:
            if node.status != 'COMPLETED':
                node.status = 'CANCELLED'
        # Strip text/whole cards, keep commands and facts needed for original-number recovery.
        node.data = {k: v for k, v in node.data.items() if k in _KEPT_NODE_FIELDS}
        if node.kind not in {'SUBMIT', 'SETTLEMENT', 'REREAD_CASH', 'REQUIRE_INPUT'}:
            node.data.pop('output', None)
    task.data = {k: v for k, v in task.data.items() if k in _KEPT_TASK_FIELDS}
    if task.data.get('requirements'):
        fields = {k: {a: b for a, b in v.items() if a not in _DROPPED_REQUIREMENT_FIELDS}
                  for k, v in task.data['requirements'].get('fields', {}).items()}
        task.data['requirements'] = {**task.data['requirements'], 'fields': fields}
    if 'deferred_request' in task.data:
        # Registered external dependencies must remain usable; raw request is not a chat archive.
        task.data['deferred_request'] = {**task.data['deferred_request'], 'session_id': None, 'version': None}
    task.data = {**task.data, 'session_closed': True}
    if not accepted and not unknown and not task.data.get('deferred_request'):
        task.status = 'CANCELLED'
        task.waiting_reason = None
    else:
        task.waiting_reason = 'NEW_SESSION_REVALIDATION'


async def _expire_window_authorizations(db, user_id, session, plan_ids):
    active_operation = (session.data.get('active_command') or {}).get('operation_id')
    preview_ids = session.data.get('preview_ids', [])
    pending = await db.scalars(select(Authorization).where(Authorization.user_id == user_id,
                                                           Authorization.status.not_in(['CONSUMED', 'EXPIRED'])))
    for auth in pending:
        belongs = (auth.command.get('plan_id') in plan_ids or auth.command.get('operation_id') == active_operation
                   or auth.authorization_id in preview_ids)
        if belongs and await db.get(Order, auth.operation_id) is None:
            auth.status = 'EXPIRED'


@audited("wealth")
async def close(db, user_id, session_id):
    """关闭理财窗口：压缩任务、作废未成交授权、删除计划与聊天记录，并留下关闭标记。"""
    await lock_profile(db, user_id)
    session = await db.get(Conversation, session_id, populate_existing=True)
    if session is None:
        return {'closed': True}
    if session.user_id != user_id:
        raise WealthPolicyError('会话不存在', 'NOT_FOUND', 404)
    context = session.data.get('context_id', 'legacy-v1')
    tasks = list(await db.scalars(select(Task).where(Task.user_id == user_id, Task.session_id == session_id)))
    plan_ids = {t.data.get('plan_id') for t in tasks if t.data.get('plan_id')}
    if session.data.get('active_plan'):
        plan_ids.add(session.data['active_plan']['plan_id'])
    for task in tasks:
        if not task.data.get('compacted'):
            await _compact_task(db, user_id, task)
    await _expire_window_authorizations(db, user_id, session, plan_ids)
    for pid in plan_ids:
        row = await db.get(Plan, pid)
        if row and row.user_id == user_id:
            await db.delete(row)
    for task in tasks:
        if task.data.get('compacted'):
            continue
        for receipt in await db.scalars(select(Control).where(Control.task_id == task.task_id)):
            receipt.result = {k: v for k, v in receipt.result.items() if k in _KEPT_RECEIPT_FIELDS}
    # No history or requirements retained. Tombstone blocks late requests from this window.
    session.data = {'closed': True, 'window_session': True, 'context_id': context,
                    'closed_at': session.data.get('closed_at') or utc_now().isoformat()}
    session.version += 1
    await db.execute(delete(ChatRequest).where(ChatRequest.user_id == user_id,
                                               ChatRequest.response['session_id'].as_string() == session_id))
    await prune_tasks(db, user_id)
    await db.commit()
    return {'closed': True}


@audited("wealth")
async def expire(db):
    cutoff=utc_now()-timedelta(hours=24)
    for row in list(await db.scalars(select(Conversation))):
        expired_at=datetime.fromisoformat(row.data['closed_at']) if row.data.get('closed_at') else row.updated_at
        if as_utc(expired_at,legacy_utc=True)<cutoff:
            if not row.data.get('closed'):await close(db,row.user_id,row.session_id)
            await db.delete(row)
    await prune_tasks(db)
    await db.execute(delete(ChatRequest).where(ChatRequest.started_at<cutoff))
    for plan in list(await db.scalars(select(Plan).where(Plan.updated_at<cutoff))):
        if plan.status not in {'EXECUTING','WAITING_SETTLEMENT'}:await db.delete(plan)
    await db.commit()


logger = logging.getLogger(__name__)


def _lease_expired(node, now):
    return node.lease_until and as_utc(node.lease_until, legacy_utc=True) <= now


def _dependencies_completed(node, nodes):
    return all(next(p for p in nodes if p.node_id == dep).status == 'COMPLETED' for dep in node.depends_on)


def _recover_nodes(nodes, eligible_ids, now):
    """租约到期只恢复原节点，后续执行先按原操作号查银行。"""
    for n in nodes:
        if n.kind == 'SUBMIT' and n.status == 'RUNNING' and _lease_expired(n, now):
            n.status = 'UNKNOWN'
            eligible_ids.add(n.node_id)
        elif n.kind == 'SUBMIT' and n.status == 'UNKNOWN':
            eligible_ids.add(n.node_id)
        elif n.kind in {'SETTLEMENT', 'REREAD_CASH'} and (n.status == 'UNKNOWN' or
                                                         n.status == 'RUNNING' and _lease_expired(n, now)):
            n.status = 'READY'
            eligible_ids.add(n.node_id)
        elif n.status == 'RUNNING' and _lease_expired(n, now):
            n.status = 'READY'
            if _dependencies_completed(n, nodes):
                eligible_ids.add(n.node_id)


def _close_if_stopped(task, nodes):
    """停止新提交后，若已无待核对节点则结束任务；返回是否已结束。"""
    if not task.data.get('stop_new_submissions'):
        return False
    outstanding = any(n.status in {'RUNNING', 'UNKNOWN'} or
                      n.kind == 'SETTLEMENT' and n.status in {'READY', 'WAITING'} and _dependencies_completed(n, nodes)
                      for n in nodes)
    if outstanding:
        return False
    settled = any(n.kind == 'SETTLEMENT' and n.status == 'COMPLETED' for n in nodes)
    task.status = 'PARTIAL_COMPLETED' if settled else 'CANCELLED'
    task.waiting_reason = 'SUBMITTED_RESULTS_PRESERVED'
    return True


def _pick_node(nodes, eligible_ids, controlled):
    for n in sorted(nodes, key=lambda n: (n.attempts, n.node_id)):
        if n.node_id not in eligible_ids:
            continue
        if not controlled or n.kind in {'SETTLEMENT', 'REREAD_CASH', 'RESULT'} or n.kind == 'SUBMIT' and n.status == 'UNKNOWN':
            return n
    return None


async def _complete_local_node(db, user_id, task, node, auth):
    """确认、验证、结果和新申购计划节点不调用银行；返回是否已处理。"""
    if node.kind in {'CONFIRM', 'VERIFY'}:
        node.attempts += 1
        if node.kind == 'CONFIRM':
            permitted = auth and auth.confirmed_at
        else:
            permitted = auth and auth.status == 'VALID' and auth.verified_at
        if not permitted:
            node.status = 'WAITING'
            task.waiting_reason = 'PERSONAL_CONFIRMATION' if node.kind == 'CONFIRM' else 'SIMULATED_AUTHORIZATION'
        else:
            node.status = 'COMPLETED'
        await db.commit()
        return True
    if node.kind == 'RESULT':
        node.status = 'COMPLETED'
        task.status = 'COMPLETED'
        task.waiting_reason = None
        await db.commit()
        await prune_tasks(db, user_id)
        await db.commit()
        return True
    if node.kind == 'BUY_PLAN':
        node.status = 'WAITING'
        task.status = 'WAITING'
        task.waiting_reason = 'NEW_BUY_PLAN_AND_CONFIRMATION'
        await db.commit()
        return True
    return False


async def _call_bank(bank, user_id, task, node, command, authorization_id, query_only):
    """执行一个银行节点，返回 (银行结果, 节点新状态)。"""
    outcome, status = {}, 'WAITING'
    try:
        if node.kind == 'REREAD_CASH':
            outcome = await bank.call('POST', '/assets', {'subject_user_id': user_id, 'account_id': task.account_id})
            status = 'COMPLETED'
        else:
            try:
                outcome = await bank.query(user_id, command.operation_id)
            except BankApiError as error:
                if query_only or node.kind != 'SUBMIT' or error.status_code != 404 or isinstance(error, BankResponseUnknown):
                    raise
                if not authorization_id:
                    raise
                if command.plan_id:
                    # 整份申购仍由既有可信批量入口原子占款，不按节点偷偷拆成单笔。
                    status = 'WAITING'
                    outcome = {'code': 'TRUSTED_PLAN_EXECUTION_REQUIRED', 'operation_id': command.operation_id}
                    raise BankApiError('请在整份方案可信确认页执行', 'TRUSTED_PLAN_EXECUTION_REQUIRED', 409)
                outcome = await bank.submit(user_id, command, authorization_id)
            status = 'COMPLETED' if node.kind == 'SUBMIT' or outcome.get('status') == 'SETTLED' else 'WAITING'
            if outcome.get('status') in {'REJECTED', 'CANCELLED'}:
                status = 'FAILED'
    except BankApiError as error:
        # 暂停/接管时原号暂未查到，不能把未知提交降为WAITING并停止核对。
        unknown = query_only or isinstance(error, BankResponseUnknown) or node.kind == 'SETTLEMENT'
        status = 'UNKNOWN' if unknown else 'WAITING'
        outcome = {'code': error.code, 'operation_id': command.operation_id if command else None}
    return outcome, status


async def _record_outcome(db, user_id, task_id, node_id, task_version, outcome, status):
    await lock_profile(db, user_id)
    task = await db.get(Task, task_id, populate_existing=True)
    node = await db.get(Node, node_id, populate_existing=True)
    # 控制请求的版本不被worker覆盖；已取得银行事实仍按原号保存。
    node.status = status
    node.lease_until = None
    node.data = {**node.data, 'output': outcome}
    if task.version == task_version and task.status != 'PAUSED':
        task.status = 'RECONCILING' if status in {'UNKNOWN', 'FAILED'} else 'WAITING'
        if status == 'FAILED':
            task.data = {**task.data, 'stop_new_submissions': True}
            for pending in (await db.scalars(select(Node).where(Node.task_id == task_id))).all():
                if pending.status in {'READY', 'WAITING'} and pending.kind not in {'SETTLEMENT', 'RESULT'}:
                    pending.status = 'CANCELLED'
        if status == 'UNKNOWN':
            task.waiting_reason = 'ORIGINAL_OPERATION_QUERY'
        elif node.kind == 'SETTLEMENT' and status != 'COMPLETED':
            task.waiting_reason = 'BANK_SETTLEMENT'
        else:
            task.waiting_reason = None
    await db.commit()


@audited("wealth", skip_empty=True)
async def tick(db, task_id, bank):
    """推进一个任务图的一个节点：恢复过期租约、挑选可执行节点、调用银行并保存结果。"""
    initial = await db.get(Task, task_id)
    if initial is None or initial.status in TERMINAL:
        await prune_tasks(db)
        await db.commit()
        return
    user_id = initial.user_id
    from ...audit.context import bind_subject
    bind_subject(user_id, system_actor="wealth-worker")
    await lock_profile(db, user_id)
    task = await db.get(Task, task_id, populate_existing=True)
    nodes = (await db.scalars(select(Node).where(Node.task_id == task_id))).all()
    runnable = ready([{'node_id': n.node_id, 'status': n.status, 'depends_on': n.depends_on} for n in nodes])
    eligible_ids = {r['node_id'] for r in runnable}
    now = utc_now()
    controlled = (task.control_mode != 'AGENT' or task.status == 'PAUSED'
                  or task.data.get('stop_new_submissions', False) or task.data.get('session_closed', False))
    _recover_nodes(nodes, eligible_ids, now)
    if _close_if_stopped(task, nodes):
        await db.commit()
        return
    node = _pick_node(nodes, eligible_ids, controlled)
    if node is None:
        await db.rollback()
        return
    submit = next((n for n in nodes if n.kind == 'SUBMIT' and
                   n.operation_id == node.data.get('operation_ref', node.operation_id)), None)
    auth = None
    if submit:
        auth = await db.scalar(select(Authorization).where(Authorization.user_id == user_id,
                                                           Authorization.operation_id == submit.operation_id))
    query_only = controlled and node.kind == 'SUBMIT' and node.status == 'UNKNOWN'
    if controlled and node.kind not in {'SETTLEMENT', 'REREAD_CASH', 'RESULT'} and not query_only:
        await db.rollback()
        return
    if await _complete_local_node(db, user_id, task, node, auth):
        return
    if node.kind not in {'SUBMIT', 'SETTLEMENT', 'REREAD_CASH'}:
        await db.rollback()
        return
    node.status = 'RUNNING'
    node.attempts += 1
    node.lease_version = task.version
    node.lease_until = now + timedelta(seconds=90)
    task_version, node_id = task.version, node.node_id
    command = InvestmentCommand.model_validate(submit.data['command']) if submit else None
    authorization_id = auth.authorization_id if auth else None
    await db.commit()
    outcome, status = await _call_bank(bank, user_id, task, node, command, authorization_id, query_only)
    await _record_outcome(db, user_id, task_id, node_id, task_version, outcome, status)


async def loop(sessions):
    while True:
        await asyncio.sleep(3)
        async with sessions() as db:
            await expire(db)
            ids = list(await db.scalars(select(Task.task_id).where(Task.status.not_in(TERMINAL))))
        for key in ids:
            async with sessions() as db:
                try:
                    await tick(db, key, HttpWealthBankApi())
                except Exception:
                    await db.rollback()
                    logger.warning('理财任务待核对，保留原节点和操作号')
