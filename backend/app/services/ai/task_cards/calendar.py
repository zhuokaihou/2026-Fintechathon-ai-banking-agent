"""日历任务卡：添加、修改或删除本人日程。

数据源是 NovaSessionORM.state["calendar_tasks"] 中 kind="mutation" 的条目：changes 是卡上的日程字段，
targets 是要修改或删除的现有日程。本人在卡上改字段与模型 manage_task_card 改字段都只走 apply_changes()；
真正执行（写入日历）只能由本人在卡片上确认，确认时只读取卡上已保存的字段。
"""
from __future__ import annotations

from datetime import date, time
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ...audit.spans import audited
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "calendar_tasks", "entry_id", "calendar_tasks", "日程"
FIELDS = ("title", "start_date", "start_time", "end_date", "end_time", "location", "description")
FIELD_LABELS = {"title": "事件名称", "start_date": "开始日期", "start_time": "开始时间", "end_date": "结束日期",
                "end_time": "结束时间", "location": "地点", "description": "备注"}
ACTION_LABELS = {"add": "添加", "modify": "修改", "delete": "删除"}
MAX_TASKS = 30

ClearableField = Literal["title", "start_date", "start_time", "end_date", "end_time", "location", "description"]


def _valid_date(value):
    if value is not None:
        date.fromisoformat(value)
    return value


def _valid_time(value):
    if value is not None:
        time.fromisoformat(value)
        if len(value) != 5:
            raise ValueError("时间须为 HH:MM")
    return value


class CalendarFieldValues(BaseModel):
    """卡上的日程字段。添加时是新日程的内容；修改时只填要改成的新值。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    title: str | None = Field(default=None, min_length=1, max_length=200, description="事件名称，概括用户要安排的事")
    start_date: str | None = Field(default=None, description="开始日期 YYYY-MM-DD，按当前时间换算")
    start_time: str | None = Field(default=None, description="开始时间 HH:MM（24小时制）")
    end_date: str | None = Field(default=None, description="结束日期 YYYY-MM-DD")
    end_time: str | None = Field(default=None, description="结束时间 HH:MM；省略表示时间点或保留原持续时间")
    location: str | None = Field(default=None, min_length=1, max_length=500, description="地点")
    description: str | None = Field(default=None, min_length=1, max_length=2000, description="备注")

    @field_validator("start_date", "end_date")
    @classmethod
    def valid_date(cls, value):
        return _valid_date(value)

    @field_validator("start_time", "end_time")
    @classmethod
    def valid_time(cls, value):
        return _valid_time(value)


class CalendarTargets(BaseModel):
    """新建修改或删除卡时，用来筛选现有日程的条件；所有匹配项会一起列在卡上。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    match_title: str | None = Field(default=None, max_length=200, description="按现有事件名称筛选，可为部分名称")
    match_date: str | None = Field(default=None, description="按发生日期筛选 YYYY-MM-DD")
    match_time: str | None = Field(default=None, description="按开始时间筛选 HH:MM")
    match_date_from: str | None = Field(default=None, description="发生日期范围起始日（含）")
    match_date_to: str | None = Field(default=None, description="发生日期范围结束日（含）")
    match_time_from: str | None = Field(default=None, description="开始时间范围起始（含）")
    match_time_to: str | None = Field(default=None, description="开始时间范围结束（含）")
    event_ids: list[str] | None = Field(default=None, max_length=50, description="已有事件内部 ID")

    @field_validator("match_date", "match_date_from", "match_date_to")
    @classmethod
    def valid_date(cls, value):
        return _valid_date(value)

    @field_validator("match_time", "match_time_from", "match_time_to")
    @classmethod
    def valid_time(cls, value):
        return _valid_time(value)


class CalendarChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["add", "modify", "delete"] | None = Field(default=None, description=(
        "仅新建时填写：add 添加日程，modify 修改现有日程，delete 删除现有日程"))
    targets: CalendarTargets | None = Field(default=None, description="仅新建 modify/delete 卡时填写：要处理的现有日程筛选条件")
    timezone: str | None = Field(default=None, max_length=80, description="解释日期和时间的 IANA 时区，默认页面或北京时间")
    set: CalendarFieldValues = Field(default_factory=CalendarFieldValues, description="要写入卡片的日程字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=7, description="要从卡片上清空的字段")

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
        return self

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True) and not self.clear and self.timezone is None


# --------------------------------------------------------------------------- 卡片视图

def _status(entry: dict) -> str:
    if entry.get("closed"):
        return "CANCELLED"
    return entry.get("status", "PENDING")


def missing(entry: dict) -> list[str]:
    if entry.get("action") != "add":
        return []
    values = entry.get("changes") or {}
    return [FIELD_LABELS[key] for key in ("title", "start_date", "start_time") if not values.get(key)]


