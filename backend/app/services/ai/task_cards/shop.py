"""店铺订单任务卡：在模拟鲜花店、蛋糕店下单。

数据源是 NovaSessionORM.state["shop_tasks"] 的条目：shop、prefill（商品、数量）、payment_account_id、order_id。
本人在卡上改字段、点“提交订单”，与模型 manage_task_card 改字段、提交订单，都只走 apply_changes()。
提交订单只让店铺向银行发起付款申请，不扣款；付款须本人在卡片上确认并完成验证。
"""
from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...audit.spans import audited
from ... import shop_reads
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "shop_tasks", "entry_id", "shop_tasks", "店铺订单"
FIELD_LABELS = {"shop": "店铺", "product_id": "商品", "quantity": "数量", "payment_account_id": "付款账户"}
SHOP_NAMES = {"flower": "鲜花店", "cake": "蛋糕店"}
MAX_TASKS = 30

ClearableField = Literal["product_id", "quantity", "payment_account_id"]


class ShopFieldValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    shop: Literal["flower", "cake"] | None = Field(default=None, description="店铺：flower 鲜花店，cake 蛋糕店")
    product_id: str | None = Field(default=None, min_length=1, max_length=32,
        description="商品：填卡片 options.products 中对应商品的 option_id")
    quantity: int | None = Field(default=None, ge=1, le=20, description="购买数量 1-20；用户没说数量时不填")
    payment_account_id: str | None = Field(default=None, min_length=1, max_length=64,
        description="付款账户：填卡片 options.payment_accounts 中的 option_id；用户指定用哪张卡付款时填写")


class ShopChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    set: ShopFieldValues = Field(default_factory=ShopFieldValues, description="要写入卡片的字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=3, description="要清空的字段")
    submit: bool = Field(default=False, description=(
        "true 表示按卡上内容提交订单（店铺只向银行发起付款申请，不扣款）。用户明确要购买且店铺、商品、数量齐全时填 true"))

    @model_validator(mode="after")
    def consistent(self):
        if set(self.set.model_dump(exclude_none=True)) & set(self.clear):
            raise ValueError("同一字段不能同时写入和清空")
        return self

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True) and not self.clear and not self.submit


# --------------------------------------------------------------------------- 卡片视图

async def payment_accounts(db, user_id: str, budget: dict | None = None) -> list[dict]:
    """付款账户下拉框的选项：本人储蓄类账户（店铺付款申请只能由借记账户支付）。"""
    from ...bank.transfer_service import transfer_payer_accounts
    accounts = [item for item in await transfer_payer_accounts(db, subject_user_id=user_id)
                if item.get("account_type") in {"savings", "checking"}]
    if budget is None:
        return accounts
    return [{**item, "available_fen": budget["remaining_fen"]} for item in accounts
            if item["account_id"] == budget.get("account_id")]


def _missing(entry: dict) -> list[str]:
    prefill = entry.get("prefill") or {}
    values = {"shop": entry.get("shop"), "product_id": prefill.get("product_id"), "quantity": prefill.get("quantity")}
    return [FIELD_LABELS[key] for key, value in values.items() if value is None]


