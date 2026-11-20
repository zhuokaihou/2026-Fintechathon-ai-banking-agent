"""理财交易：申购/赎回批次、执行恢复与 NOVA 回退保护。

由原 orchestration 下的 wealth_nova_guard.py, wealth_settled_budget.py, wealth_execution.py, wealth_target_purchase.py, wealth_redemption_batch.py 合并而来。
"""
from sqlalchemy import select
from ....models.wealth import WealthConversationORM, WealthAuthorizationORM, WealthExecutionORM, WealthPlanORM, WealthProfileORM, WealthGoalORM
from ....integrations.wealth_authorization import WealthPolicyError, lock_profile
from ...audit.spans import audited
from sqlalchemy.ext.asyncio import AsyncSession
from ....integrations.bank_api import BankApiError, BankResponseUnknown
from ....integrations.wealth_bank_api import HttpWealthBankApi
from ....schemas.wealth import InvestmentCommand
import hashlib
import json
from uuid import uuid5, NAMESPACE_URL
from . import planning


async def require_no_pending_backtrack(db,user_id,plan_id):
    if not plan_id:return
    rows=await db.scalars(select(WealthConversationORM).where(
        WealthConversationORM.user_id==user_id,WealthConversationORM.session_id.like('NW%')).execution_options(populate_existing=True))
    if any(r.data.get('execution_plan_id')==plan_id and r.data.get('pending_backtrack') for r in rows):
        raise WealthPolicyError('请先在卡片确认或取消回退，当前不会确认、验证或提交交易','BACKTRACK_PENDING',409)


async def record(db: AsyncSession, user_id: str, operation_id: str, authorization_id: str,
                 status: str, result: dict) -> None:
    """短事务记录观察；不靠此表判断账款可以释放。"""
    await lock_profile(db, user_id)
    row = await db.get(WealthExecutionORM, operation_id)
    if row is None:
        db.add(WealthExecutionORM(operation_id=operation_id, user_id=user_id,
            authorization_id=authorization_id, status=status, result=result))
    else:
        row.status, row.result = status, result
    await db.commit()


@audited("wealth")
async def execute(db: AsyncSession, user_id: str, authorization_id: str, bank: HttpWealthBankApi) -> dict:
    """先核对原编号；查询404后只允许同号同参显式提交。"""
    row = await db.get(WealthAuthorizationORM, authorization_id)
    if row is None or row.user_id != user_id:
        raise WealthPolicyError("预览不存在", "NOT_FOUND", 404)
    command = InvestmentCommand.model_validate(row.command)
    if command.plan_id:
        raise WealthPolicyError("组合子单请从方案入口原子受理", "PLAN_EXECUTION_REQUIRED")
    await db.rollback()
    try:
        fact = await bank.query(user_id, command.operation_id)
    except BankResponseUnknown as error:
        await record(db, user_id, command.operation_id, authorization_id, "UNKNOWN", {"code": error.code})
        raise
    except BankApiError as error:
        if error.status_code != 404:
            raise
        await record(db, user_id, command.operation_id, authorization_id, "SUBMITTING", {})
        try:
            fact = await bank.submit(user_id, command, authorization_id)
        except BankResponseUnknown as unknown:
            await record(db, user_id, command.operation_id, authorization_id, "UNKNOWN", {"code": unknown.code})
            raise
        except BankApiError as rejected:
            await record(db, user_id, command.operation_id, authorization_id, "REJECTED", {"code": rejected.code})
            raise
    await record(db, user_id, command.operation_id, authorization_id, fact["status"], fact)
    from .lifecycle import prune_tasks
    await prune_tasks(db,user_id);await db.commit()
    return fact


