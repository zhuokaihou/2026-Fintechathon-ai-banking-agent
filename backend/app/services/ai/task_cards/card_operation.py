"""银行卡操作任务卡：申请虚拟卡、锁卡/解锁、挂失、补卡、注销虚拟卡、调整限额/额度/渠道。

数据源是 NovaSessionORM.state["card_operations"] 的条目：action、card_id、prefill（各操作的填写值）、
notice（银行提示）、operation_id（已生成的待确认单）。本人在卡上切换操作、选卡、填写和“生成确认信息”，
与模型 manage_task_card 写入、submit=true 都只走 apply_changes()。
生成确认信息只让银行开出待确认单，不执行；确认和验证码只能由本人在卡片上完成。
"""
from __future__ import annotations

import re
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...audit.spans import audited
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "card_operations", "entry_id", "card_operations", "卡片操作"
MAX_TASKS = 30
YUAN = r"^\d{1,9}(\.\d{1,2})?$"
CHANNELS = {"online_enabled": "线上支付", "atm_enabled": "ATM取现", "overseas_enabled": "境外交易",
            "contactless_enabled": "免密/闪付"}
AMOUNTS = {"single_txn_limit": "单笔限额", "daily_txn_limit": "单日限额", "credit_limit": "新信用额度"}
FIELD_LABELS = {"action": "操作", "card_id": "目标卡片", "account_id": "关联借记账户", **AMOUNTS, **CHANNELS}
OPEN_OPERATION = {"AWAITING_CONFIRMATION", "AWAITING_MFA", "AUTHORIZED"}
CardActionName = Literal["card_apply_virtual", "card_set_transaction_limits", "card_adjust_credit_limit",
                         "card_unlock", "card_report_lost", "card_lock", "card_cancel_virtual", "card_reissue",
                         "card_set_channels"]
ClearableField = Literal["card_id", "account_id", "single_txn_limit", "daily_txn_limit", "credit_limit"]


class CardOperationFieldValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: CardActionName | None = Field(default=None, description=(
        "要办理的操作，须是所选卡片 options.cards[].available_actions 中的一项；申请虚拟卡不需要选卡"))
    card_id: str | None = Field(default=None, min_length=1, max_length=32,
        description="目标卡片：填 options.cards 中的 option_id；勿填卡号或尾号")
    account_id: str | None = Field(default=None, min_length=1, max_length=32,
        description="申请虚拟卡时关联的借记账户：填 options.accounts 中的 option_id")
    single_txn_limit: str | None = Field(default=None, pattern=YUAN, description="新的单笔交易限额，单位元")
    daily_txn_limit: str | None = Field(default=None, pattern=YUAN, description="新的单日交易限额，单位元")
    credit_limit: str | None = Field(default=None, pattern=YUAN, description="新的信用额度，单位元")
    online_enabled: bool | None = Field(default=None, description="是否开启线上支付")
    atm_enabled: bool | None = Field(default=None, description="是否开启 ATM 取现")
    overseas_enabled: bool | None = Field(default=None, description="是否开启境外交易")
    contactless_enabled: bool | None = Field(default=None, description="是否开启免密/闪付")


class CardOperationChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    set: CardOperationFieldValues = Field(default_factory=CardOperationFieldValues, description="要写入卡片的字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=5,
        description="要清空的字段；清空限额或额度即恢复为卡片当前值")
    submit: bool = Field(default=False, description=(
        "true 表示按卡上内容让银行生成确认信息（待本人确认的变更明细，不执行）。用户明确要办理且信息齐全时填 true"))

    @model_validator(mode="after")
    def consistent(self):
        if set(self.set.model_dump(exclude_none=True)) & set(self.clear):
            raise ValueError("同一字段不能同时写入和清空")
        return self

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True) and not self.clear and not self.submit


# --------------------------------------------------------------------------- 卡片视图

def available_actions(card: dict) -> list[str]:
    """与卡片页、聊天卡片上可点的操作栏目一致。"""
    status = card["status"]
    active, closed = status == "ACTIVE", status in {"LOST", "CANCELLED"}
    rules = {
        "card_set_transaction_limits": active, "card_adjust_credit_limit": active and card["card_type"] == "CREDIT",
        "card_set_channels": active, "card_lock": active, "card_unlock": status == "LOCKED",
        "card_cancel_virtual": not closed and card["is_virtual"], "card_report_lost": not closed,
        "card_reissue": status == "LOST" and not card.get("replaced_by_card_id"),
    }
    return [action for action, allowed in rules.items() if allowed]


