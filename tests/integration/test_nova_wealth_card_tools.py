"""Well-defined wealth card tools translate explicit actions into the existing card contract."""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.models.wealth import WealthConversationORM
from backend.app.services.ai import nova
from backend.app.services.ai import wealth_agent as agent
from backend.app.services.ai import wealth_card_tools as tools
from tests.integration.test_nova_wealth import context, conversation
from tests.integration.test_wealth_bank import store  # noqa: F401  (fixture)

PRODUCT = {'product_id': 'B017', 'product_version': 1, 'name': '测试活钱'}
OTHER = {'product_id': 'B018', 'product_version': 1, 'name': '测试稳健'}


@pytest.fixture
def bank(monkeypatch):
    monkeypatch.setattr(agent.llm, 'generate_structured', AsyncMock(side_effect=AssertionError('不应调用理财子模型')))
    monkeypatch.setattr(agent, 'HttpWealthBankApi', lambda: SimpleNamespace(
        assets=AsyncMock(return_value={'context_id': 'test', 'cash': [], 'asset_summary': {}, 'lots': []}),
        call=AsyncMock(return_value=[{'product_id': p['product_id'], 'version': 1, 'name': p['name']}
                                     for p in (PRODUCT, OTHER)])))


def add_card(db, task_id, kind, **view):
    db.add(WealthConversationORM(session_id=task_id, user_id='U1', version=1, data={
        'nova_session_id': 'NOVA-test-session', 'request_id': 'prior', 'context_id': 'test', 'closed': False,
        'command': {'kind': kind, 'products': view.pop('products', []), 'cash_yuan': None, 'cash_field': None},
        'view_context': {'visible_products': [PRODUCT, OTHER], 'selected_products': [], 'completed_stages': [], **view}}))


def card_arguments(card_type, arguments):
    """统一任务卡工具参数：action 与 card_id 在外层，其余为该类卡片的修改内容。"""
    arguments = dict(arguments)
    wrapped = {'action': arguments.pop('action', 'create'), 'card_type': card_type}
    if 'card_id' in arguments:
        wrapped['card_id'] = arguments.pop('card_id')
    if arguments:
        wrapped[card_type] = arguments
    return wrapped


async def call(ctx, card_type, arguments, message, request='r-tool'):
    return await nova.execute_tool({'function': {'name': 'manage_task_card', 'arguments': json.dumps(
        card_arguments(card_type, arguments), ensure_ascii=False)}}, replace(ctx, request_id=request, original_message=message))


def card_of(result, task_id=None):
    cards = result['wealth_cards']
    return next(c for c in cards if c['task_id'] == task_id) if task_id else cards[-1]


@pytest.mark.asyncio
async def test_create_purchase_card_by_category_or_name(store, bank):
    async with store() as db:
        await conversation(db)
        result = await call(context(db), 'wealth_purchase',
                            {'action': 'create', 'category': 'bond_fund'}, '我想买债券基金', 'r-cat')
        assert card_of(result)['command']['kind'] == 'recommend'
        assert card_of(result)['command']['category'] == 'bond_fund'
        named = await call(context(db), 'wealth_purchase',
                           {'action': 'create', 'name_query': '华夏'}, '我想买华夏的基金', 'r-name')
        assert card_of(named)['command']['name_query'] == '华夏' and card_of(named)['command']['products'] == []


@pytest.mark.asyncio
async def test_update_selects_visible_candidate_with_amount_in_fen(store, bank):
    async with store() as db:
        await conversation(db)
        add_card(db, 'NW-buy', 'recommend')
        await db.commit()
        result = await call(context(db), 'wealth_purchase',
                            {'action': 'update', 'card_id': 'NW-buy',
                             'items': [{'candidate_index': 1, 'amount_fen': 100000}]}, '选第一个，买1000元')
        command = card_of(result, 'NW-buy')['command']
        assert command['products'][0]['product_id'] == 'B017'
        assert command['amounts_yuan'] == ['1000']


