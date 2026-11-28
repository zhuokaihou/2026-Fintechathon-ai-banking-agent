"""NOVA 理财只读工具：只查询银行事实，不创建或修改任何理财任务卡。

这些工具供任务图的 query 节点使用。参数由主模型按语义填写到严格 Schema；
服务端只做格式与归属核验（产品代码须存在于银行目录），不解析用户原文。
申购、赎回、规划等写入由 wealth_card_tools 中的写卡工具打开任务卡。
"""
import asyncio
from typing import Literal

from pydantic import Field, model_validator

from ...schemas.nova import StrictModel
from ...domain import wealth_card_form as form
from .grounding import money

MAX_PRODUCTS = 3
CATEGORY = form.literal('category')


def _bank():
    from ...integrations.wealth_bank_api import HttpWealthBankApi
    return HttpWealthBankApi()


def _browsing(bank):
    from ..orchestration.wealth_portfolio_joint import BrowsingBankReads
    return BrowsingBankReads(bank)


def _provider():
    from ..orchestration.wealth_portfolio_joint import installed_provider
    return installed_provider()


def _fen(value):
    return {'fen': value, 'display': money(value)} if type(value) is int else {'fen': None, 'display': '尚未核实'}


# --------------------------------------------------------------------------- arguments

class ProductSearchArguments(StrictModel):
    mode: Literal['category', 'name', 'general'] = Field(description=(
        'category 按产品类别筛选；name 按产品名称、简称或代码检索；general 不限类别的一般候选'))
    category: CATEGORY | None = Field(default=None, description=(
        'mode=category 时必填，与理财卡上“产品类别”的选项相同：' + form.describe('category') + '；用户未指定类别时不要猜'))
    name_query: str | None = Field(default=None, min_length=1, max_length=120, description=(
        'mode=name 时必填：具有辨识作用的名称核心关键词或代码，多个关键词用空格分隔；不补全、不加类别泛称'))
    next_batch_cursor: str | None = Field(default=None, min_length=8, max_length=128, description=(
        '换一批：用户要看同一检索条件下的其他产品时，原样填上一次本工具返回的 next_batch_cursor，'
        '并保持 mode、category、name_query 与上一次相同；首次检索或换了条件时留空'))

    @model_validator(mode='after')
    def fields_match_mode(self):
        if self.mode == 'category' and (not self.category or self.name_query):
            raise ValueError('category 模式只需要 category')
        if self.mode == 'name' and (not self.name_query or not self.name_query.strip() or self.category):
            raise ValueError('name 模式只需要 name_query')
        if self.mode == 'general' and (self.category or self.name_query):
            raise ValueError('general 模式不带筛选条件')
        return self


class ProductDetailArguments(StrictModel):
    product_id: str = Field(min_length=1, max_length=120, description='产品代码，须来自本轮查询结果、持仓或已有任务卡')
    period: form.literal('chart_period') = Field(default='1y', description='净值表现区间：' + form.describe('chart_period'))


class ProductCompareArguments(StrictModel):
    product_ids: list[str] = Field(min_length=2, max_length=4, description='2 至 4 个不同的产品代码，须来自查询结果、持仓或已有任务卡')

    @model_validator(mode='after')
    def distinct(self):
        if len(set(self.product_ids)) != len(self.product_ids) or any(not 1 <= len(x) <= 120 for x in self.product_ids):
            raise ValueError('产品代码须互不相同')
        return self


class EmptyArguments(StrictModel):
    pass


class ReturnsArguments(StrictModel):
    period: form.literal('period') = Field(default='day', description=(
        '整体收益周期：day 北京时间昨日、month 近一月、year 近一年、cumulative 累计；未指定时为 day'))


# --------------------------------------------------------------------------- compact views

def _point(point: dict | None) -> str | None:
    if not isinstance(point, dict) or point.get('value_percent') is None:
        return None
    return point['value_percent']


def _share(share: dict, sharpe: dict) -> dict:
    performance = share.get('performance') or {}
    value = sharpe.get(share.get('product_id'))
    return {'product_id': share.get('product_id'), 'product_version': share.get('product_version'),
            'share_class': share.get('share_class'), 'risk_level': share.get('product_risk_level'),
            'status': share.get('status'), 'tradable': share.get('tradable'),
            'min_purchase': _fen(share.get('min_amount_fen')),
            'one_year_return_percent': _point(performance.get('one_year')),
            'latest_day_change_percent': _point(performance.get('latest_day')),
            'one_year_sharpe': round(value, 2) if isinstance(value, (int, float)) else None,
            'data_as_of': share.get('data_as_of')}


