"""理财结构化动作入口：把前端的只读查询、赎回预览、申购准备等动作分发到现有处理器。"""
from ...audit.spans import audited
from uuid import uuid4
from sqlalchemy import select
from ....domain.time import utc_now
from ....domain.time import BEIJING
from ....models.wealth import WealthConversationORM
from ....models.wealth import WealthTaskControlORM
from ....models.wealth import WealthTaskORM
from ....integrations.wealth_authorization import lock_profile
from ....integrations.wealth_authorization import WealthPolicyError
from datetime import datetime
from ....models.wealth_research import WealthChatRequestORM
from ....schemas.wealth import InvestmentCommand
from ....domain.wealth_synthetic import fingerprint
from decimal import Decimal
from copy import deepcopy
from types import SimpleNamespace
from ....schemas.wealth_action import WealthActionResultV1
from ....schemas.wealth_redemption import RedemptionRequest
from ....integrations import wealth_authorization as policy
from .tasks import create_command, owned, view


def envelope(task: dict, request_id: str | None=None, cards: dict | None=None) -> dict:
    return {'schema_version':'wealth-subtask-v1','child_task_id':task['task_id'],
        'session_id':task['session_id'],'parent_task_id':task.get('parent_task_id'),'request_id':request_id,
        'session_version':(cards or {}).get('version'),
        'version':task['version'],'requirement_version':task.get('requirement_version'),
        'status':task['status'],'waiting_reason':task['waiting_reason'],
        'cards':cards or {},'result':task,'error':None,'code':(cards or {}).get('code')}


async def select_main(db,user_id,task_id,body,bank):
    scope=(await bank.call('POST','/contexts',{'subject_user_id':user_id}))['selected']
    await lock_profile(db,user_id)
    task=await owned(db,user_id,task_id)
    if task.context_id!=scope:raise WealthPolicyError('主任务不在当前资金范围','STALE_CONTEXT',409)
    key=user_id+':'+body['request_id'];digest=fingerprint(['select_main',task_id,body])
    old=await db.get(WealthTaskControlORM,key)
    if old:
        if old.digest!=digest:raise WealthPolicyError('请求编号冲突','IDEMPOTENCY_CONFLICT',409)
        return old.result
    if task.version!=body['expected_version']:raise WealthPolicyError('任务已变化','STALE_TASK',409)
    session=await db.get(WealthConversationORM,task.session_id)
    if session is None or session.user_id!=user_id:raise WealthPolicyError('会话不存在','NOT_FOUND',404)
    task_view=await view(db,task)
    command=next((n.get('command') for n in reversed(task_view['nodes'])
        if n['kind']=='SUBMIT' and n.get('command') and n['status']!='CANCELLED'),None)
    session.data={**session.data,'active_task':{'task_id':task_id,'version':task.version},
        'active_command':command,
        'active_plan':{'plan_id':task.data['plan_id'],'version':task.data['plan_version']} if task.data.get('plan_id') else None,
        'requirements':task.data.get('requirements',session.data.get('requirements'))}
    session.version+=1
    result=envelope(await view(db,task),body['request_id'])
    result['session_version']=session.version
    db.add(WealthTaskControlORM(request_key=key,task_id=task_id,actor_id=user_id,action='select_main',digest=digest,result=result,occurred_at=utc_now()))
    await db.commit()
    return result


READ_ACTIONS=['list_orders','list_positions','show_wealth_returns','show_product_detail','compare_products']


def reject(message,code='INVALID_SELECTION',status=409):
    raise policy.WealthPolicyError(message,code,status)


def quantity(scaled):return f'{scaled//10000}.{scaled%10000:04d}'


