"""取消订阅任务卡：选定要取消的本人订阅，取消本身由本人在卡上查看银行详情后确认。

数据源是 NovaSessionORM.state["subscription_tasks"] 的条目：subscription_id（已选定的订阅）、
merchant_name_hint（同名多项时限定可选范围）。本人在卡上选订阅与模型 manage_task_card 选订阅都只走 apply_changes()。
卡上列出的可选订阅（options.subscriptions）与模型读到的完全一致。
"""
from __future__ import annotations

from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ...audit.spans import audited
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "subscription_tasks", "entry_id", "subscription_tasks", "取消订阅"
MAX_TASKS = 30


class SubscriptionFieldValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    subscription_id: str | None = Field(default=None, min_length=1, max_length=40,
        description="要取消的订阅：填卡片 options.subscriptions 中的 option_id（即 subscription_id）")
    merchant_name: str | None = Field(default=None, min_length=1, max_length=128, description=(
        "订阅商户名称，须与订阅列表中的 merchant_name 一致；唯一时自动选定，同名多项时卡片只列出这些供本人选择"))


class SubscriptionChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    set: SubscriptionFieldValues = Field(default_factory=SubscriptionFieldValues, description="要写入卡片的字段")

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True)


# --------------------------------------------------------------------------- 卡片视图

async def subscriptions(db, user_id: str) -> list[dict]:
    from ....schemas.subscriptions import SubscriptionView
    from ...bank import subscription_service
    return [SubscriptionView.model_validate(row).model_dump(mode="json")
            for row in await subscription_service.list_subscriptions(user_id=user_id, session=db)]


def _choices(entry: dict, rows: list[dict]) -> list[dict]:
    hint = (entry.get("merchant_name_hint") or "").casefold()
    return [row for row in rows if row["status"] == "ACTIVE" and (not hint or row["merchant_name"].casefold() == hint)]


def card_view(entry: dict, rows: list[dict]) -> dict:
    """卡上展示的全部内容：可选的生效订阅、已选订阅的周期金额与扣费账户、取消结果。"""
    selected = next((row for row in rows if row["subscription_id"] == entry.get("subscription_id")), None)
    if entry.get("closed"):
        status = "CANCELLED"
    elif selected is not None and selected["status"] == "CANCELLED":
        status = "COMPLETED"
    else:
        status = "DRAFT"
    subscription = {key: selected.get(key) for key in (
        "subscription_id", "merchant_name", "amount_fen", "currency", "billing_cycle", "debit_account_label",
        "next_charge_at", "cancelled_at", "status")} if selected else None
    open_card = status == "DRAFT"
    return {
        "card_id": entry[ID], "card_type": "subscription", "version": entry.get("card_version", 0), "status": status,
        "fields": {"subscription_id": entry.get("subscription_id"),
                   "merchant_name": selected["merchant_name"] if selected else entry.get("merchant_name_hint")},
        "options": {"subscriptions": [
            {"option_id": row["subscription_id"], "label": row["merchant_name"], "amount_fen": row["amount_fen"],
             "currency": row["currency"], "billing_cycle": row["billing_cycle"],
             "selected": row["subscription_id"] == entry.get("subscription_id")}
            for row in _choices(entry, rows)]},
        "subscription": subscription,
        "missing_fields": ["要取消的订阅"] if open_card and selected is None else [],
        "awaiting_user": ["等待本人在卡片上查看取消详情并确认"] if open_card and selected else [],
        "editable": open_card, "cancellable": open_card,
        "agent_released": bool(entry.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

async def _resolve(cc: CardContext, values: SubscriptionFieldValues, rows: list[dict]) -> tuple[dict, list[str]]:
    """把名称或 ID 核对为本人生效中的订阅。按字段降级：模型给出的值不合格时只丢弃这一项；本人提交的不合格值直接拒绝。"""
    def fail(message: str, code: str, label: str):
        if cc.actor == "user":
            raise TaskCardError(message, code, 422)
        rejected.append(label)

    rejected: list[str] = []
    result: dict = {}
    active = [row for row in rows if row["status"] == "ACTIVE"]
    named = None
    if values.merchant_name is not None:
        named = [row for row in active if row["merchant_name"].casefold() == values.merchant_name.casefold()]
        if not named:
            fail("没有该名称的生效订阅", "SUBSCRIPTION_NOT_FOUND", "订阅名称")
            named = None
    if values.subscription_id is not None:
        row = next((row for row in rows if row["subscription_id"] == values.subscription_id), None)
        if row is None:
            fail("订阅不存在", "SUBSCRIPTION_NOT_FOUND", "订阅")
        elif row["status"] != "ACTIVE":
            fail("该订阅已取消，无需再次取消", "SUBSCRIPTION_NOT_ACTIVE", "订阅")
        elif named is not None and row not in named:
            fail("订阅名称与所选订阅不一致", "SUBSCRIPTION_TARGET_MISMATCH", "订阅")
        else:
            result = {"subscription_id": row["subscription_id"], "merchant_name_hint": None}
    if not result and named:
        result = ({"subscription_id": named[0]["subscription_id"], "merchant_name_hint": None} if len(named) == 1
                  else {"subscription_id": None, "merchant_name_hint": named[0]["merchant_name"]})
    return result, rejected


@audited("subscription")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: SubscriptionChanges) -> dict:
    """新建（card_id 为 None）或修改一张取消订阅卡。本人与模型都只走这里；取消订阅本身不在这里执行。"""
    cc = context
    payload = ["subscription.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    rows = await subscriptions(cc.db, cc.user_id)
    resolved, rejected = await _resolve(cc, changes.set, rows)
    state = copy_state(row)
    entries = list(state.get(GROUP, []))
    created = False
    if card_id is None:
        # 同一订阅已有未完成的卡片时沿用它，不重复打开。
        entry = next((item for item in reversed(entries) if not item.get("closed") and resolved.get("subscription_id")
                      and item.get("subscription_id") == resolved["subscription_id"]), None)
        if entry is None:
            entry = {ID: uuid4().hex, "origin_request_id": cc.request_id, "subscription_id": None,
                     "merchant_name_hint": None, "closed": False, "card_version": 0}
            entries.append(entry)
            created = True
    else:
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "SUBSCRIPTION_CARD_NO_CHANGE", 422)
        entry = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, entry, expected_version)
        if card_view(entry, rows)["status"] != "DRAFT":
            raise TaskCardError("这张取消订阅卡已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
    before = (entry.get("subscription_id"), entry.get("merchant_name_hint"))
    entry.update(resolved)
    changed = (["新建任务卡"] if created else []) + (
        ["订阅"] if (entry.get("subscription_id"), entry.get("merchant_name_hint")) != before else [])
    if not changed:
        result = await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=[], rejected=rejected,
                                   error="SUBSCRIPTION_CARD_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    bump(entry)
    state[GROUP] = entries[-MAX_TASKS:]
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    return await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=changed, rejected=rejected)


