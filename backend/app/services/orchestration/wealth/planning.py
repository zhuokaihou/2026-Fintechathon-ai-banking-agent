"""理财画像、持久化计划与目标选择。

由原 orchestration 下的 wealth_profile.py, wealth_plan.py, wealth_selection.py, wealth_planning_continuation.py 合并而来。
"""
from ...audit.spans import audited
from uuid import uuid4
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ....integrations.wealth_authorization import lock_profile, WealthPolicyError
from ....integrations.wealth_bank_api import HttpWealthBankApi
from ....models.wealth import WealthGoalORM, WealthProfileORM, WealthPlanORM, WealthAuthorizationORM, WealthConversationORM, WealthTaskORM
from ....schemas.wealth import InvestmentCommand, PlanConfirmation, PersonalConfirmation
from decimal import Decimal
from ....domain.wealth_limits import MAX_EXECUTION_ITEMS
from ....integrations.bank_api import BankApiError, BankResponseUnknown
from ....domain.wealth import units
from copy import deepcopy
from collections import defaultdict
from ....schemas.wealth_selection import PortfolioPrepare
from . import tasks
from .targets import difference_actions, execution_targets, reject, require_no_pending_target_exposure


async def owned_plan(db: AsyncSession, user_id: str, plan_id: str) -> WealthPlanORM:
    """归属检查先于计划读取或变更。"""
    row = await db.get(WealthPlanORM, plan_id, populate_existing=True)
    if row is None or row.user_id != user_id:
        raise WealthPolicyError("方案不存在", "NOT_FOUND", 404)
    return row


async def confirmation_commands(db: AsyncSession, user_id: str, plan_id: str, version: int) -> list[InvestmentCommand]:
    """只预览当前未提交整份方案，不能通过删掉验证项遗漏某笔。"""
    row = await owned_plan(db, user_id, plan_id)
    if row.version != version or row.status != "AWAITING_CONFIRMATION":
        raise WealthPolicyError("方案已更新或已经受理，请核对当前版本", "STALE_PLAN")
    commands = [InvestmentCommand.model_validate(item["command"]) for item in row.data["items"]
                if item["status"] == "AWAITING_CONFIRMATION"]
    if not commands:
        raise WealthPolicyError("没有待确认订单；保留现金无需验证", "INVALID_PLAN", 422)
    return commands


@audited("wealth")
async def preview_all(db: AsyncSession, user_id: str, plan_id: str, version: int, bank: HttpWealthBankApi) -> dict:
    """整页预览，每笔仍绑定独立操作号和披露摘要。"""
    from ....integrations import wealth_authorization as policy
    commands = await confirmation_commands(db, user_id, plan_id, version)
    authorized = set(await db.scalars(select(WealthAuthorizationORM.operation_id).where(
        WealthAuthorizationORM.operation_id.in_([c.operation_id for c in commands]))))
    # Before a preview has ever been issued, these are only internal drafts.
    # Bind their first visible review to current facts; never replace an issued
    # authorization or carry its consent/MFA across a different quote.
    inputs = [c if c.operation_id in authorized else c.model_copy(update={
        'command_version': 2 if c.redemption_mode == 'quick' else 1,
        'nav_quote_id': None, 'quoted_cash_fen': None, 'context_id': None, 'context_epoch': None,
    }) for c in commands]
    await db.rollback()
    views = [await bank.precheck(user_id, command) for command in inputs]
    await policy.lock_profile(db, user_id)
    current = await confirmation_commands(db, user_id, plan_id, version)
    now_authorized = set(await db.scalars(select(WealthAuthorizationORM.operation_id).where(
        WealthAuthorizationORM.operation_id.in_([c.operation_id for c in commands]))))
    if now_authorized != authorized:
        raise WealthPolicyError('交易核对期间已有其他请求生成确认，请重试原操作', 'STALE_PLAN')
    if [c.model_dump() for c in current] != [c.model_dump() for c in commands]:
        raise WealthPolicyError('预览期间方案已变化，请重新预览', 'STALE_PLAN')
    plan = await owned_plan(db, user_id, plan_id)
    normalized = {v['command']['operation_id']: v['command'] for v in views}
    plan.data = {**plan.data, 'items': [{**item, 'command': normalized.get(item['command']['operation_id'], item['command'])}
        for item in plan.data['items']]}
    items = []
    for command, view in zip(commands, views):
        command = InvestmentCommand.model_validate(view['command'])
        auth = await policy.new_preview_authorization(db, user_id, command)
        items.append({**view, "command": command.model_dump(), "authorization_id": auth.authorization_id,
            "authorization_status": auth.status, "digest": auth.param_digest, "expires_at": policy.aware(auth.expires_at).isoformat()})
    from ....integrations.wealth_verification import verification_reference
    reference = verification_reference([await policy.owned_authorization(db,user_id,i["authorization_id"]) for i in items], grouped=True)
    await db.commit()
    return {"plan_id": plan_id, "version": version, "items": items, "verification_reference_id": reference}


