"""银行卡综合卡：绑定一张银行卡，同一张卡上可同时记录多项修改，一次生成确认信息、一次确认。

数据源是 NovaSessionORM.state["card_operations"] 中 kind="card" 的条目：card_id（绑定后不能更换）、
tab（卡上显示的栏目，只影响显示）、status_action（本次要办理的锁卡/解锁/注销/挂失/补卡，最多一项）、
prefill（新的限额、额度和渠道开关）、notice（银行提示）、operation_id（已生成的待确认单）。

与卡片当前设置不同的限额、额度、渠道，加上 status_action，就是这张卡的待办修改（pending_changes）。
生成确认信息时：只有一项就开单项确认单；多项就开一张批量确认单（card_batch_update），银行按
“先解锁、再改设置、最后锁卡”的顺序一次办理，验证要求取其中最高的一项。
本人在卡上切换栏目、填写和生成确认信息，与模型 manage_task_card 写入、submit=true 都只走 apply_changes()。
确认和验证码只能由本人在卡片上完成。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...audit.spans import audited
from .base import CardContext, TaskCardError, bump, card_result, check_version, copy_state, load_session, receipt, record_receipt
from .card_common import (AMOUNTS, CHANNELS, EXCLUSIVE_ACTIONS, GROUP, ID, MAX_TASKS, SETTING_TABS, STATUS_LABELS,
                          TAB_LABELS, CardSettingValues, awaiting, bank_cards, card_label, card_status, close,
                          find_kind_entry, kind_of, money, open_operation, operation_of, operation_reply,
                          operation_summary, setting_values, status_actions, submit_after_save, tabs, yuan)
from .card_common import read as read_cards

KIND, LABEL = "card", "银行卡综合"
FIELD_LABELS = {"tab": "栏目", "status_action": "状态操作", **AMOUNTS, **CHANNELS}
ClearableField = Literal["status_action", "single_txn_limit", "daily_txn_limit", "credit_limit", "online_enabled",
                         "atm_enabled", "overseas_enabled", "contactless_enabled"]


class CardOperationValues(CardSettingValues):
    card_id: str | None = Field(default=None, min_length=1, max_length=32, description=(
        "仅新建时填写：要办理的银行卡，填 list_cards 或卡片 options 中的 card_id，勿填卡号或尾号；"
        "用户没说清是哪张卡时不要猜，改用 card_select 选卡卡。综合卡建好后不能更换卡片"))


class CardOperationChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    set: CardOperationValues = Field(default_factory=CardOperationValues, description="要写入卡片的字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=8, description=(
        "要清除的字段：status_action 表示不再办理该状态操作；限额、额度、渠道清除后恢复为卡片当前设置（不再修改）"))
    submit: bool = Field(default=False, description=(
        "true 表示按卡上全部待办修改让银行生成一张确认信息（不执行），之后卡上内容不能再改。只有本人明确表示修改已经说完、"
        "要求生成确认信息或提交时才填 true；本人只是说出要改什么（开关某个渠道、调某项限额、锁卡等）时只写入卡片、填 false，"
        "因为本人可能还要在同一张卡上继续修改"))

    @model_validator(mode="after")
    def consistent(self):
        if set(self.set.model_dump(exclude_none=True)) & set(self.clear):
            raise ValueError("同一字段不能同时写入和清空")
        return self

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True) and not self.clear and not self.submit


# --------------------------------------------------------------------------- 待办修改

def effective(entry: dict, card: dict | None) -> dict:
    """卡上表单当前显示的值：已填写的值优先，未填写的限额、额度和渠道沿用卡片当前设置。"""
    prefill = entry.get("prefill") or {}
    values = {}
    for key in AMOUNTS:
        values[key] = prefill.get(key) or (yuan(card.get(key + "_fen")) if card else None)
    for key in CHANNELS:
        values[key] = prefill[key] if isinstance(prefill.get(key), bool) else (card.get(key) if card else None)
    return values


def _fen(text: str | None) -> int | None:
    return int(Decimal(text) * 100) if text not in (None, "") else None


def pending(entry: dict, card: dict | None) -> tuple[list[dict], list[str], str | None]:
    """返回 (银行请求项目, 给人看的待办修改, 不能办理的原因)。"""
    if card is None:
        return [], [], "绑定的银行卡已不存在，请关闭这张任务卡"
    values = effective(entry, card)
    items, labels = [], []
    action = entry.get("status_action")
    if action:
        items.append({"action": action})
        labels.append(STATUS_LABELS[action])
    single, daily = _fen(values["single_txn_limit"]), _fen(values["daily_txn_limit"])
    if (single, daily) != (card["single_txn_limit_fen"], card["daily_txn_limit_fen"]):
        items.append({"action": "card_set_transaction_limits", "single_txn_limit": values["single_txn_limit"],
                      "daily_txn_limit": values["daily_txn_limit"]})
        labels += [f"{label} {money(yuan(card[key + '_fen']))} → {money(values[key])}"
                   for key, label in (("single_txn_limit", "单笔限额"), ("daily_txn_limit", "单日限额"))
                   if _fen(values[key]) != card[key + "_fen"]]
    if card["card_type"] == "CREDIT" and _fen(values["credit_limit"]) != card.get("credit_limit_fen"):
        items.append({"action": "card_adjust_credit_limit", "credit_limit": values["credit_limit"]})
        labels.append(f"信用额度 {money(yuan(card.get('credit_limit_fen')))} → {money(values['credit_limit'])}")
    switched = [key for key in CHANNELS if values[key] != card.get(key)]
    if switched:
        items.append({"action": "card_set_channels", **{key: values[key] for key in CHANNELS}})
        labels += [("开启" if values[key] else "关闭") + CHANNELS[key] for key in switched]
    settings = [item for item in items if item["action"] in SETTING_TABS]
    blocking = None
    if action and action not in status_actions(card):
        blocking = f"这张卡当前不能{STATUS_LABELS[action]}"
    elif settings and action in EXCLUSIVE_ACTIONS:
        blocking = f"{STATUS_LABELS[action]}后卡片不能再改设置，只能单独办理：请清除限额、额度或渠道修改，或取消{STATUS_LABELS[action]}"
    elif settings and card["status"] == "LOCKED" and action != "card_unlock":
        blocking = "卡片已锁定，修改限额、额度或渠道需要同时办理解锁"
    elif settings and card["status"] not in {"ACTIVE", "LOCKED"}:
        blocking = "这张卡已挂失或注销，不能修改设置"
    return items, labels, blocking


# --------------------------------------------------------------------------- 卡片视图

def card_view(entry: dict, cards: list[dict], operation: dict | None) -> dict:
    """卡上展示的全部内容：当前设置、可用栏目与状态操作、填写值、待办修改、银行确认信息与状态。"""
    card = next((item for item in cards if item["card_id"] == entry.get("card_id")), None)
    values = effective(entry, card)
    status = card_status(entry, operation)
    action = entry.get("status_action")
    items, labels, blocking = pending(entry, card)
    available = tabs(card, action) if card else []
    tab = entry.get("tab") if entry.get("tab") in available else (available[0] if available else None)
    pending_tabs = {item["action"] for item in items}
    fields = {"card_id": entry.get("card_id"), "card_label": card_label(card) if card else None,
              "tab": tab, "tab_label": TAB_LABELS.get(tab), "status_action": action,
              "status_action_label": STATUS_LABELS.get(action),
              "single_txn_limit": values["single_txn_limit"], "daily_txn_limit": values["daily_txn_limit"],
              **({"credit_limit": values["credit_limit"]} if card and card["card_type"] == "CREDIT" else {}),
              **{key: values[key] for key in CHANNELS}}
    current = {key: card.get(key) for key in (
        "status", "card_type", "is_virtual", "single_txn_limit_fen", "daily_txn_limit_fen", "single_txn_cap_fen",
        "daily_txn_cap_fen", "credit_limit_fen", "credit_limit_cap_fen", "used_credit_fen", *CHANNELS)} if card else None
    editable = status in {"DRAFT", "AWAITING_CONFIRMATION"}
    return {
        "card_id": entry[ID], "card_type": "card_operation", "version": entry.get("card_version", 0),
        "status": status, "fields": fields, "current_card": current,
        "options": {
            "tabs": [{"option_id": key, "label": label, "available": key in available, "selected": key == tab,
                      "pending": key in pending_tabs} for key, label in TAB_LABELS.items()],
            "status_actions": [{"option_id": key, "label": STATUS_LABELS[key],
                                "available": bool(card) and key in status_actions(card), "selected": key == action}
                               for key in STATUS_LABELS],
        },
        "pending_changes": labels if editable else [],
        "blocking": blocking if editable and items else None,
        "missing_fields": (["要办理的修改"] if not items else []) if editable else [],
        "notice": entry.get("notice"),
        "operation": operation_summary(operation),
        "awaiting_user": awaiting(status),
        "editable": editable,
        "cancellable": status in {"DRAFT", "AWAITING_CONFIRMATION", "AWAITING_MFA"},
        "agent_released": bool(entry.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

def _snapshot(entry: dict) -> dict:
    return {"tab": entry.get("tab"), "status_action": entry.get("status_action"), **(entry.get("prefill") or {})}


def write(entry: dict, card: dict, values: CardSettingValues, clear: list[str], *, strict: bool) -> list[str]:
    """把修改写到综合卡条目上，返回未写入的项目。按字段降级：strict=False 时不合格的值只丢弃这一项。"""
    rejected: list[str] = []

    def drop(name: str, message: str, code: str):
        if strict:
            raise TaskCardError(message, code, 422)
        rejected.append(FIELD_LABELS[name])

    status_action = entry.get("status_action") if "status_action" not in clear else None
    if values.status_action is not None:
        if values.status_action in status_actions(card):
            status_action = values.status_action
        else:
            drop("status_action", f"这张卡当前不能{STATUS_LABELS[values.status_action]}", "CARD_ACTION_UNAVAILABLE")
    settings = setting_values(values)
    if "credit_limit" in settings and card["card_type"] != "CREDIT":
        settings.pop("credit_limit")
        drop("credit_limit", "只有信用卡可以调整信用额度", "NOT_CREDIT_CARD")
    tab = values.tab
    if tab is None and values.status_action is not None and status_action == values.status_action:
        tab = status_action  # 选了状态操作就显示它的栏目
    elif tab is None and settings:
        tab = next(name for name, keys in (("card_set_transaction_limits", ("single_txn_limit", "daily_txn_limit")),
                                           ("card_adjust_credit_limit", ("credit_limit",)),
                                           ("card_set_channels", tuple(CHANNELS)))
                   if any(key in settings for key in keys))
    if tab is not None and tab not in tabs(card, status_action):
        if values.tab is not None:
            drop("tab", "这张卡当前没有这个栏目", "CARD_TAB_UNAVAILABLE")
        tab = None
    prefill = {key: value for key, value in (entry.get("prefill") or {}).items() if key not in clear}
    prefill.update(settings)
    entry.update(prefill=prefill, status_action=status_action, notice=None)
    if tab is not None:
        entry["tab"] = tab
    return rejected


async def open_for_card(cc: CardContext, state: dict, card: dict, *, origin_request_id: str,
                        intent: dict | None = None) -> tuple[dict, bool, list[str]]:
    """为一张银行卡打开综合卡：已有未结束的就沿用；带上本人原本要办的事（intent）。返回 (条目, 是否新建, 未写入项)。"""
    entries = state.setdefault(GROUP, [])
    entry = None
    for item in reversed(entries):
        if kind_of(item) == KIND and item.get("card_id") == card["card_id"] and not item.get("closed"):
            operation = await operation_of(cc.db, cc.user_id, item)
            if card_status(item, operation) in {"DRAFT", "AWAITING_CONFIRMATION"}:
                entry = item
                break
    created = entry is None
    if created:
        entry = {ID: uuid4().hex, "kind": KIND, "origin_request_id": origin_request_id, "card_id": card["card_id"],
                 "tab": None, "status_action": None, "prefill": {}, "notice": None, "operation_id": None,
                 "closed": False, "card_version": 0}
        state[GROUP] = (entries + [entry])[-MAX_TASKS:]
    rejected: list[str] = []
    if intent:
        values = CardSettingValues.model_validate({"tab": intent.get("tab"), "status_action": intent.get("status_action"),
                                                   **(intent.get("prefill") or {})})
        rejected = write(entry, card, values, [], strict=False)
        if not created:
            await _cancel_if_changed(cc, entry)
    if not entry.get("tab"):
        available = tabs(card, entry.get("status_action"))
        entry["tab"] = available[0] if available else None
    return entry, created, rejected


async def _cancel_if_changed(cc: CardContext, entry: dict) -> None:
    from .card_common import cancel_open_preview
    await cancel_open_preview(cc, entry)


async def _submit(cc: CardContext, entry: dict, cards: list[dict]) -> None:
    card = next((item for item in cards if item["card_id"] == entry.get("card_id")), None)
    items, _, blocking = pending(entry, card)
    if blocking:
        raise TaskCardError(blocking, "CARD_TASK_CONFLICT", 422)
    if not items:
        raise TaskCardError("卡上没有要办理的修改：请先填写新的限额、额度、渠道或选择要办理的操作", "CARD_TASK_NO_PENDING", 422)
    if len(items) == 1:
        await open_operation(cc, entry, card_id=card["card_id"], **items[0])
    else:
        await open_operation(cc, entry, action="card_batch_update", card_id=card["card_id"], items=items)


@audited("cards")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: CardOperationChanges) -> dict:
    """新建（card_id 为 None）或修改一张综合卡，submit=true 时让银行生成确认信息。本人与模型都只走这里。"""
    cc = context
    values = changes.set
    cards = await bank_cards(cc.db, cc.user_id)
    if card_id is None:
        target = next((item for item in cards if item["card_id"] == values.card_id), None)
        if target is None:
            if cc.actor == "user":
                raise TaskCardError("请选择要办理的银行卡", "CARD_NOT_FOUND", 422)
            # 卡片未能确认时不猜：改开选卡卡，带上其余内容，由本人选卡后继续。
            from . import card_select
            intent = card_select.CardSelectChanges(set=card_select.CardSelectValues(
                **values.model_dump(exclude={"card_id"}, exclude_none=True)))
            result = await card_select.apply_changes(context=cc, card_id=None, expected_version=None, changes=intent)
            if values.card_id is not None:
                result["rejected"] = [*result.get("rejected", []), "目标卡片"]
            return result
    payload = ["card_operation.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    state = copy_state(row)
    rejected: list[str] = []
    if card_id is None:
        entry, created, rejected = await open_for_card(cc, state, target, origin_request_id=cc.request_id)
        before = None if created else _snapshot(entry)
    else:
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "CARD_TASK_NO_CHANGE", 422)
        entry = find_kind_entry(state, card_id, KIND, LABEL)
        check_version(cc, entry, expected_version)
        operation = await operation_of(cc.db, cc.user_id, entry)
        if card_view(entry, cards, operation)["editable"] is False:
            raise TaskCardError("这张综合卡已确认或已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        target = next((item for item in cards if item["card_id"] == entry.get("card_id")), None)
        if target is None:
            raise TaskCardError("绑定的银行卡已不存在，请关闭这张任务卡", "CARD_NOT_FOUND", 409)
        if values.card_id is not None and values.card_id != entry["card_id"]:
            if cc.actor == "user":
                raise TaskCardError("综合卡已绑定银行卡，不能更换；请关闭后另开", "CARD_FIXED", 422)
            rejected.append("目标卡片（综合卡不能更换卡片）")
        before = _snapshot(entry)
    rejected += write(entry, target, values, changes.clear, strict=cc.actor == "user")
    after = _snapshot(entry)
    changed = ["新建任务卡"] if before is None else list(dict.fromkeys(
        label for key, label in FIELD_LABELS.items() if before.get(key) != after.get(key)))
    submit = changes.submit and not (rejected and cc.actor == "agent")
    if card_id is not None and not changed and not submit:
        result = await card_result(cc, row, GROUP, ID, card_id, changed=[], rejected=rejected,
                                   error="CARD_TASK_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    if before is not None and changed:
        await _cancel_if_changed(cc, entry)  # 内容变了，旧确认单不再对应卡上内容
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    extra = {}
    if submit:
        done = await submit_after_save(cc, entry[ID], KIND, LABEL, lambda item: _submit(cc, item, cards))
        row = done.pop("row")
        extra = done
        if not extra:
            changed.append("生成确认信息")
    return await card_result(cc, row, GROUP, ID, entry[ID], changed=changed, rejected=rejected, **extra)


async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    return await close(context, card_id=card_id, expected_version=expected_version, kind=KIND, label=LABEL)


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, "card_operation", card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: CardOperationChanges) -> tuple[CardOperationChanges, list[str]]:
    """“这张卡”沿用本人在卡片页选中的卡片：新建时模型未给卡片则按页面选中项补上。"""
    page = getattr(cc.page, "cards", None) if cc.page is not None else None
    selected = getattr(page, "selected_card_id", None) if page is not None else None
    if changes.set.card_id is None and selected:
        return changes.model_copy(update={"set": changes.set.model_copy(update={"card_id": selected})}), []
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    if card.get("card_type") == "card_select":
        from . import card_select
        return card_select.reply(result, rejected)
    fields = card.get("fields") or {}
    rejected = [*rejected, *result.get("rejected", [])]
    target = fields.get("card_label") or "银行卡"
    if result.get("error") == "CARD_TASK_NO_CHANGE":
        text = "综合卡上已是这些内容，没有修改。"
    else:
        text = operation_reply(card, f"{target}的修改") or ""
        if not text:
            text = f"已在聊天中打开{target}的综合任务卡，尚未生成确认信息"
            if card.get("pending_changes"):
                text += "。待办修改：" + "；".join(card["pending_changes"])
            else:
                text += "，卡上还没有要办理的修改"
            if card.get("blocking"):
                text += "。暂不能办理：" + card["blocking"]
            if result.get("submit_error"):
                text += "。未能生成确认信息：" + result["submit_error"]["message"]
            text += ("。还可以继续补充其他修改，改完在卡上点“生成确认信息”或告诉 NOVA 提交，再由本人确认；"
                     "NOVA 不能代为确认或输入验证码。")
    if result.get("selected_by"):
        text = result["selected_by"] + text
    changed = [item for item in result.get("changed", []) if item not in {"新建任务卡", "生成确认信息"}]
    if changed and card.get("status") not in {"CANCELLED", "COMPLETED"}:
        text = "已更新" + "、".join(changed) + "。" + text
    if rejected:
        text += "\n未能确认以下内容，未写入：" + "、".join(rejected) + "。"
    return text
