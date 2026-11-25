"""Unified NOVA transfer drafts and handoff to the existing state machine."""
import json
from dataclasses import replace
from uuid import uuid4
from datetime import datetime, timezone, timedelta

import pytest
import httpx
from fastapi import FastAPI
from sqlalchemy import func, select

from tests.integration.test_task_transfer_flow import db, InProcessBankApi
from backend.app.models import ContactORM, TransferTaskORM, TransferOperationORM, UserORM, AccountORM, TransactionORM
from backend.app.models.nova_conversation import NovaConversationORM
from backend.app.models.nova_task import NovaSessionORM
from backend.app.services.ai import nova
from backend.app.services.ai import nova_runtime
from backend.app.services.ai.nova_session_view import get_session
from backend.app.services.ai import task_flow
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.services.orchestration import confirm_task
from backend.app.schemas.nova import PageContext
from backend.app.services.bank import nova_conversations as bank_conversations
from backend.app.services.bank import bill_service
from backend.app.services.bank.transaction_display import transfer_counterparty_names, display_counterparty
from backend.app.schemas.bills import BillQuery
from backend.app.services.ai.transfer_manager import ManagerError, _bank_request_id
from backend.app.services.ai import task_cards
from backend.app.services.bank.transfer_cards import transfer_card_number
from backend.app.routers import nova as nova_router
from backend.app.database.connection import get_db
from backend.app.middleware.auth import get_current_user


def to_card_arguments(arguments: dict) -> dict:
    """把一次转账卡操作写成统一任务卡工具 manage_task_card 的参数。"""
    flat = dict(arguments)
    result = {"card_type": "transfer", "action": flat.pop("action")}
    if flat.get("chat_task_id"):
        result["card_id"] = flat.pop("chat_task_id")
    flat.pop("chat_task_id", None)
    changes = {}
    if flat.pop("clear_note", False):
        changes["clear"] = ["note"]
    if flat.get("candidate_id"):
        changes["select"] = flat.pop("candidate_id")
    flat.pop("candidate_id", None)
    values = {key: (value.isoformat() if isinstance(value, datetime) else value) for key, value in flat.items()}
    if values:
        changes["set"] = values
    if changes:
        result["transfer"] = changes
    return result


def card_args(**arguments):
    return task_cards.ManageTaskCardArguments.model_validate_json(json.dumps(to_card_arguments(arguments)))


def user_context(db, session_id, request_id=None):
    return task_cards.CardContext(db=db, bank=InProcessBankApi(db), user_id="U1", session_id=session_id,
                                  request_id=request_id or uuid4().hex, actor="user")


def card_of(view, card_id):
    return next(item["card"] for item in view["transfer_tasks"] if item["chat_task_id"] == card_id)


async def user_change(db, view, card_id, changes, request_id=None):
    """本人在卡片上修改：与模型工具走同一个任务卡处理器。"""
    return await task_cards.user_change(user_context(db, view["session_id"], request_id), "transfer",
                                        card_id, card_of(view, card_id)["version"], changes)