@audited("wealth")
async def prepare_target_purchase(db, user_id, bank, request):
    plan_id = 'WP' + uuid5(NAMESPACE_URL, user_id + ':' + request.request_id).hex
    payload = request.model_dump(mode='json')
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    await lock_profile(db, user_id)
    row = await db.get(WealthPlanORM, plan_id, populate_existing=True)
    if row and (row.user_id != user_id or row.data.get('target_request_hash') != fingerprint):
        raise WealthPolicyError('同一请求号不能改变申购输入', 'IDEMPOTENCY_CONFLICT', 409)
    if row:
        result = planning.plan_view(row)
        await db.rollback()
    else:
        await db.rollback()
        contexts = await bank.call('POST', '/contexts', {'subject_user_id':user_id})
        context = next((c for c in contexts['items'] if c['context_id'] == request.context_id), None)
        facts = await bank.assets(user_id)
        if not context or contexts['selected'] != request.context_id or facts.get('context_id') != request.context_id:
            raise WealthPolicyError('理财环境已变化，请刷新已选产品', 'STALE_CONTEXT', 409)
        account = next((a for a in facts['cash'] if a['account_id'] == context['account_id']
                        and a['account_type'] in {'savings','checking'}), None)
        if not account:
            raise WealthPolicyError('当前理财绑定的借记账户不可用', 'CASH_ACCOUNT_REQUIRED', 409)
        total = sum(item.amount_fen for item in request.items)
        if total > account['available_fen']:
            available = account['available_fen']
            raise WealthPolicyError(f'申购合计{total / 100:.2f}元，借记账户可用{available / 100:.2f}元，'
                f'还差{(total - available) / 100:.2f}元。请减少申购金额或向绑定借记账户补足资金后重试。',
                'INSUFFICIENT_AVAILABLE_FUNDS', 409)
        commands = []
        for index, item in enumerate(request.items):
            cmd = InvestmentCommand(**item.model_dump(), account_id=account['account_id'], direction='purchase',
                operation_id='WO'+uuid5(NAMESPACE_URL, plan_id+':'+str(index)).hex,
                plan_id=plan_id, plan_version=1)
            # Context and quote bindings are established by the bank, not by
            # assigning an unverified v2 command in the browser.
            checked = await bank.precheck(user_id, cmd)
            commands.append({'command':checked['command'], 'reason':'本人逐产品指定申购金额',
                             'status':'AWAITING_CONFIRMATION', 'depends_on':[]})
        await lock_profile(db, user_id)
        row = await db.get(WealthPlanORM, plan_id, populate_existing=True)
        if row:
            if row.data.get('target_request_hash') != fingerprint:
                raise WealthPolicyError('同一请求号不能改变申购输入', 'IDEMPOTENCY_CONFLICT', 409)
        else:
            profile = await db.get(WealthProfileORM, user_id)
            goals = list(await db.scalars(select(WealthGoalORM).where(WealthGoalORM.user_id == user_id)))
            row = WealthPlanORM(plan_id=plan_id, user_id=user_id, version=1, status='AWAITING_CONFIRMATION', data={
                'manual_purchase':True, 'target_request_hash':fingerprint, 'context_id':request.context_id,
                'stage':'BUY', 'items':commands, 'history':[],
                'request':{**payload, 'kind':'target_purchase', 'account_id':account['account_id']},
                'configuration':{'investment_fen':total, 'retained_cash_fen':account['available_fen']-total,
                                 'unallocated_fen':0},
                'profile_version':profile.version, 'goal_versions':{g.goal_id:g.version for g in goals},
                'notice':'仅汇总本人指定的申购金额，一次确认与统一验证，不调用资产配置或计算推荐比例'})
            db.add(row)
            await db.flush()
            from .tasks import register_plan
            await register_plan(db, user_id, plan_id, request.context_id, planning.plan_view(row), commit=False)
        await db.commit()
        result = planning.plan_view(row)
    preview = None
    if result['status'] == 'AWAITING_CONFIRMATION' and all(i['status'] == 'AWAITING_CONFIRMATION' for i in result['items']):
        try:
            preview = await planning.preview_all(db, user_id, plan_id, result['version'], bank)
        except (BankApiError, WealthPolicyError) as error:
            if error.code not in {'QUOTE_CHANGED', 'AUTHORIZATION_EXPIRED', 'PREVIEW_REQUIRED'}:
                raise
            await db.rollback()
            # One bounded automatic renewal. Old confirmations are invalidated;
            # the response still requires a new explicit confirmation and MFA.
            return await planning.refresh_purchase_review(db, user_id, plan_id, result['version'], bank)
        result = planning.plan_view(await planning.owned_plan(db, user_id, plan_id))
    return {'plan':result, 'preview':preview}


