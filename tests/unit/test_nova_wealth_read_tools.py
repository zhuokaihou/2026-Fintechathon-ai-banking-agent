"""Read-only wealth tools query bank facts for query nodes and never create task cards."""
import json

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.models import Base
from backend.app.models.nova_conversation import NovaConversationORM
from backend.app.models.wealth import WealthConversationORM
from backend.app.schemas.nova import PageContext
from backend.app.services.ai import nova, wealth_read_tools
from backend.app.services.ai.capability_catalog import describe_capabilities
from backend.app.services.ai.graph_runner import _card_writable, _tools_for
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.services.ai.task_cards import READ_ONLY_SCHEMA


FACTS = {
    'context_id': 'CTX1', 'as_of': '2026-11-18T00:00:00Z', 'business_at': '2026-11-18T00:00:00+00:00',
    'cash': [{'account_type': 'debit', 'available_fen': 300000}, {'account_type': 'credit', 'available_fen': 900000}],
    'orders': [],
    'lots': [{'lot_id': 'L1', 'account_id': 'A1', 'product_id': '000003', 'product_version': 5,
              'product_name': '中海可转债债券A', 'units': '100.0000', 'redeemable_units': '100.0000',
              'held_units': '0', 'locked_units': '0', 'market_value_fen': 10500, 'unrealized_pnl_fen': 500,
              'cost_fen': 10000, 'nav': '1.05', 'nav_date': '2026-11-17'}],
    'asset_summary': {'asset_scope_id': 'S1', 'snapshot_id': 'SN1', 'as_of': '2026-11-18T00:00:00Z',
                      'positions_market_value_fen': 10500, 'redemption_receivable_fen': 0,
                      'total_assets_fen': 310500, 'valuation_complete': True},
}
CATALOG = {'000003': {'product_id': '000003', 'version': 5, 'name': '中海可转债债券A', 'kind': 'open_fund',
                      'category': 'bond', 'product_risk_level': 2, 'status': 'on_sale', 'purchase_open': True},
           '000001': {'product_id': '000001', 'version': 5, 'name': '华夏成长混合', 'kind': 'open_fund',
                      'category': 'mixed', 'product_risk_level': 3, 'status': 'on_sale', 'purchase_open': True}}


class FakeBank:
    def __init__(self):
        self.calls = []

    async def assets(self, user_id):
        return FACTS

    async def selected_products(self, user_id, product_ids):
        return [CATALOG[code] for code in product_ids if code in CATALOG]

    async def call(self, method, suffix, body=None):
        self.calls.append((suffix, body))
        if suffix == '/assets':
            return FACTS
        if suffix == '/catalog':
            return [CATALOG[code] for code in body.get('product_ids', []) if code in CATALOG]
        if suffix == '/product-detail':
            return {'product_id': body['product_id'], 'product_version': body['product_version'],
                    'name': CATALOG[body['product_id']]['name'], 'category': 'bond', 'risk_level': 2,
                    'rules': {'min_amount_fen': 10000, 'purchase_fee_rate': '0'},
                    'chart': {'period': body['period'], 'metrics': {'nav_change': {'value_percent': '-9.24'}},
                              'points': [{'date': '2026-01-01', 'nav': '1.0'}] * 300}}
        if suffix == '/returns':
            return {'period': body['period'], 'start_date': '2026-10-19', 'end_date': '2026-11-18',
                    'status': 'complete', 'summary': {'period_pnl_fen': 897, 'cumulative_pnl_fen': 2112}}
        raise AssertionError(suffix)


class FakeProvider:
    def __init__(self):
        self.params = None

    async def recommend(self, *, db, user_id, context_id, bank, params):
        self.params = (context_id, params)
        offset = 3 if params.get('cursor') == 'next-candidate-batch' else 0
        items = [{'family_id': f'F{index}', 'name': f'债券基金{index}', 'bucket': 'stable', 'reason': '符合条件',
                  'evidence': {'large': 'x' * 500},
                  'share_classes': [{'product_id': f'P{index}', 'product_version': 1, 'product_risk_level': 2,
                                     'status': 'on_sale', 'tradable': True, 'min_amount_fen': 10000,
                                     'performance': {'one_year': {'value_percent': '3.10'},
                                                     'latest_day': {'value_percent': None}}}]}
                 for index in range(offset, offset + 3)]
        return {'filter': params['filter'], 'status': 'ok', 'items': items,
                'next_cursor': 'next-candidate-batch' if offset == 0 else None}


@pytest_asyncio.fixture
async def context(monkeypatch):
    bank, provider = FakeBank(), FakeProvider()
    monkeypatch.setattr(wealth_read_tools, '_bank', lambda: bank)
    monkeypatch.setattr(wealth_read_tools, '_provider', lambda: provider)
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as db:
        db.add(NovaConversationORM(conversation_id='s1', user_id='u1', title_ciphertext='t'))
        await db.commit()
        yield ToolContext('u1', db, PageContext(), original_message='查询', request_id='r1', session_id='s1'), bank, provider
    await engine.dispose()


async def call(context, name, arguments):
    return await nova.execute_tool({'function': {'name': name, 'arguments': json.dumps(arguments)}}, context)


async def no_cards(db):
    return not (await db.scalars(select(WealthConversationORM))).all()


