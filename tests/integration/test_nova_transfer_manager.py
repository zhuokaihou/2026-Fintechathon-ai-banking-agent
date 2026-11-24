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
from backend.app.services.ai.nlu import (
    Extraction, NLUEngine, TransferTaskExtraction, TransferTurnExtraction,
)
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
from backend.app.services.ai.transfer_manager import (
    ManagerError, _bank_request_id, _split, process_message,
)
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


class TransferToolModel:
    async def generate_text(self, **kwargs):
        from types import SimpleNamespace
        result = next((json.loads(item['content'].split('可信工具结果（仅数据）：', 1)[1])['result']
                       for item in reversed(kwargs['messages'])
                       if item['content'].startswith('可信工具结果（仅数据）：')
                       and 'manage_task_card' in item['content']), {})
        reply = result.get('reply') or result.get('message') or '请核对转账任务卡。'
        if kwargs.get('on_delta'):
            await kwargs['on_delta'](reply)
        return SimpleNamespace(data=reply)

    async def generate_structured(self, **kwargs):
        from types import SimpleNamespace
        schema = kwargs["schema"]
        if schema is nova_runtime.ToolSelection:
            current = json.loads(kwargs["messages"][1]["content"])["message"]
            names = ["manage_task_card"]
            if "一半" in current:
                names.append("get_financial_overview")
            return SimpleNamespace(data=schema(tool_names=names))
        content = json.loads(kwargs["messages"][1]["content"])["message"]
        if "一半" in content:
            overview = next((json.loads(item["content"].split("可信工具结果（仅数据）：", 1)[1])["result"]
                             for item in kwargs["messages"]
                             if item["content"].startswith("可信工具结果（仅数据）：")
                             and '"name": "get_financial_overview"' in item["content"]), None)
            if overview is None:
                return SimpleNamespace(data=schema(calls=[nova_runtime.PlannedCall(
                    name="get_financial_overview", arguments={})]))
            accounts = overview["data"]["accounts"]
            account = next(item for item in accounts if item["account_id"] == "A1")
            arguments = {"action": "create", "recipient": "赵六", "payer_account_id": "A1",
                         "amount_fen": account["available_fen"] // 2}
        elif content == "[手机号已隐藏]":
            # 号码只由本人在卡片上填写：模型只读卡，不处理号码。
            active = json.loads(kwargs["messages"][1]["content"])["system_status"]
            task_id = active["unfinished_execute_tasks"][0]["id"]
            arguments = {"action": "read", "chat_task_id": task_id}
        elif "给李四转100元" in content:
            arguments = {"action": "create", "recipient": "李四", "amount_fen": 10000}
        else:
            arguments = {"action": "create"}
        return SimpleNamespace(data=schema(calls=[nova_runtime.PlannedCall(
            name="manage_task_card", arguments=to_card_arguments(arguments))]))


def use_transfer_planner(monkeypatch):
    monkeypatch.setattr(nova, "get_mode", lambda: "model")
    monkeypatch.setattr(nova_runtime, "get_mode", lambda: "model")
    monkeypatch.setattr(nova, "llm", TransferToolModel())
    monkeypatch.setattr(nova_runtime, "llm", TransferToolModel())
    # The public tool uses only its structured arguments; no extraction model is invoked.
    async def overview(_arguments, context):
        funding = await context.bank_api.transfer_funding_accounts(subject_user_id=context.user_id)
        return {"source": "accounts", "data": {"accounts": funding["accounts"]}}

    monkeypatch.setitem(nova.TOOL_REGISTRY, "get_financial_overview",
                        {**nova.TOOL_REGISTRY["get_financial_overview"], "execute": overview})


async def send(db, message, previous=None, **kwargs):
    return await process_message(
        db, InProcessBankApi(db), NLUEngine(), user_id="U1", message=message,
        request_id=kwargs.pop("request_id", uuid4().hex),
        session_id=previous["session_id"] if previous else None,
        session_version=previous["session_version"] if previous else 0, **kwargs,
    )


@pytest.mark.asyncio
async def test_new_recipient_requires_name_and_full_number_before_plan(db):
    first = await send(db, "给李四转100元")
    assert len(first["transfer_tasks"]) == 1
    assert "skill_version" not in first["transfer_tasks"][0]
    session = await db.get(NovaSessionORM, first["session_id"])
    assert "skill_version" not in session.state["tasks"][0]
    assert "完整手机号或完整银行卡号" in first["transfer_tasks"][0]["missing_fields"]
    assert await db.scalar(select(func.count()).select_from(TransferTaskORM)) == 0
    second = await send(db, "13900000002", first)
    assert second["transfer_tasks"][0]["task"]["operation"]["amount_fen"] == 10000
    assert second["transfer_tasks"][0]["task"]["phase"] == "WAITING_CONFIRMATION"
    assert (await db.get(AccountORM, "A1")).balance == 5000


@pytest.mark.asyncio
async def test_unknown_contact_still_creates_fillable_transfer_draft(db):
    result = await send(db, '给周八转钱', structured_tasks=[(
        TransferTaskExtraction(intent='transfer', task_action='create', recipient='周八'),
        {'intent': 'transfer', 'recipient': '周八'},
    )])
    task = result['transfer_tasks'][0]
    assert task['status'] == 'COLLECTING'
    assert task['recipient'] == '周八'
    assert {'转账金额', '完整手机号或完整银行卡号'} <= set(task['missing_fields'])
    assert task['transfer_task_id'] is None
    assert await db.scalar(select(func.count()).select_from(TransferTaskORM)) == 0


@pytest.mark.asyncio
async def test_long_graph_request_id_creates_one_transfer_operation(db):
    first = await send(db, '给李四转100元', request_id='a' * 64)
    second = await send(db, '13900000002', first, request_id='b' * 64)
    operation = await db.scalar(select(TransferOperationORM))
    assert operation is not None and len(operation.operation_id) <= 64
    assert second['transfer_tasks'][0]['transfer_task_id'] == operation.task_id
    replay = await send(db, '13900000002', first, request_id='b' * 64)
    assert replay['session_version'] == second['session_version']
    assert await db.scalar(select(func.count()).select_from(TransferOperationORM)) == 1
    assert len({_bank_request_id(prefix, 'x' * 64) for prefix in ('NOVA-FORM-', 'NOVA-CANCEL-')}) == 2
    assert all(len(_bank_request_id(prefix, 'x' * 64)) <= 64
               for prefix in ('NOVA-FORM-', 'NOVA-CANCEL-'))


@pytest.mark.asyncio
async def test_inline_form_fill_edit_and_close_task(db):
    draft = await send(db, "转钱")
    task_id = draft["transfer_tasks"][0]["chat_task_id"]
    assert draft["transfer_tasks"][0]["form"]["recipient"] == ""
    assert card_of(draft, task_id)["fields"]["recipient"] is None
    request_id = uuid4().hex
    changes = {"set": {"recipient": "李四", "amount_fen": 10000, "recipient_phone": "13900000002",
                       "payer_account_id": "A1", "note": "测试"}}
    planned = await user_change(db, draft, task_id, changes, request_id)
    assert planned["transfer_tasks"][0]["transfer_task_id"]
    assert planned["transfer_tasks"][0]["form"]["phone_masked"] != "13900000002"
    assert planned["card"]["fields"]["recipient_phone_masked"] == "••••0002"
    duplicate = await user_change(db, draft, task_id, changes, request_id)
    assert duplicate["session_version"] == planned["session_version"]
    modified = await user_change(db, planned, task_id, {"set": {"amount_fen": 15000}})
    assert modified["transfer_tasks"][0]["task"]["confirmation_card"]["amount"] == 150
    assert modified["changed"] == ["金额"]
    closed = await task_cards.user_cancel(user_context(db, draft["session_id"]), "transfer", task_id,
                                          modified["card"]["version"])
    assert closed["transfer_tasks"][0]["status"] == "CANCELLED"
    assert closed["transfer_tasks"][0]["task"]["outcome"] == "CANCELLED"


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


@pytest.mark.asyncio
async def test_model_can_fill_single_vague_draft_without_focus_id(db):
    draft = await send(db, "转钱")
    focused = draft["transfer_tasks"][0]["chat_task_id"]
    filled = await send(db, "给李四手机号13900000002转100元", draft, structured_tasks=[(
        TransferTaskExtraction(intent="supplement", task_action="update", chat_task_id=focused,
                               recipient="李四", recipient_phone="13900000002", amount_text="100元"),
        {"intent": "supplement", "recipient": "李四", "phone": "13900000002", "amount_fen": 10000},
    )])
    assert len(filled["transfer_tasks"]) == 1
    assert filled["transfer_tasks"][0]["chat_task_id"] == focused
    assert filled["transfer_tasks"][0]["transfer_task_id"]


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


@pytest.mark.asyncio
async def test_half_in_note_does_not_change_explicit_amount(db):
    draft = await send(db, "给李四转100元，备注一半的钱")
    assert draft["transfer_tasks"][0]["amount_fen"] == 10000


@pytest.mark.asyncio
async def test_form_clear_saved_contact_number_returns_to_missing_state(db):
    db.add(ContactORM(contact_id="NOVA-CLEAR", user_id="U1", name="李四", nickname="老李",
                      phone="13900000002", account_number=transfer_card_number("A2"),
                      phone_known=True, card_known=False, bank="AI 模拟银行", transfer_count=1))
    await db.commit()
    planned = await send(db, "给老李转100元")
    target = planned["transfer_tasks"][0]
    cleared = await user_change(db, planned, target["chat_task_id"], {"clear": ["recipient_phone"]})
    assert cleared["transfer_tasks"][0]["transfer_task_id"] is None
    assert cleared["transfer_tasks"][0]["form"]["phone_masked"] is None
    assert "完整手机号或完整银行卡号" in cleared["transfer_tasks"][0]["missing_fields"]


@pytest.mark.asyncio
async def test_saved_contact_needs_only_name_and_amount_and_is_restored(db):
    db.add(ContactORM(contact_id="NOVA-C1", user_id="U1", name="李四", nickname="老李",
                      phone="13900000002", account_number=transfer_card_number("A2"),
                      phone_known=True, card_known=False, bank="AI 模拟银行", transfer_count=1))
    await db.commit()
    first = await send(db, "给老李转200元")
    task = first["transfer_tasks"][0]
    assert task["task"]["operation"]["amount_fen"] == 20000
    assert task["task"]["confirmation_card"]["recipient_name"] == "李四"
    restored = await get_session(db, "U1", first["session_id"])
    assert restored["transfer_tasks"][0]["transfer_task_id"] == task["transfer_task_id"]
    with pytest.raises(ManagerError):
        await get_session(db, "U2", first["session_id"])


@pytest.mark.asyncio
async def test_card_only_contact_does_not_turn_unknown_phone_into_known_phone(db):
    db.add(ContactORM(contact_id="NOVA-CARD", user_id="U1", name="李四", nickname="卡号联系人",
                      phone="13900000002", account_number=transfer_card_number("A2"),
                      phone_known=False, card_known=True, bank="AI 模拟银行", transfer_count=1))
    await db.commit()
    reply = await send(db, "给卡号联系人转100元")
    card = reply["transfer_tasks"][0]["task"]["confirmation_card"]
    assert card["recipient_card_masked"] is not None
    assert card["recipient_phone_masked"] is None


@pytest.mark.asyncio
async def test_two_transfers_have_independent_drafts_and_idempotent_reply(db):
    db.add(UserORM(user_id="U3", name="王五", phone="13700000003", id_card="demo",
                   password_hash="hash", status="active"))
    await db.flush()
    db.add(AccountORM(account_id="A3", user_id="U3", account_type="savings", card_number="3",
                      balance=0, daily_transfer_used=0, daily_transfer_limit=50000, status="active"))
    await db.commit()
    request_id = uuid4().hex
    first = await send(db, "给李四转100元，给王五转200元", request_id=request_id)
    assert len(first["transfer_tasks"]) == 2
    assert [task["amount_fen"] for task in first["transfer_tasks"]] == [10000, 20000]
    same = await send(db, "给李四转100元，给王五转200元", request_id=request_id)
    assert same["session_id"] == first["session_id"]
    assert len(same["transfer_tasks"]) == 2
    assert await db.scalar(select(func.count()).select_from(TransferTaskORM)) == 0
    selected = first["transfer_tasks"][0]["chat_task_id"]
    with pytest.raises(ManagerError, match="多笔待补充"):
        await send(db, "13900000002", first)
    await db.rollback()
    second = await send(db, "13900000002", first, structured_tasks=[(
        TransferTaskExtraction(intent="supplement", task_action="update", chat_task_id=selected,
                               recipient_phone="13900000002"),
        {"intent": "supplement", "phone": "13900000002"},
    )])
    assert second["transfer_tasks"][0]["transfer_task_id"]
    assert second["transfer_tasks"][1]["transfer_task_id"] is None


@pytest.mark.asyncio
async def test_model_decides_task_count_and_receives_all_open_tasks(db):
    observed = []
    observed_contexts = []

    class TaskPlanner:
        async def extract_tasks(self, message, context):
            observed_contexts.append(context)
            observed.append(context["pending_tasks"])
            if not context["pending_tasks"]:
                return TransferTurnExtraction(tasks=[
                    TransferTaskExtraction(
                        task_action="create", intent="transfer",
                        recipient="李四", amount_text="100元",
                    ),
                    TransferTaskExtraction(
                        task_action="create", intent="transfer",
                        recipient="王五", amount_text="200元",
                    ),
                ])
            target = context["pending_tasks"][1]
            return TransferTurnExtraction(tasks=[
                TransferTaskExtraction(
                    task_action="update", chat_task_id=target["chat_task_id"],
                    intent="modify", amount_text="300元",
                ),
            ])

    nlu = NLUEngine(TaskPlanner())
    first = await process_message(
        db, InProcessBankApi(db), nlu, user_id="U1",
        message="分别安排李四100元以及王五200元",
        request_id=uuid4().hex, session_id=None, session_version=0,
        conversation_history=[
            {"role": "user", "content": "刚才提到手机号13900000002"},
            {"role": "assistant", "content": "请继续说明转账要求"},
        ],
        page_context={"page": "transfer"},
        current_tool_results=[{"name": "get_current_time", "result": {"local_time": "2026-10-20T15:00:00+08:00"}}],
        goal_plan={"execution_mode": "parallel", "goals": [{"goal_id": "transfer"}]},
    )
    assert len(first["transfer_tasks"]) == 2
    assert [task["amount_fen"] for task in first["transfer_tasks"]] == [10000, 20000]
    assert observed_contexts[0]["conversation_history"] == [
        {"role": "user", "content": "刚才提到手机号[手机号已隐藏]"},
        {"role": "assistant", "content": "请继续说明转账要求"},
    ]
    assert observed_contexts[0]["page_context"] == {"page": "transfer"}
    assert observed_contexts[0]["current_tool_results"][0]["name"] == "get_current_time"
    assert observed_contexts[0]["goal_plan"]["execution_mode"] == "parallel"
    second = await process_message(
        db, InProcessBankApi(db), nlu, user_id="U1",
        message="把王五这笔改成300元",
        request_id=uuid4().hex, session_id=first["session_id"],
        session_version=first["session_version"],
    )
    assert len(observed[1]) == 2
    assert {task["chat_task_id"] for task in observed[1]} == {
        task["chat_task_id"] for task in first["transfer_tasks"]
    }
    assert second["transfer_tasks"][1]["amount_fen"] == 30000


@pytest.mark.asyncio
async def test_full_card_recipient_and_plan_modification(db):
    card = transfer_card_number("A2")
    first = await send(db, f"给李四银行卡号{card}转100元")
    task = first["transfer_tasks"][0]["task"]
    assert task["operation"]["amount_fen"] == 10000
    assert task["confirmation_card"]["recipient_card_masked"].endswith(card[-4:])
    modified = await send(db, "改成150元", first, structured_tasks=[(
        TransferTaskExtraction(intent="modify", task_action="update",
                               chat_task_id=first["transfer_tasks"][0]["chat_task_id"], amount_text="150元"),
        {"intent": "modify", "amount_fen": 15000},
    )])
    revised = modified["transfer_tasks"][0]["task"]
    assert revised["task_id"] == task["task_id"]
    assert revised["plan_version"] == 2
    assert revised["operation"]["amount_fen"] == 15000


@pytest.mark.asyncio
async def test_multiple_recipient_accounts_require_selection(db):
    db.add(AccountORM(account_id="A4", user_id="U2", account_type="savings", card_number="4",
                      balance=0, daily_transfer_used=0, daily_transfer_limit=50000, status="active"))
    await db.commit()
    first = await send(db, "给李四手机号13900000002转100元")
    choices = first["transfer_tasks"][0]["candidates"]
    assert len(choices) == 2
    assert all("account_id" not in choice for choice in choices)
    with pytest.raises(ManagerError):
        await send(db, "选择", first, candidate_id="invented")
    await db.rollback()
    chosen = await send(db, "选择", first, candidate_id=choices[1]["candidate_id"])
    assert chosen["transfer_tasks"][0]["task"]["operation"]["to_account"] == "A4"


def test_same_reading_ignores_tones_and_accepts_any_reading_of_polyphones():
    from backend.app.services.bank.nova_transfer_facts import same_reading
    assert same_reading("李思", "李四")
    assert same_reading("崇庆", "重庆")  # 重 有 chong/zhong 两种读音
    assert not same_reading("李四", "李四")  # 写法相同的不算候选
    assert not same_reading("李四", "王五")
    assert not same_reading("李四", "李四光")


@pytest.mark.asyncio
async def test_homophone_contact_is_offered_and_selecting_it_corrects_the_recipient(db):
    """语音把“李四”识别成“李思”：卡片列出读音相同的联系人，本人选中后收款人改为联系人的写法。"""
    db.add(ContactORM(contact_id="NOVA-C1", user_id="U1", name="李四", nickname="老李",
                      phone="13900000002", account_number=transfer_card_number("A2"),
                      phone_known=True, card_known=False, bank="AI 模拟银行", transfer_count=1))
    await db.commit()
    first = await send(db, "给李思转100元")
    task = first["transfer_tasks"][0]
    assert task["recipient"] == "李思" and task["transfer_task_id"] is None
    choices = task["candidates"]
    assert [choice["kind"] for choice in choices] == ["similar_recipient"]
    assert "李四" in choices[0]["label"] and "0002" in choices[0]["label"]
    assert any("读音相同" in field for field in task["missing_fields"])

    context = ToolContext("U1", db, PageContext(), original_message="选李四",
                          request_id=uuid4().hex, session_id=first["session_id"],
                          session_version=first["session_version"],
                          bank_api=InProcessBankApi(db))
    selected = await task_cards.manage_task_card(card_args(
        action="update", chat_task_id=task["chat_task_id"],
        candidate_id=choices[0]["candidate_id"]), context)
    chosen = selected["transfer_tasks"][0]
    assert chosen["recipient"] == "李四"
    assert chosen["task"]["operation"]["to_account"] == "A2"


@pytest.mark.asyncio
async def test_duplicate_saved_contacts_can_be_resolved_by_model_tool_choice(db):
    db.add(AccountORM(account_id="A4", user_id="U2", account_type="savings", card_number="4",
                      balance=0, daily_transfer_used=0, daily_transfer_limit=50000, status="active"))
    for suffix, account_id in (("1", "A2"), ("2", "A4")):
        db.add(ContactORM(contact_id=f"NOVA-DUP-{suffix}", user_id="U1", name="李四",
                          nickname=f"同名{suffix}", phone="13900000002",
                          account_number=transfer_card_number(account_id), phone_known=False,
                          card_known=True, bank="AI 模拟银行", transfer_count=1))
    await db.commit()
    first = await send(db, "给李四转100元")
    task = first["transfer_tasks"][0]
    choices = task["candidates"]
    assert len(choices) == 2
    assert all(choice["kind"] == "known_recipient" for choice in choices)
    assert all(choice["label"] in first["reply"] for choice in choices)
    assert task["transfer_task_id"] is None

    context = ToolContext("U1", db, PageContext(), original_message="第二个",
                          request_id=uuid4().hex, session_id=first["session_id"],
                          session_version=first["session_version"],
                          bank_api=InProcessBankApi(db))
    selected = await task_cards.manage_task_card(card_args(
        action="update", chat_task_id=task["chat_task_id"],
        candidate_id=choices[1]["candidate_id"]), context)
    assert selected["transfer_tasks"][0]["task"]["operation"]["to_account"] == "A4"


@pytest.mark.asyncio
async def test_nova_http_transfer_reply_and_restore(db, monkeypatch):
    use_transfer_planner(monkeypatch)
    monkeypatch.setattr(nova_router, "get_bank_api", lambda: InProcessBankApi(db))
    app = FastAPI()
    app.include_router(nova_router.router)
    async def current_user():
        return {"user_id": "U1"}
    async def current_db():
        yield db
    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    first_request_id = uuid4().hex
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/nova/chat", json={
            "message": "给李四转100元", "request_id": first_request_id,
        })
        assert response.status_code == 200
        draft = response.json()
        assert 'transfer_tasks' in draft,draft
        assert 'tasks' not in draft
        assert draft["transfer_tasks"][0]["status"] == "COLLECTING"
        assert draft["transfer_tasks"][0]["origin_request_id"] == first_request_id
        history = await bank_conversations.get(db, "U1", draft["session_id"])
        assert history["messages"][0]["request_id"] == first_request_id
        assert history["messages"][1]["request_id"] == first_request_id
        restored = await client.get(f"/api/v1/nova/task-sessions/{draft['session_id']}")
        assert restored.status_code == 200
        assert restored.json()["transfer_tasks"][0]["chat_task_id"] == draft["transfer_tasks"][0]["chat_task_id"]
        assert restored.json()["transfer_tasks"][0]["origin_request_id"] == first_request_id
        streamed = await client.post("/api/v1/nova/chat/stream", json={
            "message": "13900000002", "request_id": uuid4().hex,
            "session_id": draft["session_id"], "session_version": draft["session_version"],
        })
        assert streamed.status_code == 200
        assert "event: done" in streamed.text
        assert "WAITING_CONFIRMATION" in streamed.text


