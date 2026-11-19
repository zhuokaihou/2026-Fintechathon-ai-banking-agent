"""NOVA intent bridge. No consent, verification or bank execution capability."""
from ..audit.spans import audited
import hashlib
import json
from types import SimpleNamespace


from ...models.wealth import WealthConversationORM
from ...models.wealth_research import WealthChatRequestORM
from ...integrations.wealth_bank_api import HttpWealthBankApi
from ...integrations.wealth_authorization import lock_profile
from ...domain.time import utc_now
from .skill_registry import load_skill
from .llm import llm
from ..bank.nova_conversations import redact
from .parameter_grounding import require_value, require_cash_role
from .semantic_bindings import card_frame, object_mentioned
from ...schemas.wealth_agent import AssessmentGateIntent, IntentBatch, WealthIntent, WealthPlanningArguments, WealthPlanningDiscussionArguments, WealthPositionsArguments, WealthReturnsArguments, WealthRiskArguments
from .wealth_cards import cards, owner, reject, task_records
from .wealth_risk import manage_risk
from .wealth_card_updates import apply_intent


CATEGORY_NAMES = {'债券基金':'bond_fund','混合基金':'mixed_fund','股票基金':'equity_fund',
                  '权益基金':'equity_fund','银行理财':'bank_wealth','快赎理财':'quick_redeem'}


def category_intent(intent):
    # Exact category labels are not names of individual products. Preserve real
    # names/codes and do not infer arbitrary themes or choose any concrete fund.
    if intent.kind == 'recommend' and len(intent.product_queries) == 1:
        category = CATEGORY_NAMES.get(intent.product_queries[0])
        if category and intent.category in (None, category):
            return intent.model_copy(update={'category':category,'product_queries':[]})
    return intent


async def discuss_planning(arguments: WealthPlanningDiscussionArguments, context):
    from .planning_knowledge import explain
    local_data = {'active_wealth_tasks': await task_records(context)}
    reply = await explain(llm, context.original_message, context.conversation_history or [],
                          offer=arguments.mode == 'offer', local_data=local_data)
    return {'reply': reply, 'trusted_reply': reply}


def validated_name_query(intent):
    """Keep a product name search separate from a selected product."""
    return intent.name_query.strip() if intent.name_query else None


_GATE_PROMPT = ('你是理财风险评估前的需求识别助手。当前本人尚无已确认且有效的风险评估。'
                '只识别用户在完成评估后想办理的理财类型，输出AssessmentGateIntent结构。'
                '笼统地表示想理财、做配置或规划时选择planning；明确要求风险评估时选择assessment。'
                '不要抽取金额、产品或交易参数，不要生成规划、推荐、申赎或声称已办理。'
                '用户须先在表单由本人回答并确认评估，然后才能在原卡继续相应操作。')
_INTENT_RULES = ('\n金额和份额只能来自本轮用户表达。'
                 '先根据语义识别字段和每笔金额对应的产品，不限固定措辞。'
                 '修改已有任务时根据用户本轮原话、历史和未关闭任务列表选择准确的task_id；无法唯一确定时输出kind=clarify并在question中询问目标卡片，不猜任务ID或新建卡片。只提取本轮修改值，保留值留空由服务端继承。'
                 '中文或数字序号都转成从1起始的candidate_indices；不同候选池不可混用。'
                 '不确定则留空，不能从产品代码、历史回答或余额补造用户金额。')


class _Turn:
    """一次理财工具调用的共享状态：上下文、已有卡片、银行事实和累计回复。"""

    def __init__(self, arguments, context, current, request_key, request_digest):
        self.arguments = arguments
        self.context = context
        self.db, self.user, self.session = context.db, context.user_id, context.session_id
        self.current = current
        self.editable = [card for card in current if not card.get('closed')]
        self.editable_ids = {card['task_id'] for card in self.editable}
        self.argument_key = arguments.model_dump_json(exclude_none=True) if isinstance(arguments, WealthIntent) else ''
        self.request_key = request_key
        self.request_digest = request_digest
        self.facts = None
        self.catalogue = None
        self.return_results = {}
        self.replies = []

    def card(self, task_id):
        return next((c for c in self.current if c['task_id'] == task_id), None)


async def _replay(db, request_key, request_digest):
    """本请求编号已完成的响应；编号被用于不同需求时拒绝。"""
    replay = await db.get(WealthChatRequestORM, request_key, populate_existing=True)
    if replay and replay.digest != request_digest:
        reject('请求编号不能用于不同的理财需求', 'IDEMPOTENCY_CONFLICT')
    return replay


