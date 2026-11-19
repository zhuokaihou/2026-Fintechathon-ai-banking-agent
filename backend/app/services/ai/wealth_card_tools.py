"""NOVA 理财写卡工具：每种卡片一个工具，动作显式（create / update / cancel）。

这是模型看到的接口层。参数只包含该类卡片需要的字段，金额一律为整数分；
服务端把它翻译成既有的 WealthIntent，再交给 wealth_agent.manage() 写卡。
卡片数据结构、前端重放、风险评估拦截、回退保护、金额与引用核验都沿用 manage()。
这里只做引用与格式核验（task_id 归属与卡片类型、金额对象唯一），不解析用户原文。
"""
from typing import Literal

from pydantic import Field, model_validator

from ...schemas.nova import StrictModel

CATEGORY = Literal['quick_redeem', 'bank_wealth', 'bond_fund', 'mixed_fund', 'equity_fund']
ADVANCE = {'none': 'none', 'next_step': 'continue', 'preview': 'prepare', 'next_batch': 'next_batch'}

PURCHASE_STEPS = Literal['match', 'candidates', 'selected', 'amounts', 'purchase_review']
PLANNING_STEPS = Literal['match', 'cash_management', 'stable', 'growth', 'selected', 'budget', 'allocation', 'details']
REDEMPTION_STEPS = Literal['redemption_input']

# 卡片的 command.kind（按卡片实际工作流）→ 负责该卡片的工具
TOOL_FOR_KIND = {'recommend': 'manage_wealth_recommendation_task', 'purchase': 'manage_wealth_recommendation_task',
                 'clarify': 'manage_wealth_recommendation_task', 'planning': 'manage_wealth_planning_task',
                 'positions': 'manage_wealth_redemption_task', 'redeem': 'manage_wealth_redemption_task',
                 'assessment': 'assess_wealth_risk', 'returns': 'open_wealth_returns_card',
                 'detail': 'open_wealth_product_view', 'compare': 'open_wealth_product_view'}


# --------------------------------------------------------------------------- shared argument parts

class ProductRef(StrictModel):
    product_id: str | None = Field(default=None, min_length=1, max_length=120, description=(
        '产品代码，须来自本轮只读查询结果、持仓、已有任务卡或用户原话'))
    candidate_index: int | None = Field(default=None, ge=1, le=60, description=(
        '所指任务卡当前可见候选的显示序号，从1开始：“第一个”填1'))

    @model_validator(mode='after')
    def one_reference(self):
        if (self.product_id is None) == (self.candidate_index is None):
            raise ValueError('product_id 与 candidate_index 必须且只能填写一个')
        return self


class PurchaseItem(StrictModel):
    product_id: str | None = Field(default=None, min_length=1, max_length=120, description=(
        '产品代码，须来自本轮只读查询结果、持仓、已有任务卡或用户原话'))
    candidate_index: int | None = Field(default=None, ge=1, le=60, description=(
        '所指任务卡当前可见候选的显示序号，从1开始'))
    amount_fen: int | None = Field(default=None, ge=1, le=2_000_000_000, description=(
        '该产品的申购金额，人民币整数分；用户未明确给出时留空'))

    @model_validator(mode='after')
    def reference_or_amount(self):
        if self.product_id is not None and self.candidate_index is not None:
            raise ValueError('product_id 与 candidate_index 只能填写一个')
        if self.product_id is None and self.candidate_index is None and self.amount_fen is None:
            raise ValueError('每一项至少需要产品引用或金额')
        return self


class _TaskAction(StrictModel):
    action: Literal['create', 'update', 'cancel'] = Field(description=(
        'create 新开一张卡；update 补充或修改已有卡；cancel 放弃尚未生成交易方案的卡'))
    task_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        'update/cancel 时必填，取自可信未完成任务列表；create 时留空'))

    def _check_action(self, payload_fields: tuple[str, ...]):
        if self.action == 'create' and self.task_id:
            raise ValueError('create 不能指定 task_id')
        if self.action in {'update', 'cancel'} and not self.task_id:
            raise ValueError('update/cancel 必须指定 task_id')
        if self.action == 'cancel' and any(getattr(self, name) not in (None, [], 'none', 'add', 'standard')
                                           for name in payload_fields):
            raise ValueError('cancel 不能同时修改其他字段')
        if getattr(self, 'back_to_step', None) and (self.action != 'update' or any(
                getattr(self, name) not in (None, [], 'none', 'add', 'standard')
                for name in payload_fields if name != 'back_to_step')):
            raise ValueError('back_to_step 仅用于 update，且不能同时修改其他字段')