@pytest.mark.asyncio
async def test_user_and_model_edit_the_same_transfer_card(db):
    """本人在卡片上改和 NOVA 模型改，写的是同一张卡、同一套语义，任何一方都能看到对方的修改。"""
    context = ToolContext("U1", db, PageContext(), original_message="给李四转100元",
                          request_id=uuid4().hex, session_id="NOVA-SHARED-CARD", bank_api=InProcessBankApi(db))
    created = await task_cards.manage_task_card(card_args(action="create", recipient="李四", amount_fen=10000), context)
    card_id = created["card_id"]
    assert created["card"]["fields"]["recipient"] == "李四"
    # 本人在卡上补手机号并改金额：只提交变更的字段，模型写入的收款人保持不变。
    by_user = await user_change(db, created, card_id, {"set": {"recipient_phone": "13900000002", "amount_fen": 12000}})
    assert by_user["card"]["fields"]["recipient"] == "李四"
    assert by_user["card"]["fields"]["amount_fen"] == 12000
    assert by_user["card"]["version"] == created["card"]["version"] + 1
    assert by_user["transfer_tasks"][0]["task"]["phase"] == "WAITING_CONFIRMATION"
    # 模型读卡看到本人刚做的修改。
    read = await task_cards.manage_task_card(card_args(action="read", chat_task_id=card_id),
                                             replace(context, request_id=uuid4().hex))
    assert read["card"]["fields"]["amount_fen"] == 12000
    assert read["card"]["fields"]["recipient_phone_masked"] == "••••0002"
    # 模型按旧版本修改会被拒绝，不会覆盖本人的修改。
    stale = await task_cards.manage_task_card(task_cards.ManageTaskCardArguments.model_validate_json(json.dumps({
        "card_type": "transfer", "action": "update", "card_id": card_id, "card_version": created["card"]["version"],
        "transfer": {"set": {"amount_fen": 9000}}})), replace(context, original_message="改成90元", request_id=uuid4().hex))
    assert stale["error"] == "STALE_CARD_VERSION"
    # 模型清空备注、改金额，与本人在卡上做同样操作的效果相同。
    by_model = await task_cards.manage_task_card(card_args(action="update", chat_task_id=card_id, amount_fen=9000),
                                                 replace(context, original_message="改成90元", request_id=uuid4().hex))
    assert by_model["card"]["fields"]["amount_fen"] == 9000
    assert by_model["card"]["fields"]["recipient_phone_masked"] == "••••0002"
    assert by_model["transfer_tasks"][0]["task"]["operation"]["amount_fen"] == 9000
    assert "已更新金额" in by_model["reply"]
    # 本人再清空手机号：银行计划随之撤销，卡片回到待补充。
    cleared = await user_change(db, by_model, card_id, {"clear": ["recipient_phone"]})
    assert cleared["card"]["fields"]["recipient_phone_masked"] is None
    assert cleared["transfer_tasks"][0]["transfer_task_id"] is None
    assert "完整手机号或完整银行卡号" in cleared["card"]["missing_fields"]


@pytest.mark.asyncio
async def test_unchanged_card_write_reports_no_change(db):
    context = ToolContext("U1", db, PageContext(), original_message="给李四转100元",
                          request_id=uuid4().hex, session_id="NOVA-NO-CHANGE", bank_api=InProcessBankApi(db))
    created = await task_cards.manage_task_card(card_args(action="create", recipient="李四", amount_fen=10000), context)
    same = await task_cards.manage_task_card(card_args(action="update", chat_task_id=created["card_id"], amount_fen=10000),
                                             replace(context, request_id=uuid4().hex))
    assert same["error"] == "TRANSFER_CARD_NO_CHANGE"
    assert "没有修改" in same["reply"]
    assert same["card"]["version"] == created["card"]["version"]


def test_user_changes_reject_model_only_references():
    with pytest.raises(task_cards.TaskCardError):
        task_cards.parse_user_changes("transfer", {"set": {"recipient_phone_ref": 1}})
    with pytest.raises(task_cards.TaskCardError):
        task_cards.parse_user_changes("transfer", {"set": {"amount_fen": 100}, "clear": ["amount"]})
    with pytest.raises(task_cards.TaskCardError):
        task_cards.parse_user_changes("transfer", {"select": "x", "set": {"amount_fen": 100}})


def test_transfer_task_schema_rejects_ratio_field():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        task_cards.ManageTaskCardArguments.model_validate(
            {"card_type": "transfer", "action": "create", "transfer": {"set": {"amount_ratio": "half"}}})


@pytest.mark.asyncio
async def test_legacy_transfer_account_code_is_displayed_as_verified_person_name(db):
    when = datetime(2026, 10, 10, tzinfo=timezone.utc)
    outgoing = TransactionORM(tx_id="DISPLAY-OUT", account_id="A1", type="transfer_out",
                              amount_fen=10000, counterparty="A2", category="transfer",
                              note=None, timestamp=when, status="completed", channel="app")
    incoming = TransactionORM(tx_id="DISPLAY-IN", account_id="A2", type="transfer_in",
                              amount_fen=10000, counterparty="A1", category="transfer",
                              note=None, timestamp=when, status="completed", channel="app")
    db.add_all([outgoing, incoming])
    await db.commit()
    names = await transfer_counterparty_names(db, [outgoing, incoming])
    assert display_counterparty(outgoing, names) == "李四"
    assert display_counterparty(incoming, names) == "张三"
    page = await bill_service.transactions(db, "U1", BillQuery(period="month", date="2026-10"),
                                           as_of=when+timedelta(seconds=1))
    assert page["items"][0]["counterparty"] == "李四"


