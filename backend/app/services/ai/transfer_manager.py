"""NOVA transfer skill: durable multi-task drafts backed by the existing transfer state machine."""
from ..audit.spans import audited
import hashlib
import json
import time
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.nova_task import NovaMessageReceiptORM, NovaSessionORM
from ...integrations.bank_api import BankApi, BankApiError
from ..bank.nova_transfer_facts import known_recipients as _known, card_matches as _card_match, historical_recipient, similar_recipients as _similar
from ..bank.transfer_cards import transfer_card_number
from ..bank.transfer_service import BankError, default_receiving_accounts, transfer_directory
from ..orchestration import TaskError, task_snapshot
from ..orchestration import cancel_task
from .nova_session_view import get_session as _get_session, view_session


class ManagerError(Exception):
    def __init__(self, message: str, code: str = "TRANSFER_TASK_ERROR", status_code: int = 409):
        self.message, self.code, self.status_code = message, code, status_code
        super().__init__(message)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _bank_request_id(prefix: str, request_id: str, suffix: str = "") -> str:
    """Keep bank operation IDs within the 64-character database limit."""
    value = f"{prefix}{request_id}{suffix}"
    return value if len(value) <= 64 else prefix + hashlib.sha256(value.encode()).hexdigest()[:64 - len(prefix)]


def _plan_time(slots: dict) -> datetime | None:
    raw = slots.get("scheduled_at") if slots.get("execution_mode") == "scheduled" else None
    return datetime.fromisoformat(raw) if raw else None


def _public_task(task: dict, snapshot: dict | None = None, payer_accounts: list[dict] | None = None) -> dict:
    # card 是统一任务卡视图，前端与模型都按它读写；其余字段供既有的任务摘要读取，同样只来自 slots。
    from .task_cards.transfer import card_view
    slots = task.get("slots", {})
    return {"chat_task_id": task["chat_task_id"], "status": task["status"],
            "card": card_view(task, snapshot, payer_accounts),
            "origin_request_id": task.get("origin_request_id"),
            "recipient": slots.get("recipient"), "amount_fen": slots.get("amount_fen"),
            "form": {"recipient": slots.get("recipient") or "",
                     "amount_yuan": str(Decimal(slots["amount_fen"]) / 100) if slots.get("amount_fen") else "",
                     "phone_masked": "••••" + slots["phone"][-4:] if slots.get("phone") else None,
                     "card_masked": "••••" + slots["card"][-4:] if slots.get("card") else None,
                     "payer_account_id": slots.get("from_account") or slots.get("payer") or "",
                     "note": slots.get("note") or "",
                     "execution_mode": slots.get("execution_mode") or "instant",
                     "scheduled_at": slots.get("scheduled_at") if slots.get("execution_mode") == "scheduled" else None},
            "missing_fields": task.get("missing_fields", []),
            "candidates": task.get("candidates", []),
            "transfer_task_id": task.get("transfer_task_id"), "task": snapshot}


async def transfer_tasks_view(db: AsyncSession, row: NovaSessionORM) -> list[dict]:
    """Refresh this conversation's transfer drafts from bank task snapshots."""
    from .task_cards.transfer import payer_accounts as list_payer_accounts
    state = row.state or {}
    transfer_tasks = []
    payers = await list_payer_accounts(db, row.user_id) if state.get("tasks") else []
    for task in state.get("tasks", []):
        snapshot = None
        if task.get("transfer_task_id"):
            snapshot = await task_snapshot(db, task["transfer_task_id"], row.user_id)
            if snapshot["phase"] == "FINISHED":
                task = {**task, "status": snapshot["outcome"]}
            else:
                task = {**task, "status": snapshot["phase"]}
        transfer_tasks.append(_public_task(task, snapshot, payers))
    return transfer_tasks


