"""NOVA 理财工具把一条已核验的意图落到理财卡片上：推进、回退、恢复与放弃、产品匹配、沿用卡片选择，以及写入卡片数据。"""
from copy import deepcopy
import hashlib
import re
from ...models.wealth import WealthConversationORM
from ...domain.time import utc_now
from . import wealth_steps
from .grounding import money
from .semantic_bindings import canonical_text
from .semantic_bindings import product_name_key
from .semantic_bindings import resolve_object
from .wealth_cards import propose_backtrack
from .wealth_cards import reject
from .wealth_cards import require_card


async def _answer_without_card(turn, intent):
    """澄清、资产查询和已有效的评估查询只回复文字；返回是否已处理。"""
    if intent.kind == 'clarify' and not intent.task_id and turn.editable:
        turn.replies.append('请在对话中说明要继续哪张理财卡片，可以说卡片编号或规划内容。')
        return True
    if intent.kind == 'assets':
        facts = turn.facts
        cash = sum(a['available_fen'] for a in facts['cash'] if a['account_type'] != 'credit')
        summary = facts.get('asset_summary') or {}
        turn.replies.append(f"当前可用现金 **{money(cash)}**。\n\n持仓市值：{money(summary.get('positions_market_value_fen'))}；"
                            f"理财总资产：{money(summary.get('total_assets_fen'))}。信用额度不计入可投资现金。")
        return True
    if intent.kind == 'assessment':
        from ...integrations.wealth_authorization import latest_assessment, aware
        assessment = await latest_assessment(turn.db, turn.user)
        if assessment and assessment.confirmed_at and aware(assessment.expires_at) > utc_now():
            expires = aware(assessment.expires_at).astimezone(__import__('zoneinfo').ZoneInfo('Asia/Shanghai')).date()
            turn.replies.append(f"你的本人风险评估为 **R{assessment.result['capacity_level']}，已确认且在有效期内**，"
                                f"无需重新填写。有效期至 {expires}。")
            return True
    return False


async def _propose_backtrack_from_chat(turn, intent):
    selected_task = intent.task_id
    if not selected_task:
        turn.replies.append('请先选择要回退的卡片。')
        return
    row = await require_card(turn.db, turn.user, selected_task)
    if row.data['nova_session_id'] != turn.session:
        reject('补充对象不属于此对话', 'NOT_FOUND', 404)
    stage = intent.target_stage
    if not stage:
        turn.replies.append('请说明要回到哪一步。')
        return
    await propose_backtrack(turn.db, turn.user, row, stage)
    turn.replies.append('请在卡片中核对回退范围并手动确认；确认前不会修改原输入。')


def _has_new_values(intent):
    return bool(intent.product_queries or intent.candidate_indices or intent.cash_yuan is not None
                or any(value is not None for value in intent.amounts_yuan)
                or intent.redemption_value is not None or intent.category is not None or intent.name_query is not None)


async def _advance_card(turn, intent):
    """用户要求推进卡片。返回 (已处理, 待交给卡片的推进指令, 绑定到目标卡片后的意图)。"""
    if intent.advance == 'confirm':
        turn.replies.append('交易确认需要本人手动勾选并点击卡片确认按钮；RED操作还需要独立MFA。聊天不会代为确认。')
        return True, None, intent
    selected_task = intent.task_id
    if not selected_task:
        turn.replies.append('请在对话中说明要继续哪张理财卡片。')
        return True, None, intent
    row = await require_card(turn.db, turn.user, selected_task)
    if row.data.get('pending_backtrack'):
        turn.replies.append('请先在卡片确认或取消待处理的回退。')
        return True, None, intent
    if row.data.get('nova_session_id') != turn.session:
        reject('理财补充对象不属于此对话', 'NOT_FOUND', 404)
    # A model cannot invent authority from a question/negation. Only a
    # direct user instruction advances UI; consent remains a manual checkbox.
    pending_advance = {'id': turn.context.request_id, 'action': intent.advance, 'stage': intent.stage}
    if not _has_new_values(intent):
        row.data = {**row.data, 'instruction': pending_advance}
        row.version += 1
        turn.replies.append('已交给当前卡片核对。交易同意须本人手动勾选，验证码仍在验证框输入。')
        return True, None, intent
    return False, pending_advance, intent.model_copy(update={'task_id': selected_task})


