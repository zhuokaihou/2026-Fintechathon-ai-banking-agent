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


def collection_args(arguments: dict) -> dict:
    """把一次收款卡操作写成统一任务卡工具 manage_task_card 的参数。"""
    flat = dict(arguments)
    result = {"card_type": "collection", "action": flat.pop("action")}
    if flat.get("target_card_id"):
        result["card_id"] = flat.pop("target_card_id")
    flat.pop("target_card_id", None)
    changes = {}
    if "payers" in flat:
        changes["payers"] = flat.pop("payers")
    if flat.pop("clear_note", False):
        changes["clear"] = ["note"]
    values = {key: flat.pop(key) for key in ("amount_fen", "split_equally", "note", "receive_account_id") if key in flat}
    if values:
        changes["set"] = values
    if changes:
        result["collection"] = changes
    return result


def collection_call(arguments: dict) -> dict:
    return {"function": {"name": "manage_task_card",
                         "arguments": json.dumps(collection_args(arguments), ensure_ascii=False)}}


@pytest.mark.asyncio
async def test_single_collection_tool_creates_saved_and_unknown_payers(db):
    await add_contact(db, "C2", "李四", "13900000002", "小李")
    conversation = await bank_conversations.create(db, "U1")
    context = ToolContext(user_id="U1", db=db, page=PageContext(),
                          original_message="向小李和王五AA收100元", request_id=uuid4().hex,
                          session_id=conversation["session_id"])
    result = await nova_service.execute_tool(collection_call({
        "action": "create", "payers": named("set", "小李", "王五"),
        "amount_fen": 10000, "split_equally": True}), context)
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
    result = await nova_service.execute_tool(collection_call({"action": "create"}), context)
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
    result = await nova_service.execute_tool(collection_call({
        "action": "create", "payers": named("set", "李四"),
        "amount_fen": 10000, "split_equally": True, "receive_account_id": "A2"}), context)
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
    from backend.app.services.ai.task_cards import ManageTaskCardArguments
    with pytest.raises(ValidationError):
        ManageTaskCardArguments.model_validate({
            "card_type": "collection", "action": "create", "collection": {field: "旧参数"},
        })


def test_collection_tool_rejects_payer_quotes():
    from backend.app.services.ai.task_cards import ManageTaskCardArguments
    with pytest.raises(ValidationError):
        ManageTaskCardArguments.model_validate({
            "card_type": "collection", "action": "create",
            "collection": {"payers": {**named("set", "李四"), "quote": "李四"}},
        })


def card_version(card: dict) -> int:
    return card["card"]["version"]