def _candidate(item: dict) -> dict:
    sharpe = (item.get('evidence') or {}).get('one_year_sharpe') or {}
    return {'name': item.get('name'), 'bucket': item.get('bucket'),
            # 候选卡的 reason 里写着“展示顺序不代表排名”，与批内按夏普比率排序不符；顺序说明统一放在 notice。
            'reason': str(item.get('reason') or '').split('类别／代码展示顺序')[0].split('本组随机展示')[0].rstrip('，。') or None,
            'share_classes': [_share(share, sharpe) for share in item.get('share_classes', [])]}


def _catalog_row(row: dict) -> dict:
    return {'product_id': row.get('product_id'), 'product_version': row.get('version'), 'name': row.get('name'),
            'kind': row.get('kind'), 'category': row.get('category'), 'risk_level': row.get('product_risk_level'),
            'status': row.get('status'), 'purchase_open': row.get('purchase_open'),
            'nav': row.get('nav'), 'nav_date': row.get('nav_date'), 'data_stale': row.get('data_stale'),
            'identity': row.get('identity'), 'notice': row.get('notice')}


def _detail(detail: dict) -> dict:
    chart = detail.get('chart') or {}
    rules = detail.get('rules') or {}
    return {'product_id': detail.get('product_id'), 'product_version': detail.get('product_version'),
            'name': detail.get('name'), 'category': detail.get('category'), 'risk_level': detail.get('risk_level'),
            'identity': detail.get('identity'), 'latest_nav': detail.get('latest_nav'),
            'rules': {'min_purchase': _fen(rules.get('min_amount_fen')), 'max_purchase': _fen(rules.get('max_amount_fen')),
                      'purchase_fee_rate': rules.get('purchase_fee_rate'),
                      'sales_service_fee_rate': rules.get('sales_service_fee_rate'),
                      'redeem_fee_bands': rules.get('redeem_fee_bands'), 'holding_days': rules.get('holding_days'),
                      'confirm_business_days': rules.get('confirm_business_days'),
                      'cash_business_days': rules.get('cash_business_days'), 'cutoff': rules.get('cutoff'),
                      'quick_redemption': rules.get('quick_redemption')},
            'performance': {'period': chart.get('period'), 'window_start': chart.get('window_start'),
                            'window_end': chart.get('window_end'), 'metrics': chart.get('metrics'),
                            'history_error': detail.get('history_error')},
            'notice': '比赛模拟环境／模拟资金；历史净值不代表未来收益'}


async def _assessment_view(db, user_id: str) -> dict:
    from ...domain.time import utc_now
    from ...integrations.wealth_authorization import latest_assessment, aware
    row = await latest_assessment(db, user_id)
    if row is None:
        return {'status': 'missing', 'risk_level': None, 'expires_on': None}
    confirmed = bool(row.confirmed_at)
    valid = confirmed and aware(row.expires_at) > utc_now()
    return {'status': 'valid' if valid else 'expired' if confirmed else 'unconfirmed',
            'risk_level': (row.result or {}).get('capacity_level') if confirmed else None,
            'expires_on': aware(row.expires_at).date().isoformat() if row.expires_at else None}


async def _catalog_rows(bank, user_id: str, product_ids: list[str]) -> dict[str, dict]:
    rows = await _browsing(bank).selected_products(user_id, product_ids)
    by_id = {row['product_id']: row for row in rows if row.get('product_id') in product_ids}
    return by_id


def _unknown(product_ids: list[str], found: dict) -> dict | None:
    missing = [code for code in product_ids if code not in found]
    if missing:
        return {'error': 'PRODUCT_NOT_FOUND', 'message': '以下产品代码不在银行目录中，请先检索产品再查看：' + '、'.join(missing)}
    return None


# --------------------------------------------------------------------------- tools