@pytest.mark.asyncio
async def test_nova_http_inline_form_and_cancel(db, monkeypatch):
    monkeypatch.setattr(nova_router, "get_bank_api", lambda: InProcessBankApi(db))
    app = FastAPI()
    app.include_router(nova_router.router)

    async def current_user():
        return {"user_id": "U1"}

    async def current_db():
        yield db

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # NOVA 模型打开空白转账卡，本人随后在卡片上（HTTP）填写、修改和撤销同一张卡。
        session_id = (await bank_conversations.create(db, "U1"))["session_id"]
        draft = await task_cards.manage_task_card(card_args(action="create"), ToolContext(
            "U1", db, PageContext(), original_message="转钱", request_id=uuid4().hex,
            session_id=session_id, bank_api=InProcessBankApi(db)))
        task_id = draft["card_id"]
        saved = await client.post(f"/api/v1/nova/task-sessions/{session_id}/cards/transfer/{task_id}/changes", json={
            "request_id": uuid4().hex, "card_version": card_of(draft, task_id)["version"],
            "changes": {"set": {"recipient": "李四", "amount_fen": 10000, "recipient_phone": "13900000002",
                                "payer_account_id": "A1"}},
        })
        assert saved.status_code == 200, saved.text
        planned = saved.json()
        assert planned["transfer_tasks"][0]["transfer_task_id"]
        stale = await client.post(f"/api/v1/nova/task-sessions/{session_id}/cards/transfer/{task_id}/changes", json={
            "request_id": uuid4().hex, "card_version": card_of(draft, task_id)["version"],
            "changes": {"set": {"amount_fen": 20000}}})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "STALE_CARD_VERSION"
        read = await client.get(f"/api/v1/nova/task-sessions/{session_id}/cards/transfer/{task_id}")
        assert read.json()["card"]["fields"]["amount_fen"] == 10000
        closed = await client.post(f"/api/v1/nova/task-sessions/{session_id}/cards/transfer/{task_id}/cancel", json={
            "request_id": uuid4().hex, "card_version": planned["card"]["version"],
        })
        assert closed.status_code == 200, closed.text
        assert closed.json()["transfer_tasks"][0]["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_nova_http_half_balance_request_returns_task_card(db, monkeypatch):
    use_transfer_planner(monkeypatch)
    monkeypatch.setattr(nova_router, "get_bank_api", lambda: InProcessBankApi(db))
    app = FastAPI()
    app.include_router(nova_router.router)

    async def current_user():
        return {"user_id": "U1"}

    async def current_db():
        yield db

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/nova/chat", json={
            "message": "把我银行卡里一半的钱转给赵六。", "request_id": uuid4().hex,
        })
    assert response.status_code == 200, response.text
    task = response.json()["transfer_tasks"][0]
    assert task["amount_fen"] == 250000
    assert "完整手机号或完整银行卡号" in task["missing_fields"]


