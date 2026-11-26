"""转账任务卡：统一任务卡层中的转账业务。

卡片的唯一数据源是 NovaSessionORM.state["tasks"] 中对应任务的 slots。
用户在卡片上修改（HTTP）与模型调用 manage_task_card 修改，都只经过本模块的 apply_changes()：
同一套字段语义、同一套校验、同一次收款人核对与银行计划同步。前端只按 card_view() 的结果渲染。

模型与用户的唯一区别在进入 apply_changes() 之前：模型给出的姓名、号码、备注要先经过
ground_agent_changes() 的依据核验（本轮原文或可信查询结果），不通过的字段单独丢弃。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from ....domain.time import utc_now
from ....models.nova_task import NovaMessageReceiptORM, NovaSessionORM
from ...bank.nova_transfer_facts import RECIPIENT_CHOICES, known_recipients
from ...audit.spans import audited
from ...orchestration import cancel_task, create_transfer_task, modify_task, task_snapshot
from ....domain.phone import PHONE
from ..scheduled_funding import fund_transfer_task
from .base import CardContext, TaskCardError

FINISHED = {"CANCELLED", "SUCCEEDED", "FAILED"}
MAX_CARDS_PER_SESSION = 30

ClearableField = Literal["recipient", "recipient_phone", "recipient_card", "amount",
                         "payer_account_id", "note", "scheduled_at"]


class TransferFieldValues(BaseModel):
    """要写入转账卡的字段；只填写本次要改的字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    recipient: str | None = Field(default=None, min_length=1, max_length=100,
        description="收款人户名或已保存的备注名")
    contact_id: str | None = Field(default=None, min_length=1, max_length=64,
        description='从本轮联系人查询的 contact_id 指定收款人；服务端读取姓名，无需复制联系人文本')
    recipient_phone: str | None = Field(default=None, min_length=1, max_length=32, description=(
        "收款人完整11位手机号：只由本人在卡片上填写，NOVA 不接收也不填写号码"))
    recipient_card: str | None = Field(default=None, pattern=r"^\d{16}$", description=(
        "收款人完整16位银行卡号：只由本人在卡片上填写，NOVA 不接收也不填写号码"))
    amount_fen: int | None = Field(default=None, ge=1, le=2_000_000_000,
        description="转账金额，人民币整数分；按余额比例时填 cash_share_percent，由服务端计算")
    cash_share_percent: str | None = Field(default=None, pattern=r'^\d{1,3}(?:\.\d{1,2})?$',
        description='可用现金的百分数，一半填50；与固定金额互斥')
    cash_share_quote: str | None = Field(default=None, min_length=1, max_length=100,
        description='用户要求按比例转账的逐字原文')
    payer_account_id: str | None = Field(default=None, min_length=1, max_length=64,
        description="付款账户：填卡片 options.payer_accounts 中对应账户的 option_id（用户按尾号、类型或“另一张卡”指代时从中选择）")
    note: str | None = Field(default=None, min_length=1, max_length=256, description="转账备注")
    execution_mode: Literal["instant", "scheduled"] | None = Field(default=None,
        description="instant 立即转账；scheduled 定时转账。新建省略时默认立即")
    scheduled_at: datetime | None = Field(default=None, description=(
        "定时执行时刻，带时区的 ISO 8601 时间，例如 2026-10-28T09:00:00+08:00；用户没给具体时间就留空"))

    @field_validator("scheduled_at")
    @classmethod
    def schedule_has_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("定时执行时间须包含时区")
        return value

    @model_validator(mode="after")
    def consistent(self):
        if self.cash_share_percent is not None and (self.amount_fen is not None or not self.cash_share_quote):
            raise ValueError('按比例转账须引用本轮原文，且不能同时提供固定金额')
        if self.cash_share_percent is None and self.cash_share_quote is not None:
            raise ValueError('比例原文须对应一个比例')
        if self.recipient_phone is not None and not re.fullmatch(PHONE, self.recipient_phone):
            raise ValueError("收款手机号格式不正确")
        if self.recipient_phone is not None and self.recipient_card is not None:
            raise ValueError("收款手机号和银行卡号只能填写一种")
        if self.execution_mode == "instant" and self.scheduled_at is not None:
            raise ValueError("立即转账不能填写定时执行时间")
        return self