def _masked(value: str) -> str:
    return "****" + re.sub(r"\D", "", value or "")[-4:]


async def bank_cards(db, user_id: str) -> list[dict]:
    from ....schemas.cards import CardView
    from ...bank import card_service
    return [CardView.model_validate(row).model_dump(mode="json")
            for row in await card_service.list_cards(db, user_id=user_id)]


async def debit_accounts(db, user_id: str) -> list[dict]:
    from ...bank.transfer_service import transfer_payer_accounts
    return [item for item in await transfer_payer_accounts(db, subject_user_id=user_id)
            if item.get("account_type") in {"savings", "checking"}]


async def operation_of(db, user_id: str, entry: dict) -> dict | None:
    from ....models.card import CardOperationORM
    from ...card_operations import operation_view
    if not entry.get("operation_id"):
        return None
    row = await db.get(CardOperationORM, entry["operation_id"], populate_existing=True)
    if row is None or row.user_id != user_id:
        return None
    return operation_view(row).model_dump(mode="json")


def _yuan(fen) -> str | None:
    return f"{fen / 100:.2f}" if fen is not None else None


def effective(entry: dict, card: dict | None, accounts: list[dict]) -> dict:
    """卡上表单当前显示的值：已填写的值优先，未填写的限额、额度和渠道沿用卡片当前设置。"""
    prefill = entry.get("prefill") or {}
    values = {"account_id": prefill.get("account_id") or (accounts[0]["account_id"] if accounts else None)}
    for key in AMOUNTS:
        values[key] = prefill.get(key) or (_yuan(card.get(key + "_fen")) if card else None)
    for key in CHANNELS:
        values[key] = prefill[key] if isinstance(prefill.get(key), bool) else (card.get(key) if card else None)
    return values


def _required(action: str) -> set[str]:
    from ....schemas.cards import ACTION_FIELDS
    return ACTION_FIELDS[action]


def _missing(entry: dict, card: dict | None, values: dict) -> list[str]:
    action = entry["action"]
    missing = [name for name in _required(action) if name == "card_id" and card is None
               or name != "card_id" and values.get(name) in (None, "")]
    return list(dict.fromkeys(FIELD_LABELS[name] if name not in CHANNELS else "渠道开关" for name in missing))


def _status(entry: dict, operation: dict | None) -> str:
    if entry.get("closed"):
        return "CANCELLED"
    if operation and (operation["status"] in OPEN_OPERATION or operation["status"] == "COMPLETED"):
        return operation["status"]
    return "DRAFT"


def card_view(entry: dict, cards: list[dict], accounts: list[dict], operation: dict | None) -> dict:
    """卡上展示的全部内容：可办理的操作、可选卡片及其当前设置、填写值、银行返回的确认信息与状态。"""
    from ...card_operations import ACTION_LABELS
    card = next((item for item in cards if item["card_id"] == entry.get("card_id")), None)
    action = entry["action"]
    values = effective(entry, card, accounts)
    status = _status(entry, operation)
    required = _required(action)
    fields = {"action": action, "action_label": ACTION_LABELS[action], "card_id": entry.get("card_id"),
              "card_label": _card_label(card) if card else None}
    fields.update({key: values[key] for key in required if key != "card_id"})
    if "account_id" in required:
        fields["account_label"] = next((item["label"] for item in accounts if item["account_id"] == values["account_id"]), None)
    current = {key: card.get(key) for key in (
        "status", "card_type", "is_virtual", "single_txn_limit_fen", "daily_txn_limit_fen", "single_txn_cap_fen",
        "daily_txn_cap_fen", "credit_limit_fen", "credit_limit_cap_fen", "used_credit_fen", *CHANNELS)} if card else None
    editable = status in {"DRAFT", "AWAITING_CONFIRMATION"}
    return {
        "card_id": entry[ID], "card_type": "card_operation", "version": entry.get("card_version", 0),
        "status": status, "fields": fields, "current_card": current,
        "options": {
            "actions": [{"option_id": key, "label": label, "available": card is None and key == "card_apply_virtual"
                         or bool(card) and key in available_actions(card), "selected": key == action}
                        for key, label in ACTION_LABELS.items()],
            "cards": [{"option_id": item["card_id"], "label": _card_label(item),
                       "available_actions": available_actions(item), "selected": item["card_id"] == entry.get("card_id")}
                      for item in cards if action == "card_apply_virtual" or action in available_actions(item)
                      or item["card_id"] == entry.get("card_id")],
            "accounts": [{"option_id": item["account_id"], "label": item["label"],
                          "selected": item["account_id"] == values["account_id"]} for item in accounts]
            if action == "card_apply_virtual" else [],
        },
        "missing_fields": _missing(entry, card, values) if editable else [],
        "notice": entry.get("notice"),
        "operation": {**{key: operation.get(key) for key in (
            "operation_id", "action", "status", "permission_level", "requires_mfa", "expires_at",
            "allowed_actions", "message", "result")},
            "changes": [_masked_change(item) for item in operation.get("changes") or []]} if operation else None,
        "awaiting_user": (["等待本人在卡片上确认"] if status == "AWAITING_CONFIRMATION" else
                          ["等待本人在卡片上输入验证码"] if status == "AWAITING_MFA" else []),
        "editable": editable,
        "cancellable": status in {"DRAFT", "AWAITING_CONFIRMATION", "AWAITING_MFA"},
        "agent_released": bool(entry.get("agent_released")),
    }