async def refresh_purchase_review(db, user_id, plan_id, version, bank):
    """Renew an unsubmitted purchase review, never its consent or MFA evidence."""
    from ....integrations import wealth_authorization as policy
    from .tasks import require_plan_edit
    from .tasks import register_plan
    await policy.lock_profile(db, user_id)
    task = await require_plan_edit(db, user_id, plan_id)
    commands = await confirmation_commands(db, user_id, plan_id, version)
    row = await owned_plan(db, user_id, plan_id)
    if row.data['stage'] != 'BUY' or any(i['status'] != 'AWAITING_CONFIRMATION' for i in row.data['items']):
        raise WealthPolicyError('已有提交结果，请按原操作号核对成交，不能重新生成交易', 'RECONCILIATION_REQUIRED')
    for cmd in commands:
        await policy.require_current_plan(db, user_id, cmd)
    inputs = [c.model_copy(update={'operation_id': 'WO'+uuid4().hex, 'plan_version': version+1,
        'command_version': 1, 'nav_quote_id': None, 'quoted_cash_fen': None,
        'context_id': None, 'context_epoch': None}) for c in commands]
    await db.rollback()
    facts = await bank.assets(user_id)
    for account_id in {c.account_id for c in commands}:
        total = sum(c.amount_fen for c in commands if c.account_id == account_id)
        cash = next((a['available_fen'] for a in facts['cash'] if a['account_id'] == account_id), 0)
        if total > cash:
            raise WealthPolicyError(f'申购合计{total/100:.2f}元，借记账户可用{cash/100:.2f}元，还差{(total-cash)/100:.2f}元。'
                '请减少申购金额或向绑定借记账户补足资金后重试。', 'INSUFFICIENT_AVAILABLE_FUNDS')
    views = [await bank.precheck(user_id, c) for c in inputs]
    await policy.lock_profile(db, user_id)
    task = await require_plan_edit(db, user_id, plan_id)
    current = await confirmation_commands(db, user_id, plan_id, version)
    if [c.model_dump() for c in current] != [c.model_dump() for c in commands]:
        raise WealthPolicyError('交易核对期间方案已变化，请刷新当前方案', 'STALE_PLAN')
    for cmd in current:
        await policy.require_current_plan(db, user_id, cmd)
    authorizations = list(await db.scalars(select(WealthAuthorizationORM).where(
        WealthAuthorizationORM.operation_id.in_([c.operation_id for c in commands]))))
    if any(a.status == 'CONSUMED' for a in authorizations):
        raise WealthPolicyError('已有提交结果，请按原操作号核对成交', 'RECONCILIATION_REQUIRED')
    for auth in authorizations:
        auth.status = 'EXPIRED'
    row = await owned_plan(db, user_id, plan_id)
    previous = row.data['items']
    row.data = {**row.data, 'history': [*row.data.get('history', []),
        {'version': version, 'stage': row.data['stage'], 'items': previous}],
        'items': [{**item, 'command': view['command']} for item, view in zip(previous, views)]}
    row.version = version+1
    if task:
        await register_plan(db, user_id, task.session_id, task.context_id, plan_view(row), commit=False)
    await db.commit()
    preview = await preview_all(db, user_id, plan_id, version+1, bank)
    return {'plan': plan_view(await owned_plan(db, user_id, plan_id)), 'preview': preview}


@audited("wealth")
async def confirm_all(db: AsyncSession, user_id: str, plan_id: str, request: PlanConfirmation, bank: HttpWealthBankApi) -> dict:
    """一次本人确认，所有逐笔记录原子落库；任一失效则全部拒绝。"""
    from ....integrations import wealth_authorization as policy
    commands = await confirmation_commands(db, user_id, plan_id, request.version)
    rows = [await policy.owned_authorization(db, user_id, item.authorization_id) for item in request.items]
    if len(rows) != len(commands) or {row.operation_id for row in rows} != {cmd.operation_id for cmd in commands}:
        raise WealthPolicyError("必须确认当前方案全部选中订单，不能重复或遗漏", "STALE_PLAN")
    await db.rollback()
    for command in commands:
        checked = await bank.precheck(user_id, command)
        from ....domain.wealth_command import command_digest
        if checked['digest'] != command_digest(command):
            raise WealthPolicyError('成交规则已更新，请重新预览整份方案', 'PREVIEW_REQUIRED', 409)
    await policy.lock_profile(db, user_id)
    await confirmation_commands(db, user_id, plan_id, request.version)
    from .trading import require_no_pending_backtrack
    await require_no_pending_backtrack(db,user_id,plan_id)
    for item in request.items:
        await policy.record_confirmation(db, user_id, item.authorization_id,
            PersonalConfirmation(digest=item.digest, disclosure_version=item.disclosure_version, accepted=item.accepted), commit=False)
    await db.commit()
    return {"plan_id": plan_id, "version": request.version, "status": "AWAITING_MFA"}