@audited("transfer")
async def cancel_chat_task(db: AsyncSession, bank: BankApi, *, user_id: str, session_id: str,
                           chat_task_id: str, session_version: int, request_id: str) -> dict:
    receipt_id = _digest([user_id, request_id])
    digest = _digest(["cancel", session_id, chat_task_id, session_version])
    receipt = await db.get(NovaMessageReceiptORM, receipt_id)
    if receipt:
        if receipt.payload_digest != digest:
            raise ManagerError("相同请求编号不能用于不同操作", "MESSAGE_ID_CONFLICT")
        return await _get_session(db, user_id, session_id)
    row = await db.get(NovaSessionORM, session_id)
    if row is None or row.user_id != user_id:
        raise ManagerError("聊天任务会话不存在", "SESSION_NOT_FOUND", 404)
    if row.version != session_version:
        raise ManagerError("会话已更新，请刷新后重试", "STALE_SESSION_VERSION")
    state = json.loads(json.dumps(row.state))
    target = next((item for item in state["tasks"] if item["chat_task_id"] == chat_task_id), None)
    if target is None:
        raise ManagerError("任务不存在", "TASK_NOT_FOUND", 404)
    if target.get("transfer_task_id"):
        current = await task_snapshot(db, target["transfer_task_id"], user_id)
        if "cancel" not in current["allowed_actions"]:
            raise ManagerError("当前任务无法取消", "TASK_NOT_CANCELLABLE", 409)
        result = await cancel_task(db, bank, task_id=current["task_id"], user_id=user_id,
                                   request_id=_bank_request_id("NOVA-CANCEL-", request_id), state_version=current["state_version"])
        if result["outcome"] != "CANCELLED":
            raise ManagerError("取消请求已提交，请稍后查看任务状态", "CANCEL_PENDING", 409)
    changed = await db.execute(update(NovaSessionORM).where(
        NovaSessionORM.session_id == session_id, NovaSessionORM.version == session_version
    ).values(version=session_version + 1))
    if changed.rowcount != 1:
        raise ManagerError("会话已更新，请刷新后重试", "STALE_SESSION_VERSION")
    target["status"] = "CANCELLED"
    target["missing_fields"] = []
    target["candidates"] = []
    target["card_version"] = target.get("card_version", 0) + 1
    row.state, row.version = state, session_version + 1
    db.add(NovaMessageReceiptORM(receipt_id=receipt_id, user_id=user_id,
                                 payload_digest=digest, response={"session_id": session_id}))
    await db.commit()
    return await view_session(db, row)