def card_view(entry: dict, order: dict | None, accounts: list[dict], budget: dict | None = None) -> dict:
    """卡上展示的全部内容：店铺、商品目录、数量、合计、付款账户选项，以及下单后的订单与付款状态。"""
    prefill = entry.get("prefill") or {}
    shop = entry.get("shop")
    catalog = shop_reads.products(shop) if shop else []
    product = next((item for item in catalog if item["product_id"] == prefill.get("product_id")), None)
    quantity = prefill.get("quantity")
    payer = entry.get("payment_account_id")
    if payer not in {account["account_id"] for account in accounts}:
        payer = accounts[0]["account_id"] if accounts else None
    if entry.get("closed"):
        status = "CANCELLED"
    elif order is not None:
        status = order["status"]
    else:
        status = "DRAFT"
    return {
        "card_id": entry[ID], "card_type": "shop", "version": entry.get("card_version", 0), "status": status,
        "fields": {"shop": shop, "shop_name": SHOP_NAMES.get(shop), "product_id": prefill.get("product_id"),
                   "product_name": product["name"] if product else None, "quantity": quantity,
                   "estimated_total_fen": product["price_fen"] * quantity if product and quantity else None,
                   "payment_account_id": payer,
                   "payment_account_label": next((item["label"] for item in accounts if item["account_id"] == payer), None)},
        "options": {
            "shops": [{"option_id": key, "label": name} for key, name in SHOP_NAMES.items()],
            "products": [{"option_id": item["product_id"], "label": item["name"], "price_fen": item["price_fen"],
                          "description": item.get("description")} for item in catalog],
            "payment_accounts": [{"option_id": item["account_id"], "label": item["label"],
                                  "available_fen": item.get("available_fen"), "selected": item["account_id"] == payer}
                                 for item in accounts],
        },
        "missing_fields": [] if order else _missing(entry),
        "notice": entry.get("notice"),
        "payment_budget": budget,
        "order": {key: order.get(key) for key in ("order_id", "product_name", "quantity", "unit_price_fen", "total_fen",
                                                  "status", "payment_request_id", "refunded_fen")} if order else None,
        "awaiting_user": ["等待本人在卡片上付款"] if order and order["status"] == "PENDING_PAYMENT" else [],
        "editable": not entry.get("closed") and order is None,
        "payment_editable": not entry.get("closed") and order is not None and order["status"] == "PENDING_PAYMENT",
        "cancellable": not entry.get("closed") and order is None,
        "agent_released": bool(entry.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

async def _validate(cc: CardContext, entry: dict, changes: ShopChanges) -> tuple[ShopChanges, list[str]]:
    """商品须在所选店铺目录中、付款账户须在卡片选项中。

    按字段降级：模型给出的值不合格时只丢弃这一项并告知用户，其余字段照常写入；本人提交的不合格值直接拒绝。
    """
    values = changes.set
    rejected: list[str] = []
    shop = values.shop or entry.get("shop")
    if values.product_id is not None:
        valid = shop is not None and any(item["product_id"] == values.product_id for item in shop_reads.products(shop))
        if not valid:
            if cc.actor == "user":
                raise TaskCardError("所选商品不在该店铺的商品目录中", "PRODUCT_NOT_FOUND", 422)
            rejected.append("商品")
            values = values.model_copy(update={"product_id": None})
    if values.payment_account_id is not None:
        from ..scheduled_funding import payment_budget
        budget = await payment_budget(cc.db, cc.user_id, cc.session_id)
        if values.payment_account_id not in {
                item["account_id"] for item in await payment_accounts(cc.db, cc.user_id, budget)}:
            if cc.actor == "user":
                raise TaskCardError("付款账户不在卡片的可选付款账户中", "PAYER_ACCOUNT_INVALID", 422)
            rejected.append("付款账户")
            values = values.model_copy(update={"payment_account_id": None})
    return changes.model_copy(update={"set": values}), rejected


def _apply(entry: dict, changes: ShopChanges) -> None:
    prefill = dict(entry.get("prefill") or {})
    values = changes.set
    if values.shop is not None and values.shop != entry.get("shop"):
        entry["shop"] = values.shop
        prefill.pop("product_id", None)
    for key in changes.clear:
        if key == "payment_account_id":
            entry.pop("payment_account_id", None)
        else:
            prefill.pop(key, None)
    if values.product_id is not None:
        prefill["product_id"] = values.product_id
    if values.quantity is not None:
        prefill["quantity"] = values.quantity
    if values.payment_account_id is not None:
        entry["payment_account_id"] = values.payment_account_id
    entry["prefill"] = prefill
    entry["notice"] = None


async def _submit(cc: CardContext, entry: dict) -> None:
    """按卡上内容下单：店铺向银行发起付款申请，不扣款。"""
    from ...cake_shop import CakeShopError
    from ...flower_shop import FlowerShopError
    from ..scheduled_funding import funding_for_payment, payment_budget
    missing = _missing(entry)
    if missing:
        raise TaskCardError("提交订单前还需填写：" + "、".join(missing), "SHOP_ORDER_INCOMPLETE", 422)
    prefill = entry["prefill"]
    budget = await payment_budget(cc.db, cc.user_id, cc.session_id)
    if budget is not None:
        if budget["status"] != "active":
            raise TaskCardError("该任务的锁定资金不可用", "SCHEDULED_HOLD_CLOSED", 409)
        product = next((item for item in shop_reads.products(entry["shop"])
                        if item["product_id"] == prefill["product_id"]), None)
        if product is None:
            raise TaskCardError("商品已不可用，请重新选择", "PRODUCT_NOT_FOUND", 422)
        if product["price_fen"] * prefill["quantity"] > budget["remaining_fen"]:
            raise TaskCardError("订单超过任务剩余预算，请调整商品或数量", "SCHEDULED_BUDGET_EXCEEDED", 409)
    funding = await funding_for_payment(cc.db, cc.user_id, cc.session_id)
    try:
        created = await shop_reads.SHOPS[entry["shop"]]["orders"].create_order(
            customer_user_id=cc.user_id, product_id=prefill["product_id"], quantity=prefill["quantity"],
            idempotency_key=f"NOVA-CARD-{entry[ID]}"[:64],
            **({"funding_hold_id": funding.hold_id} if funding else {}))
    except (FlowerShopError, CakeShopError) as error:
        raise TaskCardError(error.message, error.code, 422) from error
    entry["order_id"] = created["order_id"]


@audited("shop")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: ShopChanges) -> dict:
    """新建（card_id 为 None）或修改一张订单卡，submit=true 时按卡上内容提交订单。本人与模型都只走这里。"""
    cc = context
    payload = ["shop.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    state = copy_state(row)
    if card_id is None:
        entry = {ID: uuid4().hex, "origin_request_id": cc.request_id, "shop": None, "prefill": {},
                 "notice": None, "order_id": None, "closed": False, "card_version": 0}
        state[GROUP] = (list(state.get(GROUP, [])) + [entry])[-MAX_TASKS:]
        before = {}
    else:
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "SHOP_CARD_NO_CHANGE", 422)
        entry = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, entry, expected_version)
        if entry.get("closed"):
            raise TaskCardError("这张订单卡已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        if entry.get("order_id") and (changes.submit or set(changes.set.model_dump(exclude_none=True)) - {"payment_account_id"}
                                      or set(changes.clear) - {"payment_account_id"}):
            # 下单后商品和数量以订单为准，只能更换付款账户。
            raise TaskCardError("订单已提交，商品和数量不能再改；如需更换付款账户可直接修改", "SHOP_TASK_ORDERED", 409)
        before = {"shop": entry.get("shop"), **(entry.get("prefill") or {}),
                  "payment_account_id": entry.get("payment_account_id")}
    changes, rejected = await _validate(cc, entry, changes)
    _apply(entry, changes)
    after = {"shop": entry.get("shop"), **entry["prefill"], "payment_account_id": entry.get("payment_account_id")}
    changed = (["新建任务卡"] if card_id is None else []) + [
        label for key, label in FIELD_LABELS.items() if before.get(key) != after.get(key)]
    extra = {}
    if changes.submit and not (rejected and cc.actor == "agent"):
        # 有字段未能确认时不替用户提交，先让本人在卡上核对。下单被拒绝时字段仍保存，原因写入卡片提示。
        try:
            await _submit(cc, entry)
            changed.append("提交订单")
        except TaskCardError as error:
            entry["notice"] = error.message
            extra = {"submit_error": {"code": error.code, "message": error.message}}
            if card_id is not None and not changed:
                changed.append("提示")
    if card_id is not None and not changed:
        result = await card_result(cc, row, VIEW_GROUP, ID, card_id, changed=[], rejected=rejected,
                                   error="SHOP_CARD_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    changed = [item for item in changed if item != "提示"]
    return await card_result(cc, row, VIEW_GROUP, ID, entry[ID], changed=changed, rejected=rejected, **extra)


@audited("shop")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["shop.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, entry, expected_version)
    if entry.get("order_id"):
        raise TaskCardError("订单已提交，请在订单卡片中付款或拒绝付款申请", "SHOP_TASK_ORDERED", 409)
    if entry.get("closed"):
        raise TaskCardError("这张订单卡已结束", "TASK_NOT_CANCELLABLE", 409)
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


async def ground_agent_changes(cc: CardContext, changes: ShopChanges) -> tuple[ShopChanges, list[str]]:
    """“这个商品”沿用本人在店铺页选中的商品：模型未给商品时，按页面选中的商品补上。"""
    values = changes.set
    page_shop = getattr(cc.page, "shop", None) if cc.page is not None else None
    if values.product_id is None and page_shop is not None and values.shop in (None, page_shop.shop):
        selected = getattr(page_shop, "selected", None)
        if selected is not None and getattr(selected, "type", None) == "product" and selected.id:
            values = values.model_copy(update={"shop": page_shop.shop, "product_id": selected.id})
    elif values.shop is None and page_shop is not None and values.product_id is not None:
        values = values.model_copy(update={"shop": page_shop.shop})
    return changes.model_copy(update={"set": values}), []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    if result.get("error") == "SHOP_CARD_NO_CHANGE":
        return "订单卡上已是这些内容，没有修改。"
    if card.get("status") == "CANCELLED":
        return "这张订单卡已取消。"
    order = card.get("order")
    if order:
        return (f"订单已提交：{order['product_name']} × {order['quantity']}，合计 {order['total_fen'] / 100:.2f} 元。"
                "店铺已向银行发起付款申请，尚未扣款；请本人在订单卡片上选择付款账户并确认付款，NOVA 不能代为付款。")
    text = "已在聊天中打开订单卡，尚未下单"
    if result.get("submit_error"):
        text += "：" + result["submit_error"]["message"]
    if card.get("missing_fields"):
        text += "；还需补充：" + "、".join(card["missing_fields"])
    text += "。补全后可提交订单，付款仍由本人确认。"
    changed = [item for item in result.get("changed", []) if item != "新建任务卡"]
    if changed:
        text = "已更新" + "、".join(changed) + "。" + text
    rejected = [*rejected, *result.get("rejected", [])]
    if rejected:
        text += "\n未能确认以下字段，未写入：" + "、".join(rejected) + "。"
    return text