def _masked_change(change: dict) -> dict:
    """关联账户等号码只给出尾号。"""
    if change.get("field") != "account_id":
        return change
    return {**change, **{key: _masked(change[key]) for key in ("before", "after") if change.get(key)}}


def _card_label(card: dict) -> str:
    from ...bank import card_service
    kind = "信用卡" if card["card_type"] == "CREDIT" else "虚拟借记卡" if card["is_virtual"] else "借记卡"
    return f"{kind} · {_masked(card['card_number'])} · {card_service.STATUS_LABELS.get(card['status'], card['status'])}"


# --------------------------------------------------------------------------- 写入

def _validate(cc: CardContext, entry: dict, changes: CardOperationChanges, cards: list[dict],
              accounts: list[dict]) -> tuple[CardOperationChanges, list[str]]:
    """卡片、账户须来自卡上选项，操作须是所选卡片可办理的。按字段降级：模型给出的值不合格时只丢弃这一项。"""
    values = changes.set
    rejected: list[str] = []

    def drop(name: str, message: str, code: str):
        nonlocal values
        if cc.actor == "user":
            raise TaskCardError(message, code, 422)
        rejected.append(FIELD_LABELS[name])
        values = values.model_copy(update={name: None})

    if values.card_id is not None and values.card_id not in {item["card_id"] for item in cards}:
        drop("card_id", "卡片不存在或不属于本人", "CARD_NOT_FOUND")
    if values.account_id is not None and values.account_id not in {item["account_id"] for item in accounts}:
        drop("account_id", "关联账户不在可选借记账户中", "ACCOUNT_INVALID")
    card_id = values.card_id or (None if "card_id" in changes.clear else entry.get("card_id"))
    action = values.action or entry.get("action")
    card = next((item for item in cards if item["card_id"] == card_id), None)
    if card is not None and action != "card_apply_virtual" and action not in available_actions(card):
        if values.action is not None:
            drop("action", "这张卡当前不能办理该操作", "CARD_ACTION_UNAVAILABLE")
        elif values.card_id is not None:
            drop("card_id", "所选卡片当前不能办理该操作", "CARD_ACTION_UNAVAILABLE")
    return changes.model_copy(update={"set": values}), rejected


def _apply(entry: dict, changes: CardOperationChanges) -> None:
    values = changes.set.model_dump(exclude_none=True)
    prefill = dict(entry.get("prefill") or {})
    for key in changes.clear:
        if key == "card_id":
            entry["card_id"] = None
        else:
            prefill.pop(key, None)
    if "action" in values:
        entry["action"] = values.pop("action")
    if "card_id" in values:
        if values["card_id"] != entry.get("card_id"):
            # 换卡后限额、额度和渠道沿用新卡的当前设置，除非本次同时写入。
            prefill = {key: value for key, value in prefill.items() if key == "account_id"}
        entry["card_id"] = values.pop("card_id")
    prefill.update(values)
    entry["prefill"] = prefill
    entry["notice"] = None


def _snapshot(entry: dict) -> dict:
    return {"action": entry.get("action"), "card_id": entry.get("card_id"), **(entry.get("prefill") or {})}