class TransferChanges(BaseModel):
    """对一张转账卡的一次修改：写入字段、清空字段，或勾选卡上的一个候选项。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    set: TransferFieldValues = Field(default_factory=TransferFieldValues, description="要写入的字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=7, description=(
        "要清空的字段：recipient 收款人、recipient_phone 手机号、recipient_card 银行卡号、amount 金额、"
        "payer_account_id 付款账户（清空后自动选择）、note 备注、scheduled_at 定时时间"))
    select: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "勾选卡片 options.candidates 中的一个候选（填 option_id），用于同名收款人、读音相同的收款人、收款账户或付款账户的选择；"
        "只在用户明确选择时填写，且不与其他字段同时修改"))

    @model_validator(mode="after")
    def consistent(self):
        written = set(self.set.model_dump(exclude_none=True))
        cleared = set(self.clear)
        overlap = {"amount" if name == "amount_fen" else name for name in written} & cleared
        if overlap:
            raise ValueError("同一字段不能同时写入和清空")
        if self.select is not None and (written or cleared):
            raise ValueError("勾选候选时请单独提交，不要同时修改其他字段")
        return self

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True) and not self.clear and self.select is None


# --------------------------------------------------------------------------- 卡片视图

USER_ACTIONS = {"confirm": "等待本人在卡片上确认", "verify": "等待本人完成身份验证", "reconcile": "等待本人核对银行结果"}


def _bank_plan(snapshot: dict | None) -> dict | None:
    """卡片上展示给本人的银行计划信息（确认信息、状态提示、待本人操作），模型读到的是同一份。"""
    if snapshot is None:
        return None
    confirmation = snapshot.get("confirmation_card") or {}
    amount = confirmation.get("amount")
    return {
        "phase": snapshot["phase"], "outcome": snapshot["outcome"], "message": snapshot.get("message"),
        "scheduled_at": snapshot.get("scheduled_at"),
        "confirmation": {
            "recipient_name": confirmation.get("recipient_name"),
            "recipient_account_masked": (confirmation.get("recipient_card_masked")
                                         or confirmation.get("recipient_phone_masked")),
            "payer_card_masked": confirmation.get("payer_card_masked"),
            "amount_fen": int(round(float(amount) * 100)) if amount is not None else None,
            "note": confirmation.get("note"),
            "risk_level": confirmation.get("risk_level"),
        } if confirmation else None,
        "awaiting_user": [label for action, label in USER_ACTIONS.items()
                          if action in snapshot.get("allowed_actions", [])],
    }


def card_view(task: dict, snapshot: dict | None = None, payer_accounts: list[dict] | None = None) -> dict:
    """前端与模型共同读取的转账卡：卡片上能看到的字段、可选项和银行计划信息都在这里，号码只给尾号。

    payer_accounts 为本人可转账账户（银行目录），即卡片付款账户下拉框的全部选项。
    """
    slots = task.get("slots", {})
    status = task["status"]
    if snapshot is not None:
        status = snapshot["outcome"] if snapshot["phase"] == "FINISHED" else snapshot["phase"]
    finished = status in FINISHED
    allowed = snapshot["allowed_actions"] if snapshot is not None else None
    payer_id = slots.get("from_account") or slots.get("payer")
    payers = [{"option_id": item["account_id"], "label": item["label"], "account_type": item.get("account_type"),
               "available_fen": item.get("available_fen"), "selected": item["account_id"] == payer_id}
              for item in (payer_accounts or [])]
    return {
        "card_id": task["chat_task_id"],
        "card_type": "transfer",
        "version": task.get("card_version", 0),
        "status": status,
        "fields": {
            "recipient": slots.get("recipient"),
            "amount_fen": slots.get("amount_fen"),
            "recipient_phone_masked": "••••" + slots["phone"][-4:] if slots.get("phone") else None,
            "recipient_card_masked": "••••" + slots["card"][-4:] if slots.get("card") else None,
            "payer_account_id": payer_id,
            "payer_account_label": next((item["label"] for item in payers if item["selected"]), None),
            "note": slots.get("note"),
            "execution_mode": slots.get("execution_mode") or "instant",
            "scheduled_at": slots.get("scheduled_at") if slots.get("execution_mode") == "scheduled" else None,
        },
        "options": {
            "candidates": [{"option_id": item["candidate_id"], "label": item["label"], "kind": item["kind"]}
                           for item in task.get("candidates", [])],
            "payer_accounts": payers,
        },
        "missing_fields": task.get("missing_fields", []),
        "bank_plan": _bank_plan(snapshot),
        "editable": not finished and (allowed is None or "modify" in allowed),
        "cancellable": not finished and (allowed is None or "cancel" in allowed),
        "agent_released": bool(task.get("agent_released")),
    }


async def payer_accounts(db, user_id: str) -> list[dict]:
    """付款账户下拉框的选项：本人可作为付款方的全部账户（含信用卡）。写入时的付款账户校验使用同一份列表。"""
    from ...bank.transfer_service import transfer_payer_accounts
    return await transfer_payer_accounts(db, subject_user_id=user_id)


# --------------------------------------------------------------------------- 字段语义（用户与模型共用）

def apply_slot_changes(slots: dict, values: dict, clear: set[str]) -> None:
    """把一次修改写入 slots。values 为已核验的值（号码为完整原值），clear 为要清空的字段。"""
    old = dict(slots)
    recipient_changed = False
    if "recipient" in clear:
        slots.pop("recipient", None)
        recipient_changed = bool(old.get("recipient"))
    if values.get("recipient") is not None:
        slots["recipient"] = values["recipient"]
        recipient_changed = values["recipient"] != old.get("recipient")
    if recipient_changed:
        # 换了收款人，原来核对过的号码和账户都不再适用。
        for key in ("phone", "card", "to_account", "phone_source", "history_reference_tx_id", "no_auto_recipient"):
            slots.pop(key, None)
    if "recipient_phone" in clear:
        for key in ("phone", "phone_source", "to_account"):
            slots.pop(key, None)
        slots["no_auto_recipient"] = True
    if "recipient_card" in clear:
        for key in ("card", "to_account"):
            slots.pop(key, None)
        slots["no_auto_recipient"] = True
    if values.get("phone"):
        slots["phone"] = values["phone"]
        for key in ("card", "phone_source", "to_account", "no_auto_recipient"):
            slots.pop(key, None)
    if values.get("card"):
        slots["card"] = values["card"]
        for key in ("phone", "phone_source", "to_account", "no_auto_recipient"):
            slots.pop(key, None)
    if "amount" in clear:
        slots.pop("amount_fen", None)
        slots.pop("amount_source_tx_id", None)
    if values.get("amount_fen") is not None:
        slots["amount_fen"] = values["amount_fen"]
        slots.pop("amount_source_tx_id", None)
    if "payer_account_id" in clear:
        slots.pop("from_account", None)
        slots.pop("payer", None)
    if values.get("payer_account_id"):
        slots["from_account"] = slots["payer"] = values["payer_account_id"]
    if "note" in clear:
        slots["note"] = None
        slots["note_cleared"] = True
    if values.get("note") is not None:
        slots["note"] = values["note"]
        slots.pop("note_cleared", None)
    if values.get("execution_mode") is not None:
        slots["execution_mode"] = values["execution_mode"]
        if values["execution_mode"] == "instant":
            slots.pop("scheduled_at", None)
    if "scheduled_at" in clear:
        slots.pop("scheduled_at", None)
    if values.get("scheduled_at") is not None:
        slots["execution_mode"] = "scheduled"
        slots["scheduled_at"] = values["scheduled_at"]


def _scheduled_iso(value: datetime) -> str:
    if value.astimezone(timezone.utc) <= utc_now():
        raise TaskCardError("定时执行时间必须晚于当前时间", "SCHEDULE_TIME_IN_PAST", 422)
    return value.astimezone(timezone.utc).isoformat()


async def _business_values(cc: CardContext, values: TransferFieldValues) -> dict:
    """两种操作者共用的业务核验：时间、付款账户归属。号码引用已在此前解析为原值。"""
    result = {"recipient": values.recipient.strip() if values.recipient else None,
              "phone": values.recipient_phone, "card": values.recipient_card,
              "amount_fen": values.amount_fen, "payer_account_id": values.payer_account_id,
              "note": values.note.strip() if values.note else None,
              "execution_mode": values.execution_mode,
              "scheduled_at": _scheduled_iso(values.scheduled_at) if values.scheduled_at else None}
    if values.contact_id:
        from ...bank import contacts
        listed = await contacts.read_contact_shortcuts(cc.user_id)
        contact = next((item for item in listed['items'] if item['contact_id'] == values.contact_id), None)
        if contact is None:
            raise TaskCardError('联系人不在本人当前可选范围内', 'CONTACT_NOT_FOUND', 404)
        if result['recipient'] and result['recipient'] not in {contact['name'], contact.get('nickname')}:
            raise TaskCardError('联系人编号与姓名不一致', 'CONTACT_CHANGED', 409)
        result['recipient'] = contact['name']
    if result["recipient"] == "":
        raise TaskCardError("收款人不能为空，如需清空请使用 clear", "FORM_INVALID", 422)
    if values.payer_account_id is not None:
        # 与卡片 options.payer_accounts 同一份列表：用户能选的，模型也能选；列表外的一律拒绝。
        if values.payer_account_id not in {item["account_id"] for item in await payer_accounts(cc.db, cc.user_id)}:
            raise TaskCardError("付款账户不在卡片的可选付款账户中", "PAYER_ACCOUNT_INVALID", 422)
    return result


# --------------------------------------------------------------------------- 模型依据核验

async def ground_agent_changes(cc: CardContext, changes: TransferChanges) -> tuple[TransferChanges, list[str]]:
    """手机号、银行卡号只由本人在卡片上填写：模型即使提交了号码字段也整项丢弃，不写入卡片。"""
    values = changes.set
    rejected: list[str] = []
    if values.recipient_phone is not None or values.recipient_card is not None:
        rejected.append("收款号码（须本人在卡片上填写）")
    updates = {"recipient_phone": None, "recipient_card": None}
    if values.cash_share_percent is not None:
        percent = Decimal(values.cash_share_percent)
        accounts = await payer_accounts(cc.db, cc.user_id)
        account_id = values.payer_account_id or (accounts[0]['account_id'] if len(accounts) == 1 else None)
        account = next((item for item in accounts if item['account_id'] == account_id), {})
        available = account.get('available_fen')
        if (values.cash_share_quote not in (cc.original_message or '') or not 0 < percent <= 100
                or type(available) is not int or available <= 0):
            rejected.append('可用资金比例（请核对原文和付款账户）')
        else:
            amount = int(Decimal(available) * percent / 100)
            if 0 < amount <= 2_000_000_000:
                updates.update(amount_fen=amount, payer_account_id=account_id)
            else:
                rejected.append('按比例计算的金额')
        updates.update(cash_share_percent=None, cash_share_quote=None)
    grounded = values.model_copy(update=updates)
    return changes.model_copy(update={"set": grounded}), rejected


# --------------------------------------------------------------------------- 写入（唯一入口）

def _digest(value: object) -> str:
    from ..transfer_manager import _digest as digest
    return digest(value)


async def _load_session(cc: CardContext, *, create: bool) -> NovaSessionORM:
    row = (await cc.db.execute(select(NovaSessionORM).where(
        NovaSessionORM.session_id == cc.session_id).with_for_update())).scalar_one_or_none()
    if row is not None and row.user_id != cc.user_id:
        raise TaskCardError("聊天任务会话不存在", "SESSION_NOT_FOUND", 404)
    if row is None:
        if not create:
            raise TaskCardError("聊天任务会话不存在", "SESSION_NOT_FOUND", 404)
        row = NovaSessionORM(session_id=cc.session_id, user_id=cc.user_id, version=0, state={"tasks": []})
        cc.db.add(row)
        await cc.db.flush()
    return row


async def _snapshot(cc: CardContext, task: dict) -> dict | None:
    return await task_snapshot(cc.db, task["transfer_task_id"], cc.user_id) if task.get("transfer_task_id") else None


def _target(state: dict, card_id: str) -> dict:
    task = next((item for item in state.get("tasks", []) if item["chat_task_id"] == card_id), None)
    if task is None:
        raise TaskCardError("指定的转账任务卡不存在或不属于当前会话", "TRANSFER_TASK_NOT_FOUND", 404)
    return task


async def _check_editable(cc: CardContext, task: dict, expected_version: int | None, action: str) -> dict | None:
    if task["status"] in FINISHED:
        raise TaskCardError("这张转账任务卡已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
    if cc.actor == "agent" and task.get("agent_released"):
        raise TaskCardError("这张转账任务卡已转交本人办理，NOVA 不能再修改", "TASK_RELEASED", 409)
    if expected_version is not None and expected_version != task.get("card_version", 0):
        raise TaskCardError("任务卡已被更新，请按最新内容核对后再修改", "STALE_CARD_VERSION", 409)
    snapshot = await _snapshot(cc, task)
    if snapshot is not None:
        if cc.actor == 'agent' and snapshot['phase'] != 'WAITING_CONFIRMATION':
            raise TaskCardError('请本人在原转账任务卡中修改或取消并重新核对。', 'USER_CONFIRMATION_REQUIRED', 409)
        if snapshot["phase"] == "FINISHED":
            raise TaskCardError("这笔转账已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        if action not in snapshot["allowed_actions"]:
            raise TaskCardError("当前转账计划不能" + ("修改" if action == "modify" else "取消"),
                                "TASK_NOT_EDITABLE" if action == "modify" else "TASK_NOT_CANCELLABLE", 409)
    return snapshot


def _select_candidate(task: dict, option_id: str) -> dict:
    choice = next((item for item in task.get("candidate_map", []) if item["candidate_id"] == option_id), None)
    if choice is None or task.get("candidate_expires_at", 0) < time.time():
        raise TaskCardError("候选已过期或不在当前任务卡上，请按卡片上的最新候选选择", "STALE_CANDIDATE", 409)
    slots = task["slots"]
    if choice["kind"] in RECIPIENT_CHOICES:
        if choice["kind"] == "similar_recipient":
            # 本人选中读音相同的联系人：收款人改成该联系人的写法。
            slots["recipient"] = choice["name"]
            slots.pop("to_account", None)
        if choice["card"]:
            slots["card"] = choice["card"]
            slots.pop("phone", None)
        else:
            slots["phone"] = choice["phone"]
            slots.pop("card", None)
    else:
        slots["to_account" if choice["kind"] == "recipient" else "from_account"] = choice["account_id"]
        task["selected_account"] = choice["account_id"]
    return choice


async def _sync_bank_plan(cc: CardContext, task: dict, choice: dict | None) -> None:
    """核对收款人后，让银行转账计划与卡片一致：缺字段则撤销旧计划，齐全则新建或修改计划。"""
    from ..transfer_manager import _bank_request_id, _plan_time, _resolve
    slots = task["slots"]
    await _resolve(cc.db, cc.bank, cc.user_id, task)
    if choice is not None and choice["kind"] not in RECIPIENT_CHOICES:
        chosen = "to_account" if choice["kind"] == "recipient" else "from_account"
        slots[chosen] = choice["account_id"]
        task["missing_fields"] = [field for field in task["missing_fields"]
                                  if field != ("选择收款账户" if choice["kind"] == "recipient" else "付款账户")]
        if not task["missing_fields"]:
            task["status"] = "READY_FOR_REVIEW"
    if task["missing_fields"] and task.get("transfer_task_id"):
        current = await task_snapshot(cc.db, task["transfer_task_id"], cc.user_id)
        await cancel_task(cc.db, cc.bank, task_id=current["task_id"], user_id=cc.user_id,
                          request_id=_bank_request_id("NOVA-CANCEL-", cc.request_id),
                          state_version=current["state_version"])
        task.pop("transfer_task_id", None)
    if not task["missing_fields"] and slots.get("to_account") and slots.get("from_account"):
        operation_id = _bank_request_id("NOVA-CARD-", cc.request_id)
        params = dict(user_id=cc.user_id, request_id=operation_id, operation_id=operation_id,
                      from_account=slots["from_account"], to_account=slots["to_account"],
                      amount=Decimal(slots["amount_fen"]) / 100, note=slots.get("note"),
                      note_source=("manual" if slots.get("note") else
                                   "cleared" if slots.get("note_cleared") else "automatic"),
                      recipient_phone=slots.get("phone"), scheduled_at=_plan_time(slots), commit=False)
        if task.get("transfer_task_id"):
            current = await task_snapshot(cc.db, task["transfer_task_id"], cc.user_id)
            planned = await modify_task(cc.db, cc.bank, task_id=current["task_id"],
                                        state_version=current["state_version"], **params)
        else:
            planned = await create_transfer_task(cc.db, cc.bank, recipient_card_number=slots.get("card"), **params)
        task["transfer_task_id"] = planned["task_id"]
        await fund_transfer_task(cc.db, cc.user_id, cc.session_id, planned["task_id"])
        task["status"] = planned["phase"]


FIELD_LABELS = {"recipient": "收款人", "phone": "收款手机号", "card": "收款银行卡号", "amount_fen": "金额",
                "from_account": "付款账户", "note": "备注", "execution_mode": "执行方式", "scheduled_at": "定时执行时间",
                "to_account": "收款账户"}


def _changed_labels(before: dict, after: dict) -> list[str]:
    return [label for key, label in FIELD_LABELS.items() if before.get(key) != after.get(key)]


async def _receipt(cc: CardContext, payload: list) -> tuple[str, str, NovaMessageReceiptORM | None]:
    """同一请求编号重放同一操作时返回原结果；同一轮内对不同卡片的不同操作互不冲突。"""
    digest = _digest(payload)
    receipt_id = _digest([cc.user_id, cc.request_id, digest])
    return receipt_id, digest, await cc.db.get(NovaMessageReceiptORM, receipt_id)


async def _result(cc: CardContext, row: NovaSessionORM, card_id: str, **extra) -> dict:
    from ..nova_session_view import view_session
    view = await view_session(cc.db, row)
    card = next((item["card"] for item in view["transfer_tasks"] if item["chat_task_id"] == card_id), None)
    return {**extra, "card_id": card_id, "card": card, **view}


@audited("transfer")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: TransferChanges) -> dict:
    """新建（card_id 为 None）或修改一张转账卡。用户与模型都只走这里。"""
    cc = context
    create = card_id is None
    payload = ["transfer.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, digest, receipt = await _receipt(cc, payload)
    if receipt:
        row = await cc.db.get(NovaSessionORM, cc.session_id)
        return await _result(cc, row, receipt.response["card_id"], changed=receipt.response.get("changed", []),
                             replayed=True)
    if not create and changes.empty():
        raise TaskCardError("没有提供要修改的字段", "TRANSFER_CARD_NO_CHANGE", 422)
    values = await _business_values(cc, changes.set)
    row = await _load_session(cc, create=create)
    state = json.loads(json.dumps(row.state or {}))
    tasks = state.setdefault("tasks", [])
    if create:
        if len(tasks) >= MAX_CARDS_PER_SESSION:
            raise TaskCardError("当前会话任务已满，请新建聊天窗口", "SESSION_TASK_LIMIT", 409)
        task = {"chat_task_id": uuid4().hex, "origin_request_id": cc.request_id, "status": "COLLECTING",
                "slots": {"execution_mode": "instant"}, "missing_fields": [], "candidates": [], "card_version": 0}
        tasks.append(task)
    else:
        task = _target(state, card_id)
        await _check_editable(cc, task, expected_version, "modify")
    slots = task["slots"]
    before = dict(slots)
    choice = _select_candidate(task, changes.select) if changes.select else None
    apply_slot_changes(slots, values, set(changes.clear))
    if not create and choice is None and slots == before:
        # 内容已与卡上一致：没有实际变化，不能回复“已更新”。结果取完后立即释放行锁。
        result = await _result(cc, row, task["chat_task_id"], changed=[], error="TRANSFER_CARD_NO_CHANGE",
                               message="卡片上已是这些内容，没有需要修改的字段。")
        await cc.db.rollback()
        return result
    await _sync_bank_plan(cc, task, choice)
    task["card_version"] = task.get("card_version", 0) + 1
    changed = (["新建任务卡"] if create else []) + _changed_labels(before, slots)
    row.state, row.version = state, row.version + 1
    cc.db.add(NovaMessageReceiptORM(receipt_id=receipt_id, user_id=cc.user_id, payload_digest=digest,
                                    response={"session_id": cc.session_id, "card_id": task["chat_task_id"],
                                              "changed": changed}))
    await cc.db.commit()
    return await _result(cc, row, task["chat_task_id"], changed=changed)


@audited("transfer")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    from ..transfer_manager import _bank_request_id
    cc = context
    payload = ["transfer.cancel", cc.session_id, card_id, expected_version]
    receipt_id, digest, receipt = await _receipt(cc, payload)
    row = await _load_session(cc, create=False)
    if receipt:
        return await _result(cc, row, card_id, replayed=True)
    state = json.loads(json.dumps(row.state or {}))
    task = _target(state, card_id)
    snapshot = await _check_editable(cc, task, expected_version, "cancel")
    if snapshot is not None:
        result = await cancel_task(cc.db, cc.bank, task_id=snapshot["task_id"], user_id=cc.user_id,
                                   request_id=_bank_request_id("NOVA-CANCEL-", cc.request_id),
                                   state_version=snapshot["state_version"])
        if result["outcome"] != "CANCELLED":
            raise TaskCardError("取消请求已提交，请稍后查看任务状态", "CANCEL_PENDING", 409)
    task.update(status="CANCELLED", missing_fields=[], candidates=[], candidate_map=[],
                card_version=task.get("card_version", 0) + 1)
    row.state, row.version = state, row.version + 1
    cc.db.add(NovaMessageReceiptORM(receipt_id=receipt_id, user_id=cc.user_id, payload_digest=digest,
                                    response={"session_id": cc.session_id, "card_id": card_id}))
    await cc.db.commit()
    return await _result(cc, row, card_id)


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    from ..nova_session_view import get_session
    try:
        view = await get_session(cc.db, cc.user_id, cc.session_id)
    except Exception as error:
        if getattr(error, "code", None) == "SESSION_NOT_FOUND":
            return {"cards": []}
        raise
    cards = [item["card"] for item in view["transfer_tasks"]]
    if card_id is None:
        return {"cards": [card for card in cards if card["status"] not in FINISHED]}
    card = next((card for card in cards if card["card_id"] == card_id), None)
    if card is None:
        raise TaskCardError("指定的转账任务卡不存在或不属于当前会话", "TRANSFER_TASK_NOT_FOUND", 404)
    return {"card": card}


def reply(result: dict, rejected: list[str]) -> str:
    """回复只由实际写入结果生成。"""
    card = result.get("card") or {}
    if result.get("error") == "TRANSFER_CARD_NO_CHANGE":
        text = "转账任务卡上已是这些内容，没有修改。"
    elif card.get("status") == "CANCELLED":
        text = "这笔转账任务已取消。"
    elif card.get("missing_fields"):
        text = "转账任务卡请补充或选择：" + "、".join(card["missing_fields"])
        candidates = card.get("options", {}).get("candidates", [])
        if candidates:
            text += "。可选：" + "；".join(item["label"] for item in candidates) + "。可在卡片上勾选，或在对话中说明选择哪一个"
        text += "。"
    else:
        text = "转账已生成待确认计划，请在任务卡上核对后由本人确认。"
    changed = [item for item in result.get("changed", []) if item != "新建任务卡"]
    if changed and not result.get("error"):
        text = "已更新" + "、".join(changed) + "。" + text
    if rejected:
        text += "\n未能确认以下字段，未写入：" + "、".join(rejected) + "。"
    return text