# --------------------------------------------------------------------------- tool arguments

class PurchaseTaskArguments(_TaskAction):
    category: CATEGORY | None = Field(default=None, description=(
        '按类别展示候选：quick_redeem 可快速赎回、bank_wealth 银行理财、bond_fund 债券基金、'
        'mixed_fund 混合基金、equity_fund 股票/权益基金；用户未指定类别时留空，不要猜'))
    name_query: str | None = Field(default=None, min_length=1, max_length=120, description=(
        '按名称或代码打开候选：名称核心关键词，多个用空格分隔；不补全、不加类别泛称'))
    items: list[PurchaseItem] = Field(default_factory=list, max_length=4, description=(
        '本人已明确指定的产品及各自金额。多只产品时每项金额只给对应产品，不要把一个金额分给多只。'
        '卡片上只有一只已选产品时，只改金额可只填 amount_fen'))
    selection: Literal['add', 'replace', 'remove'] = Field(default='add', description=(
        'items 中的产品与卡上已选产品的关系：add 加入、replace 替换全部、remove 移除'))
    advance: Literal['none', 'next_step', 'preview', 'next_batch'] = Field(default='none', description=(
        '本人明确要求推进时填写：next_step 进入下一步，preview 生成核对预览，next_batch 换一批候选；'
        '确认交易和验证只能由本人在卡片上完成'))
    back_to_step: PURCHASE_STEPS | None = Field(default=None, description=(
        '本人明确要求回到已完成的步骤时填写；回退须本人在卡片上确认'))

    @model_validator(mode='after')
    def consistent(self):
        self._check_action(('category', 'name_query', 'items', 'selection', 'advance', 'back_to_step'))
        if self.name_query and (self.category or self.items):
            raise ValueError('name_query 是名称检索，不能同时指定类别或已选产品')
        return self


class PlanningTaskArguments(_TaskAction):
    budget_field: Literal['reserve', 'invest', 'total'] | None = Field(default=None, description=(
        'budget_fen 的含义：reserve 保留现金、invest 本次新增投资、total 总投资；用户没说明时留空'))
    budget_fen: int | None = Field(default=None, ge=1, le=2_000_000_000, description=(
        '用户本轮明确给出的规划金额，人民币整数分；不要猜预算'))
    products: list[ProductRef] = Field(default_factory=list, max_length=4, description='本人明确选入规划的产品')
    selection: Literal['add', 'replace', 'remove'] = 'add'
    advance: Literal['none', 'next_step', 'preview', 'next_batch'] = 'none'
    back_to_step: PLANNING_STEPS | None = None

    @model_validator(mode='after')
    def consistent(self):
        self._check_action(('budget_field', 'budget_fen', 'products', 'selection', 'advance', 'back_to_step'))
        if self.budget_field and self.budget_fen is None:
            raise ValueError('budget_field 需要同时给出 budget_fen')
        return self


class RedemptionQuantity(StrictModel):
    type: Literal['units', 'market_value', 'holding_ratio'] = Field(description=(
        'units 按份额、market_value 按持仓市值、holding_ratio 按持仓比例'))
    units: str | None = Field(default=None, pattern=r'^\d+(\.\d{1,6})?$', description='type=units 时的份额')
    market_value_fen: int | None = Field(default=None, ge=1, le=2_000_000_000, description='type=market_value 时的金额，整数分')
    holding_ratio_percent: str | None = Field(default=None, pattern=r'^\d+(\.\d{1,4})?$', description='type=holding_ratio 时的百分比，如 50 表示 50%')

    @model_validator(mode='after')
    def matching_value(self):
        values = {'units': self.units, 'market_value': self.market_value_fen, 'holding_ratio': self.holding_ratio_percent}
        if values[self.type] is None or any(value is not None for key, value in values.items() if key != self.type):
            raise ValueError('只填写与 type 对应的数量字段')
        if self.type == 'holding_ratio' and not 0 < float(self.holding_ratio_percent) <= 100:
            raise ValueError('持仓比例须在 0 到 100 之间')
        return self


