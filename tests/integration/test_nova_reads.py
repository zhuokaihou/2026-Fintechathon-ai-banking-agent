"""NOVA 业务闭环：共用口径、身份隔离、页面继承与只读验证。"""
import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from tests.integration.test_bills import db, tx, QUERY
from backend.app.database.connection import get_db
from backend.app.middleware.auth import create_access_token
from backend.app.models import AccountORM, TransactionORM
from backend.app.models.wealth import WealthCashHoldORM
from backend.app.models.wealth_research import WealthContextORM, WealthDatasetORM
from backend.app.routers.nova import router
from backend.app.schemas.nova import PageContext, BillFilters, Selection, BillDetailContext
from backend.app.services.ai import nova, nova_runtime
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.services.ai.llm import LLMService
from backend.app.services.bank import bill_service, data_service
from backend.app.schemas.bills import BillAnalysis


def call(name, arguments=None):
    return {'function': {'name': name, 'arguments': json.dumps(arguments or {})}}


def context(db, **kwargs):
    return ToolContext('U1', db, PageContext(page='insights', filters=BillFilters(date='2026-09'), **kwargs))


@pytest.mark.asyncio
async def test_overview_matches_accounts_and_excludes_other_users_contexts_credit(db):
    db.add(AccountORM(account_id='C1', user_id='U1', account_type='credit', card_number='6222000012345678', balance_fen=990000))
    db.add(WealthDatasetORM(dataset_key='test', dataset_id='test', version='1', mode='synthetic', manifest={}, ingested_at=datetime.now(timezone.utc)))
    await db.flush()
    db.add(WealthContextORM(context_id='test', user_id='U1', account_id='A2', dataset_key='test', data={}))
    # Fixture 的内存 SQLite 不启用 FK；只读占款口径测试不需要构造订单状态机。
    db.add(WealthCashHoldORM(operation_id='test-hold', account_id='A1', amount_fen=2222, status='HELD'))
    await db.commit()
    before = (await db.get(AccountORM, 'A1')).balance_fen
    result = await nova.execute_tool(call('get_financial_overview'), context(db))
    page = await data_service.list_accounts('U1', session=db)
    cash = [row for row in page if row['account_type'] == 'savings']
    assert result['data']['totals'] == {'balance_fen': 100000, 'available_fen': 97778, 'held_fen': 2222}
    assert result['data']['totals']['available_fen'] == sum(row['available_fen'] for row in cash)
    assert {row['account_id'] for row in result['data']['accounts']} == {'A1', 'C1'}
    assert '6222000012345678' not in json.dumps(result)
    assert 'user_id' not in json.dumps(result) and 'password' not in json.dumps(result)
    assert (await db.get(AccountORM, 'A1')).balance_fen == before
    assert result['data_kind'] == 'simulated_bank' and result['amount_unit'] == 'fen'


@pytest.mark.asyncio
async def test_analysis_matches_page_and_aggregates_beyond_pagination(db):
    db.add_all([tx(f'T{i:04}', 1) for i in range(61)] + [tx('other-user', 99999, account='A3')])
    await db.commit()
    result = await nova.execute_tool(call('get_bill_analysis'), context(db))
    page = BillAnalysis.model_validate(await bill_service.analyze(db, 'U1', QUERY)).model_dump(mode='json')
    assert result['data']['totals'] == page['totals']
    assert result['data']['categories'] == page['categories']
    assert result['data']['trend'] == page['trend']
    assert result['data']['totals']['consumption_fen'] == 61
    listing = await nova.execute_tool(call('list_transactions', {'page_size': 10}), context(db))
    assert listing['data']['total'] == 61 and len(listing['data']['items']) == 10
    assert listing['data']['has_more'] is True and listing['data']['query']['date'] == '2026-09'
    assert await db.scalar(select(func.count()).select_from(TransactionORM)) == 62