def card_view(entry: dict) -> dict:
    """卡上展示的全部内容：操作、日程字段、要处理的现有日程、缺失项和执行结果。"""
    status = _status(entry)
    pending = status == "PENDING"
    values = entry.get("changes") or {}
    return {
        "card_id": entry[ID], "card_type": "calendar", "version": entry.get("card_version", 0), "status": status,
        "fields": {"action": entry.get("action"), "timezone": entry.get("timezone"),
                   **{key: values.get(key) for key in FIELDS}},
        "options": {"targets": entry.get("targets", [])},
        "missing_fields": missing(entry),
        "result": entry.get("result"),
        "editable": pending and entry.get("action") != "delete",
        "cancellable": pending,
        "agent_released": bool(entry.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

def _zone(cc: CardContext, changes: CalendarChanges, entry: dict | None = None) -> str:
    if changes.timezone:
        return changes.timezone
    if entry is not None:
        return entry["timezone"]
    page = getattr(cc.page, "calendar", None) if cc.page is not None else None
    return page.timezone if page is not None and page.timezone else "Asia/Shanghai"


def _apply_fields(entry: dict, changes: CalendarChanges) -> None:
    values = dict(entry.get("changes") or {})
    for key in changes.clear:
        values.pop(key, None)
    values.update(changes.set.model_dump(exclude_none=True))
    if values.get("title") is not None and not values["title"].strip():
        raise TaskCardError("事件名称不能为空", "CALENDAR_MISSING_TITLE", 422)
    entry["changes"] = values


async def _create(cc: CardContext, changes: CalendarChanges, state: dict) -> dict:
    from ..calendar_mutation import _matches, _snapshot, _target
    if changes.action is None:
        raise TaskCardError("新建日程卡时请说明是添加、修改还是删除", "CALENDAR_ACTION_REQUIRED", 422)
    zone = _zone(cc, changes)
    filters = changes.targets.model_dump(exclude_none=True) if changes.targets else {}
    if changes.action == "add" and filters:
        raise TaskCardError("添加日程不需要筛选现有日程", "CALENDAR_INVALID_FILTER", 422)
    if changes.action != "add" and not filters:
        raise TaskCardError("修改或删除日程时，请至少指定名称、日期、时间或事件 ID", "MISSING_FILTER", 422)
    if changes.action == "delete" and (changes.set.model_dump(exclude_none=True) or changes.clear):
        raise TaskCardError("删除日程不需要填写日程字段", "CALENDAR_INVALID_CHANGES", 422)
    rows = [] if changes.action == "add" else await _matches(cc.db, cc.user_id, filters, zone)
    if changes.action != "add" and not rows:
        raise TaskCardError("没有找到符合筛选条件的日程", "NO_MATCHES", 404)
    if changes.action == "modify" and any(row.ics_text for row in rows):
        raise TaskCardError("导入或重复日程暂不能修改；可删除整个系列后重新添加", "IMPORTED_EVENT_NOT_EDITABLE", 409)
    entry = {"kind": "mutation", ID: uuid4().hex, "origin_request_id": cc.request_id, "action": changes.action,
             "timezone": zone, "filters": filters, "changes": {},
             "targets": [_target(row, zone) for row in rows],
             "snapshots": {row.event_id: _snapshot(row) for row in rows},
             "status": "PENDING", "closed": False, "card_version": 0}
    _apply_fields(entry, changes)
    if changes.action == "modify" and not entry["changes"]:
        raise TaskCardError("请指定要修改的日程字段", "MISSING_CHANGES", 422)
    state[GROUP] = (list(state.get(GROUP, [])) + [entry])[-MAX_TASKS:]
    return entry


@audited("calendar")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: CalendarChanges) -> dict:
    """新建（card_id 为 None）或修改一张日程卡。本人与模型都只走这里。"""
    cc = context
    payload = ["calendar.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    state = copy_state(row)
    if card_id is None:
        entry = await _create(cc, changes, state)
        changed = ["新建任务卡"]
    else:
        if changes.action is not None or changes.targets is not None:
            raise TaskCardError("已有日程卡不能更改操作类型或目标日程；如需处理其他日程请新建一张卡",
                                "CALENDAR_ACTION_IMMUTABLE", 422)
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "CALENDAR_CARD_NO_CHANGE", 422)
        entry = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, entry, expected_version)
        if entry.get("kind") != "mutation" or _status(entry) != "PENDING":
            raise TaskCardError("这张日程卡已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        if entry["action"] == "delete":
            raise TaskCardError("删除日程卡没有可修改的字段", "TASK_NOT_EDITABLE", 409)
        before = dict(entry.get("changes") or {})
        before_zone = entry["timezone"]
        _apply_fields(entry, changes)
        entry["timezone"] = _zone(cc, changes, entry)
        changed = [FIELD_LABELS[key] for key in FIELDS if before.get(key) != entry["changes"].get(key)]
        if entry["timezone"] != before_zone:
            changed.append("时区")
        if not changed:
            result = await card_result(cc, row, VIEW_GROUP, ID, card_id, changed=[],
                                       error="CALENDAR_CARD_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
            await cc.db.rollback()
            return result
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed})
    await cc.db.commit()
    return await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=changed)


@audited("calendar")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["calendar.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, entry, expected_version)
    if entry.get("closed") or entry.get("status", "PENDING") != "PENDING":
        raise TaskCardError("这张日程卡已结束，不能再取消", "TASK_NOT_CANCELLABLE", 409)
    entry["closed"] = True
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    result = await card_result(cc, row, VIEW_GROUP, ID, card_id)
    result["card"] = card_view(entry)
    return result


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, VIEW_GROUP, ID, card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: CalendarChanges) -> tuple[CalendarChanges, list[str]]:
    """日程字段由模型按用户意思填写，服务端只做格式、归属与目标核验，不做原文比对。"""
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    action = ACTION_LABELS.get((card.get("fields") or {}).get("action"), "处理")
    if result.get("error") == "CALENDAR_CARD_NO_CHANGE":
        return "日程卡上已是这些内容，没有修改。"
    if card.get("status") == "CANCELLED":
        return "这张日程任务卡已取消。"
    targets = card.get("options", {}).get("targets", [])
    text = f"已在聊天中打开{action}日程任务卡"
    if targets:
        text += f"，共 {len(targets)} 项"
    if card.get("missing_fields"):
        text += "；还需补充：" + "、".join(card["missing_fields"])
    text += "。请本人核对后在卡片上点击确认才会执行。"
    changed = [item for item in result.get("changed", []) if item != "新建任务卡"]
    if changed:
        text = "已更新" + "、".join(changed) + "。" + text
    return text