class RedemptionTaskArguments(_TaskAction):
    product: ProductRef | None = Field(default=None, description=(
        '要赎回的持仓：持仓查询结果或卡片中的产品代码，或持仓卡上的显示序号；未指定时由本人在持仓卡勾选'))
    quantity: RedemptionQuantity | None = Field(default=None, description='用户本轮明确给出的赎回数量；未给出时留空')
    mode: Literal['standard', 'quick'] = Field(default='standard', description='standard 普通赎回；quick 快速赎回')
    advance: Literal['none', 'next_step', 'preview'] = 'none'
    back_to_step: REDEMPTION_STEPS | None = None

    @model_validator(mode='after')
    def consistent(self):
        self._check_action(('product', 'quantity', 'mode', 'advance', 'back_to_step'))
        return self


class ReturnsCardArguments(StrictModel):
    period: Literal['day', 'month', 'year', 'cumulative'] = Field(default='day', description=(
        'day 北京时间昨日、month 近一月、year 近一年、cumulative 累计'))


class ProductViewArguments(StrictModel):
    view: Literal['detail', 'compare'] = Field(description='detail 查看1只产品资料；compare 比较2至4只产品')
    task_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        '从某张选品或持仓卡上查看时填写该卡 task_id，查看卡会挂在原卡下，不影响原卡的选择'))
    products: list[ProductRef] = Field(default_factory=list, max_length=4, description=(
        '要查看的产品；省略时使用 task_id 所指卡片上已选的产品'))

    @model_validator(mode='after')
    def consistent(self):
        if any(item.candidate_index is not None for item in self.products) and not self.task_id:
            raise ValueError('candidate_index 需要同时指定 task_id')
        if not self.products and not self.task_id:
            raise ValueError('请指定产品，或指定已选好产品的卡片 task_id')
        if self.view == 'detail' and len(self.products) > 1:
            raise ValueError('detail 只查看一只产品')
        return self


# --------------------------------------------------------------------------- translation helpers