def positions(facts):
    grouped={}
    for lot in facts['lots']:
        key=f"{lot['account_id']}:{lot['product_id']}:{lot['product_version']}"
        grouped.setdefault(key,[]).append(lot)
    rows=[]
    for key,lots in sorted(grouped.items()):
        first=lots[0]
        def total(field):return sum(int(Decimal(x[field])*10000) for x in lots)
        def known(field):return None if any(x.get(field) is None for x in lots) else sum(x[field] for x in lots)
        value=known('market_value_fen');basis=facts['asset_summary']['total_assets_fen']
        same=all(x.get('nav')==first.get('nav') and x.get('nav_date')==first.get('nav_date') for x in lots)
        rows.append(dict(object_type='positions',position_key=key,account_id=first['account_id'],product_id=first['product_id'],
            product_version=first['product_version'],product_name=first['product_name'],disclosure_version=first.get('disclosure_version'),
            share_class=first.get('share_class'),lot_ids=[x['lot_id'] for x in lots],lots=lots,
            units=quantity(total('units')),redeemable_units=quantity(total('redeemable_units')),
            held_units=quantity(total('held_units')),locked_units=quantity(total('locked_units')),
            market_value_fen=value,unrealized_pnl_fen=known('unrealized_pnl_fen'),cost_fen=sum(x['cost_fen'] for x in lots),
            total_ratio=str(Decimal(value)/Decimal(basis)) if basis and value is not None else None,
            nav=first.get('nav') if same else None,nav_date=first.get('nav_date') if same else None,
            daily_metric=first.get('daily_metric') if same else None))
    return rows


class _Action:
    """一次结构化动作的共享状态：输入、银行事实，以及处理器写入的结果。"""

    def __init__(self, db, user_id, bank, request, facts, row, handlers, portfolio_source):
        self.db = db
        self.user_id = user_id
        self.bank = bank
        self.request = request
        self.facts = facts
        self.row = row
        self.handlers = handlers
        self.portfolio_source = portfolio_source
        self.params = request.params
        self.action = request.action
        self.selection = request.selection_context
        self.held = positions(facts)
        self.catalog = None
        self.data = None
        self.status = 'ok'
        self.message = '查询完成'
        self.required = []

    async def products(self):
        if self.catalog is None:
            p, action, selection = self.params, self.action, self.selection
            if selection and selection.object_type == 'products':
                codes = [ref.rsplit(':', 1)[0] for ref in selection.ids]
            elif action == 'compare_products':
                codes = p.get('product_ids')
            elif action == 'show_product_detail' and p.get('product_id'):
                codes = [p['product_id']]
            else:
                codes = None
            if codes is not None and hasattr(self.bank, 'selected_products'):
                self.catalog = await self.bank.selected_products(self.user_id, codes)
            elif hasattr(self.bank, 'call'):
                self.catalog = await self.bank.call('POST', '/catalog', {
                    'subject_user_id': self.user_id, 'facts_only': True, 'policy_references': True})
            else:
                self.catalog = await self.bank.products(self.user_id)
        return self.catalog

    def clarify(self, field, reason, options=None):
        self.status = 'clarify'
        self.message = reason
        self.required.append(dict(field=field, reason=reason, options=options))

    def match(self, kind, ids):
        if self.selection and (self.selection.object_type != kind or set(self.selection.ids) != set(ids)):
            reject('参数对象与已选对象不一致', 'SELECTION_MISMATCH')

    def block(self, code, message):
        self.status = 'blocked'
        self.message = message
        self.data = {'code': code, 'reason': message}


async def _validate_selection(ctx):
    selection = ctx.selection
    if not selection:
        return
    if selection.object_type == 'orders':
        valid = {x['operation_id'] for x in ctx.facts['orders']}
    elif selection.object_type == 'positions':
        valid = {x['position_key'] for x in ctx.held}
    else:
        valid = {f"{x['product_id']}:{x['version']}" for x in await ctx.products()}
    if not set(selection.ids) <= valid:
        reject('选择对象不属于当前范围或版本', 'OBJECT_SCOPE_MISMATCH')