@pytest.mark.asyncio
async def test_user_and_model_edit_the_same_collection_card_then_user_sends(db, monkeypatch):
    """本人在卡上勾选付款人、改金额，与 NOVA 修改写的是同一张卡；发出申请只按卡上内容发送。"""
    calls = []

    async def fake_batch(**kwargs):
        calls.append(kwargs)
        return [{"payment_request_id": f"PR-{index}"} for index, _ in enumerate(kwargs["payer_user_ids"])]

    monkeypatch.setattr(collection_manager, "create_payment_request_batch", fake_batch)
    await add_contact(db, "C2", "李四", "13900000002", "小李")
    conversation = await bank_conversations.create(db, "U1")
    session_id = conversation["session_id"]
    context = ToolContext(user_id="U1", db=db, page=PageContext(), original_message="向小李和王五各收100元",
                          request_id=uuid4().hex, session_id=session_id)
    created = await nova_service.execute_tool(collection_call({
        "action": "create", "payers": named("set", "小李", "王五"), "amount_fen": 10000, "split_equally": False}), context)
    card = created["card"]
    assert card["unknown_names"] == ["王五"] and "待补全联系人：王五" in card["missing_fields"]
    assert [item["option_id"] for item in card["options"]["payers"] if item["selected"]] == ["U2"]
    async with client_for(db) as client:
        base = f"/api/v1/nova/task-sessions/{session_id}"
        url = f"{base}/collections/{card['card_id']}/send"
        assert (await client.post(url, json={"card_version": card["version"]})).status_code == 422
        await add_wangwu(db)
        refreshed = (await client.post(f"{base}/collections/{card['card_id']}/refresh", json={})).json()
        card = refreshed["collection_cards"][0]["card"]
        assert card["unknown_names"] == [] and {item["option_id"] for item in card["options"]["payers"] if item["selected"]} == {"U2", "U3"}
        # 本人取消勾选王五、改金额；NOVA 读卡看到同样的内容。
        edited = await client.post(f"{base}/cards/collection/{card['card_id']}/changes", json={
            "request_id": uuid4().hex, "card_version": card["version"],
            "changes": {"deselect": ["U3"], "set": {"amount_fen": 8000, "note": "聚餐"}}})
        assert edited.status_code == 200, edited.text
        card = edited.json()["card"]
        read = await nova_service.execute_tool({"function": {"name": "manage_task_card", "arguments": json.dumps({
            "card_type": "collection", "action": "read", "card_id": card["card_id"]})}}, context)
        assert read["card"]["fields"]["amount_fen"] == 8000
        assert [item["option_id"] for item in read["card"]["options"]["payers"] if item["selected"]] == ["U2"]
        # NOVA 用同样的勾选操作把王五加回来。
        added = await nova_service.execute_tool({"function": {"name": "manage_task_card", "arguments": json.dumps({
            "card_type": "collection", "action": "update", "card_id": card["card_id"],
            "collection": {"select": ["U3"]}})}}, context)
        assert "添加付款人王五" in added["reply"]
        card = added["card"]
        stale = await client.post(url, json={"card_version": card["version"] - 1})
        assert stale.status_code == 409
        sent = await client.post(url, json={"card_version": card["version"]})
        assert sent.status_code == 200, sent.text
        assert sent.json()["collection_cards"][0]["status"] == "SENT"
        assert calls[0]["payer_user_ids"] == ["U2", "U3"] and calls[0]["amount"] == 80 and calls[0]["note"] == "聚餐"


@pytest.mark.asyncio
async def test_aa_card_shows_each_share_including_the_requester_and_sends_it(db, monkeypatch):
    """AA 默认含本人：两位付款人加本人共 3 人分 300 元，卡上每人应付 100 元，发出时每位付款人各收 100 元。"""
    calls = []

    async def fake_batch(**kwargs):
        calls.append(kwargs)
        return [{"payment_request_id": f"PR-{index}"} for index, _ in enumerate(kwargs["payer_user_ids"])]

    monkeypatch.setattr(collection_manager, "create_payment_request_batch", fake_batch)
    await add_contact(db, "C2", "李四", "13900000002", "小李")
    await add_wangwu(db)
    conversation = await bank_conversations.create(db, "U1")
    session_id = conversation["session_id"]
    context = ToolContext(user_id="U1", db=db, page=PageContext(), original_message="我们三个AA 300",
                          request_id=uuid4().hex, session_id=session_id)
    created = await nova_service.execute_tool(collection_call({
        "action": "create", "payers": named("set", "小李", "王五"), "amount_fen": 30000, "split_equally": True}), context)
    card = created["card"]
    assert card["fields"]["per_payer_fen"] == 10000 and card["fields"]["split_people"] == 3
    assert "每位付款人应付100.00元" in created["reply"] and card["missing_fields"] == []
    async with client_for(db) as client:
        url = f"/api/v1/nova/task-sessions/{session_id}/collections/{card['card_id']}/send"
        sent = await client.post(url, json={"card_version": card["version"]})
    assert sent.status_code == 200, sent.text
    assert calls[0]["amount"] == 100 and calls[0]["split_equally"] is False


@pytest.mark.asyncio
async def test_offline_mode_does_not_guess_collection(db, monkeypatch):
    monkeypatch.setenv("LLM_MODE", "offline")
    async with client_for(db) as client:
        result = await say(client, "向李四收100元")
    assert not result.get("collection_cards")
    assert (await db.scalars(select(NovaSessionORM))).all() == []