async def _lock_session(turn):
    """模型和网络调用结束后，再串行化短暂的写入阶段。"""
    await turn.db.rollback()
    await lock_profile(turn.db, turn.user)
    await owner(turn.db, turn.user, turn.session)


async def _assessment_gate(turn):
    """本人尚无有效风险评估：只识别想办的理财类型，打开评估表单。"""
    arguments, context, current = turn.arguments, turn.context, turn.current
    if isinstance(arguments, WealthIntent):
        gated = SimpleNamespace(data=AssessmentGateIntent(kind=arguments.kind))
    else:
        pending = [{'task_id': c['task_id'], 'kind': c.get('command', {}).get('kind')}
                   for c in current if c.get('assessment_pending') and not c.get('closed')]
        gated = await llm.generate_structured(messages=[
            {'role': 'system', 'content': _GATE_PROMPT},
            {'role': 'user', 'content': json.dumps({'message': redact(context.original_message),
                                                    'pending_tasks': pending}, ensure_ascii=False)},
        ], schema=AssessmentGateIntent, max_tokens=200)
    facts = await HttpWealthBankApi().assets(turn.user)
    if not facts.get('context_id'):
        reject('理财账户范围暂不可用，请重试', 'STALE_CONTEXT')
    await _lock_session(turn)
    repeated = await _replay(turn.db, turn.request_key, turn.request_digest)
    if repeated:
        await turn.db.rollback()
        return {'reply': repeated.response['reply'],
                'trusted_reply': repeated.response.get('trusted_reply'),
                'wealth_cards': await cards(turn.db, turn.user, turn.session)}
    kind = gated.data.kind
    name_query = validated_name_query(arguments) if isinstance(arguments, WealthIntent) else None
    existing = next((c for c in current if c.get('assessment_pending') and not c.get('closed')
                     and not c.get('execution_plan_id') and c.get('command', {}).get('kind') == kind
                     and (not name_query or c.get('command', {}).get('name_query') == name_query)), None)
    if not existing:
        task_id = 'NW' + hashlib.sha256(f'{turn.user}:{turn.session}:{context.request_id}:assessment'.encode()).hexdigest()[:40]
        command = WealthIntent(kind=kind).model_dump(mode='json')
        if name_query:
            command.update(name_query=name_query)
        command['products'] = []
        turn.db.add(WealthConversationORM(session_id=task_id, user_id=turn.user, version=1, data={
            'nova_session_id': turn.session, 'request_id': context.request_id, 'context_id': facts['context_id'],
            'command': command, 'assessment_pending': True, 'closed': False}))
    reply = '请先完成并本人确认风险评估。已打开评估表单；确认有效后可在原卡继续理财操作。'
    turn.db.add(WealthChatRequestORM(request_key=turn.request_key, user_id=turn.user, digest=turn.request_digest,
                                     status='COMPLETED', started_at=utc_now(),
                                     response={'session_id': turn.session, 'reply': reply, 'trusted_reply': reply}))
    await turn.db.commit()
    return {'reply': reply, 'trusted_reply': reply, 'wealth_cards': await cards(turn.db, turn.user, turn.session)}


async def _understand(turn):
    """结构化入参直接作为单条意图；否则由模型把本轮原话理解为意图列表。"""
    if isinstance(turn.arguments, WealthIntent):
        return IntentBatch(intents=[turn.arguments.model_copy(deep=True)]).intents
    context = turn.context
    tasks = [{k: c.get(k) for k in ('task_id', 'version', 'command', 'view_context', 'closed', 'execution_plan_id')}
             for c in turn.editable[-20:]]
    result = await llm.generate_structured(messages=[
        {'role': 'system', 'content': load_skill('wealth') + _INTENT_RULES},
        {'role': 'user', 'content': json.dumps({
            'message': redact(context.original_message),
            'history': (context.conversation_history or [])[-12:],
            'tasks': tasks,
        }, ensure_ascii=False)}], schema=IntentBatch, max_tokens=2000)
    return result.data.intents


def _normalize_intents(turn, intents):
    """丢弃未通过核验的名称和任务引用；只读下钻不推进父卡。返回需要告知用户的提示。"""
    notices = []
    for intent in intents:
        if intent.name_query and not validated_name_query(intent):
            intent.name_query = None
            notices.append('请在目标产品推荐中填写名称或代码。')
        if intent.task_id and intent.task_id not in turn.editable_ids:
            if turn.editable:
                intent.kind = 'clarify'
            intent.task_id = None
    # Read-only drill-downs never replace their parent selection/holding task.
    for intent in intents:
        if intent.kind in {'detail', 'compare', 'returns'}:
            intent.advance = 'none'
        if intent.kind == 'returns':
            intent.product_queries = []
            intent.candidate_indices = []
            intent.anchor_date = None
    return notices