@audited("wealth")
async def verify_all(db: AsyncSession, user_id: str, plan_id: str, request, bank: HttpWealthBankApi) -> dict:
    """一次统一第二因素验证当前方案，银行再次核对完整集合。"""
    from ....integrations import wealth_authorization as policy
    commands = await confirmation_commands(db, user_id, plan_id, request.version)
    ids = []
    for command in commands:
        row = (await db.scalars(select(WealthAuthorizationORM).where(WealthAuthorizationORM.operation_id == command.operation_id))).one_or_none()
        if row is None:
            raise WealthPolicyError("请先预览并确认整份方案", "CONFIRMATION_REQUIRED")
        row = await policy.owned_authorization(db, user_id, row.authorization_id)
        ids.append(row.authorization_id)
    await db.rollback()
    return await bank.call("POST", "/verify/batch", {"subject_user_id": user_id, "authorization_ids": ids,
        "plan_id": plan_id, **request.model_dump()})


def plan_view(row: WealthPlanORM) -> dict:
    """返回版本化快照和逐笔状态。"""
    return {"plan_id": row.plan_id, "version": row.version, "status": row.status, **row.data}


def _settled_fact(item: dict) -> bool:
    return item['status'] == 'SETTLED' and (item.get('bank_result') or {}).get('status') == 'SETTLED'


async def progress(db: AsyncSession, user_id: str, plan_id: str, bank: HttpWealthBankApi) -> dict:
    """核对每一笔银行事实；404或网络问题不释放占款或伪造失败。"""
    row = await owned_plan(db, user_id, plan_id)
    version = row.version
    original = row.data["items"]
    observations = [dict(item) for item in original]
    await db.rollback()
    for item in observations:
        if item["status"] in {"AWAITING_CONFIRMATION", "PAUSED", "REJECTED", "CANCELLED"}:
            continue
        try:
            fact = await bank.query(user_id, item["command"]["operation_id"])
            item["status"], item["bank_result"] = fact["status"], fact
        except BankApiError:
            item["status"] = "UNKNOWN"
    await lock_profile(db, user_id)
    row = await owned_plan(db, user_id, plan_id)
    if row.version != version:
        raise WealthPolicyError("计划已更新", "STALE_PLAN")
    # Bank reads are outside the profile lock. Keep facts saved by another
    # request while these observations were in flight.
    data = dict(row.data)
    items = [observations[index] if index < len(original) and item == original[index] else item
             for index, item in enumerate(data["items"])]
    statuses = {item["status"] for item in items}
    if items and statuses <= {"SETTLED"}:
        row.status = "AWAITING_CONFIRMATION" if data["stage"] == "SELL" and not data.get('manual_redemption') else "COMPLETED"
        if data.get('manual_redemption'):
            data['next_action'] = '赎回已全部成交，资金与持仓已刷新'
        elif data["stage"] == "SELL":
            data["next_action"] = "赎回已到账，请刷新可用现金并创建新购买版本，重新确认与强验证"
    elif "PAUSED" in statuses or statuses & {"REJECTED", "CANCELLED"}:
        row.status = "PAUSED"
        data["next_action"] = "未提交步骤已暂停；继续核对在途及成功订单，调整需创建新版本，不自动回滚"
    elif statuses & {"UNKNOWN", "SUBMITTING", "ACCEPTED", "PENDING_PRICING", "PENDING_CASH"}:
        row.status = "WAITING_SETTLEMENT"
    elif "SETTLED" in statuses:
        row.status = "PARTIALLY_COMPLETED"
    data["items"] = items
    row.data = data
    await db.commit()
    return plan_view(row)


