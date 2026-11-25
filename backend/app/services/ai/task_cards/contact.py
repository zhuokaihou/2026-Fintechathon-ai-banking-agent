"""联系人任务卡：新增联系人、修改备注、删除联系人。

数据源是 NovaSessionORM.state["contact_tasks"] 的条目。模型和本人都只通过 apply_changes() 填写卡片；
真正写入联系人（保存、改备注、删除）只在本人在卡上点击确认（confirm=true，actor="user"）时执行，
复用联系人页面同一套银行服务，姓名与号码须对应同一位可收款的银行用户。
卡上列出的可选联系人（options.contacts）与模型读到的完全一致；完整号码只存在服务端，视图只给脱敏值。
"""
from __future__ import annotations

import re
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from ...audit.spans import audited
from ...bank.phone import mask_phone
from ....domain.phone import PHONE
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "contact_tasks", "entry_id", "contact_tasks", "联系人"
MAX_TASKS = 30
ACTION_LABELS = {"add": "新增联系人", "rename": "修改备注", "delete": "删除联系人"}

ClearableField = Literal["name", "phone", "card_number", "nickname"]


class ContactFieldValues(BaseModel):
    """要写入联系人卡的字段；只填写本次要改的字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=64,
        description="add：联系人真实姓名（须与号码对应的银行户名一致）")
    phone: str | None = Field(default=None, min_length=1, max_length=20, description=(
        "add：完整11位手机号，只由本人在卡片上填写，NOVA 不接收也不填写号码"))
    card_number: str | None = Field(default=None, pattern=r"^\d{16}$", description=(
        "add：完整16位银行卡号，只由本人在卡片上填写，NOVA 不接收也不填写号码"))
    nickname: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "add：可选备注名；rename：新的备注名（要清除备注时改用 clear=[\"nickname\"]）"))
    target_name: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "rename/delete：按姓名或备注名筛选要操作的联系人，匹配项列在卡片 options.contacts 上；唯一匹配时自动选中"))
    contact_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "rename/delete：要操作的联系人，填 options.contacts 或联系人查询结果中的 contact_id"))


class ContactChanges(BaseModel):
    """对一张联系人卡的一次修改。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["add", "rename", "delete"] | None = Field(default=None, description=(
        "新建卡片时必填：add 新增联系人；rename 修改备注；delete 删除联系人。已有卡片不能改"))
    set: ContactFieldValues = Field(default_factory=ContactFieldValues, description="要写入卡片的字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=4, description=(
        "要清空的字段：name 姓名、phone 手机号、card_number 银行卡号、nickname 备注名（rename 卡清空表示把备注清除）"))
    select: list[str] = Field(default_factory=list, max_length=20, description=(
        "勾选 options.contacts 中的联系人（填 option_id）：rename 卡只能选一位（新选的替换旧的），delete 卡可多选"))
    deselect: list[str] = Field(default_factory=list, max_length=20, description="取消勾选 options.contacts 中的联系人")
    confirm: bool = Field(default=False, description=(
        "仅本人在卡片上点击“保存”或“确认删除”时为 true；NOVA 不能代为确认，模型不要填写"))

    def empty(self) -> bool:
        return (self.action is None and not self.set.model_dump(exclude_none=True) and not self.clear
                and not self.select and not self.deselect and not self.confirm)


# --------------------------------------------------------------------------- 卡片视图

async def contact_rows(db, user_id: str) -> list[dict]:
    from ....models.contact import ContactORM
    rows = (await db.scalars(select(ContactORM).where(ContactORM.user_id == user_id)
                             .order_by(ContactORM.name, ContactORM.contact_id))).all()
    return [{"contact_id": row.contact_id, "name": row.name, "nickname": row.nickname,
             "phone_masked": mask_phone(row.phone) if row.phone_known else None,
             "card_masked": f"**** **** **** {row.account_number[-4:]}" if row.card_known else None}
            for row in rows]


def _matches(entry: dict, rows: list[dict]) -> list[dict]:
    target = (entry.get("target_name") or "").strip().casefold()
    if not target:
        return rows
    return [row for row in rows if target in {row["name"].casefold(), (row["nickname"] or "").casefold()}]


def _choices(entry: dict, rows: list[dict]) -> list[dict]:
    """卡上可勾选的联系人：已勾选的始终保留；按名称筛选无匹配时列出全部联系人。"""
    matched = _matches(entry, rows)
    pool = matched if matched else rows
    selected = set(entry.get("selected") or [])
    return [row for row in rows if row in pool or row["contact_id"] in selected]