async def _cancel_open_preview(cc: CardContext, entry: dict, *, allow_mfa: bool = False) -> None:
    """卡上内容改变或卡片关闭时撤销尚未确认的旧确认单；本人已确认的单子不能被替换。"""
    from ....integrations.card_authorization import AWAITING_CONFIRMATION, AWAITING_MFA, CardAuthorizationError, cancel
    from ....models.card import CardOperationORM
    if not entry.get("operation_id"):
        return
    row = await cc.db.get(CardOperationORM, entry["operation_id"], with_for_update=True, populate_existing=True)
    if row is None or row.user_id != cc.user_id:
        return
    if row.status == "AUTHORIZED" or (row.status == AWAITING_MFA and not allow_mfa):
        raise TaskCardError("这项卡片操作已由本人确认，请先完成验证或取消原操作", "CARD_TASK_CONFIRMED", 409)
    if row.status in {AWAITING_CONFIRMATION, AWAITING_MFA}:
        try:
            cancel(cc.db, row)
        except CardAuthorizationError as error:
            if error.code != "AUTHORIZATION_EXPIRED":
                raise TaskCardError(error.message, error.code, error.status_code) from error


async def _submit(cc: CardContext, entry: dict, cards: list[dict], accounts: list[dict]) -> None:
    """按卡上内容让银行开出待确认单；不执行。"""
    from ....integrations.card_authorization import CardAuthorizationError
    from ....schemas.cards import CardOperationCreate
    from ...bank.transfer_service import BankError
    from ...card_operations import open_preview
    card = next((item for item in cards if item["card_id"] == entry.get("card_id")), None)
    values = effective(entry, card, accounts)
    missing = _missing(entry, card, values)
    if missing:
        raise TaskCardError("生成确认信息前还需填写：" + "、".join(missing), "CARD_TASK_INCOMPLETE", 422)
    payload = {name: (entry["card_id"] if name == "card_id" else values[name]) for name in _required(entry["action"])}
    await _cancel_open_preview(cc, entry)
    try:
        row = await open_preview(cc.db, user_id=cc.user_id, request=CardOperationCreate(
            operation_id=f"NOVA-{uuid4().hex}", action=entry["action"], **payload))
    except (BankError, CardAuthorizationError) as error:
        raise TaskCardError(error.message, error.code, getattr(error, "status_code", 422)) from error
    except ValueError as error:
        raise TaskCardError(str(error), "CARD_TASK_INVALID", 422) from error
    entry["operation_id"] = row.operation_id


async def _focus(cc: CardContext, operation_id: str) -> None:
    """待确认单成为本对话当前办理中的卡片操作，后续追问按这张卡续接。"""
    from types import SimpleNamespace
    from .. import task_flow
    ctx = SimpleNamespace(db=cc.db, user_id=cc.user_id, session_id=cc.session_id)
    flow_row, data = await task_flow.load(ctx)
    active = data.get("active") or {}
    if not active or active.get("type") == "card":
        data["active"] = {"type": "card", "id": operation_id}
        await task_flow.save(ctx, flow_row, data)