@audited("wealth")
async def execute(db: AsyncSession, user_id: str, plan_id: str, version: int, bank: HttpWealthBankApi) -> dict:
    """纯申购全部原子占款，卖出逐笔执行；失败暂停剩余，不撤销成功。"""
    await lock_profile(db, user_id)
    row = await owned_plan(db, user_id, plan_id)
    items = row.data.get("items") or []
    if row.version == version and row.status == "COMPLETED" and items and all(map(_settled_fact, items)):
        result = plan_view(row)
        await db.rollback()
        return result
    from .trading import require_no_pending_backtrack
    await require_no_pending_backtrack(db,user_id,plan_id)
    if row.version != version or row.status not in {"AWAITING_CONFIRMATION", "EXECUTING", "WAITING_SETTLEMENT"}:
        raise WealthPolicyError("旧版本或不可执行方案", "STALE_PLAN")
    data = dict(row.data)
    pending = [dict(item) for item in data["items"] if item["status"] == "AWAITING_CONFIRMATION"]
    submissions = []
    for item in pending:
        auth = (await db.scalars(select(WealthAuthorizationORM).where(
            WealthAuthorizationORM.user_id == user_id,
            WealthAuthorizationORM.operation_id == item["command"]["operation_id"]))).first()
        if auth is None or auth.status != "VALID":
            raise WealthPolicyError("每笔都需要当前版本的本人确认及强验证", "AUTHORIZATION_REQUIRED")
        submissions.append({"subject_user_id": user_id, "command": item["command"], "authorization_id": auth.authorization_id})
    if not submissions:
        await db.rollback()
        return await progress(db, user_id, plan_id, bank)
    data["items"] = [{**item, "status": "SUBMITTING"} if item["status"] == "AWAITING_CONFIRMATION" else item for item in data["items"]]
    row.data, row.status = data, "EXECUTING"
    await db.commit()
    try:
        if data["stage"] == "BUY":
            await bank.call("POST", "/orders/batch", {"subject_user_id": user_id, "submissions": submissions})
        else:
            for index, item in enumerate(submissions):
                try:
                    await bank.submit(user_id, InvestmentCommand.model_validate(item["command"]), item["authorization_id"])
                except BankApiError as error:
                    if not isinstance(error, BankResponseUnknown):
                        for child in data["items"]:
                            if child["command"]["operation_id"] == item["command"]["operation_id"]:
                                child["status"] = "REJECTED"
                    # 后续尚未提交的卖出明确暂停，当前笔仍保留UNKNOWN核对。
                    for unsubmitted in submissions[index+1:]:
                        for child in data["items"]:
                            if child["command"]["operation_id"] == unsubmitted["command"]["operation_id"]:
                                child["status"] = "PAUSED"
                    raise
    except BankApiError as error:
        await lock_profile(db, user_id)
        row = await owned_plan(db, user_id, plan_id)
        current = list(row.data["items"])
        if row.version != version:
            raise WealthPolicyError("计划已更新", "STALE_PLAN")
        if current and all(map(_settled_fact, current)):
            result = plan_view(row)
            await db.rollback()
            return result
        if data["stage"] == "BUY" and not isinstance(error, BankResponseUnknown):
            data["items"] = [{**item, "status": "PAUSED"} if item["status"] == "SUBMITTING" else item for item in data["items"]]
        stopped = {item["command"]["operation_id"]: item["status"] for item in data["items"]
                   if item["status"] in {"PAUSED", "REJECTED"}}
        for index, item in enumerate(current):
            if item["status"] in {"SUBMITTING", "UNKNOWN"} and (status := stopped.get(item["command"]["operation_id"])):
                current[index] = {**item, "status": status}
        row.data = {**row.data, "items": current, "last_error": {"code": error.code, "message": error.message}}
        row.status = "PAUSED"
        await db.commit()
    return await progress(db, user_id, plan_id, bank)


def prepared_view(row):
    return {'portfolio_id': row.data['portfolio_id'], 'portfolio_version': row.data['portfolio_version'],
            'execution_plan_id': row.plan_id, 'execution_plan_version': row.version,
            'actions': row.data['portfolio_actions'], 'stage': row.data['stage'],
            'execution_plan': plan_view(row)}


def _reconcile_positions(facts, snapshot):
    """按当前银行持仓核对可信快照中的持仓（份额编号、估值、可赎回份额）；返回按持仓聚合的银行事实。"""
    # Reconcile trusted snapshot positions against current bank lots, including
    # their IDs, valuation and redeemable units. Snapshot is never browser input.
    grouped = {}
    for lot in facts['lots']:
        if type(lot.get('product_version')) is not int or lot['product_version'] < 1:
            reject('持仓缺少明确产品历史版本', 'PRODUCT_VERSION_UNAVAILABLE', 409)
        key = (lot['account_id'], lot['product_id'], lot['product_version'])
        group = grouped.setdefault(key, {'lots': set(), 'value': 0, 'units': Decimal(0), 'redeemable': Decimal(0), 'nav': lot['nav']})
        if lot['market_value_fen'] is None:
            reject('银行持仓缺少估值', 'VALUATION_INCOMPLETE', 409)
        group['lots'].add(lot['lot_id'])
        group['value'] += lot['market_value_fen']
        group['units'] += units(lot['units'])
        group['redeemable'] += units(lot['redeemable_units'], positive=False)
    if len(grouped) != len(snapshot['positions']):
        reject('持仓范围已变化', 'STALE_SNAPSHOT', 409)
    for position in snapshot['positions']:
        group = grouped.get((position['account_id'], position['product_id'], position['product_version']))
        expected = (set(position['lot_ids']), position['market_value_fen'], units(position['units']),
                    units(position['redeemable_units'], positive=False), position['nav'])
        if not group or expected != (group['lots'], group['value'], group['units'], group['redeemable'], group['nav']):
            reject('持仓事实已变化', 'STALE_SNAPSHOT', 409)
    return grouped