@pytest.mark.asyncio
async def test_amount_only_binds_to_the_single_selected_product(store, bank):
    async with store() as db:
        await conversation(db)
        add_card(db, 'NW-one', 'recommend', selected_products=[PRODUCT])
        add_card(db, 'NW-two', 'recommend', selected_products=[PRODUCT, OTHER])
        await db.commit()
        result = await call(context(db), 'wealth_purchase',
                            {'action': 'update', 'card_id': 'NW-one', 'items': [{'amount_fen': 50050}]}, '买500.5元')
        assert card_of(result, 'NW-one')['command']['amounts_yuan'] == ['500.50']
        ambiguous = await call(context(db), 'wealth_purchase',
                               {'action': 'update', 'card_id': 'NW-two', 'items': [{'amount_fen': 50000}]}, '买500元')
        assert ambiguous['error'] == 'WEALTH_AMOUNT_TARGET_AMBIGUOUS'


@pytest.mark.asyncio
async def test_product_code_from_this_turns_read_tool_is_accepted(store, bank):
    async with store() as db:
        await conversation(db)
        search = {'name': 'search_wealth_products', 'result': {'products': [
            {'name': PRODUCT['name'], 'share_classes': [{'product_id': 'B017', 'product_version': 1}]}]}}
        ctx = replace(context(db), current_tool_results=[search])
        result = await call(ctx, 'wealth_purchase',
                            {'action': 'create', 'items': [{'product_id': 'B017', 'amount_fen': 200000}]},
                            '推荐一只活钱产品，就买第一只，2000元')
        command = card_of(result)['command']
        assert command['kind'] == 'recommend'
        assert command['products'][0]['product_id'] == 'B017' and command['amounts_yuan'] == ['2000']


@pytest.mark.asyncio
async def test_tool_rejects_cards_of_another_kind_and_unknown_ids(store, bank):
    async with store() as db:
        await conversation(db)
        add_card(db, 'NW-plan', 'planning')
        await db.commit()
        wrong = await call(context(db), 'wealth_purchase',
                           {'action': 'update', 'card_id': 'NW-plan', 'advance': 'next_step'}, '下一步')
        assert wrong['error'] == 'WEALTH_TASK_KIND_MISMATCH' and 'card_type=wealth_planning' in wrong['message']
        missing = await call(context(db), 'wealth_planning',
                             {'action': 'update', 'card_id': 'NW-none', 'budget_fen': 100000}, '投1000元')
        assert missing['error'] == 'WEALTH_TASK_NOT_FOUND'


@pytest.mark.asyncio
async def test_planning_budget_advance_and_cancel(store, bank):
    async with store() as db:
        await conversation(db)
        add_card(db, 'NW-plan', 'planning')
        await db.commit()
        budget = await call(context(db), 'wealth_planning',
                            {'action': 'update', 'card_id': 'NW-plan', 'budget_field': 'invest', 'budget_fen': 100000},
                            '本次投资1000元', 'r-budget')
        command = card_of(budget, 'NW-plan')['command']
        assert command['cash_yuan'] == '1000' and command['cash_field'] == 'invest'
        advanced = await call(context(db), 'wealth_planning',
                              {'action': 'update', 'card_id': 'NW-plan', 'advance': 'next_step'}, '下一步', 'r-next')
        assert card_of(advanced, 'NW-plan')['instruction']['action'] == 'continue'
        cancelled = await call(context(db), 'wealth_planning',
                               {'action': 'cancel', 'card_id': 'NW-plan'}, '不规划了', 'r-cancel')
        assert card_of(cancelled, 'NW-plan')['closed'] is True


@pytest.mark.asyncio
async def test_redemption_from_visible_holding_with_market_value(store, bank):
    async with store() as db:
        await conversation(db)
        add_card(db, 'NW-hold', 'positions', selection_kind='positions')
        await db.commit()
        result = await call(context(db), 'wealth_redemption',
                            {'action': 'update', 'card_id': 'NW-hold', 'product': {'candidate_index': 1},
                             'quantity': {'type': 'market_value', 'market_value_fen': 10000}},
                            '赎回第一个持仓，赎回100元')
        command = card_of(result, 'NW-hold')['command']
        assert command['kind'] == 'redeem' and command['products'][0]['product_id'] == 'B017'
        assert command['redemption_input'] == 'market_value' and command['redemption_value'] == '100'


