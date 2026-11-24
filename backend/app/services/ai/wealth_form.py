"""聊天理财卡的服务端表单：推荐与申购卡、规划卡的表单状态只存在卡片数据行里。

- 检索条件、已选产品（含份额）、各产品金额、规划资金在 view_context；
- 候选卡片、规划基准方案、带选择的配置方案、银行动作会话在 form；
- 本人在卡上的每次修改与模型的 manage_task_card 写入都改这一行，前端只按卡片渲染；
- 需要银行实时数据的检索、换一批、生成规划方案由服务端在改卡后执行，结果写回卡片。
需要本人亲自点击的确认、验证码、回退确认不在这里。
"""
from __future__ import annotations

import re
from copy import deepcopy
from uuid import uuid4

from ...domain import wealth_card_form
from ...models.wealth import WealthConversationORM

FORM_KINDS = {'recommend', 'purchase', 'planning'}
REDEEM_KINDS = {'redeem', 'positions'}
EDITABLE_KINDS = FORM_KINDS | REDEEM_KINDS
POOL_STAGES = ('cash_management', 'stable', 'growth')


# --------------------------------------------------------------------------- 银行动作

def _handlers():
    from ..orchestration.wealth_portfolio_joint import installed_provider
    provider = installed_provider()
    if provider is None:
        return None, None
    return {'plan_portfolio': provider.plan, 'recommend_products': provider.recommend,
            'revise_portfolio': provider.revise}, provider


async def run_action(db, user_id: str, task_id: str, action: str, params: dict, bank) -> dict:
    """在卡片自己的理财动作会话里执行一个只读/准备类动作；会话编号记在卡片上，前端后续步骤沿用同一会话。"""
    from ...schemas.wealth_action import WealthActionV1
    from ..orchestration.wealth.actions import dispatch
    from ...integrations.wealth_authorization import WealthPolicyError
    handlers, source = _handlers()
    if handlers is None:
        raise WealthPolicyError('理财配置服务尚未接入，暂时不能检索候选', 'PORTFOLIO_PROVIDER_UNAVAILABLE', 503)
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    session_id, version = row.data.get('action_session_id'), None
    if session_id:
        session = await db.get(WealthConversationORM, session_id, populate_existing=True)
        if session is None or session.data.get('closed') or session.data.get('context_id') != row.data.get('context_id'):
            session_id = None
        else:
            version = session.version
    request = WealthActionV1(request_id='WN' + uuid4().hex, context_id=row.data.get('context_id') or 'legacy-v1',
                             session_id=session_id, expected_session_version=version, action=action, params=params)
    result = await dispatch(db, user_id, bank, request, handlers, source)
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    if row.data.get('action_session_id') != result['session_id']:
        row.data = {**row.data, 'action_session_id': result['session_id'],
                    'action_session_ids': sorted(set(row.data.get('action_session_ids', []) + [result['session_id']]))}
        await db.commit()
    return result


# --------------------------------------------------------------------------- 候选卡片

def _valid_shares(candidate: dict) -> list[dict]:
    return [share for share in candidate.get('share_classes') or []
            if share.get('tradable') and share.get('status') in {'on_sale', 'purchase_eligible'}
            and share.get('product_risk_level') is not None]


def _displayed_share(candidate: dict, selected: dict) -> dict | None:
    valid = _valid_shares(candidate)
    chosen = selected.get(candidate['family_id'])
    default = ((candidate.get('evidence') or {}).get('default_share') or {}).get('product_id')
    return (next((s for s in valid if s['product_id'] == chosen), None)
            or next((s for s in valid if s['product_id'] == default), None)
            or (sorted(valid, key=lambda s: s['product_id']) or candidate.get('share_classes') or [None])[0])


def _families(groups: list[dict]) -> list[dict]:
    return [item for group in groups for item in group.get('items') or []]


def _family_of(groups: list[dict], product_id: str) -> dict | None:
    return next((item for item in _families(groups)
                 if any(share['product_id'] == product_id for share in item.get('share_classes') or [])), None)


def visible_products(groups: list[dict], selected_products: list[dict]) -> list[dict]:
    """卡上候选卡片的统一视图：一只基金一项，按卡上顺序（候选组已按近一年夏普比率排好）；product_id 为当前显示的份额。"""
    chosen = {}
    for item in selected_products:
        family = _family_of(groups, item['product_id'])
        if family:
            chosen[family['family_id']] = item['product_id']
    result = []
    for family in _families(groups):
        share = _displayed_share(family, chosen)
        if share is None:
            continue
        # 卡上显示的近一年夏普比率（候选已按它排序），模型读到的与本人看到的同一份。
        sharpe = (family.get('evidence') or {}).get('one_year_sharpe') or {}
        result.append({'product_id': share['product_id'], 'product_version': share['product_version'],
                       'name': family.get('name'), 'bucket': family.get('bucket'), 'family_id': family['family_id'],
                       **({'one_year_sharpe': sharpe[share['product_id']]} if share['product_id'] in sharpe else {}),
                       'shares': [{'product_id': s['product_id'], 'product_version': s['product_version'],
                                   'share_class': s.get('share_class') if s.get('share_class') in ('A', 'C') else None,
                                   **({'one_year_sharpe': sharpe[s['product_id']]} if s['product_id'] in sharpe else {})}
                                  for s in family.get('share_classes') or []]})
    return result[:60]