@pytest.mark.asyncio
async def test_filters_selection_and_ownership(db):
    db.add_all([tx('own', 321), tx('shop', 100, category='shopping'), tx('foreign', 900, account='A3'),
                tx('pending', 123, status='pending')])
    await db.commit()
    ctx = context(db, selected=Selection(type='transaction', id='own'),
                  details=BillDetailContext(category='dining', tx_ids=['own']))
    detail = await nova.execute_tool(call('get_transaction'), ctx)
    assert detail['data']['tx_id'] == 'own' and detail['data']['amount_fen'] == 321
    listing = await nova.execute_tool(call('list_transactions'), ctx)
    assert [row['tx_id'] for row in listing['data']['items']] == ['own']
    listing = await nova.execute_tool(call('list_transactions', {'category': None, 'tx_ids': []}), ctx)
    assert listing['data']['total'] == 2
    for key in ('foreign', 'missing', 'pending'):
        result = await nova.execute_tool(call('get_transaction', {'tx_id': key}), ctx)
        assert result['error'] == 'TRANSACTION_NOT_FOUND'
    ctx_foreign = context(db, selected=Selection(type='transaction', id='foreign'))
    assert (await nova.execute_tool(call('get_transaction'), ctx_foreign))['error'] == 'TRANSACTION_NOT_FOUND'
    assert (await nova.execute_tool(call('get_bill_analysis', {'account_id': 'A3'}), ctx))['error'] == 'ACCOUNT_NOT_FOUND'
    assert (await nova.execute_tool(call('get_transaction'), context(db)))['error'] == 'MISSING_SELECTION'
    assert (await nova.execute_tool(call('get_financial_overview')))['error'] == 'AUTH_CONTEXT_REQUIRED'
    for name in ('get_financial_overview', 'get_bill_analysis', 'list_transactions', 'get_transaction'):
        assert (await nova.execute_tool(call(name, {'user_id': 'U2'}), ctx))['error'] == 'INVALID_ARGUMENTS'
    for arguments in ({'page_size': 51}, {'page': 0}, {'page_size': '10'}, {'category': 'invalid'}, {'tx_ids': ['x'] * 11}):
        assert (await nova.execute_tool(call('list_transactions', arguments), ctx))['error'] == 'INVALID_ARGUMENTS'
    assert (await nova.execute_tool(call('get_bill_analysis', {'date': 'bad'}), ctx))['error'] == 'INVALID_BILL_PERIOD'


@pytest.mark.asyncio
async def test_offline_business_same_tools(db):
    db.add(tx('own', 321))
    await db.commit()
    ctx = context(db, selected=Selection(type='transaction', id='own'))
    for message, name in [('我现在有多少钱可以用？', 'get_financial_overview'),
                          ('解释当前筛选的账单', 'get_bill_analysis'),
                          ('这笔流水是什么？', 'get_transaction'), ('查看流水明细', 'list_transactions')]:
        result = await nova.chat(message, [], context=ctx)
        assert result['mode'] == 'offline' and result['tool_calls'][0]['name'] == name
        assert '模拟银行' in result['reply']
    transfer = await nova.chat('给别人转账并查询余额', [], context=ctx)
    assert all(call['result'].get('error') for call in transfer['tool_calls'])