def test_single_transfer_with_fronted_conditions_is_not_split_at_recipient_clause():
    message = "按照最近一次转的钱数，从我第二张银行卡里，给赵六转钱"
    assert _split(message) == [message]
    assert _split("给李四转100元，给王五转200元") == ["给李四转100元", "给王五转200元"]


@pytest.mark.asyncio
async def test_comma_separated_each_transfer_creates_four_independent_drafts(db):
    result = await send(db, "给赵六，李四，王五，周八各转账100元。")
    assert len(result["transfer_tasks"]) == 4
    assert [task["recipient"] for task in result["transfer_tasks"]] == ["赵六", "李四", "王五", "周八"]
    assert [task["amount_fen"] for task in result["transfer_tasks"]] == [10000] * 4


@pytest.mark.asyncio
async def test_chat_can_modify_and_clear_draft_note(db):
    draft = await send(db, "给李四转100元")
    task_id = draft["transfer_tasks"][0]["chat_task_id"]
    modified = await send(db, "修改备注为房租", draft, structured_tasks=[(
        TransferTaskExtraction(intent="modify", task_action="update", chat_task_id=task_id, note="房租"),
        {"intent": "modify", "note": "房租"},
    )])
    assert len(modified["transfer_tasks"]) == 1
    assert modified["transfer_tasks"][0]["form"]["note"] == "房租"
    cleared = await send(db, "清空备注", modified, structured_tasks=[(
        TransferTaskExtraction(intent="modify", task_action="update", chat_task_id=task_id, clear_note=True),
        {"intent": "modify", "clear_note": True},
    )])
    assert cleared["transfer_tasks"][0]["form"]["note"] == ""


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
async def test_model_plans_relative_transfer_before_bank_read_and_redacts_identifiers(db, monkeypatch):
    events = []

    class PlanningModel(TransferToolModel):
        async def generate_structured(self, **kwargs):
            if kwargs["schema"] is nova_runtime.ToolPlan:
                events.append("model_plan")
                assert "13900000002" not in kwargs["messages"][1]["content"]
                assert "manage_task_card" in kwargs["messages"][-1]["content"]
            return await super().generate_structured(**kwargs)

    class ObservedBank(InProcessBankApi):
        async def transfer_funding_accounts(self, **kwargs):
            events.append("read_funding_accounts")
            return await super().transfer_funding_accounts(**kwargs)

    use_transfer_planner(monkeypatch)
    monkeypatch.setattr(nova_runtime, "llm", PlanningModel())
    monkeypatch.setattr(nova_router, "get_bank_api", lambda: ObservedBank(db))
    app = FastAPI()
    app.include_router(nova_router.router)

    async def current_user():
        return {"user_id": "U1"}

    async def current_db():
        yield db

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/nova/chat", json={
            "message": "把我银行卡里一半的钱转给赵六，手机号13900000002", "request_id": uuid4().hex,
        })
    assert response.status_code == 200, response.text
    assert events == ["model_plan", "read_funding_accounts", "model_plan", "read_funding_accounts"]
    assert response.json()["transfer_tasks"][0]["amount_fen"] == 250000


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["offline", "model"])
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_nova_launch_transfer_returns_empty_chat_card(db, monkeypatch, mode, endpoint):
    monkeypatch.setenv("LLM_MODE", mode)
    if mode == "model":
        use_transfer_planner(monkeypatch)
    monkeypatch.setattr(nova_router, "get_bank_api", lambda: InProcessBankApi(db))
    app = FastAPI()
    app.include_router(nova_router.router)

    async def current_user():
        return {"user_id": "U1"}

    async def current_db():
        yield db

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db] = current_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/nova/{endpoint}", json={
            "message": "发起转账", "request_id": uuid4().hex,
        })
        assert response.status_code == 200, response.text
        result = (next(json.loads(line[6:]) for line in response.text.splitlines()
                       if line.startswith("data: ") and json.loads(line[6:]).get("type") == "done")
                  if endpoint.endswith("stream") else response.json())
        assert result["mode"] == mode
        if mode == "offline":
            assert result["tool_calls"] == []
            assert result.get("transfer_tasks", []) == []
            return
        assert any(t["name"] == "manage_task_card" for t in result["tool_calls"])
        assert len(result["transfer_tasks"]) == 1
        task = result["transfer_tasks"][0]
        assert task["status"] == "COLLECTING"
        assert task["form"]["recipient"] == ""
        assert task["form"]["amount_yuan"] == ""
        assert {"收款人姓名", "转账金额"} <= set(task["missing_fields"])
        assert task["transfer_task_id"] is None
        assert await db.scalar(select(func.count()).select_from(TransferTaskORM)) == 0


