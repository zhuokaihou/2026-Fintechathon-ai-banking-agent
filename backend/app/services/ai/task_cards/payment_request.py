"""现有收款申请任务卡：取消本人发出的待处理申请，或支付、拒绝别人向本人发起的申请。

数据源是 NovaSessionORM.state["payment_request_tasks"] 的条目：action（cancel/respond）、payment_request_ids
（卡上列出的申请）、selected_ids（勾选的申请）、payer_account_id（支付时的付款账户）。
本人在卡上勾选、换付款账户，与模型 manage_task_card 勾选、换账户都只走 apply_changes()。
取消、支付、拒绝本身须本人在卡片上点击，走银行接口。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ...audit.spans import audited
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "payment_request_tasks", "entry_id", "payment_request_tasks", "收款申请"
MAX_TASKS = 50
ACTIONABLE = {"cancel": {"PENDING"}, "respond": {"PENDING", "ACCEPTED"}}


class PaymentRequestFilters(BaseModel):
    """新建卡片时筛选申请的条件；都不填时选中该方向全部可处理申请。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=100,
        description="对方姓名：cancel 时是付款人，respond 时是申请人")
    amount_fen: int | None = Field(default=None, ge=1, description="申请金额，整数分，精确匹配")
    created_from: datetime | None = Field(default=None, description="创建时间下界（含），须带时区的 ISO 8601")
    created_to: datetime | None = Field(default=None, description="创建时间上界（含），须带时区的 ISO 8601")
    payment_request_ids: list[str] | None = Field(default=None, max_length=50,
        description="已从 list_payment_requests 查询结果得到的申请 ID")

    @field_validator("created_from", "created_to", mode="before")
    @classmethod
    def parse_time(cls, value):
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("创建时间必须包含时区")
        return value

    @model_validator(mode="after")
    def valid_range(self):
        if self.created_from and self.created_to and self.created_from > self.created_to:
            raise ValueError("开始时间不能晚于结束时间")
        return self


class PaymentRequestFieldValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    payer_account_id: str | None = Field(default=None, min_length=1, max_length=64,
        description="respond 卡的付款账户：填卡片 options.payer_accounts 中的 option_id")


class PaymentRequestChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["cancel", "respond"] | None = Field(default=None, description=(
        "仅新建时必填：cancel 取消本人发出的待处理申请；respond 支付或拒绝别人向本人发起的申请"))
    filters: PaymentRequestFilters | None = Field(default=None, description="仅新建时：筛选要列在卡上的申请")
    set: PaymentRequestFieldValues = Field(default_factory=PaymentRequestFieldValues, description="要写入卡片的字段")
    select: list[str] = Field(default_factory=list, max_length=50, description=(
        "勾选申请：填 options.requests 中的 option_id；也可填同方向其他可处理申请的 ID，加入本卡"))
    deselect: list[str] = Field(default_factory=list, max_length=50, description="取消勾选 options.requests 中的申请")

    @model_validator(mode="after")
    def consistent(self):
        if set(self.select) & set(self.deselect):
            raise ValueError("同一申请不能同时勾选和取消勾选")
        return self

    def empty(self) -> bool:
        return (self.action is None and self.filters is None and not self.set.model_dump(exclude_none=True)
                and not self.select and not self.deselect)


# --------------------------------------------------------------------------- 卡片视图

def _created(item: dict) -> datetime:
    value = item["created_at"]
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    return value.astimezone(timezone.utc)


def _owned(item: dict, action: str, user_id: str) -> bool:
    return item["requester_user_id" if action == "cancel" else "payer_user_id"] == user_id


async def payer_accounts(db, user_id: str) -> list[dict]:
    from ...bank.transfer_service import transfer_payer_accounts
    return await transfer_payer_accounts(db, subject_user_id=user_id)