@audited("subscription")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    """关闭任务卡；订阅本身不因此取消。"""
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["subscription.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, entry, expected_version)
    rows = await subscriptions(cc.db, cc.user_id)
    if card_view(entry, rows)["status"] != "DRAFT":
        raise TaskCardError("这张取消订阅卡已结束", "TASK_NOT_CANCELLABLE", 409)
    entry["closed"] = True
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    result = await card_result(cc, row, VIEW_GROUP, ID, card_id)
    result["card"] = card_view(entry, rows)
    return result


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, VIEW_GROUP, ID, card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: SubscriptionChanges) -> tuple[SubscriptionChanges, list[str]]:
    """“这个订阅”沿用本人在订阅页选中的订阅：模型未给出任何目标时按页面选中项补上。"""
    page = getattr(cc.page, "subscriptions", None) if cc.page is not None else None
    selected = getattr(page, "selected_subscription_id", None) if page is not None else None
    if changes.empty() and selected:
        return changes.model_copy(update={"set": SubscriptionFieldValues(subscription_id=selected)}), []
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    rejected = [*rejected, *result.get("rejected", [])]
    if result.get("error") == "SUBSCRIPTION_CARD_NO_CHANGE":
        text = "取消订阅卡上已是这些内容，没有修改。"
    elif card.get("status") == "CANCELLED":
        text = "取消订阅任务卡已关闭；订阅本身没有被取消。"
    elif card.get("status") == "COMPLETED":
        text = "该订阅已由本人确认取消。"
    elif card.get("subscription"):
        item = card["subscription"]
        text = (f"已在聊天中打开取消订阅卡：{item['merchant_name']}，{item['amount_fen'] / 100:.2f} {item['currency']}"
                f" / {item['billing_cycle']}。尚未取消，请本人在卡片上查看取消详情并确认，NOVA 不能代为确认。")
    elif len(card.get("options", {}).get("subscriptions", [])) > 1 and card.get("fields", {}).get("merchant_name"):
        text = "该名称对应多项生效订阅，已在取消订阅卡中列出，请本人选择具体订阅后查看详情并确认。"
    else:
        text = "已在聊天中打开取消订阅卡，请本人选择要取消的订阅后查看详情并确认；尚未取消。"
    if rejected:
        text += "\n未能确认以下内容，未写入：" + "、".join(rejected) + "。"
    return text
