"""自定义定时任务卡：让 NOVA 到某个时间再办理一件事，可为任务锁定活期资金。

数据源是 NovaSessionORM.state["scheduled_tasks"] 的条目：prefill（任务内容、执行日期与时间、锁定金额与账户）
和创建后的 task_id。本人在卡上改字段、点“保存”，与模型 manage_task_card 改字段、提交，都只走 apply_changes()。
开始执行、完成和取消任务只能由本人在卡片上点击。
"""
from __future__ import annotations

import hashlib
from copy import deepcopy
from datetime import date, datetime, time
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ....domain.time import utc_iso, utc_now
from ...audit.spans import audited
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "scheduled_tasks", "entry_id", "scheduled_tasks", "定时任务"
FIELD_LABELS = {"description": "任务内容", "run_date": "执行日期", "run_time": "执行时间",
                "lock_amount_fen": "锁定金额", "lock_account_id": "锁定账户"}
MAX_TASKS = 30

ClearableField = Literal["description", "run_date", "run_time", "lock_amount_fen", "lock_account_id"]


class ScheduledFieldValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    description: str | None = Field(default=None, min_length=1, max_length=2000, description=(
        "到时要让 NOVA 办理的事，用用户的意思完整表述，如“查询本月支出并帮我制定预算”"))
    run_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="执行日期 YYYY-MM-DD，按当前时间换算")
    run_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="执行时间 HH:MM（24小时制）")
    lock_amount_fen: int | None = Field(default=None, ge=1, le=2_000_000_000,
        description="用户要求为任务锁定的活期金额，整数分；没说就不填")
    lock_account_id: str | None = Field(default=None, min_length=1, max_length=64,
        description="锁定资金的账户：填卡片 options.lock_accounts 中的 option_id")

    @field_validator("run_date")
    @classmethod
    def valid_date(cls, value):
        if value is not None:
            date.fromisoformat(value)
        return value


class ScheduledChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    task_id: str | None = Field(default=None, min_length=1, max_length=40, description=(
        "仅新建时填写：要在聊天中显示的已有定时任务 ID（取自 list_scheduled_tasks），以便本人开始、完成或取消"))
    timezone: str | None = Field(default=None, max_length=80, description="解释执行时间的 IANA 时区，默认页面或北京时间")
    set: ScheduledFieldValues = Field(default_factory=ScheduledFieldValues, description="要写入卡片的字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=5, description="要清空的字段")
    submit: bool = Field(default=False, description=(
        "true 表示按卡上内容创建定时任务；有锁定金额时只准备草稿，由本人在卡片确认后锁定"))

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        if value is not None:
            try:
                ZoneInfo(value)
            except (ValueError, ZoneInfoNotFoundError):
                raise ValueError("请使用合法 IANA 时区") from None
        return value

    @model_validator(mode="after")
    def consistent(self):
        if set(self.set.model_dump(exclude_none=True)) & set(self.clear):
            raise ValueError("同一字段不能同时写入和清空")
        if self.task_id is not None and (self.set.model_dump(exclude_none=True) or self.clear or self.submit):
            raise ValueError("显示已有任务时不能同时填写或提交字段")
        return self

    def empty(self) -> bool:
        return (not self.set.model_dump(exclude_none=True) and not self.clear and not self.submit
                and self.timezone is None)


# --------------------------------------------------------------------------- 卡片视图

async def lock_accounts(db, user_id: str) -> list[dict]:
    """锁定账户下拉框的选项：本人活期（储蓄类）账户。"""
    from ...bank.transfer_service import transfer_payer_accounts
    return [item for item in await transfer_payer_accounts(db, subject_user_id=user_id)
            if item.get("account_type") in {"savings", "checking"}]


def _missing(entry: dict) -> list[str]:
    prefill = entry.get("prefill") or {}
    return [FIELD_LABELS[key] for key in ("description", "run_date", "run_time") if not prefill.get(key)]


def card_view(entry: dict, task: dict | None, accounts: list[dict]) -> dict:
    """卡上展示的全部内容：任务内容、执行时间、锁定金额与账户选项；创建后为任务状态与锁定资金情况。"""
    prefill = entry.get("prefill") or {}
    lock_account = prefill.get("lock_account_id") or (accounts[0]["account_id"] if len(accounts) == 1 else None)
    if entry.get("closed"):
        status = "CANCELLED"
    elif task is not None:
        status = task["status"]
    else:
        status = "DRAFT"
    lock = (task or {}).get("lock")
    return {
        "card_id": entry[ID], "card_type": "scheduled", "version": entry.get("card_version", 0), "status": status,
        "fields": {"description": prefill.get("description"), "run_date": prefill.get("run_date"),
                   "run_time": prefill.get("run_time"), "timezone": entry.get("timezone", "Asia/Shanghai"),
                   "lock_amount_fen": prefill.get("lock_amount_fen"), "lock_account_id": lock_account},
        "options": {"lock_accounts": [{"option_id": item["account_id"], "label": item["label"],
                                       "available_fen": item.get("available_fen"),
                                       "selected": item["account_id"] == lock_account} for item in accounts]},
        "missing_fields": [] if task else _missing(entry),
        "notice": entry.get("notice"),
        "task": {"task_id": task["task_id"], "description": task["description"], "status": task["status"],
                 "scheduled_at": utc_iso(task["scheduled_at"]) if isinstance(task["scheduled_at"], datetime)
                 else task["scheduled_at"],
                 "lock": {key: lock.get(key) for key in ("status", "amount_fen", "used_fen", "remaining_fen", "returned_fen")}
                 if lock else None} if task else None,
        "awaiting_user": [label for flag, label in (("can_start", "可由本人点击开始执行"), ("can_finish", "可由本人点击完成任务"),
                                                    ("can_cancel", "可由本人点击取消任务"))
                          if task and task.get(flag)],
        "editable": not entry.get("closed") and task is None,
        "cancellable": not entry.get("closed") and task is None,
        "agent_released": bool(entry.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

def _zone(cc: CardContext, changes: ScheduledChanges, entry: dict) -> str:
    if changes.timezone:
        return changes.timezone
    if entry.get("timezone"):
        return entry["timezone"]
    page = getattr(cc.page, "calendar", None) if cc.page is not None else None
    return page.timezone if page is not None and page.timezone else "Asia/Shanghai"


async def _validate(cc: CardContext, changes: ScheduledChanges) -> tuple[ScheduledChanges, list[str]]:
    """锁定账户须在卡片选项中。按字段降级：模型给出的账户不合格时只丢弃这一项；本人提交的直接拒绝。"""
    values = changes.set
    rejected: list[str] = []
    if values.lock_account_id is not None and values.lock_account_id not in {
            item["account_id"] for item in await lock_accounts(cc.db, cc.user_id)}:
        if cc.actor == "user":
            raise TaskCardError("锁定账户不在卡片的可选账户中", "LOCK_ACCOUNT_INVALID", 422)
        rejected.append("锁定账户")
        values = values.model_copy(update={"lock_account_id": None})
    return changes.model_copy(update={"set": values}), rejected


def _apply(entry: dict, changes: ScheduledChanges) -> None:
    prefill = dict(entry.get("prefill") or {})
    for key in changes.clear:
        prefill.pop(key, None)
    prefill.update(changes.set.model_dump(exclude_none=True))
    if "lock_amount_fen" not in prefill:
        prefill.pop("lock_account_id", None)
    entry["prefill"] = prefill
    entry["notice"] = None


async def _submit(cc: CardContext, entry: dict, row, state: dict) -> None:
    """按卡上内容创建任务；有锁定金额时立即锁定。业务拒绝（如余额不足）时任务不保存，卡片保留供调整。"""
    from ... import scheduled_tasks as tasks
    if cc.actor == 'agent' and entry.get('prefill', {}).get('lock_amount_fen'):
        raise TaskCardError('锁定资金须本人在任务卡核对并确认。', 'USER_CONFIRMATION_REQUIRED', 403)
    missing = _missing(entry)
    if missing:
        raise TaskCardError("保存定时任务前还需填写：" + "、".join(missing), "SCHEDULED_TASK_INCOMPLETE", 422)
    prefill = entry["prefill"]
    run_at = datetime.combine(date.fromisoformat(prefill["run_date"]), time.fromisoformat(prefill["run_time"]),
                              ZoneInfo(entry["timezone"]))
    if run_at <= utc_now():
        raise TaskCardError("执行时间必须晚于当前时间", "SCHEDULE_TIME_IN_PAST", 422)
    account = prefill.get("lock_account_id")
    if prefill.get("lock_amount_fen") and account is None:
        accounts = await lock_accounts(cc.db, cc.user_id)
        account = accounts[0]["account_id"] if len(accounts) == 1 else None
        if account is None:
            raise TaskCardError("请选择锁定资金的活期账户", "LOCK_ACCOUNT_REQUIRED", 422)
    try:
        # Bank creation may commit the hold. Flush the card's deterministic link in
        # that same transaction, so a crash cannot leave an unlinked funded task.
        task_id = 'SCT' + hashlib.sha256(f'{cc.user_id}:{cc.session_id}:{entry[ID]}'.encode()).hexdigest()[:32]
        entry['task_id'] = task_id
        row.state = deepcopy(state)
        view = await tasks.create_custom_task(
            cc.db, user_id=cc.user_id, description=prefill["description"], scheduled_at=run_at,
            lock_amount_fen=prefill.get("lock_amount_fen"), lock_account_id=account if prefill.get("lock_amount_fen") else None,
            task_id=task_id)
    except tasks.ScheduledTaskError as error:
        raise TaskCardError(error.message, getattr(error, "code", "SCHEDULED_TASK_REJECTED"), 422) from error
    entry["task_id"] = view["task_id"]


@audited("scheduled_tasks")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: ScheduledChanges) -> dict:
    """新建（card_id 为 None）或修改一张定时任务卡，submit=true 时按卡上内容创建任务。本人与模型都只走这里。"""
    from ... import scheduled_tasks as tasks
    cc = context
    payload = ["scheduled.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    state = copy_state(row)
    if card_id is None:
        entry = {ID: uuid4().hex, "origin_request_id": cc.request_id, "prefill": {}, "notice": None,
                 "task_id": None, "closed": False, "card_version": 0}
        entry["timezone"] = _zone(cc, changes, entry)
        if changes.task_id is not None:
            if await tasks.owned_view(cc.db, cc.user_id, changes.task_id) is None:
                raise TaskCardError("没有找到这个定时任务，请先查询定时任务列表。", "SCHEDULED_TASK_NOT_FOUND", 404)
            entry["task_id"] = changes.task_id
            state[GROUP] = [item for item in state.get(GROUP, []) if item.get("task_id") != changes.task_id]
        state[GROUP] = (list(state.get(GROUP, [])) + [entry])[-MAX_TASKS:]
        before = {}
    else:
        if changes.task_id is not None:
            raise TaskCardError("已有定时任务卡不能改为显示其他任务", "SCHEDULED_CARD_IMMUTABLE", 422)
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "SCHEDULED_CARD_NO_CHANGE", 422)
        entry = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, entry, expected_version)
        if entry.get("closed") or entry.get("task_id"):
            raise TaskCardError("定时任务已创建或卡片已结束；开始、完成或取消请本人在卡片上操作", "TASK_NOT_EDITABLE", 409)
        before = {**(entry.get("prefill") or {}), "timezone": entry.get("timezone")}
    changes, rejected = await _validate(cc, changes)
    _apply(entry, changes)
    entry["timezone"] = _zone(cc, changes, entry)
    after = {**entry["prefill"], "timezone": entry["timezone"]}
    changed = (["新建任务卡"] if card_id is None else []) + [
        label for key, label in {**FIELD_LABELS, "timezone": "时区"}.items() if before.get(key) != after.get(key)]
    if card_id is None and changes.task_id is None:
        changed = [item for item in changed if item != "时区"]
    submit = changes.submit and not (rejected and cc.actor == "agent")  # 有字段未能确认时不替用户创建
    if card_id is not None and not changed and not submit:
        result = await card_result(cc, row, VIEW_GROUP, ID, card_id, changed=[], rejected=rejected,
                                   error="SCHEDULED_CARD_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    # 先保存卡上字段，再创建任务：创建被业务拒绝（如余额不足）时字段仍保留在卡上，拒绝原因写入卡片提示。
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    extra = {}
    if submit:
        row = await load_session(cc)
        state = copy_state(row)
        entry = find_entry(state, GROUP, ID, entry[ID], LABEL)
        try:
            await _submit(cc, entry, row, state)
            changed.append("创建定时任务")
        except TaskCardError as error:
            await cc.db.rollback()
            row = await load_session(cc)
            state = copy_state(row)
            entry = find_entry(state, GROUP, ID, entry[ID], LABEL)
            entry["notice"] = error.message
            extra = {"submit_error": {"code": error.code, "message": error.message}}
        bump(entry)
        row.state = state
        await cc.db.commit()
    return await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=changed, rejected=rejected, **extra)


@audited("scheduled_tasks")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["scheduled.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, entry, expected_version)
    if entry.get("task_id"):
        raise TaskCardError("定时任务已创建；如需取消任务请本人在卡片上点击取消", "SCHEDULED_TASK_CREATED", 409)
    if entry.get("closed"):
        raise TaskCardError("这张定时任务卡已结束", "TASK_NOT_CANCELLABLE", 409)
    entry["closed"] = True
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    result = await card_result(cc, row, VIEW_GROUP, ID, card_id)
    result["card"] = card_view(entry, None, [])
    return result


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, VIEW_GROUP, ID, card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: ScheduledChanges) -> tuple[ScheduledChanges, list[str]]:
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    if result.get("error") == "SCHEDULED_CARD_NO_CHANGE":
        return "定时任务卡上已是这些内容，没有修改。"
    if card.get("status") == "CANCELLED":
        return "这张定时任务卡已取消。"
    task = card.get("task")
    if task:
        text = "定时任务已在卡片中显示" if "创建定时任务" not in result.get("changed", []) else "已创建定时任务"
        text += "；到执行时间后由本人在任务卡点击“开始执行”，NOVA 才会按任务内容办理。"
        if task.get("lock"):
            text += "锁定的资金在任务结束前不能被其他付款使用。"
    else:
        text = "已在聊天中打开定时任务卡，尚未创建"
        if result.get("submit_error"):
            text += "：" + result["submit_error"]["message"] + "，请调整后再保存"
        if card.get("missing_fields"):
            text += "；还需补充：" + "、".join(card["missing_fields"])
        text += "。"
    changed = [item for item in result.get("changed", []) if item not in {"新建任务卡", "创建定时任务"}]
    if changed:
        text = "已更新" + "、".join(changed) + "。" + text
    rejected = [*rejected, *result.get("rejected", [])]
    if rejected:
        text += "\n未能确认以下字段，未写入：" + "、".join(rejected) + "。"
    return text
