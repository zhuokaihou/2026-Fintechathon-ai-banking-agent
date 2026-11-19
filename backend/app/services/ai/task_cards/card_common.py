"""银行卡业务三张任务卡的公共部分：申请虚拟卡卡、选卡卡、综合卡。

三张卡都存放在 NovaSessionORM.state["card_operations"]，以条目的 kind 区分：
- virtual：申请虚拟卡，选择关联借记账户；
- select：选卡卡，用户没说清是哪张卡时打开，记录本人原本要办的事（intent），只让本人选卡；
- card：综合卡，绑定一张银行卡，可同时记录多项修改，一次生成确认信息、一次确认。
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .base import (CardContext, FINISHED_STATUSES, TaskCardError, bump, card_result, check_version, copy_state,
                   load_session, receipt, record_receipt)

GROUP, ID = "card_operations", "entry_id"
MAX_TASKS = 30
YUAN = r"^\d{1,9}(\.\d{1,2})?$"
CHANNELS = {"online_enabled": "线上支付", "atm_enabled": "ATM取现", "overseas_enabled": "境外交易",
            "contactless_enabled": "免密/闪付"}
AMOUNTS = {"single_txn_limit": "单笔限额", "daily_txn_limit": "单日限额", "credit_limit": "信用额度"}
OPEN_OPERATION = {"AWAITING_CONFIRMATION", "AWAITING_MFA", "AUTHORIZED"}

# 综合卡上的栏目（横条）：前三个是设置类，可以和锁卡/解锁合并成一次办理；后面是改变卡片状态的操作。
TAB_LABELS = {"card_set_transaction_limits": "交易限额", "card_adjust_credit_limit": "调整额度",
              "card_set_channels": "交易渠道", "card_lock": "锁卡", "card_unlock": "解锁",
              "card_cancel_virtual": "注销虚拟卡", "card_report_lost": "挂失", "card_reissue": "补卡"}
SETTING_TABS = ("card_set_transaction_limits", "card_adjust_credit_limit", "card_set_channels")
STATUS_ACTIONS = ("card_lock", "card_unlock", "card_cancel_virtual", "card_report_lost", "card_reissue")
# 办理后卡片不能再改设置的操作：只能单独办理，不能与其他修改合并。
EXCLUSIVE_ACTIONS = ("card_cancel_virtual", "card_report_lost", "card_reissue")
STATUS_LABELS = {"card_lock": "锁定卡片", "card_unlock": "解锁卡片", "card_cancel_virtual": "注销虚拟卡",
                 "card_report_lost": "卡片挂失", "card_reissue": "挂失补卡"}
TabName = Literal["card_set_transaction_limits", "card_adjust_credit_limit", "card_set_channels", "card_lock",
                  "card_unlock", "card_cancel_virtual", "card_report_lost", "card_reissue"]
StatusActionName = Literal["card_lock", "card_unlock", "card_cancel_virtual", "card_report_lost", "card_reissue"]


class CardSettingValues(BaseModel):
    """综合卡与选卡卡共用的修改内容：要显示的栏目、要办理的状态操作、新的限额/额度与渠道开关。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    tab: TabName | None = Field(default=None, description=(
        "卡上当前显示的栏目（横条），只影响显示、不代表要办理；须是 options.tabs 中 available 的一项"))
    status_action: StatusActionName | None = Field(default=None, description=(
        "本次要办理的卡片状态操作（锁卡、解锁、注销虚拟卡、挂失、补卡），一次最多一项；须是 options.status_actions 中 "
        "available 的一项。锁卡/解锁可与限额、额度、渠道修改一起办理；注销、挂失、补卡只能单独办理"))
    single_txn_limit: str | None = Field(default=None, pattern=YUAN, description="新的单笔交易限额，单位元")
    daily_txn_limit: str | None = Field(default=None, pattern=YUAN, description="新的单日交易限额，单位元")
    credit_limit: str | None = Field(default=None, pattern=YUAN, description="新的信用额度，单位元（仅信用卡）")
    online_enabled: bool | None = Field(default=None, description="是否开启线上支付")
    atm_enabled: bool | None = Field(default=None, description="是否开启 ATM 取现")
    overseas_enabled: bool | None = Field(default=None, description="是否开启境外交易")
    contactless_enabled: bool | None = Field(default=None, description="是否开启免密/闪付")


def setting_values(values: BaseModel) -> dict:
    """修改内容中属于卡片设置（限额、额度、渠道）的部分。"""
    return {key: value for key, value in values.model_dump(exclude_none=True).items() if key in AMOUNTS or key in CHANNELS}


# --------------------------------------------------------------------------- 银行事实

def masked(value: str) -> str:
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


def card_label(card: dict) -> str:
    from ...bank import card_service
    kind = "信用卡" if card["card_type"] == "CREDIT" else "虚拟借记卡" if card["is_virtual"] else "借记卡"
    return f"{kind} · {masked(card['card_number'])} · {card_service.STATUS_LABELS.get(card['status'], card['status'])}"


