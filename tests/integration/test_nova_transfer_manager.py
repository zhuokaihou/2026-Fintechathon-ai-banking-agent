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
    change_task_form, cancel_chat_task,
)
from backend.app.services.bank.transfer_cards import transfer_card_number
from backend.app.routers import nova as nova_router
from backend.app.database.connection import get_db
from backend.app.middleware.auth import get_current_user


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
    request_id = uuid4().hex
    fields = dict(user_id="U1", session_id=draft["session_id"], chat_task_id=task_id,
                  session_version=draft["session_version"], request_id=request_id,
                  recipient="李四", amount_yuan="100", phone="13900000002", card=None,
                  clear_phone=False, clear_card=False, payer_account_id="A1", note="测试")
    planned = await change_task_form(db, InProcessBankApi(db), **fields)
    assert planned["transfer_tasks"][0]["transfer_task_id"]
    assert planned["transfer_tasks"][0]["form"]["phone_masked"] != "13900000002"
    duplicate = await change_task_form(db, InProcessBankApi(db), **fields)
    assert duplicate["session_version"] == planned["session_version"]
    fields.update(session_version=planned["session_version"], request_id=uuid4().hex,
                  amount_yuan="150", phone=None)
    modified = await change_task_form(db, InProcessBankApi(db), **fields)
    assert modified["transfer_tasks"][0]["task"]["confirmation_card"]["amount"] == 150
    closed = await cancel_chat_task(db, InProcessBankApi(db), user_id="U1",
                                    session_id=draft["session_id"], chat_task_id=task_id,
                                    session_version=modified["session_version"], request_id=uuid4().hex)
    assert closed["transfer_tasks"][0]["status"] == "CANCELLED"
    assert closed["transfer_tasks"][0]["task"]["outcome"] == "CANCELLED"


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


@pytest.mark.asyncio
async def test_single_draft_can_be_cancelled_without_focus_id(db):
    draft = await send(db, "转钱")
    assert "focus_task_id" not in draft
    cancelled = await send(db, "取消", draft)
    assert cancelled["transfer_tasks"][0]["status"] == "CANCELLED"
    assert "focus_task_id" not in cancelled


@pytest.mark.asyncio
async def test_pending_card_accepts_natural_language_field_reply(db):
    draft = await send(db, "转钱")
    task_id = draft["transfer_tasks"][0]["chat_task_id"]
    named = await send(db, "收款人是李四", draft)
    assert len(named["transfer_tasks"]) == 1
    assert named["transfer_tasks"][0]["form"]["recipient"] == "李四"
    assert "转账金额" in named["transfer_tasks"][0]["missing_fields"]


def test_transfer_task_schema_rejects_ratio_field():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        nova.ManageTransferTaskArguments.model_validate({"action": "create", "amount_ratio": "half"})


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
    cleared = await change_task_form(db, InProcessBankApi(db), user_id="U1",
                                     session_id=planned["session_id"], chat_task_id=target["chat_task_id"],
                                     session_version=planned["session_version"], request_id=uuid4().hex,
                                     recipient=target["form"]["recipient"], amount_yuan="100",
                                     phone=None, card=None, clear_phone=True, clear_card=False,
                                     payer_account_id=target["form"]["payer_account_id"], note="")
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
    selected = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="update", chat_task_id=task["chat_task_id"],
        candidate_id=choices[1]["candidate_id"]), context)
    assert selected["transfer_tasks"][0]["task"]["operation"]["to_account"] == "A4"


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
            raise AssertionError("manage_transfer_task must not launch extraction")

    monkeypatch.setattr(nova, "get_nlu", lambda: NoExtraction())
    context = ToolContext(
        "U1", db, PageContext(),
        original_message="按照最近一次转的钱数，从我第二张银行卡里，给李四手机号13900000002转钱",
        request_id=uuid4().hex, session_id="NOVA-DERIVED-TRANSFER",
        bank_api=InProcessBankApi(db),
    )
    result = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="create", recipient="李四", recipient_phone_ref=1,
        amount_fen=12345, payer_account_id="A4",
    ), context)
    task = result["transfer_tasks"][0]
    assert len(result["transfer_tasks"]) == 1
    assert task["amount_fen"] == 12345
    assert task["form"]["payer_account_id"] == "A4"
    assert task["task"]["phase"] == "WAITING_CONFIRMATION"