def test_same_reading_ignores_tones_and_accepts_any_reading_of_polyphones():
    from backend.app.services.bank.nova_transfer_facts import same_reading
    assert same_reading("李思", "李四")
    assert same_reading("崇庆", "重庆")  # 重 有 chong/zhong 两种读音
    assert not same_reading("李四", "李四")  # 写法相同的不算候选
    assert not same_reading("李四", "王五")
    assert not same_reading("李四", "李四光")


@pytest.mark.asyncio
async def test_structured_transfer_fields_create_plan_without_secondary_extraction(db, monkeypatch):
    source = TransactionORM(
        tx_id="SOURCE-TRANSFER", account_id="A1", type="transfer_out",
        amount_fen=12345, counterparty="A2", category="transfer", note=None,
        timestamp=datetime(2026, 10, 19, tzinfo=timezone.utc),
        status="completed", channel="app",
    )
    db.add_all([
        source,
        AccountORM(account_id="A4", user_id="U1", account_type="savings", card_number="4",
                   balance=1000, daily_transfer_used=0, daily_transfer_limit=50000, status="active"),
    ])
    await db.commit()

    class NoExtraction:
        mode = "model"

        async def extract_tasks(self, *_args, **_kwargs):
            raise AssertionError("manage_task_card must not launch extraction")

    context = ToolContext(
        "U1", db, PageContext(),
        original_message="按照最近一次转的钱数，从我第二张银行卡里，给李四手机号13900000002转钱",
        request_id=uuid4().hex, session_id="NOVA-DERIVED-TRANSFER",
        bank_api=InProcessBankApi(db),
    )
    created = await task_cards.manage_task_card(card_args(
        action="create", recipient="李四", amount_fen=12345, payer_account_id="A4",
    ), context)
    assert "完整手机号或完整银行卡号" in created["transfer_tasks"][0]["missing_fields"]
    # 号码只由本人在卡片上填写。
    result = await user_change(db, created, created["card_id"], {"set": {"recipient_phone": "13900000002"}})
    task = result["transfer_tasks"][0]
    assert len(result["transfer_tasks"]) == 1
    assert task["amount_fen"] == 12345
    assert task["form"]["payer_account_id"] == "A4"
    assert task["task"]["phase"] == "WAITING_CONFIRMATION"