def enrich_selection(groups: list[dict], selected_products: list[dict]) -> list[dict]:
    """已选产品补上所属基金与候选池；同一只基金只保留最后指定的一种份额。"""
    result: dict = {}
    for item in selected_products:
        family = _family_of(groups, item['product_id'])
        key = family['family_id'] if family else item.get('family_id') or item['product_id']
        result.pop(key, None)
        result[key] = {**item, **({'family_id': family['family_id'], 'bucket': family.get('bucket'),
                                   'name': item.get('name') or family.get('name')} if family else {})}
    return list(result.values())


def _with_selected(groups: list[dict], form: dict) -> list[dict]:
    """候选组加上已选产品的基金资料。换批后已选产品不再出现在候选里，但仍计入已选，
    份额、所属候选池和生成方案都从这里取。"""
    kept = form.get('selected_families') or []
    return [*groups, {'bucket': None, 'items': kept}] if kept else groups


def selection_with_pools(form: dict, selected: list[dict]) -> list[dict]:
    """已选产品按卡上的基金资料补上所属候选池。模型经意图命令勾选的产品不带候选池，
    候选池提示、缺失项和卡片视图都按这里的结果统计，与本人在卡上勾选的一致。"""
    return enrich_selection(_with_selected(form.get('candidate_groups') or [], form), selected or [])


def _selected_families(groups: list[dict], form: dict, selected: list[dict]) -> list[dict]:
    """已选产品对应的基金资料，与卡片一起保存；前端据此显示已选列表，不必在候选里找回它们。"""
    pool = _with_selected(groups, form)
    result: dict = {}
    for item in selected:
        family = _family_of(pool, item['product_id'])
        if family:
            result[family['family_id']] = family
    return list(result.values())


def _refreshable(kind: str, group: dict) -> bool:
    """这一组候选能否换一批。规划卡按排除已展示和已选产品的方式换批（活钱池按设计不提供换批）；
    其他卡按分页游标换。"""
    if kind == 'planning':
        return group.get('bucket') not in (None, 'cash_management') and bool(group.get('items'))
    return bool(group.get('next_cursor'))


def _replace_group(groups: list[dict], group: dict) -> list[dict]:
    index = next((i for i, g in enumerate(groups) if g.get('bucket') == group.get('bucket')
                  and g.get('filter') == group.get('filter')), None)
    return [*groups, group] if index is None else [group if i == index else g for i, g in enumerate(groups)]


# --------------------------------------------------------------------------- 规划资金与候选池提示（与卡上计算一致）

def planning_cash(available: int, field: str | None, text: str | None, holdings: int | None) -> dict | None:
    if holdings is None or available < 0 or not text or not re.fullmatch(r'\d+(\.\d{1,2})?', text):
        return None
    whole, _, part = text.partition('.')
    value = int(whole) * 100 + int(part.ljust(2, '0') or 0)
    field = 'investment' if field == 'invest' else field or 'reserve'
    if field == 'total':
        increment = value - holdings
        if increment < 0 or increment > available:
            return None
        return {'reserve': available - increment, 'investment': increment}
    if value > available:
        return None
    return {'reserve': value, 'investment': available - value} if field == 'reserve' else \
        {'reserve': available - value, 'investment': value}


