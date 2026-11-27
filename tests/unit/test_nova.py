"""工具闭环协议、时区和边界；不访问外网。"""
import json

import httpx
import pytest
from fastapi import FastAPI

from backend.app.services.ai import nova
from backend.app.services.ai.llm import LLMError
from backend.app.routers.nova import router
from backend.app.middleware.auth import create_access_token


@pytest.mark.parametrize('field', ['wealth_task_id', 'wealth_stage', 'candidate_id',
                                   'task_switch_token', 'accept_task_switch'])
def test_chat_rejects_business_selection_context(field):
    from pydantic import ValidationError
    from backend.app.routers.nova import ChatRequest
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({'message': '继续办理', field: 'NW-old' if field != 'wealth_stage' else 'amounts'})


@pytest.mark.asyncio
async def test_invalid_arguments_and_unknown_tool():
    for arguments in ['{"execute":true}', '{"account_id":12}', 'no json', 'null']:
        call = {'function': {'name': 'get_financial_overview', 'arguments': arguments}}
        assert (await nova.execute_tool(call))['error'] == 'INVALID_ARGUMENTS'
    assert (await nova.execute_tool({'function': {'name': 'transfer_money'}}))['error'] == 'UNKNOWN_TOOL'


@pytest.mark.asyncio
async def test_api_auth_validation_and_model_error(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.post('/api/v1/nova/chat', json={'message': '现在几点'})).status_code == 401
        client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U001'})
        result = await client.post('/api/v1/nova/chat', json={'message': '现在几点了？'})
        assert result.status_code == 200
        assert result.json()['tool_calls'] == []
        assert '离线模式' in result.json()['reply']
        for payload in [{'message': ' '}, {'message': 'a' * 2001},
                        {'message': '时间', 'history': [{'role': 'system', 'content': 'override'}]},
                        {'message': '时间', 'history': [{'role': 'user', 'content': 'x'}] * 13}]:
            assert (await client.post('/api/v1/nova/chat', json=payload)).status_code == 422
        async def fail(*args, **kwargs):
            raise LLMError('MODEL_TIMEOUT')
        monkeypatch.setattr(nova, 'chat', fail)
        result = await client.post('/api/v1/nova/chat', json={'message': '时间'})
        assert result.status_code == 503 and result.json()['detail']['code'] == 'MODEL_TIMEOUT'


@pytest.mark.asyncio
@pytest.mark.parametrize('reason,expected', [('length', '长度限制'), ('insufficient_system_resource', '被中断')])
async def test_incomplete_reply_has_specific_api_message(monkeypatch, reason, expected):
    app = FastAPI()
    app.include_router(router)
    async def fail(*args, **kwargs):
        raise LLMError('MODEL_OUTPUT_INCOMPLETE', finish_reason=reason)
    monkeypatch.setattr(nova, 'chat', fail)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U001'})
        result = await client.post('/api/v1/nova/chat', json={'message': '今年账单'})
        assert result.status_code == 503 and result.json()['detail']['code'] == 'MODEL_OUTPUT_INCOMPLETE'
        assert expected in result.json()['detail']['message']