def _label(row: dict) -> str:
    numbers = [f"手机号 {row['phone_masked']}" if row["phone_masked"] else None,
               f"银行卡尾号 {row['card_masked'][-4:]}" if row["card_masked"] else None]
    head = f"{row['nickname']}（{row['name']}）" if row["nickname"] else row["name"]
    return " · ".join([head, *[item for item in numbers if item]])


def _status(entry: dict) -> str:
    if entry.get("closed"):
        return "CANCELLED"
    return "COMPLETED" if entry.get("result") else "DRAFT"


def _missing(entry: dict) -> list[str]:
    action, selected = entry["action"], entry.get("selected") or []
    if action == "add":
        return ([] if entry.get("name") else ["联系人姓名"]) + (
            [] if entry.get("phone") or entry.get("card_number") else ["手机号或银行卡号"])
    if action == "rename":
        return ([] if len(selected) == 1 else ["要修改备注的联系人"]) + (
            [] if entry.get("nickname") or entry.get("clear_nickname") else ["新的备注名（或选择清除备注）"])
    return [] if selected else ["要删除的联系人"]


def _notice(entry: dict, rows: list[dict]) -> str | None:
    target = entry.get("target_name")
    if target and entry["action"] != "add" and not _matches(entry, rows):
        return f"没有名为“{target}”的联系人，已列出全部联系人供选择。"
    nickname = entry.get("nickname")
    if nickname:
        selected = set(entry.get("selected") or [])
        others = [row for row in rows if row["nickname"] == nickname and row["contact_id"] not in selected]
        if others:
            return f"备注“{nickname}”已用于{'、'.join(row['name'] for row in others)}，转账时按备注找人会出现多位候选。"
    return None


