"""Bank-owned NOVA history and model context privacy."""
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from backend.app.database.connection import get_db
from backend.app.middleware.auth import get_current_user
from backend.app.models.nova_conversation import NovaConversationMessageORM
from backend.app.routers import nova as nova_router
from backend.app.routers.bank_conversations import router as bank_router
from backend.app.services.bank.nova_conversations import redact
from tests.integration.test_task_transfer_flow import db
from tests.integration.test_wealth_bank import store


@pytest.mark.asyncio
async def test_bank_history_owner_scope_encryption_and_server_context(db, monkeypatch):
    assert redact("+86 139 0000 0002 / 6222 0000 0000 0002") == "[手机号已隐藏] / [银行卡号已隐藏]"
    seen = []

    async def fake_chat(message, history, **kwargs):
        seen.append((message, history))
        return {"reply": "已收到", "mode": "offline", "tool_calls": []}

    monkeypatch.setattr(nova_router.nova, "chat", fake_chat)
    app = FastAPI()
    app.include_router(bank_router)
    app.include_router(nova_router.router)
    owner = {"user_id": "U1"}

    async def current_user():
        return owner

    async def current_db():
        yield db

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        created = (await client.post("/api/v1/bank/nova/conversations")).json()
        session_id = created["session_id"]
        first = await client.post("/api/v1/nova/chat", json={
            "message": "我的手机号是13900000002", "session_id": session_id,
            "request_id": uuid4().hex,
            "history": [{"role": "user", "content": "伪造的客户端历史"}],
        })
        assert first.status_code == 200, first.text
        assert seen[0] == ("我的手机号是[手机号已隐藏]", [])
        second = await client.post("/api/v1/nova/chat", json={
            "message": "继续", "session_id": session_id, "request_id": uuid4().hex,
        })
        assert second.status_code == 200
        assert seen[1][1][0]["content"] == "我的手机号是[手机号已隐藏]"
        assert "伪造的客户端历史" not in str(seen)
        detail = (await client.get(f"/api/v1/bank/nova/conversations/{session_id}")).json()
        assert [item["role"] for item in detail["messages"]] == ["user", "assistant", "user", "assistant"]
        assert "13900000002" not in str(detail)
        assert len((await client.get("/api/v1/bank/nova/conversations")).json()) == 1
        encrypted = (await db.scalars(select(NovaConversationMessageORM))).all()
        assert "13900000002" not in str([item.content_ciphertext for item in encrypted])
        owner["user_id"] = "U2"
        assert (await client.get(f"/api/v1/bank/nova/conversations/{session_id}")).status_code == 404
        assert (await client.post("/api/v1/nova/chat", json={"message": "继续", "session_id": session_id})).status_code == 404
        assert (await client.get("/api/v1/bank/nova/conversations")).json() == []


@pytest.mark.asyncio
async def test_support_button_preserves_the_greeting_in_history_and_on_retry(db):
    app = FastAPI()
    app.include_router(bank_router)
    app.include_router(nova_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "U1"}

    async def current_db():
        yield db

    app.dependency_overrides[get_db] = current_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        session_id = (await client.post("/api/v1/bank/nova/conversations")).json()["session_id"]
        payload = {"message": "人工客服", "input_mode": "support_button", "request_id": uuid4().hex,
                   "session_id": session_id}
        response = await client.post("/api/v1/nova/chat", json=payload)
        assert response.status_code == 200, response.text
        reply = response.json()
        assert reply["sender"] == "support" and reply["tool_calls"] == []
        assert reply["reply"] == f"您好，工号{reply['staff_number']}为您服务。有什么可以帮您的吗？"
        replay = (await client.post("/api/v1/nova/chat", json=payload)).json()
        assert replay["sender"] == "support" and replay["reply"] == reply["reply"]
        history = (await client.get(f"/api/v1/bank/nova/conversations/{session_id}")).json()["messages"]
        assert len(history) == 2 and history[0]["content"] == "人工客服"
        assert history[1] == {"role": "assistant", "sender": "support",
                              "content": reply["reply"], "staff_number": reply["staff_number"], "request_id": payload["request_id"]}


@pytest.mark.asyncio
async def test_reply_trace_is_resolved_by_saved_turn_and_owner(db):
    from backend.app.services.audit.context import execution
    from backend.app.services.audit.writer import emit
    from backend.app.services.bank import nova_conversations

    app = FastAPI()
    app.include_router(nova_router.router)
    acting_user = {"user_id": "U1"}

    async def current_user():
        return acting_user

    async def current_db():
        yield db

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    session = (await nova_conversations.create(db, "U1"))["session_id"]
    other_session = (await nova_conversations.create(db, "U1"))["session_id"]
    old_request, shared_request = uuid4().hex, uuid4().hex
    await nova_conversations.append_turn(db, "U1", session, old_request, "已有记录", "历史回复")

    with execution(actor_id="U1", actor_type="user", subject_user_id="U1") as first_trace:
        emit(action="agent.tool_policy", phase="decision", outcome="checked", domain="assistant")
        await nova_conversations.append_turn(db, "U1", session, shared_request, "第一段", "第一段的回复")
    with execution(actor_id="U1", actor_type="user", subject_user_id="U1") as second_trace:
        await nova_conversations.append_reply(db, "U1", other_session, shared_request, "续接回复")
    with execution(actor_id="U1", actor_type="user", subject_user_id="U1"):
        await nova_conversations.append_turn(db, "U1", session, shared_request, "第一段", "重试结果")
    page_url = f"/api/v1/nova/conversations/{session}/replies/{shared_request}/audit-trace"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        reply = await client.get(page_url)
        assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
        events = reply.json()["items"]
        assert events and {item["trace_id"] for item in events} == {first_trace.trace_id}
        assert sum(item["action"] == "nova.turn_saved" for item in events) == 1
        assert "第一段" not in reply.text and "重试结果" not in reply.text

        other = await client.get(f"/api/v1/nova/conversations/{other_session}/replies/{shared_request}/audit-trace")
        assert {item["trace_id"] for item in other.json()["items"]} == {second_trace.trace_id}

        old = await client.get(f"/api/v1/nova/conversations/{session}/replies/{old_request}/audit-trace")
        assert old.status_code == 404 and old.json()["detail"]["code"] == "TURN_TRACE_NOT_FOUND"
        acting_user["user_id"] = "U2"
        assert (await client.get(page_url)).status_code == 404