@pytest.mark.asyncio
async def test_authenticated_api_grounded_business_loop_and_context_validation(db, monkeypatch):
    db.add(tx('own', 321))
    await db.commit()
    seen = []
    def handler(request):
        body = json.loads(request.content)
        if body.get('response_format'):
            seen.append(body)
            assert 'user_id' not in json.dumps(body)
            # The security boundary precedes the schema system message.
            schema = next(item['content'] for item in body['messages']
                          if item['content'].startswith('Return one JSON object matching this schema: '))
            data = ({'depends_on_prior_task': False, 'reason': 'independent'}
                    if 'depends_on_prior_task' in schema else
                    {'tool_names': ['get_transaction']}
                    if 'tool_names' in schema else
                    {'calls': [{'name': 'get_transaction', 'arguments': {}}], 'clarification': None})
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {
                'content': json.dumps(data)}}]})
        pytest.fail('authenticated chat must use structured planning and server-rendered replies')
    monkeypatch.setenv('LLM_MODE', 'model')
    monkeypatch.setenv('LLM_API_KEY', 'test-secret')
    model = LLMService(httpx.MockTransport(handler))
    monkeypatch.setattr(nova, 'llm', model)
    monkeypatch.setattr(nova_runtime, 'llm', model)
    app = FastAPI()
    app.include_router(router)
    async def request_db():
        yield db
    app.dependency_overrides[get_db] = request_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U1'})
            payload = {'message': '这笔多少钱？', 'page_context': {'version': 1, 'page': 'insights',
                'filters': {'date': '2026-09'}, 'selected': {'type': 'transaction', 'id': 'own'},
                'observed_as_of': '2026-10-01T00:00:00+08:00'}}
            response = await client.post('/api/v1/nova/chat', json=payload)
            assert response.status_code == 200 and '3.21 CNY' in response.json()['reply']
            assert response.json()['grounding']['status'] == 'grounded'
            cards = response.json()['bill_result_cards']
            assert len(cards)==1 and cards[0]['kind']=='transaction'
            assert cards[0]['rows'][0]['metrics'][0]['amount_fen']==321
            assert cards[0]['content_hash'] == response.json()['grounding']['sources'][0]['content_hash']
            assert len(seen) >= 3
            page_data = json.loads(next(item['content'] for item in seen[0]['messages'] if item['role'] == 'user'))
            assert page_data['page_context']['selected']['id'] == 'own'
            invalid = [
                {'page': 'home', 'user_id': 'U2'}, {'version': 2, 'page': 'home'},
                {'page': 'home', 'filters': {'date': '2026-09'}},
                {'page': 'insights', 'observed_as_of': '2026-10-01T00:00:00'},
                {'page': 'insights', 'filters': {'balance': 100000}},
                {'page': 'insights', 'details': {'page': 0}},
            ]
            for value in invalid:
                assert (await client.post('/api/v1/nova/chat', json={'message': '查询', 'page_context': value})).status_code == 422
    finally:
        await model.aclose()


@pytest.mark.asyncio
async def test_transfer_verification_binds_amount_direction_owner_identity_and_shanghai_period(db):
    from dataclasses import replace
    from backend.app.models import UserORM
    from backend.app.models.bank_operation import BankOperationORM

    other = await db.get(UserORM, 'U2')
    other.name = '李四'
    (await db.get(AccountORM, 'A3')).card_number = '****1234'
    db.add(UserORM(user_id='U3', name='李四', phone='13900000003',
                   id_card='demo', password_hash='hash', status='active'))
    db.add(AccountORM(account_id='A4', user_id='U3', account_type='savings', card_number='****2345'))
    db.add(AccountORM(account_id='A5', user_id='U2', account_type='savings', card_number='****3456'))
    db.add_all([
        tx('own-out', 9900, 'transfer_out', counterparty='A3', when='2026-09-09T16:00:00'),
        tx('same-person', 9900, 'transfer_out', counterparty='A5', when='2026-09-10T03:00:00'),
        tx('wrong-person', 9900, 'transfer_out', counterparty='A4', when='2026-09-10T16:00:00'),
        tx('wrong-amount', 9901, 'transfer_out', counterparty='A3'),
        tx('wrong-direction', 9900, 'transfer_in', counterparty='A3'),
        tx('other-owner', 9900, 'transfer_out', account='A4', counterparty='A3'),
        BankOperationORM(operation_id='pending-test', status='PROCESSING', param_digest='test',
                         from_account='A1', to_account='A3', amount_fen=9900, currency='CNY',
                         created_at=datetime(2026, 9, 10, 4, tzinfo=timezone.utc)),
    ])
    await db.commit()

    args = {'recipient': '李四', 'amount_quote': '99元', 'start': '2026-09-10',
            'end': '2026-09-10', 'period_quote': '9月10日'}
    ctx = replace(context(db), original_message='用A1查9月10日向李四转99元，另查尾号1234')
    query = lambda **changes: nova.execute_tool(call('verify_outgoing_transfer', args | changes), ctx)
    found = (await query())['data']
    assert found['counts'] == {'completed': 2, 'pending': 1}
    assert not found['ambiguous']
    exact = (await query(account_id='A1', recipient_card_last4='1234'))['data']
    assert exact['counts'] == {'completed': 1, 'pending': 1}
    assert (await query(account_id='A3'))['error'] == 'PARAMETER_NOT_GROUNDED'
    foreign = replace(ctx, original_message=ctx.original_message + ' A3')
    assert (await nova.execute_tool(call('verify_outgoing_transfer', args | {'account_id': 'A3'}),
                                    foreign))['error'] == 'ACCOUNT_NOT_FOUND'
    whole_history = await nova.execute_tool(call('verify_outgoing_transfer',
        {'recipient': '李四', 'amount_quote': '99元'}), ctx)
    assert whole_history['data']['ambiguous'] and whole_history['data']['counts'] == {}
    assert whole_history['data']['candidate_card_tails'] == ['1234', '2345', '3456']