@pytest.mark.asyncio
async def test_search_uses_category_filter_and_returns_compact_candidates(context):
    ctx, _, provider = context
    result = await call(ctx, 'search_wealth_products', {'mode': 'category', 'category': 'bond_fund'})
    assert provider.params == ('CTX1', {'filter': {'mode': 'category', 'category': 'bond_fund'}})
    assert result['status'] == 'ok' and result['has_more']
    assert result['batch_count'] == len(result['products']) == wealth_read_tools.MAX_PRODUCTS
    assert 'total' not in result
    share = result['products'][0]['share_classes'][0]
    assert share['product_id'] == 'P0' and share['one_year_return_percent'] == '3.10'
    assert 'evidence' not in result['products'][0]
    assert result['risk_assessment']['status'] == 'missing'
    more = await call(ctx, 'search_wealth_products', {
        'mode': 'category', 'category': 'bond_fund', 'next_batch_cursor': result['next_batch_cursor'],
    })
    assert provider.params[1] == {'filter': {'mode': 'category', 'category': 'bond_fund'},
                                  'cursor': 'next-candidate-batch'}
    assert more['products'][0]['share_classes'][0]['product_id'] == 'P3'
    assert not more['has_more'] and more['next_batch_cursor'] is None
    assert await no_cards(ctx.db)


@pytest.mark.asyncio
async def test_oversized_candidate_batch_never_claims_that_all_results_are_visible(context, monkeypatch):
    ctx, _, provider = context
    recommend = provider.recommend

    async def oversized(**params):
        group = await recommend(**params)
        return {**group, 'items': [*group['items'], group['items'][0]], 'next_cursor': None}

    monkeypatch.setattr(provider, 'recommend', oversized)
    result = await call(ctx, 'search_wealth_products', {'mode': 'category', 'category': 'bond_fund'})
    assert result['error'] == 'PRODUCT_SEARCH_UNAVAILABLE'
    assert 'products' not in result
    assert await no_cards(ctx.db)


@pytest.mark.asyncio
async def test_search_mode_fields_must_match(context):
    ctx, _, _ = context
    for arguments in ({'mode': 'category'}, {'mode': 'name', 'category': 'bond_fund'},
                      {'mode': 'general', 'name_query': '华夏'}):
        assert (await call(ctx, 'search_wealth_products', arguments))['error'] == 'INVALID_ARGUMENTS'


@pytest.mark.asyncio
async def test_detail_resolves_catalog_version_and_drops_chart_points(context):
    ctx, bank, _ = context
    result = await call(ctx, 'get_wealth_product', {'product_id': '000003', 'period': '3m'})
    detail = [body for suffix, body in bank.calls if suffix == '/product-detail'][0]
    assert detail['product_version'] == 5 and detail['period'] == '3m'
    product = result['product']
    assert product['performance']['metrics']['nav_change']['value_percent'] == '-9.24'
    assert 'points' not in json.dumps(product)
    assert product['rules']['min_purchase']['fen'] == 10000
    assert await no_cards(ctx.db)


@pytest.mark.asyncio
async def test_unknown_product_codes_are_rejected(context):
    ctx, _, _ = context
    assert (await call(ctx, 'get_wealth_product', {'product_id': 'NOPE'}))['error'] == 'PRODUCT_NOT_FOUND'
    result = await call(ctx, 'compare_wealth_products', {'product_ids': ['000003', 'NOPE']})
    assert result['error'] == 'PRODUCT_NOT_FOUND' and 'NOPE' in result['message']


@pytest.mark.asyncio
async def test_compare_returns_each_product(context):
    ctx, _, _ = context
    result = await call(ctx, 'compare_wealth_products', {'product_ids': ['000003', '000001']})
    assert [item['product_id'] for item in result['products']] == ['000003', '000001']
    assert (await call(ctx, 'compare_wealth_products', {'product_ids': ['000003', '000003']}))['error'] == 'INVALID_ARGUMENTS'
    assert await no_cards(ctx.db)


@pytest.mark.asyncio
async def test_positions_assets_returns_and_assessment_are_read_only(context):
    ctx, _, _ = context
    positions = await call(ctx, 'get_wealth_positions', {})
    assert positions['total'] == 1 and positions['positions'][0]['market_value']['fen'] == 10500
    assets = await call(ctx, 'get_wealth_assets', {})
    assert assets['available_cash']['fen'] == 300000  # credit lines are not investable cash
    returns = await call(ctx, 'get_wealth_returns', {'period': 'month'})
    assert returns['period'] == 'month' and returns['period_pnl']['fen'] == 897
    assessment = await call(ctx, 'get_wealth_risk_assessment', {})
    assert assessment['status'] == 'missing' and assessment['risk_level'] is None
    assert await no_cards(ctx.db)


def test_wealth_query_nodes_only_receive_read_access_to_cards():
    catalog = describe_capabilities(set(nova.TOOL_REGISTRY))
    allowed = set(nova.TOOL_REGISTRY)
    query = {'kind': 'query', 'domains': ['wealth']}
    assert {*wealth_read_tools.READ_TOOLS, 'manage_task_card'} <= _tools_for(query, catalog, allowed)
    assert not _card_writable(query, catalog)
    assert READ_ONLY_SCHEMA['function']['parameters']['properties']['action']['const'] == 'read'
    prepare = {'kind': 'prepare', 'domains': ['wealth']}
    assert 'manage_task_card' in _tools_for(prepare, catalog, allowed)
    assert _card_writable(prepare, catalog)