@audited("cards")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: CardOperationChanges) -> dict:
    """新建（card_id 为 None）或修改一张卡片操作卡，submit=true 时让银行生成确认信息。本人与模型都只走这里。"""
    cc = context
    payload = ["card_operation.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    cards, accounts = await bank_cards(cc.db, cc.user_id), await debit_accounts(cc.db, cc.user_id)
    state = copy_state(row)
    if card_id is None:
        entry = {ID: uuid4().hex, "origin_request_id": cc.request_id, "action": "card_set_transaction_limits",
                 "card_id": None, "prefill": {}, "notice": None, "operation_id": None, "closed": False,
                 "card_version": 0}
        if changes.set.action is None and changes.set.card_id:
            # 只指定卡片时停在这张卡第一个可办理的栏目（默认交易限额）。
            card = next((item for item in cards if item["card_id"] == changes.set.card_id), None)
            if card is not None and available_actions(card) and entry["action"] not in available_actions(card):
                entry["action"] = available_actions(card)[0]
        state[GROUP] = (list(state.get(GROUP, [])) + [entry])[-MAX_TASKS:]
        before = {}
    else:
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "CARD_TASK_NO_CHANGE", 422)
        entry = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, entry, expected_version)
        operation = await operation_of(cc.db, cc.user_id, entry)
        if card_view(entry, cards, accounts, operation)["editable"] is False:
            raise TaskCardError("这项卡片操作已确认或已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        before = _snapshot(entry)
    changes, rejected = _validate(cc, entry, changes, cards, accounts)
    _apply(entry, changes)
    after = _snapshot(entry)
    if card_id is None:
        changed = ["新建任务卡"]
    else:
        changed = list(dict.fromkeys(label for key, label in FIELD_LABELS.items() if before.get(key) != after.get(key)))
    submit = changes.submit and not (rejected and cc.actor == "agent")
    if card_id is not None and not changed and not submit:
        result = await card_result(cc, row, VIEW_GROUP, ID, card_id, changed=[], rejected=rejected,
                                   error="CARD_TASK_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    if card_id is not None and changed:
        await _cancel_open_preview(cc, entry)  # 内容变了，旧确认单不再对应卡上内容
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    extra = {}
    if submit:
        # 先保存卡上字段，再让银行开单：银行要求调整时字段仍保留，原因写入卡片提示。
        row = await load_session(cc)
        state = copy_state(row)
        entry = find_entry(state, GROUP, ID, entry[ID], LABEL)
        try:
            await _submit(cc, entry, cards, accounts)
            await _focus(cc, entry["operation_id"])
            changed.append("生成确认信息")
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


@audited("cards")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    """关闭任务卡并撤销尚未完成的确认单；银行卡设置不因此改变。"""
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["card_operation.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, entry, expected_version)
    operation = await operation_of(cc.db, cc.user_id, entry)
    if entry.get("closed") or (operation and operation["status"] in {"COMPLETED", "AUTHORIZED"}):
        raise TaskCardError("这项卡片操作已授权或已结束，不能取消", "TASK_NOT_CANCELLABLE", 409)
    await _cancel_open_preview(cc, entry, allow_mfa=True)
    entry["closed"] = True
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    result = await card_result(cc, row, VIEW_GROUP, ID, card_id)
    result["card"] = card_view(entry, await bank_cards(cc.db, cc.user_id), [],
                               await operation_of(cc.db, cc.user_id, entry))
    return result


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, VIEW_GROUP, ID, card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: CardOperationChanges) -> tuple[CardOperationChanges, list[str]]:
    """“这张卡”沿用本人在卡片页选中的卡片：模型未给卡片且不是申请虚拟卡时按页面选中项补上。"""
    values = changes.set
    page = getattr(cc.page, "cards", None) if cc.page is not None else None
    selected = getattr(page, "selected_card_id", None) if page is not None else None
    if values.card_id is None and selected and values.action != "card_apply_virtual" and "card_id" not in changes.clear:
        return changes.model_copy(update={"set": values.model_copy(update={"card_id": selected})}), []
    return changes, []


def _change_text(change: dict, value) -> str:
    from ...bank import card_service
    if value is None:
        return "无"
    if isinstance(value, bool):
        return "开启" if value else "关闭"
    if change.get("unit") == "fen" and isinstance(value, int):
        return f"{value / 100:.2f} 元"
    return card_service.STATUS_LABELS.get(str(value), str(value))


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    fields = card.get("fields") or {}
    rejected = [*rejected, *result.get("rejected", [])]
    label = fields.get("action_label") or "卡片操作"
    target = f"（{fields['card_label']}）" if fields.get("card_label") else ""
    if result.get("error") == "CARD_TASK_NO_CHANGE":
        text = "卡片操作任务卡上已是这些内容，没有修改。"
    elif card.get("status") == "CANCELLED":
        text = "卡片操作任务卡已关闭，未完成的确认已撤销；银行卡设置没有改变。"
    elif card.get("status") == "COMPLETED":
        text = f"{label}{target}已由本人确认完成。"
    elif card.get("operation") and card["status"] in {"AWAITING_CONFIRMATION", "AWAITING_MFA"}:
        operation = card["operation"]
        lines = "；".join(f"{item['label']}：{_change_text(item, item.get('before'))} → {_change_text(item, item.get('after'))}"
                         for item in operation.get("changes") or [])
        text = (f"银行已为{label}{target}生成确认信息，尚未执行" + (f"：{lines}" if lines else "") + "。"
                "请本人在卡片上核对并确认" + ("，再输入验证码完成强验证" if operation.get("requires_mfa") else "")
                + "；NOVA 不能代为确认或输入验证码。")
    else:
        text = f"已在聊天中打开“{label}”任务卡{target}，尚未生成确认信息"
        if result.get("submit_error"):
            text += "：" + result["submit_error"]["message"]
        if card.get("missing_fields"):
            text += "；还需补充：" + "、".join(card["missing_fields"])
        text += "。核对后生成确认信息，再由本人确认；NOVA 不能代为确认或输入验证码。"
    changed = [item for item in result.get("changed", []) if item not in {"新建任务卡", "生成确认信息"}]
    if changed and card.get("status") not in {"CANCELLED", "COMPLETED"}:
        text = "已更新" + "、".join(changed) + "。" + text
    if rejected:
        text += "\n未能确认以下内容，未写入：" + "、".join(rejected) + "。"
    return text