@pytest.mark.asyncio
@pytest.mark.parametrize('tool,query,arguments,expected', [
    ('get_financial_overview', '现在还有多少可用？我记得有8888元。', {}, '2,000.00 CNY'),
    ('verify_outgoing_transfer', '查有没有给乙转过99元，我记得已经到账8888元。',
     {'recipient': '乙', 'amount_quote': '99元'}, '未查到匹配记录'),
])
async def test_current_bank_evidence_is_shared_by_http_sse_and_history(
        db, monkeypatch, tool, query, arguments, expected):
    from types import SimpleNamespace
    from backend.app.services.bank import nova_conversations
    from tests.unit.test_nova_stream import parse_events

    class Model:
        async def generate_structured(self, **kwargs):
            schema = kwargs['schema']
            if schema is nova_runtime.DependencyDecision:
                return SimpleNamespace(data=schema(depends_on_prior_task=False, reason='查询'))
            if schema is nova_runtime.ToolSelection:
                return SimpleNamespace(data=schema(tool_names=[tool]))
            if schema is nova_runtime.ToolPlan:
                return SimpleNamespace(data=schema(calls=[{'name': tool, 'arguments': arguments}]))
            raise AssertionError(schema)
        async def generate_text(self, **kwargs):
            pytest.fail('unverified text generation must not run after bank reads')

    monkeypatch.setenv('LLM_MODE', 'model')
    monkeypatch.setenv('NOVA_TASK_GRAPH', '0')
    monkeypatch.setattr(nova_runtime, 'llm', Model())
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test',
                                 headers={'Authorization': 'Bearer ' + create_access_token({'sub': 'U1'})}) as client:
        response = await client.post('/api/v1/nova/chat', json={'message': query})
        assert response.status_code == 200, response.text
        http = response.json()
        stream = await client.post('/api/v1/nova/chat/stream', json={'message': query})
        events = parse_events(stream.text)
        assert events[0] == {'type': 'tool', 'name': tool}
        assert events[-1]['type'] == 'done'
        assert ''.join(e['text'] for e in events if e['type'] == 'delta') == events[-1]['reply']
        for result in (http, events[-1]):
            assert expected in result['reply'] and '8888' not in result['reply']
            assert result['grounding']['sources'][0]['tool'] == tool
            history = await nova_conversations.get(db, 'U1', result['session_id'])
            assert history['messages'][-1]['content'] == result['reply']