def card_view(entry: dict, rows: list[dict]) -> dict:
    """卡上展示的全部内容：操作类型、填写的字段（号码脱敏）、可勾选的联系人与保存结果。"""
    status = _status(entry)
    open_card = status == "DRAFT"
    selected = set(entry.get("selected") or [])
    missing = _missing(entry) if open_card else []
    confirm_label = "确认删除" if entry["action"] == "delete" else "保存"
    return {
        "card_id": entry[ID], "card_type": "contact", "version": entry.get("card_version", 0), "status": status,
        "action": entry["action"], "action_label": ACTION_LABELS[entry["action"]],
        "fields": {"name": entry.get("name"),
                   "phone_masked": mask_phone(entry["phone"]) if entry.get("phone") else None,
                   "card_masked": f"**** **** **** {entry['card_number'][-4:]}" if entry.get("card_number") else None,
                   "nickname": entry.get("nickname"), "clear_nickname": bool(entry.get("clear_nickname")),
                   "target_name": entry.get("target_name"), "selected": sorted(selected)},
        "options": {"contacts": [{"option_id": row["contact_id"], "label": _label(row), "name": row["name"],
                                  "nickname": row["nickname"], "phone_masked": row["phone_masked"],
                                  "card_masked": row["card_masked"], "selected": row["contact_id"] in selected}
                                 for row in _choices(entry, rows)] if entry["action"] != "add" else []},
        "result": entry.get("result"),
        "notice": _notice(entry, rows) if open_card else None,
        "missing_fields": missing,
        "awaiting_user": [f"等待本人在卡片上核对后点击“{confirm_label}”"] if open_card and not missing else [],
        "confirm_label": confirm_label,
        "editable": open_card, "cancellable": open_card,
        "agent_released": bool(entry.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

def _apply_fields(cc: CardContext, entry: dict, changes: ContactChanges, rows: list[dict]) -> list[str]:
    """把修改写到条目上，返回改动项。不合格的选择：本人操作直接拒绝，模型操作只丢弃该项。"""
    values, action, rejected = changes.set, entry["action"], []
    known = {row["contact_id"] for row in rows}

    def fail(message: str, code: str, label: str):
        if cc.actor == "user":
            raise TaskCardError(message, code, 422)
        rejected.append(label)

    before = {key: entry.get(key) for key in ("name", "phone", "card_number", "nickname", "clear_nickname",
                                              "target_name", "selected")}
    if action == "add":
        if values.name is not None:
            entry["name"] = values.name.strip()
        if values.phone is not None:
            if not re.fullmatch(PHONE, values.phone):
                fail("请输入有效的手机号", "INVALID_PHONE", "手机号")
            else:
                entry["phone"] = re.sub(r"\D", "", values.phone)[-11:]
        if values.card_number is not None:
            entry["card_number"] = values.card_number
    elif any(value is not None for value in (values.name, values.phone, values.card_number)):
        fail("修改备注或删除联系人时不能填写姓名和号码", "CONTACT_FIELD_NOT_ALLOWED", "姓名或号码")
    if values.nickname is not None:
        if action == "delete":
            fail("删除联系人时不能填写备注", "CONTACT_FIELD_NOT_ALLOWED", "备注名")
        else:
            entry["nickname"], entry["clear_nickname"] = values.nickname.strip(), False
    for field in changes.clear:
        if field == "nickname":
            entry["nickname"] = None
            entry["clear_nickname"] = action == "rename"
        elif action == "add":
            entry[field] = None
    if action != "add":
        if values.target_name is not None:
            entry["target_name"] = values.target_name.strip()
        selected = list(entry.get("selected") or [])
        picks = [*changes.select, *([values.contact_id] if values.contact_id else [])]
        for option_id in picks:
            if option_id not in known:
                fail("所选联系人不存在或不属于本人", "CONTACT_NOT_FOUND", "联系人")
            elif action == "rename":
                selected = [option_id]
            elif option_id not in selected:
                selected.append(option_id)
        selected = [item for item in selected if item not in set(changes.deselect)]
        if not picks and values.target_name is not None:
            matched = _matches(entry, rows)
            if len(matched) == 1 and (action == "rename" or not selected):
                selected = [matched[0]["contact_id"]]
        entry["selected"] = [item for item in selected if item in known]
    names = {"name": "姓名", "phone": "手机号", "card_number": "银行卡号", "nickname": "备注名",
             "clear_nickname": "备注名", "target_name": "筛选名称", "selected": "勾选的联系人"}
    changed = list(dict.fromkeys(names[key] for key, value in before.items() if entry.get(key) != value))
    entry["_rejected"] = rejected
    return changed


async def _execute(cc: CardContext, entry: dict, rows: list[dict]) -> dict:
    """本人确认后真正写入联系人；复用联系人页面的银行服务，失败时卡片保持草稿并返回原因。"""
    from ...bank import contacts as contact_service
    from ...bank.transfer_service import BankError
    by_id = {row["contact_id"]: row for row in rows}
    try:
        if entry["action"] == "add":
            saved = await contact_service.create_contact(
                cc.user_id, entry.get("phone"), None, entry.get("nickname"), entry.get("card_number"),
                entry.get("name"))
            return {"done": "saved", "contacts": [{"contact_id": saved["contact_id"], "name": saved["name"],
                                                   "nickname": saved["nickname"]}]}
        targets = [by_id[item] for item in entry.get("selected") or [] if item in by_id]
        if len(targets) != len(entry.get("selected") or []):
            raise TaskCardError("勾选的联系人已不存在，请重新选择", "CONTACT_NOT_FOUND", 409)
        if entry["action"] == "rename":
            saved = await contact_service.rename_contact(cc.user_id, targets[0]["contact_id"],
                                                         None if entry.get("clear_nickname") else entry.get("nickname"))
            return {"done": "renamed", "contacts": [{"contact_id": saved["contact_id"], "name": saved["name"],
                                                     "nickname": saved["nickname"]}]}
        for row in targets:
            await contact_service.delete_contact(cc.user_id, row["contact_id"])
        return {"done": "deleted", "contacts": [{"contact_id": row["contact_id"], "name": row["name"],
                                                 "nickname": row["nickname"]} for row in targets]}
    except BankError as error:
        raise TaskCardError(error.message, error.code, error.status_code) from error


@audited("contacts")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: ContactChanges) -> dict:
    """新建（card_id 为 None）或修改一张联系人卡；confirm=true 只接受本人在卡上的点击，并在此执行写入。"""
    cc = context
    if changes.confirm and cc.actor != "user":
        raise TaskCardError("保存或删除联系人须本人在卡片上点击确认，NOVA 不能代为确认", "CONTACT_CONFIRM_BY_USER", 403)
    payload = ["contact.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    rows = await contact_rows(cc.db, cc.user_id)
    state = copy_state(row)
    entries = list(state.get(GROUP, []))
    created = False
    if card_id is None:
        if changes.action is None:
            raise TaskCardError("新建联系人卡须指定 action：add、rename 或 delete", "CONTACT_ACTION_REQUIRED", 422)
        entry = {ID: uuid4().hex, "origin_request_id": cc.request_id, "action": changes.action,
                 "selected": [], "closed": False, "card_version": 0}
        entries.append(entry)
        created = True
    else:
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "CONTACT_CARD_NO_CHANGE", 422)
        entry = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, entry, expected_version)
        if _status(entry) != "DRAFT":
            raise TaskCardError("这张联系人卡已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        if changes.action is not None and changes.action != entry["action"]:
            raise TaskCardError("已有联系人卡不能改变操作类型；请撤销后新建另一张卡", "CONTACT_ACTION_FIXED", 422)
    changed = (["新建任务卡"] if created else []) + _apply_fields(cc, entry, changes, rows)
    rejected = entry.pop("_rejected", [])
    if changes.confirm:
        missing = _missing(entry)
        if missing:
            raise TaskCardError("还需填写：" + "、".join(missing), "CONTACT_CARD_INCOMPLETE", 422)
        entry["result"] = await _execute(cc, entry, rows)
        entry.pop("phone", None)
        entry.pop("card_number", None)
        changed.append(ACTION_LABELS[entry["action"]] + "已完成")
        rows = await contact_rows(cc.db, cc.user_id)
    if not changed:
        result = await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=[], rejected=rejected,
                                   error="CONTACT_CARD_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    bump(entry)
    state[GROUP] = entries[-MAX_TASKS:]
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    return await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=changed, rejected=rejected)