async def _verified_inputs(db, user_id, portfolio_id, request, bank, source):
    """读取整体方案、资产快照和银行事实，并逐项核对三者一致。"""
    plan = await source.owned_plan(db, user_id, portfolio_id)
    if plan['portfolio_id'] != portfolio_id or plan['version'] != request.expected_version:
        reject('整体方案已更新，请重新核对', 'STALE_PORTFOLIO', 409)
    snapshot = await source.snapshot(db, user_id, plan['context_id'], bank)
    if (snapshot['snapshot_id'] != request.snapshot_id or plan['snapshot_id'] != request.snapshot_id
            or snapshot['asset_scope_id'] != plan['asset_scope_id'] or snapshot['context_id'] != plan['context_id']):
        reject('资产快照或范围已更新，请先重新修订整体目标', 'STALE_SNAPSHOT', 409)
    facts = await bank.assets(user_id)
    # Include zero/tiny targets and all relevant holdings. The existing loop
    # below still rejects unavailable or changed selected products explicitly.
    relevant = sorted({p['product_id'] for p in plan['selected_positions']} |
                      {p['product_id'] for p in snapshot['positions']})
    products = await bank.selected_products(user_id, relevant)
    real_accounts = {a['account_id']: a for a in facts['cash'] if a['account_type'] != 'credit'}
    if facts['context_id'] != plan['context_id'] or set(snapshot['account_ids']) != set(real_accounts):
        reject('整体资产范围与当前银行环境不一致', 'ACCOUNT_CONTEXT_MISMATCH', 409)
    if any(a != real_accounts.get(a['account_id']) for a in snapshot['accounts']):
        reject('现金或冻结已变化，请重新读取事实', 'STALE_SNAPSHOT', 409)
    grouped = _reconcile_positions(facts, snapshot)
    basis = (sum(a['balance_fen'] for a in real_accounts.values()) + sum(g['value'] for g in grouped.values())
             + facts['receivable_fen'])
    if snapshot['basis_fen'] != basis or snapshot['receivable_fen'] != facts['receivable_fen']:
        reject('整体资产或应收已变化', 'STALE_SNAPSHOT', 409)
    return plan, snapshot, facts, products


async def _check_selected_products(db, user_id, executable, catalog, snapshot):
    for item in executable['selected_positions']:
        product = catalog.get(item['product_id'])
        if (product is None or product['version'] != item['product_version']
                or product['disclosure']['version'] != item['disclosure_version']):
            reject('所选产品或披露版本已变化', 'RULE_VERSION_CHANGED', 409)
        if item.get('share_class') != product.get('share_class', product['rules'].get('share_class')):
            reject('所选具体份额与银行当前份额不一致', 'SELECTED_SHARE_IDENTITY_MISMATCH', 409)
        key = (item['account_id'], item['product_id'], item['product_version'])
        existing = next((p for p in snapshot['positions'] if (p['account_id'], p['product_id'], p['product_version']) == key), None)
        # A zero/tiny target is still a newly selected product. Check its actual
        # grade before difference_actions can silently omit a zero-sized order.
        # Maintaining/reducing a real existing holding remains an exit operation.
        if existing is None or item['target_fen'] > existing['market_value_fen']:
            from ....integrations.wealth_authorization import require_suitability
            await require_suitability(db, user_id, product['product_risk_level'])


