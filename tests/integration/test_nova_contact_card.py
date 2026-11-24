"""NOVA 联系人卡：模型只填卡，保存、改备注和删除只在本人点击卡上的确认后生效。"""
import json
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.models import ContactORM
from backend.app.schemas.nova import PageContext
from backend.app.services.ai import task_cards
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.services.bank import contacts, data_service
from tests.integration.test_task_transfer_flow import db, InProcessBankApi

SESSION = "S-contact-card"


@pytest.fixture
def services(db, monkeypatch):
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    monkeypatch.setattr(contacts, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(data_service, "AsyncSessionLocal", sessions)


async def model_call(db, arguments, message=""):
    context = ToolContext("U1", db, PageContext(), original_message=message, request_id=uuid4().hex,
                          session_id=SESSION, bank_api=InProcessBankApi(db))
    parsed = task_cards.ManageTaskCardArguments.model_validate_json(json.dumps({"card_type": "contact", **arguments}))
    return await task_cards.manage_task_card(parsed, context)


async def user_change(db, card, changes):
    context = task_cards.CardContext(db=db, bank=InProcessBankApi(db), user_id="U1", session_id=SESSION,
                                     request_id=uuid4().hex, actor="user")
    return await task_cards.user_change(context, "contact", card["card_id"], card["version"], changes)


def seed(db):
    db.add_all([
        ContactORM(contact_id="C1", user_id="U1", name="李四", nickname="老四", phone="13900000002",
                   account_number="2", bank="AI 模拟银行", phone_known=True, card_known=False, transfer_count=0),
        ContactORM(contact_id="C2", user_id="U1", name="王五", nickname="老四", phone="13900000003",
                   account_number="3", bank="AI 模拟银行", phone_known=True, card_known=False, transfer_count=0),
    ])


@pytest.mark.asyncio
async def test_model_fills_add_card_but_only_the_user_can_save_it(db, services):
    created = await model_call(db, {"action": "create", "contact": {"action": "add", "set": {
        "name": "李四", "nickname": "老同学"}}}, message="把李四 [手机号已隐藏] 加到联系人，备注老同学")
    card = created["card"]
    assert card["status"] == "DRAFT" and card["missing_fields"] == ["手机号或银行卡号"]
    # 号码只由本人在卡片上填写。
    card = (await user_change(db, card, {"set": {"phone": "13900000002"}}))["card"]
    assert card["missing_fields"] == [] and card["awaiting_user"]
    assert card["fields"]["phone_masked"] == "139****0002"
    assert "13900000002" not in json.dumps(card, ensure_ascii=False)

    refused = await model_call(db, {"action": "update", "card_id": card["card_id"], "contact": {"confirm": True}})
    assert refused["error"] == "CONTACT_CONFIRM_BY_USER"
    assert await db.scalar(select(ContactORM).where(ContactORM.user_id == "U1")) is None

    saved = (await user_change(db, card, {"confirm": True}))["card"]
    assert saved["status"] == "COMPLETED" and saved["result"]["done"] == "saved"
    row = await db.scalar(select(ContactORM).where(ContactORM.user_id == "U1"))
    assert (row.name, row.nickname, row.phone) == ("李四", "老同学", "13900000002")


@pytest.mark.asyncio
async def test_add_card_reports_the_bank_reason_when_name_and_number_do_not_match(db, services):
    card = (await model_call(db, {"action": "create", "contact": {"action": "add", "set": {
        "name": "王五"}}}, message="加联系人王五"))["card"]
    card = (await user_change(db, card, {"set": {"phone": "13900000002"}}))["card"]
    with pytest.raises(task_cards.TaskCardError) as error:
        await user_change(db, card, {"confirm": True})
    assert error.value.code == "RECIPIENT_MISMATCH"


@pytest.mark.asyncio
async def test_rename_lists_every_contact_sharing_a_nickname_and_saves_the_chosen_one(db, services):
    seed(db)
    await db.commit()
    card = (await model_call(db, {"action": "create", "contact": {"action": "rename", "set": {
        "target_name": "老四", "nickname": "五哥"}}}))["card"]
    assert {item["option_id"] for item in card["options"]["contacts"]} == {"C1", "C2"}
    assert card["fields"]["selected"] == [] and "要修改备注的联系人" in card["missing_fields"]

    card = (await model_call(db, {"action": "update", "card_id": card["card_id"],
                                  "contact": {"select": ["C2"]}}))["card"]
    assert card["fields"]["selected"] == ["C2"] and card["missing_fields"] == []
    done = (await user_change(db, card, {"confirm": True}))["card"]
    assert done["result"]["done"] == "renamed"
    assert (await db.get(ContactORM, "C2", populate_existing=True)).nickname == "五哥"
    assert (await db.get(ContactORM, "C1", populate_existing=True)).nickname == "老四"


@pytest.mark.asyncio
async def test_duplicate_nickname_is_flagged_and_delete_needs_the_users_confirmation(db, services):
    seed(db)
    await db.commit()
    rename = (await model_call(db, {"action": "create", "contact": {"action": "rename", "set": {
        "contact_id": "C1", "nickname": "老四"}}}))["card"]
    assert rename["notice"] and "王五" in rename["notice"]

    delete = (await model_call(db, {"action": "create", "contact": {"action": "delete", "set": {
        "target_name": "王五"}}}))["card"]
    assert delete["fields"]["selected"] == ["C2"] and delete["confirm_label"] == "确认删除"
    assert await db.get(ContactORM, "C2") is not None
    done = (await user_change(db, delete, {"confirm": True}))["card"]
    assert done["status"] == "COMPLETED" and done["result"]["done"] == "deleted"
    db.expunge_all()
    assert await db.get(ContactORM, "C2") is None and await db.get(ContactORM, "C1") is not None


def test_node_schema_keeps_only_the_card_types_of_its_domains():
    from backend.app.services.ai.task_cards import card_types_for_domains, scoped_schema
    schema = scoped_schema(card_types_for_domains(["contacts"]))["function"]
    parameters = schema["parameters"]
    assert parameters["properties"]["card_type"]["enum"] == ["contact"]
    assert "transfer" not in parameters["properties"] and "contact" in parameters["properties"]
    assert "TransferFieldValues" not in parameters.get("$defs", {})
    assert "【contact 联系人】" in schema["description"] and "【transfer" not in schema["description"]
    assert card_types_for_domains(["collection"]) == {"collection", "payment_request"}
    full = scoped_schema([])["function"]["parameters"]["properties"]["card_type"]["enum"]
    assert set(full) == set(task_cards.CARD_TYPES)


@pytest.mark.asyncio
async def test_numbers_sent_by_the_model_are_dropped_and_never_written(db, services):
    """手机号、银行卡号只由本人在卡上填写：模型提交的号码（包括还原的口语号码）整项丢弃，其余字段照常写入。"""
    created = await model_call(db, {"action": "create", "contact": {"action": "add", "set": {
        "name": "李四", "phone": "13800000006", "nickname": "老四"}}}, message="把李四138七个06加到联系人，备注老四")
    card = created["card"]
    assert "联系人号码（须本人在卡片上填写）" in created["reply"]
    assert card["fields"]["name"] == "李四" and card["fields"]["nickname"] == "老四"
    assert card["fields"]["phone_masked"] is None and "手机号或银行卡号" in card["missing_fields"]


def test_model_tool_schema_has_no_number_fields_and_prompts_forbid_handling_numbers():
    from backend.app.services.ai import nova_runtime
    from backend.app.services.ai.task_cards import card_types_for_domains, scoped_schema, tool_registry
    for schema in (tool_registry()["manage_task_card"]["schema"],
                   scoped_schema(card_types_for_domains(["transfer", "contacts"]))):
        defs = schema["function"]["parameters"]["$defs"]
        assert not {"recipient_phone", "recipient_card"} & set(defs["TransferFieldValues"]["properties"])
        assert not {"phone", "card_number"} & set(defs["ContactFieldValues"]["properties"])
    for prompt in (nova_runtime.GRAPH_SYSTEM_PROMPT, nova_runtime.SYSTEM_PROMPT):
        assert "只由本人在任务卡上填写" in prompt and "一刻" in prompt
    # 本人在卡片上提交的号码照常通过同一套 Schema 校验。
    assert task_cards.parse_user_changes("contact", {"set": {"phone": "13900000002"}}).set.phone == "13900000002"