async def _resume_or_abandon(turn, intent, command):
    """处理指向已有卡片的恢复和放弃；返回是否已处理。"""
    if not intent.task_id:
        if intent.kind in ('resume', 'abandon'):
            # Never guess which task to abandon.
            command.update(kind='clarify', question='请明确要恢复或放弃哪一个理财任务。')
        return False
    prior = turn.card(intent.task_id)
    if not prior:
        reject('找不到所指的理财任务，请明确选择')
    if intent.kind == 'resume':
        return True
    row = await require_card(turn.db, turn.user, intent.task_id)
    if row.version != prior['version']:
        reject('理财任务在理解需求期间发生变化，请重新读取', 'STALE_WEALTH_CARD')
    if intent.kind == 'abandon':
        if prior.get('execution_plan_id'):
            reject('已有交易方案，请在卡片核对后处理草稿')
        row.data = {**row.data, 'closed': True}
        row.version += 1
        return True
    return False


def _match_products(turn, intent, command):
    """把用户点名的产品和候选序号唯一匹配到银行目录；无法唯一匹配时改为澄清。"""
    refs = []
    if not (intent.product_queries or intent.candidate_indices):
        return refs
    queries = list(intent.product_queries)
    prior = turn.card(intent.task_id)
    selected_refs = (prior or {}).get('view_context', {}).get('selected_products', [])
    previously_named = (prior or {}).get('command', {}).get('products', [])
    grounded_ids = {p['product_id'] for p in [*selected_refs, *previously_named]}
    # 本轮只读理财工具返回的产品是服务端可信结果，可作为产品代码的引用依据。
    from .wealth_read_tools import trusted_product_ids
    grounded_ids |= trusted_product_ids(turn.context.current_tool_results)
    message_key = product_name_key(turn.context.original_message)
    # The submodel may understand a goal, but cannot silently pick a
    # concrete fund for a category-only request.
    if any(product_name_key(q) not in message_key and not any(
            p['product_id'] in grounded_ids and q in (p['product_id'], p['name']) for p in turn.catalogue)
           for q in queries):
        queries = []
        command.update(kind='clarify', question='请提供产品名称／代码，或在候选卡中自行勾选产品。')
    # Ordinals resolve only against a saved, explicitly referenced card.
    if intent.candidate_indices:
        visible = (prior or {}).get('view_context', {}).get('visible_products', [])
        if not visible or any(i < 1 or i > len(visible) for i in intent.candidate_indices):
            command.update(kind='clarify', question='候选序号范围不明确，请说明要操作的理财卡片及产品。')
        else:
            queries.extend(resolve_object(f'第{i}个', visible, id_field='product_id')['product_id']
                           for i in intent.candidate_indices)
    for query in queries:
        matches = [p for p in turn.catalogue if canonical_text(query) == canonical_text(p['product_id'])
                   or product_name_key(query) == product_name_key(p['name'])]
        if len(matches) != 1:
            command.update(kind='clarify', question=f'“{query}”未唯一匹配，请提供准确名称或代码，或在候选卡中选择。')
            break
        p = matches[0]
        refs.append({'product_id': p['product_id'], 'product_version': p['version'], 'name': p['name']})
    return refs


def _selected_holdings(turn, prior):
    """持仓卡上已勾选、且仍属于当前账户的持仓；为空表示尚未勾选。"""
    view_context = prior.get('view_context') or {}
    selected = view_context.get('selected_products', []) if view_context.get('selection_kind') == 'positions' else []
    if not selected:
        return []
    held = {(lot['product_id'], str(lot['version_id'])) for lot in turn.facts.get('lots', [])}
    refs = []
    for p in selected:
        matches = [c for c in turn.catalogue if c['product_id'] == p['product_id'] and c['version'] == p['product_version']]
        if len(matches) != 1 or (p['product_id'], f"{p['product_id']}:{p['product_version']}") not in held:
            reject('已选持仓已变化或不属于当前账户，请重新勾选当前持仓。', 'STALE_HOLDING_SELECTION')
        refs.append({'product_id': p['product_id'], 'product_version': p['product_version'], 'name': matches[0]['name']})
    return refs


