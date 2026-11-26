"""NOVA 流式输出：模型 SSE 增量解析、工具循环事件与 /chat/stream 协议；不访问外网。"""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI

from backend.app.middleware.auth import create_access_token
from backend.app.routers.bank_conversations import router as conversation_router
from backend.app.routers import nova as nova_router
from backend.app.routers.nova import router
from backend.app.services.ai import nova
from backend.app.services.ai.llm import LLMError, LLMService


def configure(monkeypatch):
    monkeypatch.setenv('LLM_MODE', 'model')
    monkeypatch.setenv('LLM_API_KEY', 'test-secret')


def sse(*chunks) -> httpx.Response:
    body = ''.join(f'data: {json.dumps(chunk, ensure_ascii=False)}\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
    return httpx.Response(200, content=body.encode(), headers={'content-type': 'text/event-stream'})


def text_chunk(text, finish=None):
    return {'choices': [{'delta': {'content': text}, 'finish_reason': finish}]}


def parse_events(text: str) -> list[dict]:
    return [json.loads(line[5:]) for line in text.splitlines() if line.startswith('data:')]


@pytest.mark.asyncio
async def test_client_streams_text_deltas_and_returns_full_message(monkeypatch):
    configure(monkeypatch)
    seen, deltas = [], []
    def handler(request):
        seen.append(json.loads(request.content))
        return sse(text_chunk('你好，'), text_chunk('这是'), text_chunk('流式回答', 'stop'))
    async def on_delta(text):
        deltas.append(text)
    client = LLMService(httpx.MockTransport(handler))
    try:
        result = await client.generate_with_tools(messages=[{'role': 'user', 'content': 'hi'}],
                                                  tools=[nova.TOOL_REGISTRY['get_current_time']['schema']], on_delta=on_delta)
        assert deltas == ['你好，', '这是', '流式回答']
        assert result.data == {'role': 'assistant', 'content': '你好，这是流式回答'}
        assert seen[0]['stream'] is True
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_generate_text_streams_model_deltas_without_tool_schema(monkeypatch):
    configure(monkeypatch)
    requests, deltas = [], []

    def handler(request):
        requests.append(json.loads(request.content))
        return sse(text_chunk('第一段'), text_chunk('第二段', 'stop'))

    async def on_delta(chunk):
        deltas.append(chunk)

    client = LLMService(httpx.MockTransport(handler))
    try:
        result = await client.generate_text(messages=[{'role': 'user', 'content': '你好'}], on_delta=on_delta)
    finally:
        await client.aclose()
    assert result.data == '第一段第二段'
    assert deltas == ['第一段', '第二段']
    assert requests[0]['stream'] is True and 'tools' not in requests[0]


@pytest.mark.asyncio
async def test_malformed_stream_and_http_errors(monkeypatch):
    configure(monkeypatch)
    async def on_delta(text):
        pass
    for response, code in [(httpx.Response(200, content=b'data: {not json\n\n'), 'MODEL_RESPONSE_INVALID'),
                           (httpx.Response(429, content=b''), 'MODEL_HTTP_429'),
                           (sse({'choices': [{'delta': {}, 'finish_reason': 'stop'}]}), 'MODEL_RESPONSE_INVALID')]:
        client = LLMService(httpx.MockTransport(lambda _, r=response: r))
        try:
            with pytest.raises(LLMError, match=code):
                await client.generate_with_tools(messages=[{'role': 'user', 'content': 'hi'}],
                                                 tools=[nova.TOOL_REGISTRY['get_current_time']['schema']], on_delta=on_delta)
        finally:
            await client.aclose()


def app_client():
    app = FastAPI()
    app.include_router(router)
    app.include_router(conversation_router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')


@pytest.mark.asyncio
async def test_waiting_stream_emits_comments_without_restarting_or_altering_the_reply(monkeypatch):
    monkeypatch.setattr(nova_router, 'SSE_HEARTBEAT_SECONDS', 0.01)
    queue = asyncio.Queue()
    release = asyncio.Event()
    runs = 0

    async def run():
        nonlocal runs
        runs += 1
        await release.wait()
        await queue.put({'type': 'status', 'text': '核对完成'})
        await queue.put({'type': 'done', 'reply': '已保存的真实结果'})
        await queue.put(None)

    opening = {'type': 'resume', 'request_id': 'existing-request'}
    stream = nova_router._stream_events(queue, run, opening=opening)
    assert parse_events(await anext(stream)) == [opening]
    assert await anext(stream) == ': keep-alive\n\n'
    assert await anext(stream) == ': keep-alive\n\n'
    assert runs == 1
    release.set()
    remaining = [chunk async for chunk in stream]
    assert parse_events(''.join(remaining)) == [
        {'type': 'status', 'text': '核对完成'},
        {'type': 'done', 'reply': '已保存的真实结果'},
    ]


@pytest.mark.asyncio
async def test_waiting_stream_cancels_the_active_turn_after_disconnect(monkeypatch):
    monkeypatch.setattr(nova_router, 'SSE_HEARTBEAT_SECONDS', 0.01)
    queue = asyncio.Queue()
    closed = asyncio.Event()

    async def run():
        try:
            await asyncio.Future()
        finally:
            closed.set()

    stream = nova_router._stream_events(queue, run)
    assert await anext(stream) == ': keep-alive\n\n'
    await stream.aclose()
    assert closed.is_set()


@pytest.mark.asyncio
async def test_same_conversation_has_one_active_continuation_per_worker():
    user = {'user_id': 'U001'}
    first = nova_router._admit_space_continuation('graph-session', user)
    second = nova_router._admit_space_continuation('graph-session', user)
    try:
        assert await anext(first) == 'U001'
        assert await anext(second) is None
        await second.aclose()
        duplicate = nova_router._admit_space_continuation('graph-session', user)
        assert await anext(duplicate) is None
        await duplicate.aclose()
    finally:
        await first.aclose()
        await second.aclose()
    resumed = nova_router._admit_space_continuation('graph-session', user)
    try:
        assert await anext(resumed) == 'U001'
    finally:
        await resumed.aclose()


@pytest.mark.asyncio
async def test_stream_endpoint_auth_validation_and_events(monkeypatch):
    async with app_client() as client:
        assert (await client.post('/api/v1/nova/chat/stream', json={'message': '现在几点'})).status_code == 401
        client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U001'})
        assert (await client.post('/api/v1/nova/chat/stream', json={'message': ' '})).status_code == 422

        # 离线规则同样以 done 事件返回完整结果。
        monkeypatch.setenv('LLM_MODE', 'offline')
        response = await client.post('/api/v1/nova/chat/stream', json={'message': '现在几点了？'})
        assert response.status_code == 200 and response.headers['content-type'].startswith('text/event-stream')
        events = parse_events(response.text)
        assert [event['type'] for event in events] == ['done']
        assert events[0]['mode'] == 'offline' and events[0]['tool_calls'] == []
        assert '离线模式' in events[0]['reply']

        async def streaming(message, history, *, context, on_event):
            assert context.user_id == 'U001'
            await on_event({'type': 'tool', 'name': 'get_current_time'})
            result = nova.ground_reply({
                'mode': 'model',
                'tool_calls': [{'name': 'get_current_time', 'result': {
                    'local_time': '2026-11-27T09:00:00+08:00', 'timezone': 'Asia/Shanghai',
                }}]}, message)
            await nova._stream_reply(on_event, result)
            return result
        monkeypatch.setattr(nova, 'chat', streaming)
        response = await client.post('/api/v1/nova/chat/stream', json={'message': '现在几点？'})
        events = parse_events(response.text)
        assert events[0] == {'type': 'tool', 'name': 'get_current_time'}
        assert events[-1]['type'] == 'done' and events[-1]['session_id'].startswith('NOVA-')
        assert events[-1]['grounding']['status'] == 'grounded'
        assert events[-1]['bill_result_cards'] == events[-1]['wealth_product_views'] == []
        assert len(events) > 2 and all(event['type'] == 'delta' for event in events[1:-1])
        assert ''.join(event['text'] for event in events[1:-1]) == events[-1]['reply']


@pytest.mark.asyncio
async def test_saved_turn_replays_across_rest_and_sse_without_model_or_second_message(monkeypatch):
    calls = []

    async def reply_once(message, history, *, context, on_event=None):
        calls.append((context.session_id, context.request_id))
        assert len(calls) == 1
        return nova.ground_reply({
            'mode': 'model',
            'tool_calls': [{'name': 'get_current_time', 'result': {
                'local_time': '2026-11-27T09:00:00+08:00', 'timezone': 'Asia/Shanghai',
            }}],
        }, message)

    monkeypatch.setattr(nova, 'chat', reply_once)
    async with app_client() as client:
        client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U001'})
        payload = {'message': '现在几点？', 'request_id': 'saved-turn-test', 'voice_output': False}
        initial = await client.post('/api/v1/nova/chat', json=payload)
        assert initial.status_code == 200
        payload['session_id'] = initial.json()['session_id']

        replay = await client.post('/api/v1/nova/chat/stream', json=payload)
        assert replay.status_code == 200
        events = parse_events(replay.text)
        assert [event['type'] for event in events] == ['done']
        assert events[0]['reply'] == initial.json()['reply']
        assert events[0]['mode'] == 'replay' and events[0]['tool_calls'] == []
        assert events[0]['session_id'] == payload['session_id']
        repeat = await client.post('/api/v1/nova/chat', json=payload)
        assert repeat.json() == {key: value for key, value in events[0].items() if key != 'type'}

        different = await client.post('/api/v1/nova/chat/stream', json={**payload, 'message': '今天星期几？'})
        assert different.status_code == 409
        history = await client.get('/api/v1/bank/nova/conversations/' + payload['session_id'])
        assert [(item['request_id'], item['role']) for item in history.json()['messages']] == [
            (payload['request_id'], 'user'), (payload['request_id'], 'assistant'),
        ]
        stranger = {'Authorization': 'Bearer ' + create_access_token({'sub': 'U002'})}
        forbidden = await client.post('/api/v1/nova/chat', headers=stranger, json=payload)
        assert forbidden.status_code == 404 and events[0]['reply'] not in forbidden.text
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('error, code, expected', [
    (LLMError('MODEL_OUTPUT_INCOMPLETE', finish_reason='length'), 'MODEL_OUTPUT_INCOMPLETE', '长度限制'),
    (LLMError('MODEL_TIMEOUT'), 'MODEL_TIMEOUT', '暂时无法完成'),
    (RuntimeError('boom'), 'NOVA_STREAM_FAILED', '暂时无法完成'),
])
async def test_stream_endpoint_reports_errors_as_events(monkeypatch, error, code, expected):
    async def fail(message, history, *, context, on_event):
        await on_event({'type': 'delta', 'text': '半截'})
        raise error
    monkeypatch.setattr(nova, 'chat', fail)
    async with app_client() as client:
        client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U001'})
        response = await client.post('/api/v1/nova/chat/stream', json={'message': '今年账单'})
    events = parse_events(response.text)
    assert events[0] == {'type': 'delta', 'text': '半截'}
    assert events[-1]['type'] == 'error' and events[-1]['code'] == code and expected in events[-1]['message']
    assert 'boom' not in response.text


@pytest.mark.asyncio
async def test_voice_reply_is_separate_and_stored_reply_is_owner_scoped(monkeypatch):
    from backend.app.routers import nova as nova_router

    monkeypatch.setenv('LLM_MODE', 'offline')
    calls = []

    async def spoken(question, result, request_id=None):
        calls.append((question, result['reply'], request_id))
        return '现在是下午三点。'

    monkeypatch.setattr(nova_router.voice_reply, 'compose', spoken)
    async with app_client() as client:
        client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U001'})
        response = await client.post('/api/v1/nova/chat/stream', json={
            'message': '现在几点？', 'voice_output': True, 'request_id': 'voice-test-001',
        })
        done = parse_events(response.text)[-1]
        assert done['voice_reply'] == '现在是下午三点。'
        assert done['reply'] != done['voice_reply']
        session = done['session_id']
        replay = await client.post(f'/api/v1/nova/conversations/{session}/replies/voice-test-001/voice')
        assert replay.status_code == 200 and replay.json()['voice_reply'] == done['voice_reply']
        missing = await client.post(f'/api/v1/nova/conversations/{session}/replies/other-id/voice')
        assert missing.status_code == 404
        assert len(calls) == 2

        client.headers['Authorization'] = 'Bearer ' + create_access_token({'sub': 'U002'})
        forbidden = await client.post(f'/api/v1/nova/conversations/{session}/replies/voice-test-001/voice')
        assert forbidden.status_code == 404



@pytest.mark.asyncio
async def test_streamed_reply_is_not_sent_twice_and_a_replaced_reply_is_reset():
    events = []

    async def on_event(event):
        events.append(event)

    shown = {'reply': '你有两张卡', 'mode': 'model', '_streamed': '你有两张卡'}
    await nova._stream_reply(on_event, shown)
    assert events == [] and '_streamed' not in shown

    # Generation broke off and the reply was replaced: clear what was shown, then send the final reply.
    replaced = {'reply': '回复未能完整生成，请重试。', 'mode': 'model', '_streamed': '你有两'}
    await nova._stream_reply(on_event, replaced)
    assert events[0] == {'type': 'reset'}
    assert ''.join(event['text'] for event in events[1:]) == replaced['reply']

    # Replies that were not streamed are still sent in segments.
    events.clear()
    await nova._stream_reply(on_event, {'reply': '固定回复', 'mode': 'model'})
    assert events == [{'type': 'delta', 'text': '固定回复'}]

    # Without a stream the internal marker is still removed from the response body.
    plain = {'reply': '你好', 'mode': 'model', '_streamed': '你好'}
    await nova._stream_reply(None, plain)
    assert '_streamed' not in plain
