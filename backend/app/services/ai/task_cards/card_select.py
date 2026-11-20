"""选卡卡：用户要办理银行卡操作（申请虚拟卡除外）但没说清是哪张卡时打开，只让本人选卡。

数据源是 NovaSessionORM.state["card_operations"] 中 kind="select" 的条目：intent（本人原本要办的事：
栏目、状态操作、限额/额度/渠道），卡上以一行文字展示，模型与本人看到的一致。
本人在下拉框选卡、或模型 update 填 card_id，都只走 apply_changes()：选定后关闭选卡卡、为这张卡打开综合卡并带上 intent。
选卡卡因此结束（任务图中视为完成），等待选卡的节点之后的步骤随即继续执行。
可选的卡只有一张时不打开选卡卡，直接为这张卡打开综合卡。
本对话正好有一张未完成（可修改）的综合卡、且它能办这件事时，没指明卡片的操作默认继续修改这张综合卡；
本人明确说是另一张卡时（other_card=true）才打开选卡卡。
"""
from __future__ import annotations

from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ...audit.spans import audited
from .base import CardContext, TaskCardError, bump, card_result, check_version, copy_state, load_session, receipt, record_receipt
from .card_common import (AMOUNTS, CHANNELS, GROUP, ID, MAX_TASKS, STATUS_LABELS, TAB_LABELS, CardSettingValues,
                          bank_cards, card_label, card_status, close, eligible, find_kind_entry, money, setting_values)
from .card_common import read as read_cards

KIND, LABEL = "select", "选择银行卡"


class CardSelectValues(CardSettingValues):
    card_id: str | None = Field(default=None, min_length=1, max_length=32, description=(
        "本人选定的银行卡：填 options.cards 中的 option_id；用户没说清是哪张卡时不填、不猜"))
    other_card: bool | None = Field(default=None, description=(
        "仅在本人明确表示要办理的是另一张卡、不是当前未完成综合卡上的那张卡时填 true；否则不填，"
        "服务端会让没指明卡片的操作继续修改本对话唯一未完成的综合卡"))


class CardSelectChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    set: CardSelectValues = Field(default_factory=CardSelectValues, description=(
        "card_id 为选定的卡；其余字段记录本人原本要办的事，选卡后带到综合卡上"))

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True)


def _intent(values: CardSettingValues, previous: dict | None = None) -> dict:
    intent = {"tab": None, "status_action": None, "prefill": {}, **(previous or {})}
    if values.tab is not None:
        intent["tab"] = values.tab
    if values.status_action is not None:
        intent["status_action"] = values.status_action
    intent["prefill"] = {**intent.get("prefill", {}), **setting_values(values)}
    return intent


def intent_summary(intent: dict) -> str | None:
    """卡上展示的“要办理”说明；与模型读到的 intent 一致。"""
    parts = []
    if intent.get("status_action"):
        parts.append(STATUS_LABELS[intent["status_action"]])
    prefill = intent.get("prefill") or {}
    parts += [f"{label} {money(prefill[key])}" for key, label in AMOUNTS.items() if prefill.get(key)]
    parts += [("开启" if prefill[key] else "关闭") + label for key, label in CHANNELS.items() if isinstance(prefill.get(key), bool)]
    if not parts and intent.get("tab"):
        parts.append(TAB_LABELS[intent["tab"]])
    return "、".join(parts) or None


async def _open_card(cc: CardContext, state: dict, choices: list[dict]) -> dict | None:
    """本对话唯一一张还能修改的综合卡所绑定的银行卡（且能办这件事）；没有或不止一张时返回 None。"""
    from .card_common import kind_of, operation_of
    open_cards = []
    for item in state.get(GROUP, []):
        if kind_of(item) != "card" or item.get("closed"):
            continue
        if card_status(item, await operation_of(cc.db, cc.user_id, item)) in {"DRAFT", "AWAITING_CONFIRMATION"}:
            open_cards.append(item["card_id"])
    if len(set(open_cards)) != 1:
        return None
    return next((item for item in choices if item["card_id"] == open_cards[0]), None)


def card_view(entry: dict, cards: list[dict]) -> dict:
    intent = entry.get("intent") or {}
    status = card_status(entry, None)
    choices = [item for item in cards if eligible(item, intent)]
    return {
        "card_id": entry[ID], "card_type": "card_select", "version": entry.get("card_version", 0), "status": status,
        "fields": {"intent": intent, "intent_summary": intent_summary(intent), "card_id": None},
        "options": {"cards": [{"option_id": item["card_id"], "label": card_label(item)} for item in choices]},
        "next_card_id": entry.get("switched_to"),
        "missing_fields": ["要办理的银行卡"] if status == "DRAFT" else [],
        "awaiting_user": ["等待本人选择要办理的银行卡"] if status == "DRAFT" else [],
        "editable": status == "DRAFT", "cancellable": status == "DRAFT",
        "agent_released": bool(entry.get("agent_released")),
    }