@pytest.mark.asyncio
async def test_returns_card_only_takes_a_period(store, bank, monkeypatch):
    async with store() as db:
        await conversation(db)
        seen = []
        original = agent.manage

        async def capture(arguments, ctx):
            seen.append(arguments)
            return {'reply': '已打开', 'wealth_cards': []}

        monkeypatch.setattr(agent, 'manage', capture)
        await call(context(db), 'wealth_returns', {'period': 'year'}, '打开近一年收益卡片')
        assert seen[0].kind == 'returns' and seen[0].period == 'year'
        assert (await call(context(db), 'wealth_returns', {'action': 'update', 'card_id': 'x', 'period': 'year'},
                           '打开收益'))['error'] == 'WEALTH_RETURNS_CREATE_ONLY'
        monkeypatch.setattr(agent, 'manage', original)


@pytest.mark.parametrize('name,arguments', [
    ('wealth_purchase', {'action': 'create', 'card_id': 'NW-x'}),
    ('wealth_purchase', {'action': 'update'}),
    ('wealth_purchase', {'action': 'cancel', 'card_id': 'NW-x', 'category': 'bond_fund'}),
    ('wealth_purchase', {'action': 'create', 'name_query': '华夏', 'items': [{'product_id': 'B017'}]}),
    ('wealth_purchase', {'action': 'create', 'items': [{'product_id': 'B017', 'candidate_index': 1}]}),
    ('wealth_purchase', {'action': 'create', 'items': [{'amount_fen': '1000'}]}),
    ('wealth_planning', {'action': 'create', 'budget_field': 'invest'}),
    ('wealth_redemption', {'action': 'create', 'quantity': {'type': 'units', 'market_value_fen': 100}}),
    ('wealth_redemption', {'action': 'update', 'card_id': 'NW-x', 'back_to_step': 'redemption_input',
                                       'mode': 'quick'}),
    ('wealth_view', {'view': 'compare', 'products': [{'candidate_index': 1}]}),
])
def test_schemas_reject_ambiguous_combinations(name, arguments):
    with pytest.raises(ValueError):
        nova.TOOL_REGISTRY['manage_task_card']['arguments'].model_validate_json(json.dumps(card_arguments(name, arguments)))


def test_wealth_cards_use_the_unified_task_card_tool():
    from backend.app.services.ai.task_cards import CARD_TYPES
    for name in ('wealth_purchase', 'wealth_planning', 'wealth_redemption', 'wealth_risk', 'wealth_returns', 'wealth_view'):
        assert len(CARD_TYPES[name].changes.model_json_schema()['properties']) <= 8, name
    assert not {'plan_wealth', 'manage_wealth_positions', 'show_wealth_returns', 'assess_wealth_risk',
                'manage_wealth_recommendation_task'} & set(nova.TOOL_REGISTRY)


def test_catalog_routes_wanting_to_invest_or_recommend_to_the_recommendation_card():
    """The planner only sees the catalog: recommending must be an operation that opens a card."""
    from backend.app.services.ai.capability_catalog import describe_capabilities
    wealth = next(item for item in describe_capabilities(set(nova.TOOL_REGISTRY))['businesses']
                  if item['domain'] == 'wealth')
    operations = [entry['description'] for entry in wealth['operations'] if entry['tool'] == 'manage_task_card']
    queries = {entry['tool']: entry['description'] for entry in wealth['queries']}
    card = next(item for item in operations if 'wealth_purchase' in item)
    assert all(phrase in card for phrase in ('想理财', '要推荐', '想买', '空白推荐表单'))
    assert 'manage_task_card' not in queries
    assert '推荐与申购卡' in queries['search_wealth_products']