def _serial_step_error(turn, intents):
    """串行队列步骤只能补充当前卡片；不允许时返回错误响应。"""
    context, current = turn.context, turn.current
    if (context.execution_step or context.serial_focus_only) and len(intents) != 1:
        return {'error': 'SERIAL_STEP_AMBIGUOUS', 'message': '当前步骤包含多个操作，请明确单个目标。', 'wealth_cards': current}
    if not context.serial_focus_only:
        return None
    focused = turn.card(context.active_entry_id) if context.active_entry_type == 'wealth' else None
    for intent in intents:
        if intent.kind in {'assets', 'positions', 'returns', 'detail', 'compare', 'assessment'}:
            continue
        if not focused or intent.task_id not in (None, focused['task_id']):
            return {'error': 'SERIAL_STEP_PENDING', 'message': '请先完成当前队列卡片或停止后续办理。', 'wealth_cards': current}
        focused_kind = focused['command']['kind']
        follow_up = ((focused_kind == 'recommend' and intent.kind == 'purchase') or
                     (focused_kind == 'positions' and intent.kind == 'redeem'))
        if focused_kind != 'clarify' and intent.kind not in {focused_kind, 'resume', 'abandon'} and not follow_up:
            return {'error': 'SERIAL_STEP_PENDING', 'message': '当前只可补充本步骤，请先完成当前卡片。', 'wealth_cards': current}
        intent.task_id = focused['task_id']
    return None


def _ground_parameters(turn, intents):
    """金额、份额和序号必须在本轮原话中有依据；任何一项没有依据时抛出 ValueError。"""
    message = turn.context.original_message
    for intent in intents:
        require_value(intent.cash_yuan, message)
        focused = turn.card(intent.task_id) or {}
        frame = card_frame(focused) if focused else None
        intent.cash_field = require_cash_role(intent.cash_field, intent.cash_yuan, message,
                                              frame.focused_field if frame else None)
        if any(not object_mentioned(message, ordinal=i) for i in intent.candidate_indices):
            raise ValueError('REFERENCE_NOT_GROUNDED')
        for value in intent.amounts_yuan:
            require_value(value, message)
        unit = ('money' if intent.redemption_input == 'market_value' else
                'percent' if intent.redemption_input == 'holding_ratio' else 'units')
        require_value(intent.redemption_value, message, unit=unit)
        # 自由问题不能作为事实正文进入可信任务卡。
        intent.question = '请补充具体产品、金额或要处理的任务，或在卡片中选择。'


async def _read_bank(turn, intents):
    bank = HttpWealthBankApi()
    turn.facts = await bank.assets(turn.user)
    for index, intent in enumerate(intents):
        if intent.kind == 'returns':
            turn.return_results[index] = await bank.call('POST', '/returns', {
                'subject_user_id': turn.user, 'scope': 'all', 'period': intent.period, 'overview': True})
    needs_catalogue = any(i.product_queries or i.candidate_indices or (i.kind in {'redeem', 'detail', 'compare'} and i.task_id)
                          for i in intents)
    if needs_catalogue:
        turn.catalogue = await bank.call('POST', '/catalog', {'subject_user_id': turn.user, 'facts_only': True,
                                                              'policy_references': True})