async def search_products(arguments: ProductSearchArguments, context) -> dict:
    provider = _provider()
    if provider is None:
        return {'error': 'PORTFOLIO_PROVIDER_UNAVAILABLE', 'message': '产品推荐服务尚未接入'}
    bank = _bank()
    facts = await _browsing(bank).assets(context.user_id)
    product_filter = {'mode': arguments.mode}
    if arguments.category:
        product_filter['category'] = arguments.category
    if arguments.name_query:
        product_filter['name_query'] = arguments.name_query.strip()
    params = {'filter': product_filter}
    if arguments.next_batch_cursor:
        params['cursor'] = arguments.next_batch_cursor
    from ..orchestration.wealth_portfolio_candidates import CandidateError
    try:
        group = await provider.recommend(db=context.db, user_id=context.user_id, context_id=facts['context_id'],
                                         bank=_browsing(bank), params=params)
    except CandidateError as error:
        if arguments.next_batch_cursor:
            return {'error': 'NEXT_BATCH_UNAVAILABLE', 'message': (
                '换一批的位置已失效或与检索条件不一致；请不带 next_batch_cursor、用相同条件重新检索。')}
        return {'error': 'PRODUCT_SEARCH_UNAVAILABLE', 'message': f'产品检索暂时无法完成（{error}），请稍后重试。'}
    items = group.get('items') or []
    if len(items) > MAX_PRODUCTS:
        return {'error': 'PRODUCT_SEARCH_UNAVAILABLE', 'message': '候选产品批次超出约定数量，请重新检索。'}
    explanation = group.get('risk_explanation')
    next_cursor = group.get('next_cursor')
    has_more = isinstance(next_cursor, str) and bool(next_cursor)
    return {'data_kind': 'wealth_product_candidates', 'filter': group.get('filter'), 'status': group.get('status'),
            'batch_count': len(items), 'has_more': has_more, 'next_batch_cursor': next_cursor if has_more else None,
            'products': [_candidate(item) for item in items],
            'risk_explanation': explanation if isinstance(explanation, (dict, str)) else None,
            'risk_assessment': await _assessment_view(context.db, context.user_id),
            'notice': ('候选分批展示，每批最多 3 只，batch_count 只是本批数量，不是符合条件的全部数量。'
                       + ('has_more=true：还有更多符合条件的产品，回答时说明“先列出这几只、还可以换一批”，'
                          '用户要看更多时带 next_batch_cursor 再查一次。' if has_more else
                          'has_more=false：符合条件的产品已全部展示。')
                       + '分批按产品类别和代码轮换选取；本批内按近一年夏普比率从高到低排列（没有数值的排在最后）。'
                       '夏普比率只反映过去一年风险调整后的表现，不代表未来收益，也不是对全部产品的排名；'
                       '尚未选择或申购任何产品。')}


async def product_detail(arguments: ProductDetailArguments, context) -> dict:
    bank = _bank()
    found = await _catalog_rows(bank, context.user_id, [arguments.product_id])
    if error := _unknown([arguments.product_id], found):
        return error
    row = found[arguments.product_id]
    detail = await _browsing(bank).call('POST', '/product-detail', {
        'subject_user_id': context.user_id, 'product_id': row['product_id'],
        'product_version': row['version'], 'period': arguments.period})
    return {'data_kind': 'wealth_product_detail', 'product': {**_detail(detail), 'status': row.get('status'),
            'purchase_open': row.get('purchase_open')}}


async def compare_products(arguments: ProductCompareArguments, context) -> dict:
    bank = _bank()
    found = await _catalog_rows(bank, context.user_id, arguments.product_ids)
    if error := _unknown(arguments.product_ids, found):
        return error
    browsing = _browsing(bank)
    details = await asyncio.gather(*(browsing.call('POST', '/product-detail', {
        'subject_user_id': context.user_id, 'product_id': code, 'product_version': found[code]['version'],
        'period': '1y'}) for code in arguments.product_ids))
    products = []
    for code, detail in zip(arguments.product_ids, details):
        view = _detail(detail)
        products.append({**_catalog_row(found[code]), 'rules': view['rules'], 'performance_1y': view['performance']})
    return {'data_kind': 'wealth_product_comparison', 'products': products,
            'notice': '比赛模拟环境／模拟资金；历史净值不代表未来收益，比较不构成推荐。'}


async def positions(arguments: EmptyArguments, context) -> dict:
    from ..orchestration.wealth.actions import positions as group_positions
    facts = await _bank().assets(context.user_id)
    rows = group_positions(facts)
    return {'data_kind': 'wealth_positions', 'total': len(rows),
            'positions': [{'product_id': row['product_id'], 'product_version': row['product_version'],
                           'product_name': row['product_name'], 'share_class': row.get('share_class'),
                           'units': row['units'], 'redeemable_units': row['redeemable_units'],
                           'locked_units': row['locked_units'], 'market_value': _fen(row['market_value_fen']),
                           'cost': _fen(row['cost_fen']), 'unrealized_pnl': _fen(row['unrealized_pnl_fen']),
                           'total_ratio': row.get('total_ratio'), 'nav': row.get('nav'), 'nav_date': row.get('nav_date')}
                          for row in rows],
            'as_of': facts.get('as_of')}