def _ceil(a: int, b: int) -> int:
    return -(-a // b)


def incremental_budget(level, total, held, reserve, available, unavailable, model, fee='0'):
    values = [total, reserve, available, unavailable, *held, *model]
    if level not in (1, 2, 3, 4, 5) or len(held) != 3 or any(not isinstance(n, int) or n < 0 for n in values) \
            or reserve > available or sum(held) + available + unavailable != total:
        return None
    fixed = reserve + unavailable
    if level == 1:
        targets, sales = [total, 0, 0], [0, held[1], held[2]]
    else:
        p, den = level - 1, 4
        liquid_min = max(fixed + held[0], _ceil(total, 10))
        n = total - liquid_min
        sell_g = max(0, held[2] - p * n // den)
        sell_s = max(0, held[1] + held[2] - n - sell_g)
        if not re.fullmatch(r'\d+(\.\d+)?', fee or '0'):
            return None
        whole, _, decimal = (fee or '0').partition('.')
        rate_den, rate = 10 ** len(decimal), int(whole + decimal)
        if rate >= rate_den:
            return None
        if (sell_g or sell_s) and rate:
            sell_g = min(held[2], sell_g + _ceil(p * rate * (sell_g + sell_s), den * rate_den - p * rate))
        keep_s, keep_g = held[1] - sell_s, held[2] - sell_g
        cash_max = min(total - keep_s - keep_g, total - _ceil(keep_g * den, p))
        liquid = max(liquid_min, min(max(model[0], fixed + held[0]), cash_max))
        noncash = total - liquid
        desired = noncash * model[2] // (model[1] + model[2]) if model[1] + model[2] else 0
        growth = max(keep_g, min(desired, min(p * noncash // den, noncash - keep_s)))
        targets, sales = [liquid, noncash - growth, growth], [0, sell_s, sell_g]
    purchases = [targets[i] - held[i] + sales[i] - (fixed if i == 0 else 0) for i in range(3)]
    return {'targets': targets, 'sales': sales, 'purchases': purchases}


def selection_hint(plan: dict | None, reserve: int | None, selected_buckets: list[str], attempted: bool = True) -> dict:
    """卡上的候选池选择提示：要从哪些池选、还差哪些池。只作展示，交易由服务端另行核验。"""
    empty = {'required': [], 'missing': []}
    if not plan:
        return {**empty, 'description': '请先生成理财规划，系统会在这里列出需要选择的候选池。', 'warning': ''}
    snapshot = (plan.get('model_view') or {}).get('snapshot') or {}
    positions = snapshot.get('positions') or []
    if not snapshot.get('valuation_complete') or any(p.get('market_value_fen') is None or p.get('bucket') is None for p in positions):
        return {**empty, 'description': '持仓资料尚未核实，请重新生成理财规划后查看需要选择的候选池。', 'warning': ''}
    amounts = [next(b['target_fen'] for b in plan['buckets'] if b['bucket'] == bucket) for bucket in POOL_STAGES]
    accounts = snapshot.get('accounts') or []
    unavailable = sum(a['balance_fen'] - a['available_fen'] for a in accounts) + (snapshot.get('receivable_fen') or 0)
    holdings = [sum(p['market_value_fen'] for p in positions if p['bucket'] == bucket) for bucket in POOL_STAGES]
    available = sum(a['available_fen'] for a in accounts)
    reference = plan.get('planning_reference') or {}
    level = reference.get('level') or (snapshot.get('assessment') or {}).get('capacity_level') or 4
    budget = incremental_budget(level, plan['basis_fen'], holdings, reserve or 0, available, unavailable,
                                reference.get('model_amounts_fen') or amounts, reference.get('fee_rate') or '0')
    if not budget:
        return {**empty, 'description': '资产或现金安排已变化，请重新核实后查看需要选择的候选池。', 'warning': '请先核实现金安排与持仓资料。'}
    required = [bucket for i, bucket in enumerate(POOL_STAGES) if budget['purchases'][i] > 0]
    missing = [bucket for bucket in required if bucket not in selected_buckets]
    pools = lambda buckets: '、'.join(wealth_card_form.pool_name(b) for b in buckets)
    if required:
        # 已选齐时如实说明已选好，避免读到提示的人或模型以为仍需勾选。
        description = (f"已在{pools(required)}中选好产品。" if not missing else
                       f"请从{pools(required)}中{'各' if len(required) > 1 else ''}至少选择一只产品。")
        description += ('填写现金安排后，需要选择的候选池会自动更新。' if reserve is None else
                        '其他候选池已由保留现金或现有持仓覆盖，无需新增选择。' if len(required) < 3 else '')
    else:
        description = '当前保留现金和现有持仓已覆盖各板块配置需求，无需新增选择。'
    warning = f"请在{pools(missing)}中{'各' if len(missing) > 1 else ''}至少选择一只产品。" if missing and attempted else ''
    return {'required': required, 'missing': missing, 'description': description, 'warning': warning}


def allocation_view(plan: dict | None) -> dict | None:
    if not plan:
        return None
    return {'cash_residual_fen': plan.get('cash_residual_fen', 0),
            'buckets': [{'bucket': b['bucket'], 'current_fen': b.get('current_fen'), 'target_fen': b['target_fen'],
                         'target_ratio': b['target_ratio']} for b in plan.get('buckets') or []],
            'positions': [{'product_id': p['product_id'], 'name': p['name'], 'bucket': p['bucket'],
                           'current_fen': p['current_fen'], 'target_fen': p['target_fen'], 'role': p['role']}
                          for p in (plan.get('advised_positions') or [])[:40]]}


# --------------------------------------------------------------------------- 表单整理（检索、换一批、生成方案）

def _kind(data: dict) -> str:
    return (data.get('command') or {}).get('kind')


def _criteria(view: dict) -> dict:
    mode = view.get('search_mode') or ('name' if view.get('name_query') else 'category')
    return {'mode': mode, 'category': view.get('search_category') or None, 'name_query': view.get('name_query') or None}


def pending_tasks(data: dict) -> dict:
    """卡片当前需要服务端执行的动作。"""
    kind, view, form = _kind(data), data.get('view_context') or {}, data.get('form') or {}
    tasks: dict = {}
    if kind in REDEEM_KINDS and not data.get('closed') and not data.get('execution_plan_id'):
        return {'positions': True} if not form.get('positions_page') else {}
    if kind not in FORM_KINDS or data.get('closed') or data.get('execution_plan_id'):
        return tasks
    if kind == 'planning':
        if not form.get('baseline'):
            tasks['baseline'] = True
    else:
        command = data.get('command') or {}
        searched_command = form.get('searched_command')
        command_criteria = {'category': command.get('category'), 'name_query': command.get('name_query')}
        if searched_command != command_criteria and (command_criteria['category'] or command_criteria['name_query']):
            tasks['adopt_command'] = command_criteria  # 模型写入的检索条件同步到卡上
        if form.get('searched') != _criteria(view) or tasks.get('adopt_command'):
            tasks['search'] = True
    selected = view.get('selected_products') or []
    groups = form.get('candidate_groups') or []
    if any(_family_of(_with_selected(groups, form), item['product_id']) is None for item in selected):
        tasks['locate'] = True
    instruction = data.get('instruction') or {}
    if instruction.get('action') == 'next_batch':
        tasks['next_batch'] = instruction.get('stage') if instruction.get('stage') in POOL_STAGES else None
    if kind == 'planning' and instruction.get('action') in {'continue', 'prepare'} and instruction.get('stage') in {'budget', 'selected', *POOL_STAGES}:
        tasks['plan'] = True
    if form.get('request_plan'):
        tasks['plan'] = True
    return tasks


async def sync(db, user_id: str, task_id: str, bank=None) -> None:
    """执行卡片需要的检索、换一批与生成方案，结果写回卡片；失败原因写入卡片提示，不抛出。"""
    from ...integrations.wealth_bank_api import HttpWealthBankApi
    from ...integrations.wealth_authorization import lock_profile
    bank = bank or HttpWealthBankApi()
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    if row is None:
        return
    tasks = pending_tasks(row.data)
    if not tasks:
        return
    if _kind(row.data) in REDEEM_KINDS:
        await _sync_positions(db, user_id, task_id, bank)
        return
    errors: list[str] = []
    updates: dict = {}
    view_updates: dict = {}
    data = deepcopy(row.data)
    view, form = data.get('view_context') or {}, dict(data.get('form') or {})
    groups = list(form.get('candidate_groups') or [])
    kind = _kind(data)
    # 换批或重新检索会替换候选：先存下已选产品的资料，之后它们不在候选里也仍计入已选。
    form['selected_families'] = _selected_families(groups, form, view.get('selected_products') or [])

    async def act(action: str, params: dict) -> dict | None:
        try:
            result = await run_action(db, user_id, task_id, action, params, bank)
        except Exception as error:  # 银行或配置服务拒绝：原因写在卡上
            message = getattr(error, 'message', None) or str(error)
            if not isinstance(message, str) or not getattr(error, 'code', None):
                raise
            errors.append(message)
            return None
        if result.get('status') != 'ok':
            errors.append(result.get('message') or '银行未返回结果')
            return None
        return result.get('data')

    if tasks.get('adopt_command'):
        command = tasks['adopt_command']
        view_updates.update(search_mode='name' if command['name_query'] else 'category',
                            name_query=command['name_query'] or '', search_category=command['category'] or '')
        view = {**view, **view_updates}
        form['searched_command'] = command
    if tasks.get('baseline'):
        plan = await act('plan_portfolio', {})
        if plan:
            form['baseline'] = plan
            groups = plan.get('candidate_groups') or []
    if tasks.get('search'):
        criteria = _criteria(view)
        groups = []
        if criteria['mode'] == 'name' and criteria['name_query']:
            group = await act('recommend_products', {'filter': {'mode': 'name', 'name_query': criteria['name_query']}})
            groups = [group] if group else []
        elif criteria['mode'] == 'category' and criteria['category']:
            group = await act('recommend_products', {'filter': {'mode': 'category', 'category': criteria['category']}})
            groups = [group] if group else []
        form['searched'] = criteria
        if 'searched_command' not in form:
            form['searched_command'] = {'category': (data.get('command') or {}).get('category'),
                                        'name_query': (data.get('command') or {}).get('name_query')}
    selected = list(view.get('selected_products') or [])
    for item in selected:
        if _family_of(_with_selected(groups, form), item['product_id']) is None:
            group = await act('recommend_products', {'filter': {'mode': 'name', 'name_query': item['product_id']}})
            found = next((f for f in (group or {}).get('items') or []
                          if any(s['product_id'] == item['product_id'] for s in f.get('share_classes') or [])), None)
            if found:
                # 已选产品只补全资料，不塞回候选列表。
                form['selected_families'] = [*(form.get('selected_families') or []), found]
    if 'next_batch' in tasks:
        bucket = tasks['next_batch']
        group = next((g for g in groups if _refreshable(kind, g) and (bucket is None or g.get('bucket') == bucket)), None)
        if group is None:
            errors.append('这一组候选没有更多产品可以换了')
        else:
            families = [s.get('family_id') for s in enrich_selection(_with_selected(groups, form), selected)
                        if s.get('family_id')]
            params = {'filter': group['filter'], 'selected_family_ids': families}
            # 规划卡只按排除法换批：分页会话只存在推荐服务内存里，重启后游标失效，不能依赖它。
            if group.get('next_cursor') and kind != 'planning':
                params['cursor'] = group['next_cursor']
            if kind == 'planning':
                # 排除已选和本组正在展示的产品，从池中剩余产品里取新的一批（与理财工作台的换批一致）。
                params['selected_family_ids'] = list(dict.fromkeys([*families, *(f['family_id'] for f in group.get('items') or [])]))
                pool = _with_selected(groups, form)
                params['selected'] = [_share_ref(pool, item) for item in selected if _share_ref(pool, item)]
            fresh = await act('recommend_products', params)
            if fresh and fresh.get('items'):
                groups = _replace_group(groups, fresh)
            else:
                errors.append('这一组候选没有更多产品可以换了')  # 保留当前这批候选
        data.pop('instruction', None)
    selected = enrich_selection(_with_selected(groups, form), selected)
    form['selected_families'] = _selected_families(groups, form, selected)
    if tasks.get('plan'):
        plan = await _plan(act, bank, user_id, view, form, _with_selected(groups, form), selected, errors)
        if plan:
            form['portfolio'] = plan
            stages = view.get('completed_stages') or []
            view_updates['completed_stages'] = list(dict.fromkeys([*stages, 'match', *[s for s in POOL_STAGES], 'selected', 'budget']))
        form.pop('request_plan', None)
        if (data.get('instruction') or {}).get('stage') in {'budget', 'selected', *POOL_STAGES}:
            data.pop('instruction', None)
    form['candidate_groups'] = groups
    form['error'] = '；'.join(errors) or None
    view_updates['selected_products'] = selected
    view_updates['visible_products'] = visible_products(groups, selected)
    # 写回：动作会话可能已提交，重新读取最新行后只更新表单相关字段。
    await lock_profile(db, user_id)
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    latest = deepcopy(row.data)
    latest['form'] = form  # 表单由本次整理完整给出（含已清除的请求标记）
    latest['view_context'] = {**(latest.get('view_context') or {}), **view_updates}
    if 'instruction' not in data:
        latest.pop('instruction', None)
    row.data = latest
    row.version += 1
    await db.commit()


def _share_ref(groups: list[dict], item: dict) -> dict | None:
    family = _family_of(groups, item['product_id'])
    share = next((s for s in (family or {}).get('share_classes') or [] if s['product_id'] == item['product_id']), None)
    if share is None:
        return None
    return {'product_id': share['product_id'], 'product_version': share['product_version'],
            'share_class': share.get('share_class') if share.get('share_class') in ('A', 'C') else None}


async def _plan(act, bank, user_id, view, form, groups, selected, errors) -> dict | None:
    """按卡上的已选产品和规划资金生成配置方案（不下单、不占款）。"""
    if _handlers()[0] is None:
        errors.append('理财配置服务尚未接入，暂时不能生成规划方案')
        return None
    facts = await bank.assets(user_id)
    available = sum(a['available_fen'] for a in facts.get('cash') or [] if a.get('account_type') != 'credit')
    holdings = (facts.get('asset_summary') or {}).get('positions_market_value_fen')
    budget = planning_cash(available, view.get('cash_field'), view.get('cash_yuan'), holdings)
    if budget is None:
        errors.append('请先填写有效的规划资金：保留现金和本次投资不超过可用现金，总投资在当前持仓至持仓加可用现金之间')
        return None
    hint = selection_hint(form.get('baseline'), budget['reserve'], [s.get('bucket') for s in selected])
    if hint['missing']:
        errors.append(hint['warning'] or '请先在要求的候选池中选择产品')
        return None
    refs = [ref for ref in (_share_ref(groups, item) for item in selected) if ref]
    return await act('plan_portfolio', {'selected': refs, 'cash_reserve_fen': budget['reserve'], 'available_cash_fen': available})


# --------------------------------------------------------------------------- 卡片上的派生内容

def card_extras(data: dict) -> dict:
    """卡片视图中由表单推导出的内容：候选池提示、配置建议，模型与本人看到的一致。"""
    if _kind(data) != 'planning':
        return {}
    view, form = data.get('view_context') or {}, data.get('form') or {}
    holdings = None
    plan = form.get('baseline')
    snapshot = ((plan or {}).get('model_view') or {}).get('snapshot') or {}
    if snapshot.get('positions') is not None:
        holdings = sum(p.get('market_value_fen') or 0 for p in snapshot['positions'])
    available = sum(a.get('available_fen', 0) for a in snapshot.get('accounts') or [])
    budget = planning_cash(available, view.get('cash_field'), view.get('cash_yuan'), holdings)
    hint = selection_hint(plan, budget['reserve'] if budget else None,
                          [s.get('bucket') for s in selection_with_pools(form, view.get('selected_products'))], attempted=True)
    return {'selection_hint': hint, 'allocation': allocation_view(form.get('portfolio'))}


# --------------------------------------------------------------------------- 本人与模型共用的表单修改

def _yuan(fen: int) -> str:
    return f"{fen // 100}.{fen % 100:02d}"


def _resolve(view: dict, item) -> dict | None:
    """卡上候选的引用：份额代码或候选卡片序号，只认卡上已有的候选与已选产品。"""
    visible = view.get('visible_products') or []
    if getattr(item, 'candidate_index', None):
        index = item.candidate_index
        return dict(visible[index - 1]) if 0 < index <= len(visible) else None
    product_id = item.product_id
    for entry in [*visible, *(view.get('selected_products') or [])]:
        if entry['product_id'] == product_id:
            return dict(entry)
        share = next((s for s in entry.get('shares') or [] if s['product_id'] == product_id), None)
        if share:
            return {**entry, 'product_id': share['product_id'], 'product_version': share['product_version']}
    return None


def _family_key(view: dict, entry: dict) -> str:
    if entry.get('family_id'):
        return entry['family_id']
    for item in view.get('visible_products') or []:
        if any(s['product_id'] == entry['product_id'] for s in item.get('shares') or []):
            return item.get('family_id') or item['product_id']
    return entry['product_id']


def edit_selection(view: dict, refs: list[dict], operation: str) -> list[dict]:
    """add 加入或换份额（同一只基金只保留一种份额），replace 整体替换，remove 移除这些基金。"""
    current = list(view.get('selected_products') or [])
    keys = {_family_key(view, ref) for ref in refs}
    if operation == 'remove':
        return [item for item in current if _family_key(view, item) not in keys]
    if operation == 'replace':
        current = []
    current = [item for item in current if _family_key(view, item) not in keys]
    return [*current, *({k: v for k, v in ref.items() if k != 'shares'} for ref in refs)]


def apply_form_edits(data: dict, card_type: str, changes, actor: str) -> list[str]:
    """把一次修改写进卡片表单；返回未能写入的项目。本人提交的不合格值直接拒绝，模型的按字段降级。"""
    from .task_cards.base import TaskCardError
    if card_type == 'wealth_redemption':
        return _redemption_edits(data, changes, actor)
    view = data.setdefault('view_context', {'visible_products': [], 'selected_products': []})
    form = data.setdefault('form', {})
    rejected: list[str] = []
    values = changes.model_dump(exclude_defaults=True)
    before = (deepcopy(view.get('selected_products')), view.get('cash_field'), view.get('cash_yuan'))
    if card_type == 'wealth_purchase':
        if 'search_mode' in values:
            view['search_mode'] = values['search_mode']
        if 'category' in values:
            view.update(search_mode='category', search_category=values['category'])
        if 'name_query' in values:
            view.update(search_mode='name', name_query=values['name_query'])
        items = list(changes.items)
    else:
        if changes.budget_fen is not None:
            view['cash_yuan'] = _yuan(changes.budget_fen)
            if changes.budget_field:
                view['cash_field'] = 'investment' if changes.budget_field == 'invest' else changes.budget_field
            view.setdefault('cash_field', 'reserve')
        items = list(changes.products)
    refs = []
    amounts = dict(view.get('amounts_yuan') or {})
    for item in items:
        ref = _resolve(view, item) if (getattr(item, 'product_id', None) or getattr(item, 'candidate_index', None)) else None
        if ref is None:
            if actor == 'user':
                raise TaskCardError('所选产品不在卡上的候选中，请重新选择', 'WEALTH_PRODUCT_NOT_ON_CARD', 422)
            rejected.append('产品')
            continue
        refs.append(ref)
        if getattr(item, 'amount_fen', None):
            amounts[ref['product_id']] = _yuan(item.amount_fen)
    if refs or changes.selection == 'replace' and 'selection' in values:
        view['selected_products'] = edit_selection(view, refs, changes.selection)
    view['amounts_yuan'] = {key: value for key, value in amounts.items()
                            if any(p['product_id'] == key for p in view.get('selected_products') or [])}
    if changes.advance == 'next_batch':
        bucket = getattr(changes, 'batch_bucket', None)
        data['instruction'] = {'id': uuid4().hex, 'action': 'next_batch', 'stage': bucket}
    elif changes.advance == 'next_step' and card_type == 'wealth_planning':
        form['request_plan'] = True
    after = (view.get('selected_products'), view.get('cash_field'), view.get('cash_yuan'))
    if before != after and form.get('portfolio'):
        # 已选产品或规划资金变了：原配置方案不再对应卡上内容，回到规划资金之前重新生成。
        form.pop('portfolio', None)
        view['completed_stages'] = [s for s in view.get('completed_stages') or [] if s not in {'budget', 'allocation', 'details'}]
    return rejected


async def apply_user(cc, card_type: str, task_id: str, expected_version: int | None, changes) -> dict:
    """本人在卡片上的修改：与模型写入同一行，随后由服务端补做检索、换一批或生成方案。"""
    from .task_cards.base import TaskCardError
    from .wealth_cards import cards, propose_backtrack, require_card
    from .task_cards.wealth import KIND_TYPES, card_view
    from ...integrations.wealth_authorization import WealthPolicyError, lock_profile
    db, user = cc.db, cc.user_id
    try:
        await lock_profile(db, user)
        row = await require_card(db, user, task_id)
    except WealthPolicyError as error:
        raise TaskCardError(error.message, error.code, getattr(error, 'status_code', 409)) from error
    if row.data.get('nova_session_id') != cc.session_id:
        raise TaskCardError('理财任务不属于当前会话', 'TASK_CARD_NOT_FOUND', 404)
    if KIND_TYPES.get(_kind(row.data)) != card_type or _kind(row.data) not in EDITABLE_KINDS:
        raise TaskCardError('这张理财卡不能这样修改', 'WEALTH_CARD_TYPE_MISMATCH', 409)
    if expected_version is not None and row.version != expected_version:
        raise TaskCardError('任务卡已被更新，请按最新内容核对后再修改', 'STALE_CARD_VERSION', 409)
    if row.data.get('pending_backtrack'):
        raise TaskCardError('请先在卡片确认或取消待处理的回退', 'BACKTRACK_PENDING', 409)
    if changes.back_to_step:
        try:
            await propose_backtrack(db, user, row, changes.back_to_step)
        except WealthPolicyError as error:
            raise TaskCardError(error.message, error.code, getattr(error, 'status_code', 409)) from error
        await db.commit()
    else:
        if row.data.get('execution_plan_id'):
            raise TaskCardError('已生成交易方案；要修改请点进度条回到之前的步骤', 'WEALTH_PLAN_PREPARED', 409)
        data = deepcopy(row.data)
        rejected = apply_form_edits(data, card_type, changes, cc.actor)
        row.data = data
        row.version += 1
        await db.commit()
        await sync(db, user, task_id, cc.bank_wealth if hasattr(cc, 'bank_wealth') else None)
    all_cards = await cards(db, user, cc.session_id)
    target = next((item for item in all_cards if item['task_id'] == task_id), None)
    return {'card_id': task_id, 'card': card_view(target) if target else None, 'wealth_cards': all_cards,
            'changed': ['理财卡'], 'rejected': locals().get('rejected', [])}


async def after_agent_write(cc, card_id: str | None, form_only: dict, before: set[str]) -> None:
    """模型写卡后：写入只属于表单的字段（匹配方式、换一批的候选池），再为本对话需要的理财卡补做检索与生成方案。"""
    from .wealth_cards import cards
    from ...integrations.wealth_authorization import WealthPolicyError, lock_profile
    db, user = cc.db, cc.user_id
    try:
        current = await cards(db, user, cc.session_id)
    except WealthPolicyError:
        return
    target = card_id or next((item['task_id'] for item in reversed(current) if item['task_id'] not in before), None)
    if form_only and target:
        await lock_profile(db, user)
        row = await db.get(WealthConversationORM, target, populate_existing=True)
        data = deepcopy(row.data)
        view = data.setdefault('view_context', {'visible_products': [], 'selected_products': []})
        if form_only.get('search_mode'):
            view['search_mode'] = form_only['search_mode']
        if form_only.get('batch_bucket') and (data.get('instruction') or {}).get('action') == 'next_batch':
            data['instruction'] = {**data['instruction'], 'stage': form_only['batch_bucket']}
        row.data = data
        row.version += 1
        await db.commit()
        current = await cards(db, user, cc.session_id)
    for item in current:
        if pending_tasks(item):
            await sync(db, user, item['task_id'])


# --------------------------------------------------------------------------- 赎回卡：持仓列表、勾选与逐只输入

def holding_rows(form: dict) -> list[dict]:
    return ((form.get('positions_page') or {}).get('table_data') or {}).get('rows') or []


def holding_view(row: dict) -> dict:
    return {'product_id': row['product_id'], 'product_version': row['product_version'], 'name': row.get('product_name'),
            'position_key': row['position_key'], 'units': str(row.get('units')), 'redeemable_units': str(row.get('redeemable_units'))}


async def _sync_positions(db, user_id: str, task_id: str, bank) -> None:
    """服务端读取本人持仓写进赎回卡，卡上列出的持仓与模型读到的一致。"""
    from ...integrations.wealth_authorization import lock_profile
    error = None
    page = None
    try:
        result = await run_action(db, user_id, task_id, 'list_positions', {'page': 1, 'page_size': 100}, bank)
        page = result.get('data') if result.get('status') == 'ok' else None
        if page is None:
            error = result.get('message') or '持仓暂时无法读取'
    except Exception as exc:  # 银行或配置服务拒绝：原因写在卡上
        if not (isinstance(getattr(exc, 'message', None), str) and getattr(exc, 'code', None)):
            raise
        error = exc.message
    await lock_profile(db, user_id)
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    data = deepcopy(row.data)
    form = dict(data.get('form') or {})
    view = data.setdefault('view_context', {'visible_products': [], 'selected_products': []})
    if page is not None:
        form['positions_page'] = page
        rows = holding_rows(form)
        view['visible_products'] = [holding_view(item) for item in rows][:60]
        # 模型新建赎回卡时按产品指定的持仓，补上持仓编号（同一产品只有一笔持仓时）。
        selected = []
        for item in view.get('selected_products') or []:
            if item.get('position_key'):
                selected.append(item)
                continue
            matches = [r for r in rows if r['product_id'] == item['product_id']]
            if len(matches) == 1:
                selected.append(holding_view(matches[0]))
        view['selected_products'] = selected
    form['error'] = error
    data['form'] = form
    row.data = data
    row.version += 1
    await db.commit()


def _redemption_edits(data: dict, changes, actor: str) -> list[str]:
    """勾选持仓、逐只填写赎回方式与数量；本人不合格的引用直接拒绝，模型的按项降级。"""
    from .task_cards.base import TaskCardError
    view = data.setdefault('view_context', {'visible_products': [], 'selected_products': []})
    form = data.setdefault('form', {})
    rows = {row['position_key']: row for row in holding_rows(form)}
    visible = view.get('visible_products') or []
    rejected: list[str] = []
    keys = [item['position_key'] for item in view.get('selected_products') or [] if item.get('position_key')]
    inputs = dict(view.get('redemption_inputs') or {})
    touched = []
    for item in changes.holdings:
        key = None
        if item.position_key:
            key = item.position_key if item.position_key in rows else None
        elif item.candidate_index:
            entry = visible[item.candidate_index - 1] if 0 < item.candidate_index <= len(visible) else None
            key = entry.get('position_key') if entry else None
        elif item.product_id:
            matches = [k for k, r in rows.items() if r['product_id'] == item.product_id]
            key = matches[0] if len(matches) == 1 else None
        if key is None:
            if actor == 'user':
                raise TaskCardError('所选持仓不在卡上或不唯一，请重新选择', 'WEALTH_HOLDING_NOT_ON_CARD', 422)
            rejected.append('持仓')
            continue
        touched.append(key)
        # 赎回一律普通赎回：卡上与模型都不再填写赎回方式，保存的输入固定为 standard。
        values = {name: getattr(item, field) for name, field in (('mode', 'input_mode'), ('value', 'value'))
                  if getattr(item, field) is not None}
        if actor == 'user' and 'value' in item.model_fields_set and item.value is None:
            values['value'] = ''
        if values:
            row = rows[key]
            inputs[key] = {**{'mode': 'units', 'value': '', 'redemption': 'standard'}, **inputs.get(key, {}),
                           'product_id': row['product_id'], 'name': row.get('product_name') or '', **values,
                           'redemption': 'standard'}
    before = list(keys)
    if changes.selection == 'remove':
        keys = [key for key in keys if key not in touched]
    elif changes.selection == 'replace':
        keys = list(dict.fromkeys(touched))
    else:
        keys = list(dict.fromkeys([*keys, *touched]))
    view['selected_products'] = [holding_view(rows[key]) for key in keys if key in rows]
    view['redemption_inputs'] = {key: value for key, value in inputs.items() if key in keys}
    stages = list(view.get('completed_stages') or [])
    if keys != before and 'holdings' in stages:
        # 改了勾选：填写数量和核对要按新的勾选重新进行（尚未生成交易方案，不需要回退确认）。
        stages = [s for s in stages if s not in {'holdings', 'redemption_input', 'trade'}]
    if changes.advance == 'next_step' and 'holdings' not in stages:
        if keys:
            stages.append('holdings')
        elif actor == 'user':
            raise TaskCardError('请先勾选要赎回的持仓', 'WEALTH_HOLDING_REQUIRED', 422)
    elif changes.advance in {'next_step', 'preview'}:
        data['instruction'] = {'id': uuid4().hex, 'action': 'prepare', 'stage': 'redemption_input'}
    view['completed_stages'] = stages
    return rejected



async def apply_display(cc, card_type: str, task_id: str, expected_version: int | None, changes) -> dict:
    """收益卡切换统计周期、产品详情卡切换净值观察范围；本人与模型写的是同一张卡。"""
    from .task_cards.base import TaskCardError
    from .wealth_cards import cards, require_card
    from .task_cards.wealth import KIND_TYPES, card_view
    from ...integrations.wealth_authorization import WealthPolicyError, lock_profile
    from ...integrations.wealth_bank_api import HttpWealthBankApi
    db, user = cc.db, cc.user_id
    try:
        await lock_profile(db, user)
        row = await require_card(db, user, task_id)
    except WealthPolicyError as error:
        raise TaskCardError(error.message, error.code, getattr(error, 'status_code', 409)) from error
    if row.data.get('nova_session_id') != cc.session_id or KIND_TYPES.get(_kind(row.data)) != card_type:
        raise TaskCardError('理财任务不属于当前会话', 'TASK_CARD_NOT_FOUND', 404)
    if expected_version is not None and row.version != expected_version:
        raise TaskCardError('任务卡已被更新，请按最新内容核对后再修改', 'STALE_CARD_VERSION', 409)
    data = deepcopy(row.data)
    if card_type == 'wealth_returns':
        try:
            result = await HttpWealthBankApi().call('POST', '/returns', {
                'subject_user_id': user, 'scope': 'all', 'period': changes.period, 'overview': True})
        except Exception as error:
            if not isinstance(getattr(error, 'message', None), str):
                raise
            raise TaskCardError(error.message, getattr(error, 'code', 'WEALTH_RETURNS_UNAVAILABLE'), 409) from error
        data['command'] = {**data['command'], 'period': changes.period}
        data['read_result'] = result.get('performance') or {}
    else:
        if changes.chart_period is None or _kind(data) != 'detail':
            raise TaskCardError('只能切换产品详情卡的净值观察范围', 'WEALTH_VIEW_FIELD_UNSUPPORTED', 422)
        data.setdefault('view_context', {'visible_products': [], 'selected_products': []})['chart_period'] = changes.chart_period
    row = await db.get(WealthConversationORM, task_id, populate_existing=True)
    row.data = data
    row.version += 1
    await db.commit()
    all_cards = await cards(db, user, cc.session_id)
    target = next((item for item in all_cards if item['task_id'] == task_id), None)
    return {'card_id': task_id, 'card': card_view(target) if target else None, 'wealth_cards': all_cards,
            'changed': ['理财卡'], 'rejected': []}