def card_view(entry: dict, requests: dict[str, dict], accounts: list[dict], user_id: str) -> dict:
    """卡上展示的全部内容：列出的申请及勾选状态、付款账户选项、可处理笔数。"""
    action = entry["action"]
    listed = [requests[key] for key in entry["payment_request_ids"]
              if key in requests and _owned(requests[key], action, user_id)]
    selected = set(entry.get("selected_ids", entry["payment_request_ids"]))
    actionable = [item for item in listed if item["status"] in ACTIONABLE[action]]
    payer = entry.get("payer_account_id") or next(
        (item["account_id"] for item in accounts if item.get("account_type") == "savings"),
        accounts[0]["account_id"] if accounts else None)
    if entry.get("closed"):
        status = "CANCELLED"
    elif listed and not actionable:
        status = "COMPLETED"
    else:
        status = "DRAFT"
    open_card = status == "DRAFT"
    options = {"requests": [{
        "option_id": item["payment_request_id"],
        "label": (f"向 {item['payer_name']} 收款" if action == "cancel" else f"{item['requester_name']} 向你收款"),
        "amount_fen": item["amount_fen"], "note": item.get("note"), "status": item["status"],
        "created_at": item["created_at"] if isinstance(item["created_at"], str) else item["created_at"].isoformat(),
        "actionable": item["status"] in ACTIONABLE[action], "selected": item["payment_request_id"] in selected,
    } for item in listed]}
    if action == "respond":
        options["payer_accounts"] = [{"option_id": item["account_id"], "label": item["label"],
                                      "account_type": item.get("account_type"), "available_fen": item.get("available_fen"),
                                      "selected": item["account_id"] == payer} for item in accounts]
    return {
        "card_id": entry[ID], "card_type": "payment_request", "version": entry.get("card_version", 0),
        "status": status,
        "fields": {"action": action, "selected_count": sum(1 for item in actionable
                                                           if item["payment_request_id"] in selected),
                   **({"payer_account_id": payer,
                       "payer_account_label": next((item["label"] for item in accounts if item["account_id"] == payer), None)}
                      if action == "respond" else {})},
        "options": options,
        "missing_fields": [],
        "awaiting_user": (["等待本人在卡片上取消选中的申请"] if action == "cancel" else
                          ["等待本人在卡片上逐笔支付或拒绝"]) if open_card and actionable else [],
        "editable": open_card, "cancellable": open_card,
        "agent_released": bool(entry.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

def _passes(item: dict, filters: PaymentRequestFilters, names: list[str]) -> bool:
    if filters.name and not any(name.strip().casefold() == filters.name.strip().casefold() for name in names):
        return False
    if filters.amount_fen is not None and item["amount_fen"] != filters.amount_fen:
        return False
    created = _created(item)
    if filters.created_from and created < filters.created_from.astimezone(timezone.utc):
        return False
    if filters.created_to and created > filters.created_to.astimezone(timezone.utc):
        return False
    return not filters.payment_request_ids or item["payment_request_id"] in filters.payment_request_ids


def _matching(items: list[dict], action: str, filters: PaymentRequestFilters | None, user_id: str) -> list[dict]:
    """本卡办理方向上可处理且符合筛选条件的申请。"""
    filters = filters or PaymentRequestFilters()
    return [item for item in items if _owned(item, action, user_id) and item["status"] in ACTIONABLE[action]
            and _passes(item, filters, [item["payer_name"] if action == "cancel" else item["requester_name"]])]


def _matching_any(items: list[dict], filters: PaymentRequestFilters, user_id: str) -> list[dict]:
    """只读查询：两个方向都可能，姓名按对方匹配。"""
    return [item for item in items if _passes(item, filters, [
        item["payer_name"] if item["requester_user_id"] == user_id else item["requester_name"]])]


async def _requests(user_id: str) -> dict[str, dict]:
    from ...bank import payment_request_service
    return {item["payment_request_id"]: item for item in await payment_request_service.list_payment_requests(user_id=user_id)}


@audited("payment_request")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: PaymentRequestChanges) -> dict:
    """新建（card_id 为 None）或修改一张收款申请卡。本人与模型都只走这里；取消、支付、拒绝不在这里执行。"""
    cc = context
    payload = ["payment_request.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    requests = await _requests(cc.user_id)
    accounts = await payer_accounts(cc.db, cc.user_id)
    state = copy_state(row)
    rejected: list[str] = []

    def fail(message: str, code: str, label: str, status: int = 422):
        if cc.actor == "user":
            raise TaskCardError(message, code, status)
        rejected.append(label)

    if card_id is None:
        if changes.action is None:
            raise TaskCardError("新建收款申请卡时须说明是取消本人发出的申请还是处理别人发来的申请", "PAYMENT_REQUEST_ACTION_REQUIRED", 422)
        matched = _matching(list(requests.values()), changes.action, changes.filters, cc.user_id)
        if not matched:
            raise TaskCardError("没有找到符合条件且可处理的收款申请；请核对姓名、金额、时间或申请状态。",
                                "PAYMENT_REQUEST_NOT_FOUND", 404)
        ids = [item["payment_request_id"] for item in matched]
        entry = {ID: uuid4().hex, "origin_request_id": cc.request_id, "action": changes.action,
                 "payment_request_ids": ids, "selected_ids": list(ids), "payer_account_id": None,
                 "closed": False, "card_version": 0}
        state[GROUP] = (list(state.get(GROUP) or []) + [entry])[-MAX_TASKS:]
        before = None
    else:
        if changes.action is not None or changes.filters is not None:
            raise TaskCardError("已有卡片不能更改办理类型或筛选条件；如需处理其他申请请勾选或新建卡片",
                                "PAYMENT_REQUEST_CARD_FIXED", 422)
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "PAYMENT_REQUEST_CARD_NO_CHANGE", 422)
        entry = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, entry, expected_version)
        if card_view(entry, requests, accounts, cc.user_id)["status"] != "DRAFT":
            raise TaskCardError("这张收款申请卡已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        entry.setdefault("selected_ids", list(entry["payment_request_ids"]))
        before = (list(entry["payment_request_ids"]), list(entry["selected_ids"]), entry.get("payer_account_id"))
    action = entry["action"]
    for key in changes.select:
        item = requests.get(key)
        if item is None or not _owned(item, action, cc.user_id):
            fail("所选申请不存在或不属于本卡的办理方向", "PAYMENT_REQUEST_NOT_FOUND", "申请", 404)
        elif item["status"] not in ACTIONABLE[action]:
            fail("所选申请当前不可处理", "PAYMENT_REQUEST_NOT_ACTIONABLE", "申请")
        else:
            if key not in entry["payment_request_ids"]:
                entry["payment_request_ids"].append(key)
            if key not in entry["selected_ids"]:
                entry["selected_ids"].append(key)
    for key in changes.deselect:
        if key not in entry["payment_request_ids"]:
            fail("要取消勾选的申请不在卡片上", "PAYMENT_REQUEST_NOT_FOUND", "申请", 404)
        elif key in entry["selected_ids"]:
            entry["selected_ids"].remove(key)
    if changes.set.payer_account_id is not None:
        if action != "respond":
            fail("只有支付别人发来的申请时才需要付款账户", "PAYER_ACCOUNT_NOT_APPLICABLE", "付款账户")
        elif changes.set.payer_account_id not in {item["account_id"] for item in accounts}:
            fail("付款账户不在卡片的可选付款账户中", "PAYER_ACCOUNT_INVALID", "付款账户")
        else:
            entry["payer_account_id"] = changes.set.payer_account_id
    if before is None:
        changed = ["新建任务卡"]
    else:
        changed = (["勾选的申请"] if (entry["payment_request_ids"], entry["selected_ids"]) != (before[0], before[1]) else []) + (
            ["付款账户"] if entry.get("payer_account_id") != before[2] else [])
    if not changed:
        result = await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=[], rejected=rejected,
                                   error="PAYMENT_REQUEST_CARD_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    return await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=changed, rejected=rejected)


@audited("payment_request")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    """关闭任务卡；卡上的申请不因此取消、支付或拒绝。"""
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["payment_request.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, entry, expected_version)
    if entry.get("closed"):
        raise TaskCardError("这张收款申请卡已关闭", "TASK_NOT_CANCELLABLE", 409)
    entry["closed"] = True
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    result = await card_result(cc, row, VIEW_GROUP, ID, card_id)
    result["card"] = card_view(entry, await _requests(cc.user_id), [], cc.user_id)
    return result


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, VIEW_GROUP, ID, card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: PaymentRequestChanges) -> tuple[PaymentRequestChanges, list[str]]:
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    rejected = [*rejected, *result.get("rejected", [])]
    fields = card.get("fields") or {}
    if result.get("error") == "PAYMENT_REQUEST_CARD_NO_CHANGE":
        text = "收款申请卡上已是这些内容，没有修改。"
    elif card.get("status") == "CANCELLED":
        text = "收款申请任务卡已关闭；卡上的申请没有被取消、支付或拒绝。"
    elif card.get("status") == "COMPLETED":
        text = "卡上的收款申请都已处理完毕。"
    else:
        lines = [f"{item['label']} {item['amount_fen'] / 100:.2f} 元" for item in card.get("options", {}).get("requests", [])
                 if item["actionable"] and item["selected"]]
        changed = [item for item in result.get("changed", []) if item != "新建任务卡"]
        head = ("已更新" + "、".join(changed) + "。卡上" if changed else
                "已在聊天中打开取消收款申请卡，" if fields.get("action") == "cancel" else "已在聊天中打开收到的收款申请卡，")
        text = head + (f"选中 {len(lines)} 笔：" + "；".join(lines) if lines else "目前没有选中的申请") + "。"
        if fields.get("action") == "respond" and fields.get("payer_account_label"):
            text += f"付款账户：{fields['payer_account_label']}。"
        text += "取消、支付或拒绝都需要本人在卡片上点击，NOVA 不能代为操作。"
    if rejected:
        text += "\n未能确认以下内容，未写入：" + "、".join(rejected) + "。"
    return text