async def _resolve(db: AsyncSession, bank: BankApi, user_id: str, task: dict) -> None:
    slots = task["slots"]
    name, phone, card = slots.get("recipient"), slots.get("phone"), slots.get("card")
    missing = []
    schedule_missing = (["定时执行时间"] if slots.get("execution_mode") == "scheduled" and
                        not slots.get("scheduled_at") else [])
    task["candidates"] = []
    task["candidate_map"] = []
    if not name:
        missing.append("收款人姓名")
    if not slots.get("amount_fen"):
        missing.append("转账金额")
    if not name:
        task["missing_fields"], task["status"] = missing + schedule_missing, "COLLECTING"
        return
    history_recipient = None
    if slots.get("history_reference_tx_id") and slots.get("to_account"):
        recipient = await historical_recipient(db, user_id, slots["to_account"])
        if recipient is None:
            task["missing_fields"], task["status"] = (
                ["历史收款账户当前不可用"], "COLLECTING"
            )
            return
        slots["recipient"] = recipient.name
        name = recipient.name
        history_recipient = {
            "account_id": recipient.account_id,
            "recipient_name": recipient.name,
            "label": f"{recipient.name} · 账户尾号{transfer_card_number(recipient.account_id)[-4:]}",
        }
    known = await _known(db, user_id, name)
    verified_name = known[0]["name"] if len({item["name"] for item in known}) == 1 else name
    if not known and not phone and not card and history_recipient is None:
        similar = await _similar(db, user_id, name)
        if similar:
            # 语音可能把人名识别成同音字：列出读音相同的已知收款人供本人选择，不自动替换姓名。
            choices = []
            for item in similar:
                hints = ([f"手机号尾号{item['phone'][-4:]}"] if item["phone"] else []) + (
                    [f"银行卡尾号{item['card'][-4:]}"] if item["card"] else [])
                choices.append({"candidate_id": uuid4().hex, "label": f"可能是：{item['name']} · {' · '.join(hints)}",
                                "kind": "similar_recipient", "name": item["name"],
                                "phone": item["phone"], "card": item["card"]})
            task["candidate_map"] = choices
            task["candidate_expires_at"] = time.time() + 600
            task["candidates"] = [{key: choice[key] for key in ("candidate_id", "label", "kind")}
                                  for choice in choices]
            missing.append(f"确认收款人：联系人中没有“{name}”，可选择读音相同的联系人，或补充完整手机号或银行卡号")
        else:
            missing.append("完整手机号或完整银行卡号")
    if known and not phone and not card and slots.get("no_auto_recipient") and history_recipient is None:
        missing.append("完整手机号或完整银行卡号")
    elif known and not phone and not card and history_recipient is None:
        distinct = list({(item["phone"], item["card"], item["account_hint"]): item
                         for item in known}.values())
        if len(distinct) > 1:
            choices = []
            for index, item in enumerate(distinct, 1):
                if not item["phone"] and not item["card"]:
                    continue
                hints = ([f"手机号尾号{item['phone'][-4:]}"] if item["phone"] else []) + (
                    [f"银行卡尾号{item['card'][-4:]}"] if item["card"] else [])
                label = f"{index}. {item['name']} · {' · '.join(hints)}"
                choices.append({"candidate_id": uuid4().hex, "label": label,
                                "kind": "known_recipient", "phone": item["phone"],
                                "card": item["card"]})
            if choices:
                task["candidate_map"] = choices
                task["candidate_expires_at"] = time.time() + 600
                task["candidates"] = [{key: choice[key] for key in ("candidate_id", "label", "kind")}
                                      for choice in choices]
                missing.append("请选择同名收款人")
            else:
                missing.append("同名收款人的完整手机号或银行卡号")
        else:
            phone = known[0]["phone"]
            if phone:
                slots["phone"] = phone
                slots["phone_source"] = known[0]["source"]
            elif known[0]["card"]:
                card = known[0]["card"]
                slots["card"] = card
            else:
                missing.append("完整手机号或完整银行卡号")
    if missing:
        task["missing_fields"], task["status"] = missing + schedule_missing, "COLLECTING"
        return
    try:
        directory = await transfer_directory(db, subject_user_id=user_id,
                                              recipient_phone=phone, recipient_name=verified_name if phone else None) if phone else None
        recipients = (
            [history_recipient] if history_recipient is not None else
            directory["recipients"] if directory else
            await _card_match(db, user_id, card, verified_name)
        )
        if phone and card:
            card_ids = {row["account_id"] for row in await _card_match(db, user_id, card, verified_name)}
            recipients = [row for row in recipients if row["account_id"] in card_ids]
        elif phone and history_recipient is None:
            recipients = default_receiving_accounts(recipients)
        if not recipients:
            missing.append("有效收款人（请核对姓名与完整号码）")
        elif slots.get("to_account") in {row["account_id"] for row in recipients}:
            pass
        elif len(recipients) > 1:
            choices = [{"candidate_id": uuid4().hex, "label": row["label"],
                        "account_id": row["account_id"], "kind": "recipient"} for row in recipients]
            task["candidate_map"] = choices
            task["candidate_expires_at"] = time.time() + 600
            task["candidates"] = [{key: choice[key] for key in ("candidate_id", "label", "kind")}
                                  for choice in choices]
            missing.append("选择收款账户")
        else:
            slots["to_account"] = recipients[0]["account_id"]
        payers = directory["payers"] if directory else (await transfer_directory(
            db, subject_user_id=user_id, recipient_name=name))["payers"]
        payer = slots.get("payer")
        choices = [row for row in payers if not payer or payer == row["account_id"] or payer in row["label"]]
        if slots.get("from_account") in {row["account_id"] for row in payers}:
            pass
        elif not payer and payers:
            slots["from_account"] = payers[0]["account_id"]
        elif len(choices) == 1:
            slots["from_account"] = choices[0]["account_id"]
        else:
            missing.append("付款账户")
            task["candidate_map"] = task.get("candidate_map", []) + [
                {"candidate_id": uuid4().hex, "label": row["label"],
                 "account_id": row["account_id"], "kind": "payer"} for row in payers]
            task["candidates"] = [{key: choice[key] for key in ("candidate_id", "label", "kind")}
                                  for choice in task["candidate_map"]]
            task["candidate_expires_at"] = time.time() + 600
    except (BankError, BankApiError) as error:
        missing.append(error.message)
    missing.extend(schedule_missing)
    task["missing_fields"] = missing
    task["status"] = "NEEDS_SELECTION" if task["candidates"] else "COLLECTING" if missing else "READY_FOR_REVIEW"