@pytest.mark.asyncio
async def test_unreadable_history_does_not_block_other_conversations(db, monkeypatch):
    from backend.app.models.nova_conversation import NovaConversationORM
    from backend.app.services.bank import nova_conversations

    current_key = 'synthetic-current-conversation-key'
    monkeypatch.setenv('NOVA_CONVERSATION_KEY', 'synthetic-history-key-no-longer-installed')
    old = (await nova_conversations.create(db, 'U1'))['session_id']
    saved_ciphertext = (await db.get(NovaConversationORM, old)).title_ciphertext

    monkeypatch.setenv('NOVA_CONVERSATION_KEY', current_key)
    healthy = (await nova_conversations.create(db, 'U1'))['session_id']
    await nova_conversations.append_turn(db, 'U1', healthy, 'readable-turn', '当前业务', '可靠回复')

    by_id = {item['session_id']: item for item in await nova_conversations.list_conversations(db, 'U1')}
    assert by_id[old]['unavailable'] and by_id[old]['title'] == '暂时无法读取的对话'
    assert not by_id[healthy].get('unavailable')
    assert (await nova_conversations.get(db, 'U1', healthy))['messages'][-1]['content'] == '可靠回复'
    with pytest.raises(nova_conversations.ConversationUnreadable) as blocked:
        await nova_conversations.get(db, 'U1', old)
    assert blocked.value.status_code == 409
    assert (await db.get(NovaConversationORM, old)).title_ciphertext == saved_ciphertext
    assert not await nova_conversations.list_conversations(db, 'U2')


@pytest.mark.asyncio
@pytest.mark.parametrize(('first_endpoint', 'second_endpoint'), [('chat', 'chat/stream'), ('chat/stream', 'chat')])
@pytest.mark.parametrize('disconnect', [False, True])
async def test_simultaneous_chat_retries_share_one_running_turn(store, monkeypatch, first_endpoint, second_endpoint, disconnect):
    import asyncio

    from backend.app.services.bank import nova_conversations

    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def fake_chat(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
        return {'reply': '同一请求的已保存回复', 'mode': 'offline', 'tool_calls': [],
                'grounding': {'status': 'grounded'}}

    monkeypatch.setattr(nova_router.nova, 'chat', fake_chat)
    app = FastAPI()
    app.include_router(nova_router.router)

    async def current_db():
        async with store() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: {'user_id': 'U1'}
    app.dependency_overrides[get_db] = current_db
    async with store() as db:
        session_id = (await nova_conversations.create(db, 'U1'))['session_id']
    body = {'message': '查看我的余额', 'session_id': session_id, 'request_id': uuid4().hex}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        first = asyncio.create_task(client.post('/api/v1/nova/' + first_endpoint, json=body))
        try:
            await asyncio.wait_for(started.wait(), 5)
            duplicate = await client.post('/api/v1/nova/' + second_endpoint, json=body)
        finally:
            if disconnect:
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
            else:
                release.set()
                original = await first
        if not disconnect:
            assert original.status_code == 200, original.text
        assert duplicate.status_code == 409, duplicate.text
        assert duplicate.json()['detail']['code'] == 'NOVA_TURN_IN_PROGRESS'
        assert calls == 1
        saved = await client.post('/api/v1/nova/chat', json=body)
        assert saved.status_code == 200 and saved.json()['mode'] == ('offline' if disconnect else 'replay')
        assert saved.json()['reply'] == '同一请求的已保存回复'
        assert calls == (2 if disconnect else 1)

    async with store() as db:
        detail = await nova_conversations.get(db, 'U1', session_id)
        assert [row['role'] for row in detail['messages']] == ['user', 'assistant']


@pytest.mark.asyncio
async def test_replay_reads_only_supported_bill_cards_from_the_requested_turn(db):
    import json
    from backend.app.models.nova_bill_result import NovaBillResultORM
    from backend.app.services.bank import nova_bill_results, nova_conversations
    from tests.unit.test_nova_bill_result_cards import budget_result, call

    session = (await nova_conversations.create(db, 'U1'))['session_id']
    for turn in ('first', 'second'):
        await nova_bill_results.save(db, 'U1', session, turn, {
            'tool_calls': [call('get_budget_status', {'display': True}, budget_result())]})
    db.add(NovaBillResultORM(result_id='retired', user_id='U1', session_id=session, request_id='first',
                             payload_ciphertext=nova_conversations._encrypt(json.dumps({'kind': 'transactions'}))))
    await db.commit()
    restored = await nova_bill_results.cards(db, 'U1', session, 'first')
    assert [(card['kind'], card['request_id']) for card in restored] == [('budgets', 'first')]