async def _previous_execution(db, user_id, portfolio_id, plan, snapshot, payment_account_id):
    """该整体方案已有的执行映射。无需重算时返回 (现有视图, None)，否则返回 (None, 续写所需信息)。"""
    rows = list(await db.scalars(select(WealthPlanORM).where(WealthPlanORM.user_id == user_id)))
    previous = next((row for row in rows if row.data.get('portfolio_id') == portfolio_id), None)
    if not previous:
        session = next((s for s in await db.scalars(select(WealthConversationORM).where(WealthConversationORM.user_id == user_id))
                        if s.data.get('context_id') == plan['context_id'] and not s.data.get('closed')), None)
        return None, {'previous': None, 'execution_id': 'WP' + uuid4().hex, 'execution_version': 1, 'history': [],
                      'session_id': session.session_id if session else 'WC' + uuid4().hex}
    await tasks.require_plan_edit(db, user_id, previous.plan_id)
    if (previous.data['portfolio_version'] == plan['version'] and previous.data['portfolio_snapshot_id'] == snapshot['snapshot_id']
            and previous.data.get('payment_account_id') == payment_account_id):
        return prepared_view(previous), None
    if any(i['status'] != 'AWAITING_CONFIRMATION' for i in previous.data['items']):
        if previous.data['stage'] != 'SELL' or not all(i['status'] == 'SETTLED' for i in previous.data['items']):
            reject('已提交的原号须先核对，不能覆盖或再次购买', 'RECONCILIATION_REQUIRED', 409)
        task = await tasks.linked_plan_task(db, user_id, previous.plan_id)
        if not task:
            reject('缺少结算依赖记录', 'RECONCILIATION_REQUIRED', 409)
        from ....models.wealth import WealthTaskNodeORM
        nodes = list(await db.scalars(select(WealthTaskNodeORM).where(WealthTaskNodeORM.task_id == task.task_id)))
        if not any(n.kind == 'REREAD_CASH' and n.status == 'COMPLETED' for n in nodes):
            reject('须等待SETTLEMENT完成并重读实际现金', 'RECONCILIATION_REQUIRED', 409)
    history = deepcopy(previous.data.get('history', []))
    if previous.data['stage'] == 'SELL' and all(i['status'] == 'SETTLED' for i in previous.data['items']):
        history.append({'version': previous.version, 'stage': 'SELL', 'items': deepcopy(previous.data['items'])})
    return None, {'previous': previous, 'execution_id': previous.plan_id, 'execution_version': previous.version + 1,
                  'history': history, 'session_id': previous.data['session_id'],
                  'previous_data': deepcopy(previous.data), 'previous_status': previous.status}


async def _precheck_items(bank, user_id, active, execution_id, execution_version):
    """逐笔向银行预检差额动作，返回待本人确认的执行项。"""
    items = []
    for action in active:
        command = InvestmentCommand(operation_id='WO' + uuid4().hex, direction=action['direction'],
                                    product_id=action['product_id'], product_version=action['product_version'],
                                    disclosure_version=action['disclosure_version'], account_id=action['account_id'],
                                    amount_fen=action['amount_fen'], units=action['units'],
                                    plan_id=execution_id, plan_version=execution_version)
        preview = await bank.precheck(user_id, command)
        command = InvestmentCommand.model_validate(preview['command'])
        items.append({'command': command.model_dump(), 'reason': '整体目标与当前持仓的差额',
                      'status': 'AWAITING_CONFIRMATION', 'depends_on': []})
    return items


async def _bind_execution_row(db, user_id, portfolio_id, plan, run):
    """在用户锁内取得要写入的执行方案行；并发时已有同版本映射则返回 (现有视图, None)。"""
    if run['previous'] is not None:
        current_row = await owned_plan(db, user_id, run['execution_id'])
        if (current_row.version != run['execution_version'] - 1 or current_row.status != run['previous_status']
                or current_row.data != run['previous_data']):
            reject('执行方案已更新', 'STALE_PLAN', 409)
        await tasks.require_plan_edit(db, user_id, current_row.plan_id)
        for auth in await db.scalars(select(WealthAuthorizationORM).where(WealthAuthorizationORM.user_id == user_id)):
            if auth.command.get('plan_id') == current_row.plan_id and auth.status != 'CONSUMED':
                auth.status = 'EXPIRED'
        return None, current_row
    concurrent = next((p for p in await db.scalars(select(WealthPlanORM).where(WealthPlanORM.user_id == user_id))
                       if p.data.get('portfolio_id') == portfolio_id), None)
    if concurrent:
        if concurrent.data['portfolio_version'] == plan['version']:
            return prepared_view(concurrent), None
        reject('整体目标已有新执行映射', 'STALE_PLAN', 409)
    row = WealthPlanORM(plan_id=run['execution_id'], user_id=user_id, version=1, status='DRAFT', data={})
    db.add(row)
    if await db.get(WealthConversationORM, run['session_id']) is None:
        db.add(WealthConversationORM(session_id=run['session_id'], user_id=user_id, version=1,
                                     data={'context_id': plan['context_id'], 'history': [], 'pending': {}, 'candidates': []}))
    return None, row