@pytest.mark.asyncio
async def test_transfer_card_empty_draft_update_and_cancel(db, monkeypatch):
    class NoExtraction:
        mode = "model"

        async def extract_tasks(self, *_args, **_kwargs):
            raise AssertionError("manage_task_card must not launch extraction")

    context = ToolContext("U1", db, PageContext(), original_message="发起转账",
                          request_id=uuid4().hex, session_id="NOVA-STRUCTURED-EDIT",
                          bank_api=InProcessBankApi(db))
    draft = await task_cards.manage_task_card(card_args(action="create"), context)
    task_id = draft["transfer_tasks"][0]["chat_task_id"]
    assert draft["transfer_tasks"][0]["form"]["recipient"] == ""
    assert draft["transfer_tasks"][0]["amount_fen"] is None
    updated = await task_cards.manage_task_card(card_args(
        action="update", chat_task_id=task_id, recipient="李四", amount_fen=10000),
        replace(context, original_message="给李四转100元", request_id=uuid4().hex,
                session_version=draft["session_version"]))
    assert updated["transfer_tasks"][0]["recipient"] == "李四"
    assert updated["transfer_tasks"][0]["amount_fen"] == 10000
    cancelled = await task_cards.manage_task_card(card_args(
        action="cancel", chat_task_id=task_id),
        replace(context, original_message="取消这笔", request_id=uuid4().hex,
                session_version=updated["session_version"]))
    assert cancelled["transfer_tasks"][0]["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_transfer_card_scheduled_and_user_switches_execution_mode(db):
    scheduled_at = datetime.now(timezone.utc) + timedelta(hours=2)
    context = ToolContext(
        "U1", db, PageContext(), original_message="两小时后给李四手机号13900000002转100元",
        request_id=uuid4().hex, session_id="NOVA-SCHEDULED-TRANSFER",
        bank_api=InProcessBankApi(db),
    )
    created = await task_cards.manage_task_card(card_args(
        action="create", recipient="李四", amount_fen=10000,
        execution_mode="scheduled", scheduled_at=scheduled_at,
    ), context)
    result = await user_change(db, created, created["card_id"], {"set": {"recipient_phone": "13900000002"}})
    task = result["transfer_tasks"][0]
    assert task["form"]["execution_mode"] == "scheduled"
    assert datetime.fromisoformat(task["form"]["scheduled_at"]) == scheduled_at
    assert datetime.fromisoformat(task["task"]["scheduled_at"]) == scheduled_at
    assert task["task"]["phase"] == "WAITING_CONFIRMATION"
    assert (await db.get(AccountORM, "A1")).balance == 5000

    instant = await user_change(db, result, task["chat_task_id"], {"set": {"execution_mode": "instant"}})
    instant_task = instant["transfer_tasks"][0]
    assert instant_task["form"]["execution_mode"] == "instant"
    assert instant_task["task"]["scheduled_at"] is None

    new_time = scheduled_at + timedelta(hours=1)
    scheduled = await user_change(db, instant, task["chat_task_id"], {"set": {
        "execution_mode": "scheduled", "scheduled_at": new_time.isoformat()}})
    assert datetime.fromisoformat(scheduled["transfer_tasks"][0]["task"]["scheduled_at"]) == new_time

    db.add(NovaConversationORM(conversation_id=context.session_id, user_id="U1", title_ciphertext="test"))
    await db.commit()
    pending = scheduled["transfer_tasks"][0]["task"]
    confirmed = await confirm_task(
        db, task_id=pending["task_id"], user_id="U1", request_id=uuid4().hex,
        state_version=pending["state_version"], plan_version=pending["plan_version"], bank=InProcessBankApi(db))
    assert confirmed["phase"] == "WAITING_EXECUTION"
    assert (await db.get(AccountORM, "A1")).balance == 5000
    assert (await nova_runtime.inspect_active_tasks(context))["unfinished_execute_tasks"] == []
    finish = await nova_runtime.llm_finish_tool(context, [{"name": "manage_task_card", "result": {}}])
    assert finish["outcome"] == "completed"
    assert finish["target_execute_task_ids"] == []
    assert finish["execute_tasks"][0]["completed"] is True


@pytest.mark.asyncio
async def test_transfer_card_scheduled_without_time_keeps_editable_draft(db):
    context = ToolContext(
        "U1", db, PageContext(), original_message="给李四定时转100元",
        request_id=uuid4().hex, session_id="NOVA-SCHEDULED-DRAFT",
        bank_api=InProcessBankApi(db),
    )
    result = await task_cards.manage_task_card(card_args(
        action="create", recipient="李四", amount_fen=10000,
        execution_mode="scheduled",
    ), context)
    task = result["transfer_tasks"][0]
    assert task["form"]["execution_mode"] == "scheduled"
    assert task["form"]["scheduled_at"] is None
    assert "定时执行时间" in task["missing_fields"]
    assert task["task"] is None


@pytest.mark.asyncio
async def test_scheduled_transfer_can_open_beside_unfinished_calendar_card(db):
    from zoneinfo import ZoneInfo
    from backend.app.models.nova_task import NovaSessionORM

    conversation = await bank_conversations.create(db, "U1")
    session_id = conversation["session_id"]
    scheduled = datetime.now(ZoneInfo("Asia/Shanghai")) + timedelta(days=7)
    scheduled = scheduled.replace(hour=10, minute=0, second=0, microsecond=0)
    calendar_id = uuid4().hex
    db.add(NovaSessionORM(session_id=session_id, user_id="U1", version=0, state={
        "tasks": [], "calendar_tasks": [{
            "kind": "mutation", "entry_id": calendar_id,
            "origin_request_id": "birthday-request", "action": "add",
            "timezone": "Asia/Shanghai", "filters": {},
            "changes": {"title": "朋友生日", "start_date": scheduled.date().isoformat(),
                        "start_time": "10:00"},
            "targets": [], "snapshots": {}, "status": "PENDING", "closed": False,
        }],
    }))
    await db.commit()
    context = ToolContext("U1", db, PageContext(),
                          original_message="同一时间设置一个定时向王五的转账",
                          request_id=uuid4().hex, session_id=session_id,
                          bank_api=InProcessBankApi(db))
    result = await nova.execute_tool({"function": {
        "name": "manage_task_card", "arguments": json.dumps(to_card_arguments({
            "action": "create", "recipient": "王五", "execution_mode": "scheduled",
            "scheduled_at": scheduled.isoformat(),
        }))}}, context)
    assert not result.get("error"), result
    assert result["transfer_tasks"][0]["form"]["execution_mode"] == "scheduled"
    assert datetime.fromisoformat(result["transfer_tasks"][0]["form"]["scheduled_at"]) == scheduled.astimezone(timezone.utc)
    session = await db.get(NovaSessionORM, session_id, populate_existing=True)
    assert session.state["calendar_tasks"][0]["entry_id"] == calendar_id
    assert session.state["calendar_tasks"][0]["closed"] is False
    assert len(session.state["tasks"]) == 1
    assert {task["type"] for task in (await nova_runtime.inspect_active_tasks(context))["unfinished_execute_tasks"]} == {"execute", "calendar"}


@pytest.mark.asyncio
async def test_past_transfer_recipient_is_not_completed_without_a_saved_contact(db, monkeypatch):
    """历史转账人逻辑已移除：只按已保存联系人补全收款人号码，过去转过账但没保存的人仍须补号码。"""
    source = TransactionORM(
        tx_id="SOURCE-HISTORY-REFERENCE", account_id="A1", type="transfer_out",
        amount_fen=23456, counterparty="A2", category="transfer", note=None,
        timestamp=datetime(2026, 10, 18, tzinfo=timezone.utc),
        status="completed", channel="app",
    )
    db.add(source)
    await db.commit()

    class NoExtraction:
        mode = "model"

        async def extract_tasks(self, *_args, **_kwargs):
            raise AssertionError("manage_task_card must not launch extraction")

    context = ToolContext(
        "U1", db, PageContext(),
        original_message="再给李四转234.56元",
        request_id=uuid4().hex, session_id="NOVA-HISTORY-REFERENCE",
        bank_api=InProcessBankApi(db),
    )
    result = await task_cards.manage_task_card(card_args(
        action="create", recipient="李四", amount_fen=23456,
    ), context)
    task = result["transfer_tasks"][0]
    assert task["recipient"] == "李四"
    assert task["amount_fen"] == 23456
    assert task["transfer_task_id"] is None
    assert "完整手机号或完整银行卡号" in task["missing_fields"]


@pytest.mark.asyncio
async def test_saved_contact_autofill_respects_conflicting_phone(db):
    db.add(ContactORM(contact_id=uuid4().hex, user_id="U1", name="李四", nickname="房东",
                      phone="13900000002", account_number="2", phone_known=True,
                      card_known=False, bank="AI 模拟银行", transfer_count=0))
    await db.commit()
    bank = InProcessBankApi(db)
    good = await task_cards.manage_task_card(card_args(
        action="create", recipient="房东", amount_fen=10000),
        ToolContext("U1", db, PageContext(), original_message="给房东转100元",
                    request_id=uuid4().hex, session_id="NOVA-CONTACT-AUTOFILL", bank_api=bank))
    assert good["transfer_tasks"][0]["task"]["operation"]["to_account"] == "A2"
    # 模型即使提交了号码也会被丢弃；号码只由本人在卡上填写，本人填的号码与联系人记录冲突时以本人填写为准。
    created = await task_cards.manage_task_card(task_cards.ManageTaskCardArguments.model_validate_json(json.dumps({
        "card_type": "transfer", "action": "create",
        "transfer": {"set": {"recipient": "李四", "recipient_phone": "13900000003", "amount_fen": 10000}}})),
        ToolContext("U1", db, PageContext(), original_message="给李四转100元",
                    request_id=uuid4().hex, session_id="NOVA-CONTACT-CONFLICT", bank_api=bank))
    assert "收款号码（须本人在卡片上填写）" in created["reply"]
    assert created["transfer_tasks"][0]["task"]["operation"]["to_account"] == "A2"
    conflicting = await user_change(db, created, created["card_id"], {"set": {"recipient_phone": "13900000003"}})
    task = conflicting["transfer_tasks"][0]
    assert task["task"] is None
    assert "有效收款人" in "、".join(task["missing_fields"])


@pytest.mark.asyncio
async def test_model_switches_payer_account_from_card_options(db):
    """付款账户下拉框的选项就在卡片里：模型按用户“换另一张卡”的说法从同一份选项中选择。"""
    db.add_all([
        AccountORM(account_id="A4", user_id="U1", account_type="savings", card_number="6222000000004444",
                   balance=100000, daily_transfer_used=0, daily_transfer_limit=50000, status="active"),
        AccountORM(account_id="A5", user_id="U1", account_type="credit", card_number="6222000000005555",
                   balance=200000, daily_transfer_used=0, daily_transfer_limit=50000, status="active"),
    ])
    await db.commit()
    session_id = (await bank_conversations.create(db, "U1"))["session_id"]
    context = ToolContext("U1", db, PageContext(), original_message="给李四转100元",
                          request_id=uuid4().hex, session_id=session_id, bank_api=InProcessBankApi(db))
    drafted = await task_cards.manage_task_card(
        card_args(action="create", recipient="李四", amount_fen=10000), context)
    # 号码只由本人在卡片上填写。
    created = await user_change(db, drafted, drafted["card_id"], {"set": {"recipient_phone": "13900000002"}})
    card = created["card"]
    options = card["options"]["payer_accounts"]
    assert {item["option_id"] for item in options} >= {"A1", "A4"}
    assert all("尾号" in item["label"] and item["available_fen"] is not None for item in options)
    current = next(item for item in options if item["selected"])
    assert card["fields"]["payer_account_label"] == current["label"]
    assert card["bank_plan"]["confirmation"]["amount_fen"] == 10000
    assert "等待本人在卡片上确认" in card["bank_plan"]["awaiting_user"]
    # 模型在下一轮看到的任务摘要就是这张卡，包括全部付款账户选项和银行确认信息。
    context = replace(context, original_message="换另一张卡付", request_id=uuid4().hex)
    active = await nova_runtime.inspect_active_tasks(context)
    description = active["unfinished_execute_tasks"][0]["description"]
    assert description["options"]["payer_accounts"] == options
    assert description["bank_plan"] == card["bank_plan"]
    other = next(item for item in options if not item["selected"])
    switched = await task_cards.manage_task_card(
        card_args(action="update", chat_task_id=created["card_id"], payer_account_id=other["option_id"]), context)
    assert switched["card"]["fields"]["payer_account_id"] == other["option_id"]
    assert switched["card"]["fields"]["payer_account_label"] == other["label"]
    assert switched["transfer_tasks"][0]["task"]["operation"]["from_account"] == other["option_id"]
    assert "已更新付款账户" in switched["reply"]
    # 信用卡与储蓄卡一样出现在选项中，用户和模型都能选它付款。
    credit = next(item for item in options if item["option_id"] == "A5")
    assert credit["account_type"] == "credit" and credit["label"].startswith("credit · 尾号")
    by_credit = await task_cards.manage_task_card(
        card_args(action="update", chat_task_id=created["card_id"], payer_account_id="A5"),
        replace(context, request_id=uuid4().hex))
    assert by_credit["transfer_tasks"][0]["task"]["operation"]["from_account"] == "A5"
    # 不在卡片选项中的账户被拒绝，卡片不变。
    invalid = await task_cards.manage_task_card(
        card_args(action="update", chat_task_id=created["card_id"], payer_account_id="A2"),
        replace(context, request_id=uuid4().hex))
    assert invalid["error"] == "PAYER_ACCOUNT_INVALID"