@pytest.mark.asyncio
async def test_recommendation_card_cannot_be_updated_as_a_planning_card(store, bank):
    """规划卡与推荐卡互不转换：改变办理方式须 cancel 原卡后 create 另一种卡。"""
    async with store() as db:
        await conversation(db)
        add_card(db, 'NW-recommend', 'recommend', selected_products=[PRODUCT], completed_stages=['match'])
        await db.commit()
        result = await call(context(db), 'wealth_planning',
                            {'action': 'update', 'card_id': 'NW-recommend', 'budget_field': 'invest', 'budget_fen': 100000},
                            '本次投资1000元', 'r-budget-mismatch')
        assert result['error'] == 'WEALTH_TASK_KIND_MISMATCH' and 'wealth_purchase' in result['message']


SHARE_A = {'product_id': 'F01A', 'product_version': 1, 'share_class': 'A'}
SHARE_C = {'product_id': 'F01C', 'product_version': 1, 'share_class': 'C'}
FAMILY = {'product_id': 'F01A', 'product_version': 1, 'name': '测试债基', 'bucket': 'stable', 'family_id': 'FAM-1',
          'shares': [SHARE_A, SHARE_C]}
CASH = {'product_id': 'B017', 'product_version': 1, 'name': '测试活钱', 'bucket': 'cash_management', 'family_id': 'FAM-0',
        'shares': [{'product_id': 'B017', 'product_version': 1, 'share_class': None}]}


def test_planning_card_view_matches_what_the_user_sees():
    from backend.app.routers.nova import WealthViewContext
    from backend.app.services.ai.task_cards.wealth import card_view
    view = WealthViewContext(version=1, visible_products=[CASH, FAMILY],
        selected_products=[{**FAMILY, 'product_id': 'F01C'}],
        selection_hint={'description': '请从进取候选池中至少选择一只产品。', 'warning': '请在进取候选池中至少选择一只产品。',
                        'required': ['growth'], 'missing': ['growth']}).model_dump(exclude={'version'})
    card = card_view({'task_id': 'NW-plan', 'version': 1, 'request_id': 'r', 'closed': False,
                      'command': {'kind': 'planning', 'products': []}, 'view_context': view})
    candidates = card['options']['candidates']
    # 一张候选卡片即一只基金：A/C 两类份额不再占两个序号；池内序号与卡上分组一致。
    assert [(c['candidate_index'], c['bucket'], c['bucket_index']) for c in candidates] == [
        (1, 'cash_management', 1), (2, 'stable', 1)]
    assert candidates[1]['shares'] == [{'product_id': 'F01A', 'share_class': 'A'}, {'product_id': 'F01C', 'share_class': 'C'}]
    assert candidates[1]['selected'] and candidates[1]['selected_share'] == 'F01C' and not candidates[0]['selected']
    assert card['missing_fields'] == ['进取候选池至少选择一只产品']
    assert card['notice'] == '请在进取候选池中至少选择一只产品。'
    assert card['fields']['selection_hint'].startswith('请从进取候选池')


@pytest.mark.asyncio
async def test_choosing_another_share_replaces_the_selected_share_of_the_same_fund(store, bank, monkeypatch):
    monkeypatch.setattr(agent, 'HttpWealthBankApi', lambda: SimpleNamespace(
        assets=AsyncMock(return_value={'context_id': 'test', 'cash': [], 'asset_summary': {}, 'lots': []}),
        call=AsyncMock(return_value=[{'product_id': code, 'version': 1, 'name': name}
                                     for code, name in (('B017', '测试活钱'), ('F01A', '测试债基A'), ('F01C', '测试债基C'))])))
    async with store() as db:
        await conversation(db)
        add_card(db, 'NW-share', 'planning', visible_products=[CASH, FAMILY], selected_products=[CASH, FAMILY])
        await db.commit()
        result = await call(context(db), 'wealth_planning',
                            {'action': 'update', 'card_id': 'NW-share', 'products': [{'product_id': 'F01C'}]},
                            '测试债基换成C类', 'r-share')
        selected = card_of(result, 'NW-share')['view_context']['selected_products']
        assert sorted(item['product_id'] for item in selected) == ['B017', 'F01C']
