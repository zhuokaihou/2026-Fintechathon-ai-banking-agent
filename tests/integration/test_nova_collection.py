"""NOVA collection drafts: the model interprets, the server verifies and writes."""
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from fastapi import FastAPI
from sqlalchemy import select

from tests.integration.test_task_transfer_flow import db
from backend.app.models import AccountORM, ContactORM, UserORM, TransferTaskORM
from backend.app.routers import nova as nova_router
from backend.app.database.connection import get_db
from backend.app.middleware.auth import get_current_user
from backend.app.services.ai import collection_manager
from backend.app.services.ai import nova as nova_service
from backend.app.services.ai import nova_runtime
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.schemas.nova import PageContext
from backend.app.services.bank import nova_conversations as bank_conversations
from backend.app.models.nova_task import NovaSessionORM


@pytest.mark.asyncio
async def test_single_collection_tool_creates_saved_and_unknown_payers(db):
    await add_contact(db, "C2", "李四", "13900000002", "小李")
    conversation = await bank_conversations.create(db, "U1")
    context = ToolContext(user_id="U1", db=db, page=PageContext(),
                          original_message="向小李和王五AA收100元", request_id=uuid4().hex,
                          session_id=conversation["session_id"])
    result = await nova_service.execute_tool({"function": {
        "name": "manage_collection_request", "arguments": json.dumps({
            "action": "create", "payers": named("set", "小李", "王五"),
            "amount_fen": 10000, "split_equally": True,
        }, ensure_ascii=False)}}, context)
    assert "error" not in result, result
    card = result["collection_cards"][0]
    assert card["selected_payer_user_ids"] == ["U2"]
    assert card["unknown_names"] == ["王五"]
    assert card["amount_fen"] == 10000 and card["split_equally"] is True


@pytest.mark.asyncio
async def test_collection_tool_creates_draft_before_payer_is_known(db):
    conversation = await bank_conversations.create(db, "U1")
    context = ToolContext(user_id="U1", db=db, page=PageContext(),
                          original_message="向联系人发起收款", request_id=uuid4().hex,
                          session_id=conversation["session_id"])
    result = await nova_service.execute_tool({"function": {
        "name": "manage_collection_request", "arguments": '{"action":"create"}'}}, context)
    assert "error" not in result, result
    card = result["collection_cards"][0]
    assert card["status"] == "DRAFT"
    assert card["requested_names"] == [] and card["amount_fen"] is None


@pytest.mark.asyncio
async def test_single_collection_tool_drops_invalid_receive_account_only(db):
    await add_contact(db, "C2", "李四", "13900000002")
    conversation = await bank_conversations.create(db, "U1")
    context = ToolContext(user_id="U1", db=db, page=PageContext(),
                          original_message="向李四收100元", request_id=uuid4().hex,
                          session_id=conversation["session_id"])
    result = await nova_service.execute_tool({"function": {
        "name": "manage_collection_request", "arguments": json.dumps({
            "action": "create", "payers": named("set", "李四"),
            "amount_fen": 10000, "split_equally": True,
            "receive_account_id": "A2",
        }, ensure_ascii=False)}}, context)
    assert "error" not in result, result
    card = result["collection_cards"][0]
    assert card["selected_payer_user_ids"] == ["U2"]
    assert card["amount_fen"] == 10000 and card["split_equally"] is True
    assert card["receive_account_id"] == "A1"
    assert "收款账户" in result["reply"]


def app_for(db):
    app = FastAPI()
    app.include_router(nova_router.router)

    async def current_user():
        return {"user_id": "U1"}

    async def current_db():
        yield db

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    return app


def named(change, *names):
    return {"change": change, "scope": "named", "names": list(names)}


def everyone(change="set"):
    return {"change": change, "scope": "all_saved_contacts", "names": []}


async def add_contact(db, contact_id, name, phone, nickname=None):
    db.add(ContactORM(contact_id=contact_id, user_id="U1", name=name, nickname=nickname,
                      phone=phone, account_number=contact_id, bank="AI 模拟银行",
                      phone_known=True, card_known=False, transfer_count=0))
    await db.commit()


async def add_wangwu(db):
    db.add(UserORM(user_id="U3", name="王五", phone="13700000003",
                   id_card="demo", password_hash="hash", status="active"))
    await add_contact(db, "C3", "王五", "13700000003")


async def say(client, message, previous=None):
    body = {"message": message, "request_id": uuid4().hex}
    if previous:
        body.update(session_id=previous["session_id"], session_version=previous.get("session_version", 0))
    response = await client.post("/api/v1/nova/chat", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def client_for(db):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(db)), base_url="http://test")


@pytest.mark.parametrize("field", [
    "target_quote", "amount_quote", "split_quote", "receive_account_quote",
    "continues_clarification",
])
def test_collection_tool_rejects_removed_fields(field):
    with pytest.raises(ValidationError):
        collection_manager.ManageCollectionRequestArguments.model_validate({
            "action": "create", field: "旧参数",
        })


def test_collection_tool_rejects_payer_quotes():
    with pytest.raises(ValidationError):
        collection_manager.ManageCollectionRequestArguments.model_validate({
            "action": "create", "payers": {**named("set", "李四"), "quote": "李四"},
        })


@pytest.mark.asyncio
async def test_offline_mode_does_not_guess_collection(db, monkeypatch):
    monkeypatch.setenv("LLM_MODE", "offline")
    async with client_for(db) as client:
        result = await say(client, "向李四收100元")
    assert not result.get("collection_cards")
    assert (await db.scalars(select(NovaSessionORM))).all() == []