def _yuan(fen: int | None) -> str | None:
    if fen is None:
        return None
    return str(fen // 100) + (f'.{fen % 100:02d}' if fen % 100 else '')


def _error(code: str, message: str) -> dict:
    return {'error': code, 'message': message}


async def _cards(context) -> list[dict]:
    from .wealth_agent import cards
    return await cards(context.db, context.user_id, context.session_id)


def _kind(card: dict) -> str:
    from .wealth_steps import effective_kind
    return effective_kind(card)


async def _target(context, task_id: str, kinds: set[str]) -> tuple[dict | None, dict | None]:
    """Resolve an update/cancel target among this conversation's open cards."""
    card = next((item for item in await _cards(context) if item['task_id'] == task_id), None)
    if card is None or card.get('closed') or card.get('parent_task_id'):
        return None, _error('WEALTH_TASK_NOT_FOUND',
                            '指定的理财任务卡不存在、已关闭或是查看子卡；请使用未完成任务列表中的 task_id。')
    kind = _kind(card)
    if kind not in kinds:
        switched = '本人已在卡上把它切换为整体规划流程，' if kind != card['command']['kind'] else ''
        return None, _error('WEALTH_TASK_KIND_MISMATCH',
                            f'{switched}该卡片由 {TOOL_FOR_KIND.get(kind, "其他理财工具")} 负责，请改用该工具。')
    return card, None


def _current_stage(card: dict) -> str:
    from .wealth_steps import sequence
    done = (card.get('view_context') or {}).get('completed_stages', [])
    return next((stage for stage in sequence(_kind(card)) if stage not in done), 'trade')


def _selected(card: dict) -> list[dict]:
    view = card.get('view_context') or {}
    return view['selected_products'] if 'selected_products' in view else (card.get('command') or {}).get('products', [])


def _references(items) -> tuple[list[str], list[int], list]:
    """Product codes first, then candidate indices: the order manage() resolves them in."""
    by_code = [item for item in items if item.product_id is not None]
    by_index = [item for item in items if item.candidate_index is not None]
    ordered = [*by_code, *by_index]
    return ([item.product_id for item in by_code], [item.candidate_index for item in by_index], ordered)


async def _apply(intent: dict, context) -> dict:
    from .wealth_agent import WealthIntent, manage
    try:
        parsed = WealthIntent.model_validate(intent)
    except ValueError as error:
        return _error('INVALID_ARGUMENTS', '理财参数组合不合法：' + str(error).splitlines()[0])
    return await manage(parsed, context)


# --------------------------------------------------------------------------- tools

async def purchase_task(arguments: PurchaseTaskArguments, context) -> dict:
    kinds = {'recommend', 'purchase', 'clarify'}
    card = None
    if arguments.action != 'create':
        card, error = await _target(context, arguments.task_id, kinds)
        if error:
            return error
    if arguments.action == 'cancel':
        return await _apply({'kind': 'abandon', 'task_id': arguments.task_id}, context)
    kind = 'recommend' if card is None or card['command']['kind'] == 'clarify' else card['command']['kind']
    if arguments.back_to_step:
        return await _apply({'kind': kind, 'task_id': arguments.task_id, 'edit_kind': 'backtrack',
                             'target_stage': arguments.back_to_step}, context)
    items = list(arguments.items)
    unbound = [item for item in items if item.product_id is None and item.candidate_index is None]
    if unbound:
        selected = _selected(card) if card else []
        if len(unbound) > 1 or len(selected) != 1 or any(item.product_id == selected[0]['product_id'] for item in items):
            return _error('WEALTH_AMOUNT_TARGET_AMBIGUOUS',
                          '金额对应的产品不唯一；请为每个金额指明产品，或先在卡片上选定一只产品。')
        items = [PurchaseItem(product_id=selected[0]['product_id'], amount_fen=unbound[0].amount_fen)
                 if item is unbound[0] else item for item in items]
    codes, indices, ordered = _references(items)
    if indices and card is None:
        return _error('WEALTH_CANDIDATE_REQUIRES_TASK', '候选序号只能引用已有卡片上的可见候选，请同时指定 task_id。')
    intent = {'kind': kind, 'task_id': arguments.task_id, 'category': arguments.category,
              'name_query': arguments.name_query, 'product_queries': codes, 'candidate_indices': indices,
              'amounts_yuan': [_yuan(item.amount_fen) for item in ordered] if any(item.amount_fen for item in ordered) else [],
              'selection_operation': arguments.selection,
              'advance': ADVANCE[arguments.advance]}
    if card is not None and arguments.advance != 'none':
        intent['stage'] = _current_stage(card)
    return await _apply(intent, context)


async def planning_task(arguments: PlanningTaskArguments, context) -> dict:
    card = None
    if arguments.action != 'create':
        card, error = await _target(context, arguments.task_id, {'planning'})
        if error:
            return error
    if arguments.action == 'cancel':
        return await _apply({'kind': 'abandon', 'task_id': arguments.task_id}, context)
    kind = 'planning' if card is None else card['command']['kind']
    if arguments.back_to_step:
        return await _apply({'kind': kind, 'task_id': arguments.task_id, 'edit_kind': 'backtrack',
                             'target_stage': arguments.back_to_step}, context)
    codes, indices, _ = _references(arguments.products)
    if indices and card is None:
        return _error('WEALTH_CANDIDATE_REQUIRES_TASK', '候选序号只能引用已有卡片上的可见候选，请同时指定 task_id。')
    intent = {'kind': kind, 'task_id': arguments.task_id, 'product_queries': codes, 'candidate_indices': indices,
              'cash_field': arguments.budget_field, 'cash_yuan': _yuan(arguments.budget_fen),
              'selection_operation': arguments.selection, 'advance': ADVANCE[arguments.advance]}
    if card is not None and arguments.advance != 'none':
        intent['stage'] = _current_stage(card)
    return await _apply(intent, context)


async def redemption_task(arguments: RedemptionTaskArguments, context) -> dict:
    card = None
    if arguments.action != 'create':
        card, error = await _target(context, arguments.task_id, {'positions', 'redeem'})
        if error:
            return error
    if arguments.action == 'cancel':
        return await _apply({'kind': 'abandon', 'task_id': arguments.task_id}, context)
    if arguments.back_to_step:
        return await _apply({'kind': 'redeem', 'task_id': arguments.task_id, 'edit_kind': 'backtrack',
                             'target_stage': arguments.back_to_step}, context)
    quantity = arguments.quantity
    value = None
    if quantity is not None:
        value = (quantity.units if quantity.type == 'units' else _yuan(quantity.market_value_fen)
                 if quantity.type == 'market_value' else quantity.holding_ratio_percent)
    codes, indices, _ = _references([arguments.product] if arguments.product else [])
    if indices and card is None:
        return _error('WEALTH_CANDIDATE_REQUIRES_TASK', '持仓序号只能引用已有持仓卡上的可见持仓，请同时指定 task_id。')
    intent = {'kind': 'redeem', 'task_id': arguments.task_id,
              'product_queries': codes, 'candidate_indices': indices,
              'redemption_input': quantity.type if quantity else 'units', 'redemption_value': value,
              'redemption_mode': arguments.mode, 'advance': ADVANCE[arguments.advance]}
    if card is not None and arguments.advance != 'none':
        intent['stage'] = _current_stage(card)
    return await _apply(intent, context)


async def returns_card(arguments: ReturnsCardArguments, context) -> dict:
    return await _apply({'kind': 'returns', 'period': arguments.period}, context)


async def product_view(arguments: ProductViewArguments, context) -> dict:
    if arguments.task_id:
        card = next((item for item in await _cards(context) if item['task_id'] == arguments.task_id), None)
        if card is None or card.get('closed') or card.get('parent_task_id'):
            return _error('WEALTH_TASK_NOT_FOUND', '指定的理财任务卡不存在或已关闭；请使用未完成任务列表中的 task_id。')
    codes, indices, _ = _references(arguments.products)
    return await _apply({'kind': arguments.view, 'task_id': arguments.task_id,
                         'product_queries': codes, 'candidate_indices': indices}, context)


CARD_TOOLS = {
    'manage_wealth_recommendation_task': (PurchaseTaskArguments, purchase_task,
        '理财推荐与申购卡：用户想理财、要推荐、想买或想投资时打开，按类别或名称展示候选供本人在卡上选择，'
        '记录本人指定的产品与金额，推进到核对预览。用户没说类别或产品时 create 一张空白推荐表单。'
        '只问某只产品的信息（怎么样、代码、费率、比较）时请用只读工具。'
        'create 新开；update 补充产品、金额、换批或推进（需 task_id）；cancel 放弃。'),
    'manage_wealth_planning_task': (PlanningTaskArguments, planning_task,
        '整体理财规划卡：仅在本人明确要求或确认开始理财规划时 create。记录本人给出的规划金额及含义、选入的产品，推进到配置建议。'
        '缺少预算或产品也可 create，由本人在卡上补填。'),
    'manage_wealth_redemption_task': (RedemptionTaskArguments, redemption_task,
        '持仓赎回卡：用户要赎回或减持时使用。指定持仓产品和数量时直接填写；未指定时打开持仓卡由本人勾选。'
        '只是查看持仓请用 get_wealth_positions。'),
    'open_wealth_returns_card': (ReturnsCardArguments, returns_card,
        '打开可切换周期的整体收益卡片。只需要收益数字时请用 get_wealth_returns。'),
    'open_wealth_product_view': (ProductViewArguments, product_view,
        '在聊天中打开产品详情或比较卡片；从选品卡、持仓卡上查看时填写原卡 task_id，查看卡挂在原卡下，不改变原卡。'
        '只需要文字说明时请用 get_wealth_product 或 compare_wealth_products。'),
}
CARD_TOOL_NAMES = frozenset(CARD_TOOLS)


def wealth_card_tools() -> dict:
    return {name: {'schema': {'type': 'function', 'function': {
                'name': name, 'description': description, 'parameters': argument_type.model_json_schema()}},
             'arguments': argument_type, 'execute': execute, 'requires_identity': True}
            for name, (argument_type, execute, description) in CARD_TOOLS.items()}