@audited("wealth")
async def prepare_redemption_batch(db, user_id, bank, request):
    plan_id = 'WR' + uuid5(NAMESPACE_URL, user_id + ':' + request.request_id).hex
    payload = request.model_dump(mode='json')
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    await lock_profile(db, user_id)
    if request.session_id:
        session = await db.get(WealthConversationORM, request.session_id, populate_existing=True)
        if not session or session.user_id != user_id or session.data.get('closed'):
            raise WealthPolicyError('会话已关闭或不可用', 'SESSION_CLOSED', 409)
        if session.data.get('context_id', 'legacy-v1') != request.items[0].context_id:
            raise WealthPolicyError('会话资金范围已变化', 'STALE_CONTEXT', 409)
    row = await db.get(WealthPlanORM, plan_id, populate_existing=True)
    if row and (row.user_id != user_id or row.data.get('redemption_request_hash') != fingerprint):
        raise WealthPolicyError('同一请求号不能改变赎回输入', 'IDEMPOTENCY_CONFLICT', 409)
    if row:
        result = planning.plan_view(row)
        await db.rollback()
    else:
        await db.rollback()
        commands = []
        for index, item in enumerate(request.items):
            converted = await bank.call('POST', '/redemptions/preview', {
                **item.model_dump(mode='json'), 'subject_user_id': user_id,
                'operation_id': 'WO' + uuid5(NAMESPACE_URL, plan_id + ':' + str(index)).hex})
            command = {**converted['preview']['command'], 'plan_id': plan_id, 'plan_version': 1}
            commands.append({'command': command, 'reason': converted['notice'],
                             'status': 'AWAITING_CONFIRMATION', 'depends_on': []})
        await lock_profile(db, user_id)
        row = await db.get(WealthPlanORM, plan_id, populate_existing=True)
        if row:
            if row.data.get('redemption_request_hash') != fingerprint:
                raise WealthPolicyError('同一请求号不能改变赎回输入', 'IDEMPOTENCY_CONFLICT', 409)
        else:
            profile = await db.get(WealthProfileORM, user_id)
            goals = list(await db.scalars(select(WealthGoalORM).where(WealthGoalORM.user_id == user_id)))
            row = WealthPlanORM(plan_id=plan_id, user_id=user_id, version=1, status='AWAITING_CONFIRMATION', data={
                'manual_redemption': True, 'redemption_request_hash': fingerprint,
                'context_id': request.items[0].context_id, 'stage': 'SELL', 'items': commands,
                'configuration': {}, 'history': [], 'request': payload,
                'profile_version': profile.version, 'goal_versions': {g.goal_id:g.version for g in goals},
                'notice': '按本人逐项输入赎回；一次确认和统一验证，不计算资产配置或后续买入'})
            db.add(row)
            await db.flush()
            # Preserve the same per-operation pause/handoff/dependency checks as
            # the existing single-holding entry, while authorizing the set once.
            from .tasks import create_command
            for child in commands:
                await create_command(db, user_id, request.session_id or plan_id, request.items[0].context_id,
                    InvestmentCommand.model_validate(child['command']), holding_redemption=True, commit=False)
        await db.commit()
        result = planning.plan_view(row)
    preview = None
    if result['status'] == 'AWAITING_CONFIRMATION' and all(i['status'] == 'AWAITING_CONFIRMATION' for i in result['items']):
        preview = await planning.preview_all(db, user_id, plan_id, result['version'], bank)
        result = planning.plan_view(await planning.owned_plan(db, user_id, plan_id))
    return {'plan': result, 'preview': preview}