async def _require_accounts_writable(db, user_id, items):
    # New operation IDs are not in the graph yet. Do not ask submission permission
    # until register_plan has bound them; still honor human/paused control now.
    affected_accounts = {i['command']['account_id'] for i in items}
    for task in await db.scalars(select(WealthTaskORM).where(WealthTaskORM.user_id == user_id,
                                                             WealthTaskORM.status.not_in(tasks.TERMINAL))):
        if not tasks.current_workspace_task(task):
            continue
        blocked = task.control_mode != 'AGENT' or task.status == 'PAUSED' or task.data.get('stop_new_submissions')
        if task.account_id in affected_accounts and blocked:
            reject('人工接管或暂停任务尚未交还，不能准备新交易', 'TASK_WRITE_BLOCKED', 409)


async def prepare(db, user_id, portfolio_id, request, bank, source):
    """把整体目标与当前持仓的差额准备成待本人确认的执行方案；卖出与买入分两个阶段。"""
    plan, snapshot, facts, products = await _verified_inputs(db, user_id, portfolio_id, request, bank, source)
    executable, payment_account_id = execution_targets(plan, snapshot, request.payment_account_id)
    require_no_pending_target_exposure(executable, facts['orders'])
    actions = difference_actions(executable, snapshot)
    catalog = {p['product_id']: p for p in products}
    # The preceding reads are detached facts. End their SQLite read snapshot
    # before acquiring the existing writer lock; another prepare/revision may
    # have committed in the meantime. The post-precheck reread below
    # still rejects changed plans, assets and execution mappings.
    await db.rollback()
    await lock_profile(db, user_id)
    await _check_selected_products(db, user_id, executable, catalog, snapshot)
    await lock_profile(db, user_id)
    existing, run = await _previous_execution(db, user_id, portfolio_id, plan, snapshot, payment_account_id)
    if existing is not None:
        await db.rollback()
        return existing
    if sum(len(h['items']) for h in run['history']) + len(actions) > MAX_EXECUTION_ITEMS:
        reject('完整执行历史超出接口容量；不会暗拆授权')
    stage = 'SELL' if any(a['direction'] == 'redeem' for a in actions) else 'BUY'
    active = [a for a in actions if a['direction'] == ('redeem' if stage == 'SELL' else 'purchase')]
    await db.rollback()  # Bank HTTP uses its own transaction; hold no SQLite writer lock.
    items = await _precheck_items(bank, user_id, active, run['execution_id'], run['execution_version'])
    # The bank can write quotes and audit records in a separate transaction.
    # Complete its post-precheck reads before taking the local writer lock.
    current_plan = await source.owned_plan(db, user_id, portfolio_id)
    if current_plan != plan:
        reject('预检期间整体目标已修订', 'STALE_PORTFOLIO', 409)
    current_snapshot = await source.snapshot(db, user_id, plan['context_id'], bank)
    if current_snapshot['snapshot_id'] != snapshot['snapshot_id']:
        reject('预检期间银行资产已变化，请重新修订', 'STALE_SNAPSHOT', 409)
    await db.rollback()
    # Serialize the local mapping and keep a concurrent prepare's newer version.
    await lock_profile(db, user_id)
    existing, row = await _bind_execution_row(db, user_id, portfolio_id, plan, run)
    if existing is not None:
        await db.rollback()
        return existing
    await _require_accounts_writable(db, user_id, items)
    profile = await db.get(WealthProfileORM, user_id)
    goals = list(await db.scalars(select(WealthGoalORM).where(WealthGoalORM.user_id == user_id)))
    session_id = run['session_id']
    row.version = run['execution_version']
    row.status = 'AWAITING_CONFIRMATION' if items else 'COMPLETED'
    row.data = {
        'portfolio_id': portfolio_id, 'portfolio_version': plan['version'], 'portfolio_snapshot_id': snapshot['snapshot_id'],
        'context_id': plan['context_id'], 'portfolio_actions': actions, 'portfolio_plan': plan,
        'portfolio_snapshot': snapshot, 'session_id': session_id, 'payment_account_id': payment_account_id,
        'request': {'kind': 'adjustment', 'account_id': active[0]['account_id'] if active else snapshot['account_ids'][0]},
        'stage': stage, 'items': items, 'history': run['history'], 'snapshot': facts,
        'profile_version': profile.version if profile else 1,
        'goal_versions': {g.goal_id: g.version for g in goals},
        'configuration': {'investment_fen': sum(a['amount_fen'] for a in active),
                          'retained_cash_fen': plan['cash_residual_fen'], 'unallocated_fen': 0},
        'notice': '整体差额尚未交易；本人确认和统一验证码后才能提交。卖出后须到账、重读现金并重新确认买入。'}
    await db.flush()
    if items:
        await tasks.register_plan(db, user_id, session_id, plan['context_id'], plan_view(row), commit=False)
    await db.commit()
    return prepared_view(row)