@audited("wealth")
async def manage(arguments, context):
    """理财工具入口：理解本轮需求，核验参数，再把每条意图落到理财卡片上。"""
    if not context.session_id or not context.request_id or not context.original_message:
        return {'error': 'WEALTH_CONTEXT_REQUIRED', 'message': '缺少理财会话上下文'}
    db, user, session = context.db, context.user_id, context.session_id
    current = await cards(db, user, session)
    argument_key = arguments.model_dump_json(exclude_none=True) if isinstance(arguments, WealthIntent) else ''
    request_key = 'NWREQ' + hashlib.sha256(f'{user}:{session}:{context.request_id}:{argument_key}'.encode()).hexdigest()[:40]
    request_digest = hashlib.sha256(context.original_message.encode()).hexdigest()
    replay = await db.get(WealthChatRequestORM, request_key)
    if replay:
        if replay.digest != request_digest:
            reject('请求编号不能用于不同的理财需求', 'IDEMPOTENCY_CONFLICT')
        return {'reply': replay.response.get('reply') or '已恢复本次理财任务，请核对卡片。',
                'trusted_reply': replay.response.get('trusted_reply'), 'wealth_cards': current}
    turn = _Turn(arguments, context, current, request_key, request_digest)
    from ...integrations.wealth_authorization import latest_assessment, aware
    assessment = await latest_assessment(db, user)
    if not assessment or not assessment.confirmed_at or aware(assessment.expires_at) <= utc_now():
        return await _assessment_gate(turn)
    intents = [category_intent(i) for i in await _understand(turn)]
    notices = _normalize_intents(turn, intents)
    error = _serial_step_error(turn, intents)
    if error:
        return error
    try:
        _ground_parameters(turn, intents)
    except ValueError:
        return {'error': 'PARAMETER_NOT_GROUNDED', 'message': '金额或份额缺少本轮原文依据，请明确产品、数值和单位。',
                'wealth_cards': current}
    await _read_bank(turn, intents)
    await _lock_session(turn)
    if await _replay(db, request_key, request_digest):
        await db.rollback()
        return {'reply': '已恢复本次理财任务，请核对卡片。', 'wealth_cards': await cards(db, user, session)}
    turn.replies = list(notices)
    for index, intent in enumerate(intents):
        await apply_intent(turn, index, intent)
    reply = '\n\n'.join(turn.replies)
    trusted_reply = None
    db.add(WealthChatRequestORM(request_key=request_key, user_id=user, digest=request_digest, status='COMPLETED',
                                response={'session_id': session, 'reply': reply, 'trusted_reply': trusted_reply},
                                started_at=utc_now()))
    await db.commit()
    return {'reply': reply or '已更新理财任务，请核对下方卡片。',
            'trusted_reply': trusted_reply,
            'wealth_cards': await cards(db, user, session)}


def wealth_tools():
    definitions={
        'discuss_wealth_planning':(WealthPlanningDiscussionArguments,discuss_planning,
            '只读说明理财规划的理论、作用或方法；用户明确有投资办理需求、且推荐、产品查询、申购、持仓、赎回等现有功能均无法承接时，才介绍规划并邀请进入。不创建任务卡。'),
        'assess_wealth_risk':(WealthRiskArguments,manage_risk,
            '打开或操作本人风险评估卡。action=open 查询当前等级并显示是否重新评估的按钮；reassess 打开问卷；answer 将本轮明确回答的题目填入卡片；submit 在九题完整且本人明确声明成年完全民事行为能力后提交；confirm 须本人明确确认最新结果。'
            'answers 是题目 ID 到从0开始的选项编号；未回答的题目留空。submit 仅在本人明确声明成年且具有完全民事行为能力时设置 adult_declared；confirm 仅在本人明确要求确认结果时设置 confirm_requested。不得猜答案或代用户声明。'),
        'plan_wealth':(WealthPlanningArguments,manage,
            '打开或更新规划与推荐表单。kind=planning 为整体配置规划，仅本人明确要求或确认启动规划时选 planning；kind=recommend 为目标产品推荐，kind=purchase 为申购草稿，detail/compare 为产品资料查看。'
            '新对话指名要买/投资某产品而尚未选择候选时，使用kind=recommend和name_query进行名称搜索，不补全、不将匹配结果视为已选产品；无匹配仍保留搜索表单。'
            '把用户明确给出的产品、类别、预算和操作填入字段；缺失字段留空仍打开卡片。更新已有卡时传可信 task_id。'
            '用户通过聊天选择产品、调整预算、换批或继续时，用 candidate_indices、selection_operation、cash_field/cash_yuan、advance、target_stage 表达；候选须来自当前可见列表。'),
        'manage_wealth_positions':(WealthPositionsArguments,manage,
            '打开或更新本人持仓查询与调整表单。kind=positions 查询持仓；kind=redeem 在持仓卡勾选并准备赎回。'
            '已说要赎回时选 redeem；具体产品、份额、金额或比例填入 product_queries、redemption_input、redemption_value。'
            '缺失输入留空，供用户在卡片或后续聊天补充；修改现有卡传可信 task_id。'),
        'show_wealth_returns':(WealthReturnsArguments,manage,
            '打开本人整体理财收益表单并查询收益。period 可选 day、month、year、cumulative，缺省为 day；可在后续聊天调整周期。'),
    }
    return {name:{'schema':{'type':'function','function':{'name':name,'description':description,
             'parameters':argument_type.model_json_schema()}},
             'arguments':argument_type,'execute':execute,'requires_identity':True}
            for name,(argument_type,execute,description) in definitions.items()}