@pytest.mark.asyncio
async def test_manage_transfer_task_empty_draft_update_and_cancel(db, monkeypatch):
    class NoExtraction:
        mode = "model"

        async def extract_tasks(self, *_args, **_kwargs):
            raise AssertionError("manage_transfer_task must not launch extraction")

    monkeypatch.setattr(nova, "get_nlu", lambda: NoExtraction())
    context = ToolContext("U1", db, PageContext(), original_message="发起转账",
                          request_id=uuid4().hex, session_id="NOVA-STRUCTURED-EDIT",
                          bank_api=InProcessBankApi(db))
    draft = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(action="create"), context)
    task_id = draft["transfer_tasks"][0]["chat_task_id"]
    assert draft["transfer_tasks"][0]["form"]["recipient"] == ""
    assert draft["transfer_tasks"][0]["amount_fen"] is None
    updated = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="update", chat_task_id=task_id, recipient="李四", amount_fen=10000),
        replace(context, original_message="给李四转100元", request_id=uuid4().hex,
                session_version=draft["session_version"]))
    assert updated["transfer_tasks"][0]["recipient"] == "李四"
    assert updated["transfer_tasks"][0]["amount_fen"] == 10000
    cancelled = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="cancel", chat_task_id=task_id),
        replace(context, original_message="取消这笔", request_id=uuid4().hex,
                session_version=updated["session_version"]))
    assert cancelled["transfer_tasks"][0]["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_manage_transfer_task_scheduled_without_time_keeps_editable_draft(db):
    context = ToolContext(
        "U1", db, PageContext(), original_message="给李四定时转100元",
        request_id=uuid4().hex, session_id="NOVA-SCHEDULED-DRAFT",
        bank_api=InProcessBankApi(db),
    )
    result = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="create", recipient="李四", amount_fen=10000,
        execution_mode="scheduled",
    ), context)
    task = result["transfer_tasks"][0]
    assert task["form"]["execution_mode"] == "scheduled"
    assert task["form"]["scheduled_at"] is None
    assert "定时执行时间" in task["missing_fields"]
    assert task["task"] is None


@pytest.mark.asyncio
async def test_historical_recipient_is_completed_from_ledger(db, monkeypatch):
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
            raise AssertionError("manage_transfer_task must not launch extraction")

    monkeypatch.setattr(nova, "get_nlu", lambda: NoExtraction())
    context = ToolContext(
        "U1", db, PageContext(),
        original_message="再给李四转234.56元",
        request_id=uuid4().hex, session_id="NOVA-HISTORY-REFERENCE",
        bank_api=InProcessBankApi(db),
    )
    result = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="create", recipient="李四", amount_fen=23456,
    ), context)
    task = result["transfer_tasks"][0]
    assert task["recipient"] == "李四"
    assert task["amount_fen"] == 23456
    assert task["task"]["operation"]["to_account"] == "A2"
    assert task["task"]["phase"] == "WAITING_CONFIRMATION"


@pytest.mark.asyncio
async def test_saved_contact_autofill_respects_conflicting_phone(db):
    db.add(ContactORM(contact_id=uuid4().hex, user_id="U1", name="李四", nickname="房东",
                      phone="13900000002", account_number="2", phone_known=True,
                      card_known=False, bank="AI 模拟银行", transfer_count=0))
    await db.commit()
    bank = InProcessBankApi(db)
    good = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="create", recipient="房东", amount_fen=10000),
        ToolContext("U1", db, PageContext(), original_message="给房东转100元",
                    request_id=uuid4().hex, session_id="NOVA-CONTACT-AUTOFILL", bank_api=bank))
    assert good["transfer_tasks"][0]["task"]["operation"]["to_account"] == "A2"
    conflicting = await nova.manage_transfer_task(nova.ManageTransferTaskArguments(
        action="create", recipient="李四", recipient_phone="13900000003", amount_fen=10000),
        ToolContext("U1", db, PageContext(), original_message="给李四手机号13900000003转100元",
                    request_id=uuid4().hex, session_id="NOVA-CONTACT-CONFLICT", bank_api=bank))
    task = conflicting["transfer_tasks"][0]
    assert task["task"] is None
    assert "有效收款人" in "、".join(task["missing_fields"])


@pytest.mark.asyncio
async def test_vague_transfer_creates_visible_draft_and_confirmation_requests_missing_fields(db):
    draft = await send(db, "转钱")
    assert len(draft["transfer_tasks"]) == 1
    assert draft["transfer_tasks"][0]["transfer_task_id"] is None
    assert "收款人姓名" in draft["transfer_tasks"][0]["missing_fields"]
    assert "转账金额" in draft["transfer_tasks"][0]["missing_fields"]
    confirmation = await send(db, "确认", draft)
    assert "还是草稿" in confirmation["reply"]
    assert await db.scalar(select(func.count()).select_from(TransferTaskORM)) == 0


