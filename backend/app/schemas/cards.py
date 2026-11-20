"""卡片管理公开 HTTP 契约；金额以元输入、以分返回。"""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator

from ..domain import yuan_to_fen
from ..domain.time import as_utc

CardAction = Literal[
    "card_apply_virtual", "card_set_transaction_limits", "card_adjust_credit_limit",
    "card_unlock", "card_report_lost", "card_lock", "card_cancel_virtual", "card_reissue",
    "card_set_channels", "card_batch_update",
]
# 可以合并进一张批量授权单的项目，按此顺序办理：先解锁，再改设置，最后锁卡。
BATCH_ITEM_ACTIONS = ("card_unlock", "card_set_transaction_limits", "card_adjust_credit_limit", "card_set_channels", "card_lock")
CardStatus = Literal["ACTIVE", "LOCKED", "LOST", "CANCELLED"]
CardChannel = Literal["online", "pos", "contactless", "atm", "overseas"]
CHANNEL_FIELDS = ("online_enabled", "atm_enabled", "overseas_enabled", "contactless_enabled")
AMOUNT_FIELDS = ("credit_limit", "single_txn_limit", "daily_txn_limit")

# 每个动作必须且只能携带的字段；其余字段一律拒绝，避免带入未核对参数。
ACTION_FIELDS: dict[str, set[str]] = {
    "card_apply_virtual": {"account_id"},
    "card_set_transaction_limits": {"card_id", "single_txn_limit", "daily_txn_limit"},
    "card_adjust_credit_limit": {"card_id", "credit_limit"},
    "card_unlock": {"card_id"},
    "card_report_lost": {"card_id"},
    "card_lock": {"card_id"},
    "card_cancel_virtual": {"card_id"},
    "card_reissue": {"card_id"},
    "card_set_channels": {"card_id", *CHANNEL_FIELDS},
    "card_batch_update": {"card_id"},
}
OPTIONAL_FIELDS = {"card_id", "account_id", *AMOUNT_FIELDS, *CHANNEL_FIELDS}


def _fen_params(values) -> dict:
    """规范化为银行参数（分）。"""
    params: dict = {}
    if getattr(values, "account_id", None) is not None:
        params["account_id"] = values.account_id
    for name in AMOUNT_FIELDS:
        if getattr(values, name) is not None:
            params[f"{name}_fen"] = yuan_to_fen(getattr(values, name))
    for name in CHANNEL_FIELDS:
        if getattr(values, name) is not None:
            params[name] = getattr(values, name)
    return params


class CardBatchItem(BaseModel):
    """批量修改中的一项：动作及其必需字段（目标卡片由外层统一指定）。"""
    model_config = ConfigDict(extra="forbid")

    action: Literal["card_unlock", "card_set_transaction_limits", "card_adjust_credit_limit", "card_set_channels", "card_lock"]
    credit_limit: Decimal | None = None
    single_txn_limit: Decimal | None = None
    daily_txn_limit: Decimal | None = None
    online_enabled: bool | None = None
    atm_enabled: bool | None = None
    overseas_enabled: bool | None = None
    contactless_enabled: bool | None = None

    @model_validator(mode="after")
    def fields_match_action(self) -> "CardBatchItem":
        required = ACTION_FIELDS[self.action] - {"card_id"}
        provided = {name for name in (*AMOUNT_FIELDS, *CHANNEL_FIELDS) if getattr(self, name) is not None}
        if provided != required:
            raise ValueError(f"{self.action} 需要且只接受字段：{', '.join(sorted(required)) or '无'}")
        for name in AMOUNT_FIELDS:
            if getattr(self, name) is not None:
                yuan_to_fen(getattr(self, name))
        return self


class CardOperationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(min_length=8, max_length=64)
    action: CardAction
    card_id: str | None = Field(default=None, max_length=32)
    account_id: str | None = Field(default=None, max_length=32)
    credit_limit: Decimal | None = None
    single_txn_limit: Decimal | None = None
    daily_txn_limit: Decimal | None = None
    online_enabled: bool | None = None
    atm_enabled: bool | None = None
    overseas_enabled: bool | None = None
    contactless_enabled: bool | None = None
    items: list[CardBatchItem] | None = Field(default=None, max_length=len(BATCH_ITEM_ACTIONS), description=(
        "仅 card_batch_update：同一张卡一次办理的多项修改，至少两项、动作不重复，锁卡与解锁不能同时办理"))

    @model_validator(mode="after")
    def fields_match_action(self) -> "CardOperationCreate":
        required = ACTION_FIELDS[self.action]
        provided = {name for name in OPTIONAL_FIELDS if getattr(self, name) is not None}
        if provided != required:
            raise ValueError(f"{self.action} 需要且只接受字段：{', '.join(sorted(required))}")
        if (self.action == "card_batch_update") != (self.items is not None):
            raise ValueError("只有 card_batch_update 携带 items")
        if self.items is not None:
            actions = [item.action for item in self.items]
            if len(actions) < 2 or len(set(actions)) != len(actions):
                raise ValueError("批量修改至少两项，且每种动作只能出现一次")
            if {"card_lock", "card_unlock"} <= set(actions):
                raise ValueError("锁卡与解锁不能同时办理")
        for name in AMOUNT_FIELDS:
            if getattr(self, name) is not None:
                yuan_to_fen(getattr(self, name))
        return self

    def bank_params(self) -> dict:
        """规范化为银行参数（分），供预览、摘要和受理共用；批量项目按固定顺序排列。"""
        if self.items is not None:
            items = sorted(self.items, key=lambda item: BATCH_ITEM_ACTIONS.index(item.action))
            return {"items": [{"action": item.action, **_fen_params(item)} for item in items]}
        return _fen_params(self)


class CardConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(min_length=64, max_length=64)


class CardVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proof: str = Field(pattern=r"^\d{6}$")
    method: Literal["totp", "sms"] = "totp"
    challenge_id: str | None = Field(default=None, max_length=64)


class CardView(BaseModel):
    card_id: str
    account_id: str
    account_label: str
    card_type: Literal["DEBIT", "CREDIT"]
    is_virtual: bool
    card_number: str
    status: CardStatus
    lock_reason: str | None = None
    credit_limit_fen: int | None = None
    credit_limit_cap_fen: int | None = None
    used_credit_fen: int = 0
    available_credit_fen: int | None = None
    single_txn_limit_fen: int
    daily_txn_limit_fen: int
    single_txn_cap_fen: int
    daily_txn_cap_fen: int
    state_version: int
    lost_reported_at: datetime | None = None
    valid_thru: str | None = None
    online_enabled: bool = True
    atm_enabled: bool = True
    overseas_enabled: bool = False
    contactless_enabled: bool = True
    replaced_by_card_id: str | None = None
    cancelled_at: datetime | None = None

    @field_validator('lost_reported_at', 'cancelled_at')
    @classmethod
    def utc_reported_at(cls, value: datetime | None) -> datetime | None:
        """银行事件按UTC传输，兼容SQLite读取的无时区UTC值。"""
        return as_utc(value, legacy_utc=True) if value is not None else None


class CardChange(BaseModel):
    field: str
    label: str
    before: bool | int | str | None = None
    after: bool | int | str | None = None
    unit: Literal["fen"] | None = None


class CardOperationView(BaseModel):
    operation_id: str
    action: CardAction
    status: str
    permission_level: Literal["green", "yellow", "red"]
    requires_confirmation: bool
    requires_mfa: bool
    digest: str
    card_id: str | None = None
    card: CardView | None = None
    changes: list[CardChange]
    result: CardView | None = None
    error_code: str | None = None
    failed_verifications: int
    expires_at: datetime
    allowed_actions: list[str]
    message: str
    # 批量修改包含的动作（已按办理顺序）；单项操作为空。
    batch_actions: list[str] = Field(default_factory=list)

    @field_validator('expires_at')
    @classmethod
    def utc_expires_at(cls, value: datetime) -> datetime:
        """安全有效期保持现实瞬时，不随浏览器所在地变化。"""
        return as_utc(value, legacy_utc=True)


class CardPurchaseRequest(BaseModel):
    """模拟商户发起的用卡交易；金额以元输入，银行按卡片事实决定批准或拒绝。"""
    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(min_length=8, max_length=64)
    amount: Decimal
    merchant: str = Field(min_length=1, max_length=64)
    channel: CardChannel = "pos"

    @field_validator("amount")
    @classmethod
    def positive_amount(cls, value: Decimal) -> Decimal:
        if yuan_to_fen(value) <= 0:
            raise ValueError("交易金额必须大于0")
        return value

    @field_validator("merchant")
    @classmethod
    def strip_merchant(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("商户名称不能为空")
        return value.strip()


class CardAuthorizationView(BaseModel):
    auth_id: str
    operation_id: str
    card_id: str
    amount_fen: int
    merchant: str
    channel: CardChannel
    approved: bool
    decline_code: str | None = None
    tx_id: str | None = None
    authorized_at: datetime
    message: str

    @field_validator('authorized_at')
    @classmethod
    def utc_authorized_at(cls, value: datetime) -> datetime:
        return as_utc(value, legacy_utc=True)


class CardPurchaseResult(BaseModel):
    authorization: CardAuthorizationView
    card: CardView