def status_actions(card: dict) -> list[str]:
    """这张卡当前可以办理的状态操作，与卡片页可点的操作一致。"""
    status = card["status"]
    closed = status in {"LOST", "CANCELLED"}
    rules = {"card_lock": status == "ACTIVE", "card_unlock": status == "LOCKED",
             "card_cancel_virtual": not closed and card["is_virtual"], "card_report_lost": not closed,
             "card_reissue": status == "LOST" and not card.get("replaced_by_card_id")}
    return [action for action in STATUS_ACTIONS if rules[action]]


def tabs(card: dict, status_action: str | None) -> list[str]:
    """综合卡上可用的栏目。卡片锁定时，同时选了解锁才可以改设置（先解锁、再改设置）。"""
    settings = card["status"] == "ACTIVE" or (card["status"] == "LOCKED" and status_action == "card_unlock")
    available = []
    if settings:
        available += ["card_set_transaction_limits", *(["card_adjust_credit_limit"] if card["card_type"] == "CREDIT" else []),
                      "card_set_channels"]
    return available + status_actions(card)


def eligible(card: dict, intent: dict) -> bool:
    """选卡卡上列出的卡：能办理本人原本要办的事；没说要办什么时，列出还能办理任何操作的卡。"""
    status_action = intent.get("status_action")
    if status_action and status_action not in status_actions(card):
        return False
    available = tabs(card, status_action)
    wanted = [intent["tab"]] if intent.get("tab") else []
    wanted += [tab for tab, keys in (("card_set_transaction_limits", ("single_txn_limit", "daily_txn_limit")),
                                     ("card_adjust_credit_limit", ("credit_limit",)), ("card_set_channels", tuple(CHANNELS)))
               if any(key in (intent.get("prefill") or {}) for key in keys)]
    return all(tab in available for tab in wanted) if wanted else bool(available)


def yuan(fen) -> str | None:
    return f"{fen / 100:.2f}" if fen is not None else None


def money(text: str | None) -> str:
    return f"{float(text):,.2f} 元" if text not in (None, "") else "—"


# --------------------------------------------------------------------------- 条目与确认单

def kind_of(entry: dict) -> str:
    if entry.get("kind"):
        return entry["kind"]
    if entry.get("action") == "card_apply_virtual":
        return "virtual"
    return "card" if entry.get("card_id") else "select"


def find_kind_entry(state: dict, card_id: str, kind: str, label: str) -> dict:
    entry = next((item for item in state.get(GROUP, []) if item.get(ID) == card_id and kind_of(item) == kind), None)
    if entry is None:
        raise TaskCardError(f"指定的{label}任务卡不存在或不属于当前会话", "TASK_CARD_NOT_FOUND", 404)
    return entry


async def operation_of(db, user_id: str, entry: dict) -> dict | None:
    from ....models.card import CardOperationORM
    from ...card_operations import operation_view
    if not entry.get("operation_id"):
        return None
    row = await db.get(CardOperationORM, entry["operation_id"], populate_existing=True)
    if row is None or row.user_id != user_id:
        return None
    return operation_view(row).model_dump(mode="json")


def card_status(entry: dict, operation: dict | None) -> str:
    if entry.get("switched_to"):
        return "COMPLETED"
    if entry.get("closed"):
        return "CANCELLED"
    if operation and (operation["status"] in OPEN_OPERATION or operation["status"] == "COMPLETED"):
        return operation["status"]
    return "DRAFT"


def masked_change(change: dict) -> dict:
    """关联账户等号码只给出尾号。"""
    if change.get("field") != "account_id":
        return change
    return {**change, **{key: masked(change[key]) for key in ("before", "after") if change.get(key)}}


def operation_summary(operation: dict | None) -> dict | None:
    if not operation:
        return None
    return {**{key: operation.get(key) for key in (
        "operation_id", "action", "batch_actions", "status", "permission_level", "requires_mfa", "expires_at",
        "allowed_actions", "message", "result")},
        "changes": [masked_change(item) for item in operation.get("changes") or []]}


def awaiting(status: str) -> list[str]:
    return (["等待本人在卡片上确认"] if status == "AWAITING_CONFIRMATION" else
            ["等待本人在卡片上输入验证码"] if status == "AWAITING_MFA" else [])


async def cancel_open_preview(cc: CardContext, entry: dict, *, allow_mfa: bool = False) -> None:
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