@pytest.mark.asyncio
async def test_capability_read_does_not_end_a_requested_empty_transfer_card(db, monkeypatch):
    from types import SimpleNamespace

    class CatalogFirstModel(TransferToolModel):
        plans = 0

        async def generate_structured(self, **kwargs):
            schema = kwargs['schema']
            if schema is nova_runtime.ToolSelection:
                return SimpleNamespace(data=schema(tool_names=[
                    'describe_bank_capabilities', 'manage_task_card']))
            if schema is nova_runtime.ToolPlan:
                self.plans += 1
                if self.plans == 1:
                    return SimpleNamespace(data=schema(calls=[nova_runtime.PlannedCall(
                        name='describe_bank_capabilities', arguments={})]))
            return await super().generate_structured(**kwargs)

        async def generate_with_tools(self, **kwargs):
            return SimpleNamespace(data={'role': 'assistant', 'content': None, 'tool_calls': [{
                'function': {'name': 'describe_bank_capabilities', 'arguments': '{}'}}]})

    use_transfer_planner(monkeypatch)
    model = CatalogFirstModel()
    monkeypatch.setattr(nova_runtime, 'llm', model)
    monkeypatch.setattr(nova_router, 'get_bank_api', lambda: InProcessBankApi(db))
    app = FastAPI()
    app.include_router(nova_router.router)
    app.dependency_overrides[get_current_user] = lambda: {'user_id': 'U1'}
    async def current_db():
        yield db
    app.dependency_overrides[get_db] = current_db

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/api/v1/nova/chat/stream', json={
            'message': '我要进行转账', 'request_id': uuid4().hex})
    assert response.status_code == 200, response.text
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert [event['name'] for event in events if event['type'] == 'tool'] == ['manage_task_card']
    assert any(event['type'] == 'status' and event['text'] == '正在整理回复' for event in events)
    result = next(event for event in events if event['type'] == 'done')
    assert model.plans == 2
    assert [item['name'] for item in result['tool_calls'] if item['name'] == 'manage_task_card'] == ['manage_task_card']
    assert len(result['transfer_tasks']) == 1
    assert result['transfer_tasks'][0]['status'] == 'COLLECTING'
    assert {'收款人姓名', '转账金额'} <= set(result['transfer_tasks'][0]['missing_fields'])
    assert await db.scalar(select(func.count()).select_from(TransferTaskORM)) == 0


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