def _inherit_selection(intent, command, prior, refs):
    """推荐、申购和规划卡在本轮只改动用户提到的内容，其余沿用卡片已保存的选择和金额。"""
    saved = prior.get('view_context') or {}
    if intent.name_query:
        previous = []
    elif 'selected_products' in saved:
        previous = saved['selected_products']
    else:
        previous = prior.get('command', {}).get('products', [])
    # A singular amount on an explicitly identified amounts card has one
    # unambiguous recipient. Never spread it across several products.
    if (not refs and not intent.product_queries and not intent.candidate_indices
            and intent.stage == 'amounts' and len(previous) == 1
            and len(intent.amounts_yuan) == 1 and intent.amounts_yuan[0] is not None):
        refs = list(previous)
    explicit_amounts = {p['product_id']: intent.amounts_yuan[i] for i, p in enumerate(refs)
                        if i < len(intent.amounts_yuan) and intent.amounts_yuan[i] is not None}
    if intent.selection_operation == 'remove':
        refs = [p for p in previous if p['product_id'] not in {r['product_id'] for r in refs}]
    elif intent.selection_operation in ('keep', 'add'):
        refs = list({p['product_id']: p for p in [*previous, *refs]}.values())
    amounts = saved.get('amounts_yuan') or {}
    command['amounts_yuan'] = [explicit_amounts.get(p['product_id'], amounts.get(p['product_id'])) for p in refs]
    if command['cash_yuan'] is None and saved.get('cash_yuan'):
        command['cash_yuan'] = saved['cash_yuan']
        command['cash_field'] = 'invest' if saved.get('cash_field') == 'investment' else saved.get('cash_field')
    if command['category'] is None and not intent.name_query:
        command['category'] = prior.get('command', {}).get('category')
    if not command.get('name_query') and not intent.category:
        command['name_query'] = prior.get('command', {}).get('name_query')
    return refs


def _selected_for_read(turn, intent, prior):
    """详情/比较未点名产品时，取父卡上已勾选的产品；数量不合适时返回 None。"""
    selected = (prior.get('view_context') or {}).get('selected_products', [])
    if not ((intent.kind == 'detail' and len(selected) == 1) or (intent.kind == 'compare' and 2 <= len(selected) <= 4)):
        return None
    refs = []
    for p in selected:
        matches = [c for c in turn.catalogue or [] if c['product_id'] == p['product_id'] and c['version'] == p['product_version']]
        if len(matches) != 1:
            reject('已选产品版本已变化，请在原候选中重新核对。', 'STALE_PRODUCT_SELECTION')
        refs.append({'product_id': p['product_id'], 'product_version': p['product_version'], 'name': matches[0]['name']})
    return refs


def _auto_prepare(intent, command, refs):
    # Complete explicit, unambiguous parameters may advance read/precheck
    # steps. This flag never authorizes confirm, verify or execute.
    amounts_complete = (refs and intent.amounts_yuan and len(command['amounts_yuan']) == len(refs)
                        and all(v is not None and re.fullmatch(r'\d+(?:\.\d{1,2})?', v) and float(v) > 0
                                for v in command['amounts_yuan']))
    return bool(amounts_complete
                or (intent.kind == 'planning' and refs and intent.cash_yuan is not None)
                or (intent.kind == 'redeem' and refs and intent.redemption_value is not None))


def _returns_reply(performance):
    amount = performance.get('amount_fen')
    rate = performance.get('rate_percent')
    rate_text = f'{float(rate):+.2f}%' if rate is not None else '—' if amount is not None else '待更新'
    return (f"整体理财收益（{performance.get('start_date', '')}—{performance.get('end_date', '')}，含已清仓产品）："
            + (money(amount) if amount is not None else '待更新') + '；收益率：' + rate_text + '。'
            + (performance.get('notice') or ''))


def _card_data(turn, index, intent, command, refs, prior, pending_advance, parent_id):
    """本轮写入理财卡片的数据：命令、推进指令、只读结果，以及沿用的卡片视图状态。"""
    data = dict(nova_session_id=turn.session, request_id=turn.context.request_id,
                context_id=turn.facts['context_id'], command=command, closed=False)
    if pending_advance:
        data['instruction'] = pending_advance
    if parent_id:
        data['parent_task_id'] = parent_id
    if intent.kind in {'detail', 'compare'} and refs:
        data['read_result'] = {'products': refs}
    if index in turn.return_results:
        performance = turn.return_results[index].get('performance') or {}
        data['read_result'] = performance
        turn.replies.append(_returns_reply(performance))
    if intent.kind == 'redeem' or prior and (prior['command']['kind'] == 'positions' or prior.get('origin_kind') == 'positions'):
        data['origin_kind'] = 'positions'
    if prior and prior.get('view_context'):
        data['view_context'] = deepcopy(prior['view_context'])
        # 本人在卡上切换的工作流（如推荐卡改走整体规划）只在 workflow_request_id 等于卡片 request_id 时生效。
        # 本次更新会换新的 request_id，必须让仍然有效的工作流跟着换过去，否则卡片会退回原工作流、步骤错乱。
        if prior.get('request_id') and data['view_context'].get('workflow_request_id') == prior['request_id']:
            data['view_context']['workflow_request_id'] = turn.context.request_id
        if intent.kind in ('planning', 'recommend', 'purchase', 'redeem'):
            data['view_context']['selected_products'] = refs
            if intent.kind != 'redeem':
                data['view_context']['amounts_yuan'] = {p['product_id']: command['amounts_yuan'][i] or ''
                                                        for i, p in enumerate(refs)}
            if intent.cash_yuan is not None:
                data['view_context']['cash_yuan'] = command['cash_yuan']
                data['view_context']['cash_field'] = 'investment' if command['cash_field'] == 'invest' else command['cash_field']
    # 已指定产品的目标推荐可跳过匹配和候选步骤；卡片若已切换到整体规划流程，则沿用规划自己的步骤。
    if refs and intent.kind in ('recommend', 'purchase') and wealth_steps.effective_kind(data) != 'planning':
        view_context = data.setdefault('view_context', {})
        view_context['completed_stages'] = list(dict.fromkeys([*view_context.get('completed_stages', []),
                                                               'match', 'candidates', 'selected']))
    if prior and prior.get('committed_stage_ids'):
        data['committed_stage_ids'] = prior['committed_stage_ids']
    return data