async def returns(arguments: ReturnsArguments, context) -> dict:
    data = await _bank().call('POST', '/returns', {'subject_user_id': context.user_id, 'scope': 'all',
                                                   'period': arguments.period, 'overview': True})
    summary = data.get('summary') or {}
    performance = data.get('performance') or {}
    return {'data_kind': 'wealth_returns', 'period': data.get('period'), 'start_date': data.get('start_date'),
            'end_date': data.get('end_date'), 'status': data.get('status'), 'missing_fields': data.get('missing_fields', []),
            'period_pnl': _fen(summary.get('period_pnl_fen')), 'cumulative_pnl': _fen(summary.get('cumulative_pnl_fen')),
            'realized_pnl': _fen(summary.get('realized_pnl_fen')), 'unrealized_pnl': _fen(summary.get('unrealized_pnl_fen')),
            'rate_percent': performance.get('rate_percent'),
            'notice': '整体收益含已清仓产品，收益率按实际现金流校正，不等于基金净值涨幅。'}


async def assets(arguments: EmptyArguments, context) -> dict:
    facts = await _bank().assets(context.user_id)
    summary = facts.get('asset_summary') or {}
    cash = sum(item['available_fen'] for item in facts.get('cash', []) if item.get('account_type') != 'credit')
    return {'data_kind': 'wealth_assets', 'available_cash': _fen(cash),
            'positions_market_value': _fen(summary.get('positions_market_value_fen')),
            'redemption_receivable': _fen(summary.get('redemption_receivable_fen')),
            'total_assets': _fen(summary.get('total_assets_fen')), 'valuation_complete': summary.get('valuation_complete'),
            'as_of': summary.get('as_of'), 'notice': '信用额度不计入可投资现金。'}


async def risk_assessment(arguments: EmptyArguments, context) -> dict:
    return {'data_kind': 'wealth_risk_assessment', **await _assessment_view(context.db, context.user_id),
            'notice': '风险等级仅来自银行评分并须本人确认；需要填写或重新评估时使用风险评估工具打开问卷。'}


READ_TOOLS = {
    'search_wealth_products': (ProductSearchArguments, search_products,
        '只读回答具体产品信息问题：按类别、名称/代码返回产品及份额代码、风险等级、起购金额和近期表现，并返回本人风险评估状态。'
        '不建卡。用户要推荐或想买时不要只用它：指明类别或产品时用 manage_task_card（card_type=wealth_purchase）打开推荐卡，'
        '笼统的理财推荐用 card_type=wealth_planning 打开规划卡；'
        '需要产品代码再写卡时可先用它检索。'),
    'get_wealth_product': (ProductDetailArguments, product_detail,
        '只读查看单只产品资料：费率、起购与赎回规则、净值表现、波动与回撤。'
        '用户想了解某只产品（详情、净值表现或走势）时用它；查到后聊天会自动在本条回复下展示该产品的详情卡（含净值走势图），'
        '不是任务卡，无需另开卡。period 是卡上默认显示的净值观察范围。产品代码须来自查询结果、持仓或已有任务卡。'),
    'compare_wealth_products': (ProductCompareArguments, compare_products,
        '只读比较2至4只产品的类别、风险等级、费率规则和近一年净值表现。产品代码须来自查询结果、持仓或已有任务卡。'),
    'get_wealth_positions': (EmptyArguments, positions,
        '只读查询本人当前理财持仓：份额、可赎回份额、市值、成本和浮动盈亏。要赎回时再用 manage_task_card（card_type=wealth_redemption）。'),
    'get_wealth_returns': (ReturnsArguments, returns,
        '只读查询本人全部理财产品的整体收益（含已清仓），period 可选 day、month、year、cumulative。'),
    'get_wealth_assets': (EmptyArguments, assets,
        '只读查询本人理财资产概览：可投资现金、持仓市值、在途赎回和理财总资产。'),
    'get_wealth_risk_assessment': (EmptyArguments, risk_assessment,
        '只读查询本人风险评估状态与等级（未评估、待确认、有效、已过期）。'),
}


def wealth_read_tools() -> dict:
    return {name: {'schema': {'type': 'function', 'function': {
                'name': name, 'description': description, 'parameters': argument_type.model_json_schema()}},
             'arguments': argument_type, 'execute': execute, 'requires_identity': True}
            for name, (argument_type, execute, description) in READ_TOOLS.items()}