async def open_operation(cc: CardContext, entry: dict, **request) -> None:
    """让银行按卡上内容开出待确认单（不执行），并把它设为本对话当前办理中的卡片操作。"""
    from uuid import uuid4
    from ....integrations.card_authorization import CardAuthorizationError
    from ....schemas.cards import CardOperationCreate
    from ...bank.transfer_service import BankError
    from ...card_operations import open_preview
    await cancel_open_preview(cc, entry)
    try:
        row = await open_preview(cc.db, user_id=cc.user_id, request=CardOperationCreate(
            operation_id=f"NOVA-{uuid4().hex}", **request))
    except (BankError, CardAuthorizationError) as error:
        raise TaskCardError(error.message, error.code, getattr(error, "status_code", 422)) from error
    except ValueError as error:
        raise TaskCardError(str(error), "CARD_TASK_INVALID", 422) from error
    entry["operation_id"] = row.operation_id
    await _focus(cc, row.operation_id)


async def _focus(cc: CardContext, operation_id: str) -> None:
    from types import SimpleNamespace
    from .. import task_flow
    ctx = SimpleNamespace(db=cc.db, user_id=cc.user_id, session_id=cc.session_id)
    flow_row, data = await task_flow.load(ctx)
    active = data.get("active") or {}
    if not active or active.get("type") == "card":
        data["active"] = {"type": "card", "id": operation_id}
        await task_flow.save(ctx, flow_row, data)


async def submit_after_save(cc: CardContext, entry_id: str, kind: str, label: str, submit) -> dict:
    """先保存卡上字段，再让银行开单：银行要求调整时字段仍保留，原因写入卡片提示。返回附加结果。"""
    row = await load_session(cc)
    state = copy_state(row)
    entry = find_kind_entry(state, entry_id, kind, label)
    extra: dict = {}
    try:
        await submit(entry)
    except TaskCardError as error:
        await cc.db.rollback()
        row = await load_session(cc)
        state = copy_state(row)
        entry = find_kind_entry(state, entry_id, kind, label)
        entry["notice"] = error.message
        extra = {"submit_error": {"code": error.code, "message": error.message}}
    bump(entry)
    row.state = state
    await cc.db.commit()
    return {"row": row, **extra}


async def close(cc: CardContext, *, card_id: str, expected_version: int | None, kind: str, label: str) -> dict:
    """关闭任务卡并撤销尚未完成的确认单；银行卡设置不因此改变。"""
    receipt_id, payload_digest, previous = await receipt(cc, [f"{kind}.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    entry = find_kind_entry(state, card_id, kind, label)
    check_version(cc, entry, expected_version)
    operation = await operation_of(cc.db, cc.user_id, entry)
    if entry.get("closed") or (operation and operation["status"] in {"COMPLETED", "AUTHORIZED"}):
        raise TaskCardError("这张卡片任务已授权或已结束，不能取消", "TASK_NOT_CANCELLABLE", 409)
    await cancel_open_preview(cc, entry, allow_mfa=True)
    entry["closed"] = True
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    return {**await card_result(cc, row, GROUP, ID, card_id), "card": {"card_id": card_id, "status": "CANCELLED"}}


async def read(cc: CardContext, card_type: str, card_id: str | None, label: str) -> dict:
    from ..nova_session_view import get_session
    try:
        view = await get_session(cc.db, cc.user_id, cc.session_id)
    except Exception as error:
        if getattr(error, "code", None) == "SESSION_NOT_FOUND":
            return {"cards": []}
        raise
    cards = [item["card"] for item in view.get(GROUP, []) if (item.get("card") or {}).get("card_type") == card_type]
    if card_id is None:
        return {"cards": [card for card in cards if card["status"] not in FINISHED_STATUSES]}
    card = next((card for card in cards if card["card_id"] == card_id), None)
    if card is None:
        raise TaskCardError(f"指定的{label}任务卡不存在、已结束或不属于当前会话", "TASK_CARD_NOT_FOUND", 404)
    return {"card": card}


def change_text(change: dict, value) -> str:
    from ...bank import card_service
    if value is None:
        return "无"
    if isinstance(value, bool):
        return "开启" if value else "关闭"
    if change.get("unit") == "fen" and isinstance(value, int):
        return f"{value / 100:,.2f} 元"
    return card_service.STATUS_LABELS.get(str(value), str(value))


def operation_reply(card: dict, title: str) -> str | None:
    """确认单已生成、已完成或卡片已关闭时的回复；其余情况返回 None 由各卡自行说明。"""
    status = card.get("status")
    if status == "CANCELLED":
        return "卡片任务已关闭，未完成的确认已撤销；银行卡设置没有改变。"
    if status == "COMPLETED":
        return f"{title}已由本人确认完成。"
    operation = card.get("operation")
    if operation and status in {"AWAITING_CONFIRMATION", "AWAITING_MFA"}:
        lines = "；".join(f"{item['label']}：{change_text(item, item.get('before'))} → {change_text(item, item.get('after'))}"
                         for item in operation.get("changes") or [])
        return (f"银行已为{title}生成确认信息，尚未执行" + (f"：{lines}" if lines else "") + "。"
                "请本人在卡片上核对并确认" + ("，再输入验证码完成强验证" if operation.get("requires_mfa") else "")
                + "；NOVA 不能代为确认或输入验证码。")
    return None