async def apply_intent(turn, index, intent):
    """把一条意图落到理财卡片上：新建、更新、回退提议，或只回复文字。"""
    if await _answer_without_card(turn, intent):
        return
    if intent.edit_kind == 'backtrack':
        await _propose_backtrack_from_chat(turn, intent)
        return
    pending_advance = None
    if intent.advance != 'none':
        handled, pending_advance, intent = await _advance_card(turn, intent)
        if handled:
            return
    command = intent.model_dump(mode='json')
    if await _resume_or_abandon(turn, intent, command):
        return
    refs = _match_products(turn, intent, command)
    prior = turn.card(intent.task_id)
    if (prior and intent.kind == 'redeem' and prior['command']['kind'] in {'positions', 'redeem'}
            and not refs and not intent.product_queries and not intent.candidate_indices):
        refs = _selected_holdings(turn, prior)
        if not refs:
            turn.replies.append('请先在当前持仓卡勾选需要赎回的产品，再继续赎回；不会新建其他任务。')
            return
    if prior and intent.kind in ('recommend', 'purchase', 'planning'):
        refs = _inherit_selection(intent, command, prior, refs)
    if command['kind'] != 'clarify' and intent.kind == 'purchase' and not refs and not command.get('category') and not command.get('name_query'):
        command.update(kind='clarify', question='希望查找哪类产品，或哪只产品的名称／代码？')
    command['products'] = refs
    if intent.name_query:
        turn.replies.append(f'已按“{intent.name_query}”打开目标产品名称匹配，请在卡片中查看候选并选择具体产品；尚未选定或购买。')
    parent_id = None
    if intent.kind in {'detail', 'compare'} and prior:
        # Read-only drill-downs open a child card instead of editing the parent.
        parent_id = prior['task_id']
        if not refs:
            selected = _selected_for_read(turn, intent, prior)
            if selected is not None:
                refs = selected
                command['products'] = refs
        intent.task_id = None
        prior = None
    if intent.kind == 'compare' and len(refs) < 2:
        command.update(kind='clarify', question='请在推荐或规划的候选中选择2至4只产品，或明确要比较的产品名称／代码。')
    if intent.kind == 'detail' and not refs:
        command.update(kind='clarify', question='请指定产品名称／代码，或从候选及持仓中打开详情。')
    if prior and prior.get('pending_backtrack'):
        turn.replies.append('请先在卡片确认或取消待处理的回退。')
        return
    edit_stage = intent.target_stage
    if prior:
        edit_stage = wealth_steps.parameter_stage(prior, command, edit_stage)
    if prior and (prior.get('execution_plan_id') or edit_stage in (prior.get('view_context') or {}).get('completed_stages', [])):
        row = await require_card(turn.db, turn.user, prior['task_id'])
        await propose_backtrack(turn.db, turn.user, row, edit_stage or ('match' if intent.kind != 'redeem' else 'redemption_input'), command)
        turn.replies.append('此修正影响已完成步骤，请在卡片确认回退；相关后续输入和旧确认将失效。')
        return
    command['auto_prepare'] = _auto_prepare(intent, command, refs)
    task_id = intent.task_id or 'NW' + hashlib.sha256(
        f'{turn.user}:{turn.session}:{turn.context.request_id}:{turn.argument_key}:{index}'.encode()).hexdigest()[:40]
    data = _card_data(turn, index, intent, command, refs, prior, pending_advance, parent_id)
    row = await turn.db.get(WealthConversationORM, task_id, populate_existing=True)
    if row:
        row.data = data
        row.version += 1
    else:
        turn.db.add(WealthConversationORM(session_id=task_id, user_id=turn.user, version=1, data=data))
    if command['kind'] == 'planning':
        turn.replies.append('已打开理财规划卡片，请在卡片中继续选择和核对。')