async def _list_table(ctx):
    p, facts = ctx.params, ctx.facts
    kind = 'orders' if ctx.action == 'list_orders' else 'positions'
    if ctx.selection and ctx.selection.object_type != kind:
        reject('订单与持仓的选择不能混用', 'SELECTION_MISMATCH')
    if p['page'] is None:
        ctx.clarify('page', '请选择页码')
    if p['page_size'] is None:
        ctx.clarify('page_size', '请选择每页行数')
    if ctx.required:
        return
    orders = [{**x, 'object_type': 'orders'} for x in facts['orders']]
    orders.sort(key=lambda x: x['operation_id'])
    orders.sort(key=lambda x: x.get('accepted_at') or '', reverse=True)
    items = orders if kind == 'orders' else ctx.held
    total = len(items)
    pages = max(1, (total + p['page_size'] - 1) // p['page_size'])
    page = min(p['page'], pages)
    data = dict(object_type=kind, scope_key=facts['asset_summary']['asset_scope_id'],
                rows=items[(page - 1) * p['page_size']:page * p['page_size']],
                page=page, page_size=p['page_size'], pages=pages, total=total)
    # Shared complete tables page the full authorized snapshot locally,
    # preserving independent cross-page selections. Existing paged fields
    # remain compatible; no second bank read or per-card narrowed scope.
    data['table_data'] = dict(object_type=data['object_type'], scope_key=data['scope_key'], rows=items,
                              business_date=datetime.fromisoformat(facts['business_at']).astimezone(BEIJING).date().isoformat())
    data['snapshot_id'] = facts['asset_summary']['snapshot_id']
    ctx.data = data


async def _show_returns(ctx):
    p, selection = ctx.params, ctx.selection
    if selection:
        if selection.object_type != 'positions':
            reject('收益入口需要持仓对象', 'SELECTION_MISMATCH')
        ids = {x['product_id'] for x in ctx.held if x['position_key'] in selection.ids}
        if p['scope'] == 'product' and ids != {p['product_id']}:
            reject('收益产品与选择不一致', 'SELECTION_MISMATCH')
    data = await ctx.bank.call('POST', '/returns', {'subject_user_id': ctx.user_id, **p})
    if data['asset_scope_id'] != ctx.facts['asset_summary']['asset_scope_id']:
        reject('资产授权范围已变化，请刷新后重新查询', 'STALE_CONTEXT')
    ctx.data = data


async def _selected_product(ctx):
    """所选单个持仓、订单或产品对应的 (product_id, version)。"""
    selection = ctx.selection
    if len(selection.ids) != 1:
        reject('产品详情需要明确一个对象', 'SELECTION_MISMATCH')
    if selection.object_type == 'positions':
        chosen = next(x for x in ctx.held if x['position_key'] == selection.ids[0])
        return chosen['product_id'], chosen['product_version']
    if selection.object_type == 'orders':
        chosen = next(x for x in ctx.facts['orders'] if x['operation_id'] == selection.ids[0])
        return chosen['product_id'], chosen['product_version']
    chosen = next(x for x in await ctx.products() if f"{x['product_id']}:{x['version']}" == selection.ids[0])
    return chosen['product_id'], chosen['version']


async def _show_product_detail(ctx):
    p = ctx.params
    if ctx.selection:
        selected_id, selected_version = await _selected_product(ctx)
        if ((p['product_id'] is not None and p['product_id'] != selected_id)
                or (p['product_version'] is not None and p['product_version'] != selected_version)):
            reject('产品详情参数与所选对象不一致', 'SELECTION_MISMATCH')
        p = ctx.params = {**p, 'product_id': selected_id, 'product_version': selected_version}
    if not p['product_id'] or p['product_version'] is None:
        options = [{'id': f"{x['product_id']}:{x['version']}", 'label': x['name']} for x in await ctx.products()]
        ctx.clarify('product_id', '请选择明确产品及版本', options)
    else:
        ctx.data = await ctx.bank.call('POST', '/product-detail', {'subject_user_id': ctx.user_id, **p})


async def _compare_products(ctx):
    p = ctx.params
    if not p['product_ids']:
        ctx.clarify('product_ids', '请选择2至4只不同产品')
        return
    rows = [x for x in await ctx.products() if x['product_id'] in p['product_ids']]
    if len(rows) != len(p['product_ids']):
        reject('部分产品不存在', 'PRODUCT_UNAVAILABLE', 404)
    if ctx.selection:
        ctx.match('products', [f"{x['product_id']}:{x['version']}" for x in rows])
    ctx.data = rows


async def _preview_order_cancellation(ctx):
    selection = ctx.selection
    ids = ctx.params['operation_ids'] or (selection.ids if selection and selection.object_type == 'orders' else None)
    if not ids:
        ctx.clarify('operation_ids', '请选择要核对撤单资格的订单')
        return
    ctx.match('orders', ids)
    if not set(ids) <= {x['operation_id'] for x in ctx.facts['orders']}:
        reject('订单不属于当前范围', 'OBJECT_SCOPE_MISMATCH')
    items = []
    for oid in ids:
        items.append(await ctx.bank.call('POST', f'/orders/{oid}/cancellation-eligibility', {'subject_user_id': ctx.user_id}))
    ctx.data = {'items': items}
    ctx.message = '仅查询撤单资格；仍须在原接口本人确认取消'


async def _preview_redemption(ctx):
    draft, selection, held = ctx.params['redemption'], ctx.selection, ctx.held
    if draft and draft['context_id'] != ctx.request.context_id:
        reject('赎回资金范围不一致', 'STALE_CONTEXT')
    ids = selection.ids if selection and selection.object_type == 'positions' else []
    if selection and selection.object_type != 'positions':
        reject('赎回只能选择持仓', 'SELECTION_MISMATCH')
    target = (draft or {}).get('position_key')
    if target:
        ctx.match('positions', [target])
    elif len(ids) == 1:
        target = ids[0]
    else:
        options = [{'id': x['position_key'], 'label': x['product_name'] + ' · ' + x['account_id']}
                   for x in held if not ids or x['position_key'] in ids]
        ctx.clarify('redemption.position_key', '请选择具体持仓；多只持仓需分别填写市值，不能自动均摊', options)
    mode = (draft or {}).get('input_mode')
    field = {'units': 'units', 'market_value': 'market_value_fen', 'holding_ratio': 'holding_ratio'}.get(mode)
    if not field or (draft or {}).get(field) is None:
        ctx.clarify('redemption.input', '请明确输入方式和赎回数量或市值')
    if ctx.required:
        return
    if target not in {x['position_key'] for x in held}:
        reject('持仓不属于当前范围', 'OBJECT_SCOPE_MISMATCH')
    account = next(x['account_id'] for x in held if x['position_key'] == target)
    open_tasks = list(await ctx.db.scalars(select(WealthTaskORM).where(
        WealthTaskORM.user_id == ctx.user_id, WealthTaskORM.account_id == account,
        WealthTaskORM.status.not_in(['COMPLETED', 'CANCELLED', 'PARTIAL_COMPLETED', 'FAILED']))))
    if any(t.control_mode != 'AGENT' or t.status == 'PAUSED' for t in open_tasks if not t.data.get('workspace_detached')):
        ctx.block('TASK_CONTROL_BLOCKED', '该账户存在人工接管或暂停任务，请先处理原任务')
        return
    normalized = RedemptionRequest.model_validate({**draft, 'position_key': target})
    data = await ctx.bank.call('POST', '/redemptions/preview', {
        **normalized.model_dump(mode='json'), 'subject_user_id': ctx.user_id,
        'operation_id': 'WO' + fingerprint([ctx.user_id, ctx.request.request_id])[:32]})
    command = InvestmentCommand.model_validate(data['preview']['command'])
    auth = await policy.new_preview_authorization(ctx.db, ctx.user_id, command)
    data['preview'] = {**data['preview'], 'authorization_id': auth.authorization_id, 'authorization_status': auth.status,
                       'expires_at': policy.aware(auth.expires_at).isoformat()}
    ctx.data = data
    ctx.message = '赎回预览已生成；尚未本人确认或提交'


async def _prepare_purchase(ctx):
    p = ctx.params
    for field in ('portfolio_id', 'expected_version', 'snapshot_id'):
        if p[field] is None:
            ctx.clarify(field, '请先选择当前整体配置版本')
    if ctx.required:
        return
    if ctx.portfolio_source is None:
        ctx.block('PORTFOLIO_PROVIDER_UNAVAILABLE', '整体配置服务尚未接入')
        return
    from .planning import prepare
    from ....schemas.wealth_selection import PortfolioPrepare
    body = PortfolioPrepare(expected_version=p['expected_version'], snapshot_id=p['snapshot_id'],
                            payment_account_id=p.get('payment_account_id'))
    ctx.data = await prepare(ctx.db, ctx.user_id, p['portfolio_id'], body, ctx.bank, ctx.portfolio_source)


async def _portfolio_handler(ctx):
    """plan_portfolio、recommend_products、revise_portfolio 等动作交给注入的配置服务处理。"""
    p, action, selection = ctx.params, ctx.action, ctx.selection
    if action == 'recommend_products' and p['filter'] is None:
        ctx.clarify('filter', '请选择普通、类别或主题推荐')
    if action == 'revise_portfolio':
        if p['selection'] is None:
            ctx.clarify('selection', '请先填写产品和整体比例')
        elif p['selection']['context_id'] != ctx.request.context_id:
            reject('配置选择范围不一致', 'STALE_CONTEXT')
        elif selection:
            ctx.match('products', [f"{x['product_id']}:{x['product_version']}" for x in p['selection']['items']])
    if selection and action in {'plan_portfolio', 'recommend_products'}:
        reject('此动作不消费已选对象', 'SELECTION_MISMATCH')
    if ctx.required:
        return
    handler = (ctx.handlers or {}).get(action)
    if handler is None:
        ctx.block('PORTFOLIO_PROVIDER_UNAVAILABLE', '队友的配置/推荐服务尚未接入，此入口不返回固定产品')
        return
    ctx.db.info['wealth_portfolio_action_session'] = ctx.row.session_id
    try:
        ctx.data = await handler(db=ctx.db, user_id=ctx.user_id, context_id=ctx.request.context_id, bank=ctx.bank, params=p)
    finally:
        ctx.db.info.pop('wealth_portfolio_action_session', None)


_HANDLERS = {
    'list_orders': _list_table,
    'list_positions': _list_table,
    'show_wealth_returns': _show_returns,
    'show_product_detail': _show_product_detail,
    'compare_products': _compare_products,
    'preview_order_cancellation': _preview_order_cancellation,
    'preview_redemption': _preview_redemption,
    'prepare_purchase': _prepare_purchase,
}


async def _open_session(db, user_id, request, key, digest):
    """返回 (重放的响应, None)，或 (None, 本次动作所在会话的脱离快照)。"""
    old = await db.get(WealthChatRequestORM, key)
    if old:
        if old.digest != digest:
            reject('请求编号被用于不同参数', 'IDEMPOTENCY_CONFLICT')
        row = await db.get(WealthConversationORM, old.response['session_id'], populate_existing=True)
        if not row or row.user_id != user_id or row.data.get('closed'):
            reject('会话已关闭', 'SESSION_CLOSED')
        return old.response, None
    if request.session_id:
        row = await db.get(WealthConversationORM, request.session_id, populate_existing=True)
        if not row or row.user_id != user_id:
            reject('会话不存在', 'NOT_FOUND', 404)
        if row.data.get('closed'):
            reject('会话已关闭', 'SESSION_CLOSED')
        if row.data.get('context_id', 'legacy-v1') != request.context_id:
            reject('会话资金范围已变化', 'STALE_CONTEXT')
        if row.version != request.expected_session_version:
            reject('会话版本已变化，请刷新后重试', 'STALE_SESSION')
    else:
        row = WealthConversationORM(session_id='WC' + uuid4().hex, user_id=user_id, version=1,
                                    data={'context_id': request.context_id, 'history': [], 'structured_actions': True})
        db.add(row)
        await db.commit()  # Session identity must be visible to the A access check.
    # Remote bank reads may persist exact-code NAV observations in a separate
    # transaction. Do not keep a SQLite writer lock or an uncommitted session
    # insert while waiting for them. Recheck replay/session under the user lock
    # immediately before persisting the action result.
    snapshot = SimpleNamespace(session_id=row.session_id, version=row.version, data=deepcopy(row.data))
    await db.rollback()
    return None, snapshot


async def _persist(ctx, key, digest):
    """在用户锁内复核重放和会话版本，然后写入动作结果。"""
    db, user_id, request = ctx.db, ctx.user_id, ctx.request
    current = (await ctx.bank.call('POST', '/contexts', {'subject_user_id': user_id}))['selected']
    if current != request.context_id:
        reject('处理期间资金环境已变化，请重新查询', 'STALE_CONTEXT')
    await policy.lock_profile(db, user_id)
    replay = await db.get(WealthChatRequestORM, key, populate_existing=True)
    if replay:
        if replay.digest != digest:
            reject('请求编号被用于不同参数', 'IDEMPOTENCY_CONFLICT')
        replay_session = await db.get(WealthConversationORM, replay.response['session_id'], populate_existing=True)
        if not replay_session or replay_session.user_id != user_id or replay_session.data.get('closed'):
            reject('会话已关闭', 'SESSION_CLOSED')
        result = deepcopy(replay.response)
        await db.rollback()
        return result
    snapshot = ctx.row
    stored = await db.get(WealthConversationORM, snapshot.session_id, populate_existing=True)
    if stored is None:
        if request.session_id:
            reject('会话已关闭', 'SESSION_CLOSED')
        stored = WealthConversationORM(session_id=snapshot.session_id, user_id=user_id,
                                       version=snapshot.version, data=snapshot.data)
        db.add(stored)
    else:
        if stored.user_id != user_id or stored.data.get('closed'):
            reject('会话已关闭', 'SESSION_CLOSED')
        if stored.data.get('context_id', 'legacy-v1') != request.context_id:
            reject('会话资金范围已变化', 'STALE_CONTEXT')
        if stored.version != snapshot.version:
            reject('会话版本已变化，请刷新后重试', 'STALE_SESSION')
    stored.version += 1
    result = WealthActionResultV1(
        request_id=request.request_id, context_id=request.context_id, session_id=stored.session_id,
        session_version=stored.version, action=ctx.action, status=ctx.status, message=ctx.message, data=ctx.data,
        required_fields=ctx.required, allowed_actions=READ_ACTIONS.copy()).model_dump(mode='json')
    stored.data = {**stored.data, 'last_action_result': result}
    db.add(WealthChatRequestORM(request_key=key, user_id=user_id, digest=digest, status='COMPLETED',
                                response=result, started_at=utc_now()))
    if ctx.action == 'preview_redemption' and ctx.status == 'ok':
        command = InvestmentCommand.model_validate(ctx.data['preview']['command'])
        await create_command(db, user_id, stored.session_id, request.context_id, command, holding_redemption=True)
    await db.commit()
    return result


@audited("wealth")
async def dispatch(db, user_id, bank, request, handlers=None, portfolio_source=None):
    if request.action in {'recommend_products', 'show_product_detail'} and hasattr(bank, 'call'):
        from ..wealth_portfolio_joint import BrowsingBankReads
        bank = BrowsingBankReads(bank)
    # External bank scope is always checked before replay or object lookup.
    facts = await bank.assets(user_id)
    if facts['context_id'] != request.context_id:
        reject('资金范围已变化，请刷新', 'STALE_CONTEXT')
    key = 'WA' + fingerprint([user_id, request.request_id])
    digest = fingerprint(request.model_dump())
    replayed, row = await _open_session(db, user_id, request, key, digest)
    if replayed is not None:
        return replayed
    ctx = _Action(db, user_id, bank, request, facts, row, handlers, portfolio_source)
    await _validate_selection(ctx)
    await _HANDLERS.get(ctx.action, _portfolio_handler)(ctx)
    return await _persist(ctx, key, digest)