def assert_redemption_effects(original,current,items):
    expected_units=defaultdict(Decimal);actual_units=defaultdict(Decimal)
    balances={a['account_id']:a['balance_fen'] for a in original['cash'] if a['account_type']!='credit'}
    for lot in original['lots']:expected_units[(lot['account_id'],lot['product_id'],lot['product_version'])]+=Decimal(lot['units'])
    for item in items:
        command=item['command'];result=item['bank_result']
        if command['direction']!='redeem' or result.get('status')!='SETTLED' or result.get('operation_id')!=command['operation_id']:
            reject('赎回尚未全部核实到账，不能进入申购','PLANNING_REDEMPTION_NOT_SETTLED',409)
        expected_units[(command['account_id'],command['product_id'],command['product_version'])]-=Decimal(command['units'])
        cash=(result.get('details',{}).get('actual') or {}).get('cash_fen')
        if type(cash) is not int:reject('无法核实赎回实际到账金额','PLANNING_REDEMPTION_NOT_SETTLED',409)
        balances[command['account_id']]+=cash
    for lot in current['lots']:actual_units[(lot['account_id'],lot['product_id'],lot['product_version'])]+=Decimal(lot['units'])
    if ({k:v for k,v in expected_units.items() if v}!={k:v for k,v in actual_units.items() if v}
        or balances!={a['account_id']:a['balance_fen'] for a in current['cash'] if a['account_type']!='credit'}
        or original['context_id']!=current['context_id']):
        reject('赎回之外的资金或持仓也发生了变化，请重新生成规划；已到账现金保留。','PLANNING_EXTRA_ASSET_CHANGE',409)


async def continue_purchase(db,user_id,execution_id,version,bank,source):
    async with source.continuation_lock:
        row=await owned_plan(db,user_id,execution_id)
        if row.version!=version:reject('赎回执行版本已变化','STALE_PLAN',409)
        if row.data.get('stage')!='SELL' or not row.data.get('portfolio_plan',{}).get('planning'):
            reject('此交易不是可接续的增量规划赎回阶段','PLANNING_CONTINUATION_INVALID',409)
        cached=row.data.get('incremental_continuation')
        if cached:return deepcopy(cached)
        task=await tasks.require_plan_edit(db,user_id,execution_id)
        if task and (task.status=='PAUSED' or task.data.get('stop_new_submissions') or task.data.get('session_closed')):
            reject('任务已暂停或结束，请重新规划；已到账现金保留。','TASK_WRITE_BLOCKED',409)
        await db.rollback()
        redemption=await progress(db,user_id,execution_id,bank)
        if not redemption['items'] or any(i['status']!='SETTLED' for i in redemption['items']):
            reject('请先核实全部赎回已到账，未知或部分完成的结果不能发起申购。','PLANNING_REDEMPTION_NOT_SETTLED',409)
        row=await owned_plan(db,user_id,execution_id)
        previous=deepcopy(row.data)
        current=await bank.assets(user_id)
        assert_redemption_effects(previous['snapshot'],current,previous['items'])
        # No original consent, verification, or authorization is copied.
        plan=await source.resume_planning(db,user_id,previous['portfolio_plan'],bank)
        if any(plan['planning']['redemption_totals_fen']):
            reject('到账费用或净值变化后仍需减持，请重新规划并确认；不会自动追加赎回。','PLANNING_RECALCULATION_REQUIRED',409)
        prepared=await prepare(db,user_id,plan['portfolio_id'],PortfolioPrepare(
            expected_version=plan['version'],snapshot_id=plan['snapshot_id'],payment_account_id=previous.get('payment_account_id')),bank,source)
        response={'plan':plan,'prepared':prepared}
        row=await owned_plan(db,user_id,execution_id)
        row.data={**row.data,'incremental_continuation':response}
        row.status='COMPLETED'
        task=await tasks.linked_plan_task(db,user_id,execution_id)
        if task:
            # All original bank operations were just proven settled. Close the
            # old waiting BUY gate; the new BUY graph requires its own MFA.
            from sqlalchemy import select
            from ....models.wealth import WealthTaskNodeORM
            for node in await db.scalars(select(WealthTaskNodeORM).where(WealthTaskNodeORM.task_id==task.task_id)):
                if node.kind in {'SETTLEMENT','REREAD_CASH','BUY_PLAN','RESULT'}:node.status='COMPLETED'
            task.status='COMPLETED';task.waiting_reason=None
        await db.commit()
        return response