@audited("contacts")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    """关闭任务卡；联系人本身不变。"""
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["contact.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, entry, expected_version)
    if _status(entry) != "DRAFT":
        raise TaskCardError("这张联系人卡已结束", "TASK_NOT_CANCELLABLE", 409)
    entry["closed"] = True
    entry.pop("phone", None)
    entry.pop("card_number", None)
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    result = await card_result(cc, row, VIEW_GROUP, ID, card_id)
    result["card"] = card_view(entry, await contact_rows(cc.db, cc.user_id))
    return result


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, VIEW_GROUP, ID, card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: ContactChanges) -> tuple[ContactChanges, list[str]]:
    """手机号、银行卡号只由本人在卡片上填写：模型即使提交了号码字段也整项丢弃，不写入卡片。"""
    values = changes.set
    rejected: list[str] = []
    if values.phone is not None or values.card_number is not None:
        rejected.append("联系人号码（须本人在卡片上填写）")
    grounded = values.model_copy(update={"phone": None, "card_number": None})
    return changes.model_copy(update={"set": grounded}), rejected


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    rejected = [*rejected, *result.get("rejected", [])]
    action = ACTION_LABELS.get(card.get("action"), "联系人")
    if result.get("error") == "CONTACT_CARD_NO_CHANGE":
        text = "联系人卡上已是这些内容，没有修改。"
    elif card.get("status") == "CANCELLED":
        text = f"{action}任务卡已关闭；联系人没有变化。"
    elif card.get("status") == "COMPLETED":
        names = "、".join(item["name"] for item in (card.get("result") or {}).get("contacts", []))
        text = f"本人已确认{action}：{names}。"
    else:
        text = f"已在聊天中打开{action}卡。"
        if card.get("missing_fields"):
            text += "还需：" + "、".join(card["missing_fields"]) + "。"
        else:
            text += f"请本人在卡片上核对后点击“{card.get('confirm_label', '保存')}”，NOVA 不能代为确认。"
        if card.get("notice"):
            text += card["notice"]
    if rejected:
        text += "\n未能确认以下内容，未写入：" + "、".join(rejected) + "。"
    return text


async def chat_contact_tasks(db, user_id: str, state: dict) -> list[dict]:
    """联系人任务卡的会话视图；card 是本人与 NOVA 共同读写的统一卡片视图。"""
    entries = [dict(item) for item in state.get(GROUP, []) if not item.get("closed")]
    rows = await contact_rows(db, user_id) if entries else []
    return [{ID: entry[ID], "origin_request_id": entry["origin_request_id"], "action": entry["action"],
             "status": _status(entry), "card": card_view(entry, rows)} for entry in entries]