@audited("cards")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: CardSelectChanges) -> dict:
    """新建选卡卡、补充原本要办的事，或选定银行卡（随即关闭选卡卡、打开综合卡）。"""
    from . import card_operation
    cc = context
    payload = ["card_select.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    cards = await bank_cards(cc.db, cc.user_id)
    state = copy_state(row)
    values = changes.set
    rejected: list[str] = []
    if card_id is None:
        entry = {ID: uuid4().hex, "kind": KIND, "origin_request_id": cc.request_id, "intent": _intent(values),
                 "closed": False, "card_version": 0}
        choices = [item for item in cards if eligible(item, entry["intent"])]
        chosen = next((item for item in choices if item["card_id"] == values.card_id), None)
        selected_by = None
        if values.card_id is not None and chosen is None:
            rejected.append("目标卡片")
        if chosen is None and values.card_id is None and not values.other_card:
            chosen = await _open_card(cc, state, choices)
            if chosen is not None:
                selected_by = f"沿用未完成的{card_label(chosen)}综合任务卡继续修改。"
        if chosen is None and len(choices) == 1:
            chosen = choices[0]
            selected_by = f"可办理的卡只有{card_label(chosen)}，已直接选定。"
        if chosen is None:
            if not choices:
                raise TaskCardError("没有可以办理这项操作的银行卡", "CARD_NOT_AVAILABLE", 409)
            state[GROUP] = (list(state.get(GROUP, [])) + [entry])[-MAX_TASKS:]
            bump(entry)
            row.state = state
            record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": ["新建任务卡"]})
            await cc.db.commit()
            return await card_result(cc, row, GROUP, ID, entry[ID], changed=["新建任务卡"], rejected=rejected)
        target, created, more = await card_operation.open_for_card(
            cc, state, chosen, origin_request_id=cc.request_id, intent=entry["intent"])
        bump(target)
        row.state = state
        changed = ["新建任务卡"] if created else ["沿用已有综合卡"]
        record_receipt(cc, receipt_id, payload_digest, {"card_id": target[ID], "changed": changed})
        await cc.db.commit()
        result = await card_result(cc, row, GROUP, ID, target[ID], changed=changed, rejected=[*rejected, *more])
        return {**result, **({"selected_by": selected_by} if selected_by else {})}
    if changes.empty():
        raise TaskCardError("没有提供要修改的字段", "CARD_TASK_NO_CHANGE", 422)
    entry = find_kind_entry(state, card_id, KIND, LABEL)
    check_version(cc, entry, expected_version)
    if card_status(entry, None) != "DRAFT":
        raise TaskCardError("这张选卡卡已结束", "TASK_NOT_EDITABLE", 409)
    before = entry.get("intent")
    entry["intent"] = _intent(values, entry.get("intent"))
    if values.card_id is None:
        if entry["intent"] == before:
            result = await card_result(cc, row, GROUP, ID, card_id, changed=[], error="CARD_TASK_NO_CHANGE",
                                       message="卡片上已是这些内容，没有修改。")
            await cc.db.rollback()
            return result
        bump(entry)
        row.state = state
        record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id, "changed": ["要办理的事项"]})
        await cc.db.commit()
        return await card_result(cc, row, GROUP, ID, card_id, changed=["要办理的事项"])
    chosen = next((item for item in cards if item["card_id"] == values.card_id and eligible(item, entry["intent"])), None)
    if chosen is None:
        message = "所选卡片不存在或不能办理这项操作"
        if cc.actor == "user":
            raise TaskCardError(message, "CARD_NOT_AVAILABLE", 422)
        await cc.db.rollback()
        return {**await card_result(cc, row, GROUP, ID, card_id, changed=[], rejected=["目标卡片"]),
                "error": "CARD_TASK_NO_CHANGE", "message": message}
    target, created, more = await card_operation.open_for_card(
        cc, state, chosen, origin_request_id=entry["origin_request_id"], intent=entry["intent"])
    if entry.get("agent_released"):
        target["agent_released"] = True
    entry.update(closed=True, switched_to=target[ID])
    bump(entry)
    bump(target)
    row.state = state
    changed = ["选定银行卡", "新建任务卡" if created else "沿用已有综合卡"]
    record_receipt(cc, receipt_id, payload_digest, {"card_id": target[ID], "changed": changed})
    await cc.db.commit()
    return {**await card_result(cc, row, GROUP, ID, target[ID], changed=changed, rejected=more),
            "switched_from": card_id}


async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    return await close(context, card_id=card_id, expected_version=expected_version, kind=KIND, label=LABEL)


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, "card_select", card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: CardSelectChanges) -> tuple[CardSelectChanges, list[str]]:
    """“这张卡”沿用本人在卡片页选中的卡片。"""
    page = getattr(cc.page, "cards", None) if cc.page is not None else None
    selected = getattr(page, "selected_card_id", None) if page is not None else None
    if changes.set.card_id is None and selected:
        return changes.model_copy(update={"set": changes.set.model_copy(update={"card_id": selected})}), []
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    if card.get("card_type") == "card_operation":
        from . import card_operation
        return card_operation.reply(result, rejected)
    rejected = [*rejected, *result.get("rejected", [])]
    if result.get("error") == "CARD_TASK_NO_CHANGE":
        text = result.get("message") or "选卡卡上已是这些内容，没有修改。"
    elif card.get("status") == "CANCELLED":
        text = "选卡卡已关闭，没有办理任何操作。"
    else:
        summary = (card.get("fields") or {}).get("intent_summary")
        text = ("已在聊天中打开选卡卡" + (f"（要办理：{summary}）" if summary else "")
                + "，请本人在卡片上选择要办理的银行卡；选定后会打开这张卡的综合任务卡继续办理。")
    if rejected:
        text += "\n未能确认以下内容，未写入：" + "、".join(rejected) + "。"
    return text
