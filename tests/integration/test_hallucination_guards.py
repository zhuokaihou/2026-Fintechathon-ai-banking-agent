"""防护、对话保存、知识版本和无资金副作用的隔离集成验收。"""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from tests.integration.test_bills import db, tx
from tests.integration.test_nova_wealth import conversation, context
from tests.integration.test_wealth_bank import store
from backend.app.database.connection import get_db
from backend.app.middleware.auth import create_access_token
from backend.app.routers.nova import router
from backend.app.services.ai import nova, wealth_agent
from backend.app.schemas import wealth_agent as wealth_schemas
from backend.app.services.ai.llm import LLMService
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.schemas.nova import PageContext
from backend.app.models import AccountORM
from backend.app.models.wealth import WealthOrderORM, WealthCashHoldORM, WealthConversationORM
from backend.app.models.wealth_research import WealthKnowledgeORM
from backend.app.services.bank import nova_conversations, wealth_knowledge
from tests.support.wealth_bank import patch_wealth_bank


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', [False, True])
async def test_visible_final_and_persisted_history_share_grounded_text(db, monkeypatch, stream):
    db.add(tx('grounded-tx', 321))
    await db.commit()
    from backend.app.services.ai import nova_runtime

    turns = []

    def reply(message, finish_reason='stop'):
        return httpx.Response(200, json={'choices': [{'finish_reason': finish_reason, 'message': message}]})

    def tool(name, arguments):
        return reply({'content': None, 'tool_calls': [{
            'id': 'test-' + name, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)},
        }]}, 'tool_calls')

    def handler(request):
        body = json.loads(request.content)
        if body.get('response_format'):
            turns.append('plan')
            delta = {
                'rationale': '先核对银行流水，然后说明结果',
                'new_nodes': [
                    {'graph': 'new1', 'id': 'n1', 'goal': '核对已选流水', 'kind': 'query',
                     'domains': ['bills'], 'done_when': '取得银行流水'},
                    {'graph': 'new1', 'id': 'n2', 'goal': '说明已选流水金额', 'kind': 'answer',
                     'domains': [], 'depends_on': ['n1'], 'done_when': '说明已核对结果'},
                ],
            }
            return reply({'content': json.dumps(delta, ensure_ascii=False)})
        if body.get('tools'):
            if 'query' not in turns:
                turns.append('query')
                return tool('get_transaction', {'tx_id': 'grounded-tx'})
            turns.append('finish')
            assert 'grounded-tx' in str(body['messages'])
            return tool('finish_node', {'status': 'complete', 'reason': '已核对'})
        turns.append('answer')
        content = '示例假金额 99999 元，示例假余额 88888 元。'
        if body.get('stream'):
            chunk = {'choices': [{'delta': {'content': content}, 'finish_reason': 'stop'}]}
            return httpx.Response(200, text='data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n',
                                  headers={'content-type': 'text/event-stream'})
        return reply({'content': content})

    client_model = LLMService(httpx.MockTransport(handler))
    monkeypatch.setattr(nova_runtime, 'llm', client_model)
    monkeypatch.setenv('LLM_MODE', 'model')
    monkeypatch.setenv('LLM_API_KEY', 'test-only')
    monkeypatch.setenv('NOVA_SCOPE_GUARD_ENABLED', 'false')
    monkeypatch.setenv('INTERNAL_BANK_TOKEN', 'test-only-token')
    app = FastAPI()
    app.include_router(router)
    async def session():
        yield db
    app.dependency_overrides[get_db] = session
    before = (await db.get(AccountORM, 'A1')).balance_fen
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U1'})
            response = await client.post('/api/v1/nova/chat' + ('/stream' if stream else ''), json={
                'message': '这笔交易多少钱？',
                'page_context': {'version': 1, 'page': 'insights',
                                 'selected': {'type': 'transaction', 'id': 'grounded-tx'}},
            })
            assert response.status_code == 200
            if stream:
                events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith('data:')]
                result = events[-1]
                assert result['type'] == 'done'
                assert any(e['type'] == 'plan' for e in events)
                assert any(e['type'] == 'tool' and e['name'] == 'get_transaction' for e in events)
                assert ''.join(e['text'] for e in events if e['type'] == 'delta') == result['reply']
            else:
                result = response.json()
            history = await nova_conversations.get(db, 'U1', result['session_id'])
            assert history['messages'][-1]['content'] == result['reply']
            assert '3.21 CNY' in result['reply'] and '99999' not in result['reply'] and '88888' not in result['reply']
            assert any(call['name'] == 'get_transaction' for call in result['tool_calls'])
            assert all('arguments' not in call and 'internal' not in call for call in result['tool_calls'])
            assert turns[:3] == ['plan', 'query', 'finish'] and set(turns[3:]) == {'answer'}
            assert turns.count('answer') > 1
            assert (await db.get(AccountORM, 'A1')).balance_fen == before
    finally:
        await client_model.aclose()


