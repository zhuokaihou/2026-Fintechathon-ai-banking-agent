"""统一任务卡层：所有业务任务卡的读取、修改、勾选与取消。

一张任务卡只有一个数据源。本人在卡片上的操作（HTTP 接口，actor="user"）和 NOVA 模型的
manage_task_card 工具（actor="agent"）调用的是同一个业务处理器，因此两边的修改效果一致；
前端只按处理器返回的统一卡片视图（card_view）渲染。

接入新业务：在 CARD_TYPES 中注册处理器模块（提供 Changes 模型与 read / apply_changes / cancel / reply），
并在 ManageTaskCardArguments 中增加一个与 card_type 同名的修改字段。
"""
import json
from dataclasses import dataclass
from types import ModuleType
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import transfer as transfer_card
from .base import CardContext, TaskCardError


@dataclass(frozen=True)
class CardType:
    name: str
    label: str
    handler: ModuleType
    changes: type[BaseModel]


CARD_TYPES: dict[str, CardType] = {
    "transfer": CardType("transfer", "转账", transfer_card, transfer_card.TransferChanges),
}
CARD_TYPE_NAMES = tuple(CARD_TYPES)
TOOL_NAME = "manage_task_card"


class ManageTaskCardArguments(BaseModel):
    """一次只操作一张任务卡。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    card_type: Literal["transfer"] = Field(description="任务卡业务类型：transfer 本人向别人付款的转账卡")
    action: Literal["read", "create", "update", "cancel"] = Field(description=(
        "read 读取卡片当前内容（含本人在卡上的最新修改；省略 card_id 时列出该类未完成卡片）；"
        "create 新建一张卡；update 修改、清空字段或勾选候选；cancel 撤销整张卡"))
    card_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "update/cancel 必填，取自可信未完成任务列表或卡片 card_id；create 时留空"))
    card_version: int | None = Field(default=None, ge=0, description=(
        "可选：读卡时看到的 version。填写后若卡片已被本人改过，服务端拒绝并提示重新读取"))
    transfer: transfer_card.TransferChanges | None = Field(default=None, description=(
        "card_type=transfer 时的修改内容。新建时可省略或只填已知字段，生成可补填的草稿"))

    @model_validator(mode="after")
    def consistent(self):
        payloads = {name: getattr(self, name) for name in CARD_TYPES}
        if any(value is not None for name, value in payloads.items() if name != self.card_type):
            raise ValueError("修改内容须放在与 card_type 同名的字段中")
        changes = payloads[self.card_type]
        if self.action == "create" and (self.card_id is not None or self.card_version is not None):
            raise ValueError("新建任务卡不能指定 card_id 或 card_version")
        if self.action in {"update", "cancel"} and self.card_id is None:
            raise ValueError("修改或取消时必须指定现有任务卡 card_id")
        if self.action in {"read", "cancel"} and changes is not None:
            raise ValueError("读取或取消时不能同时修改字段")
        return self

    def changes(self) -> BaseModel:
        value = getattr(self, self.card_type)
        return value if value is not None else CARD_TYPES[self.card_type].changes()


TOOL_DESCRIPTION = (
    "统一的任务卡工具：读取、新建、修改（写入或清空字段）、勾选候选和撤销各业务任务卡。"
    "本人在卡片上的修改与本工具写入的是同一张卡，改之前不确定卡上现状时先 action=read；"
    "读到的卡片与本人在卡上看到的一致：fields 当前值、options 中的全部可选项、missing_fields 缺失项、bank_plan 银行确认信息。"
    "一次调用只操作一张卡；多张卡分别调用。修改只填写要变更的字段，未填写的字段保持不变。"
    "确认交易、验证码和付款只能由本人在卡片上完成，本工具不能代为确认。"
    "当前支持的 card_type：transfer（本人从自己账户向他人立即或定时人民币转账；收款申请即别人向本人付款不属于它）。"
    "转账：新建时收款人、号码、金额、付款账户、备注都可留空，生成待填写草稿；用户要定时转账时填 "
    "execution_mode=scheduled 和带时区的 scheduled_at，没给具体时间就只填 execution_mode 由本人在卡上选时间。"
    "amount_fen 是确定的整数分，按余额比例时用卡片 options.payer_accounts 中对应账户的 available_fen 算出分金额。"
    "换付款账户时从卡片 options.payer_accounts 中按用户所指（尾号、类型、另一张）选一个，把其 option_id 填入 payer_account_id。"
    "用户消息中的手机号/银行卡号对模型隐藏，用 recipient_phone_ref/recipient_card_ref 指定本轮原文中第几处号码。"
    "卡片返回 options.candidates 时向用户列出候选并询问；用户明确选择后用 update 的 select 填该候选 option_id，单独提交。"
)


def tool_registry() -> dict:
    return {TOOL_NAME: {
        "schema": {"type": "function", "function": {
            "name": TOOL_NAME, "description": TOOL_DESCRIPTION,
            "parameters": ManageTaskCardArguments.model_json_schema()}},
        "arguments": ManageTaskCardArguments,
        "execute": manage_task_card,
        "requires_identity": True,
    }}


def is_card_call(name: str, arguments: dict | str | None, card_type: str | None = None) -> bool:
    """按工具名与参数判断一次调用是否针对某类任务卡（用于运行时按业务区分）。"""
    if name != TOOL_NAME:
        return False
    if card_type is None:
        return True
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, TypeError):
            return False
    return isinstance(arguments, dict) and arguments.get("card_type") == card_type


async def manage_task_card(arguments: ManageTaskCardArguments, context) -> dict:
    """模型侧入口：先核验依据，再交给与本人卡片操作相同的业务处理器。"""
    if not all((context.request_id, context.session_id)):
        return {"error": "TASK_CARD_CONTEXT_REQUIRED", "message": "缺少任务卡会话上下文"}
    if arguments.action != "read" and context.serial_focus_only and (
            arguments.action == "create" or arguments.card_id != context.active_entry_id):
        return {"error": "SERIAL_STEP_PENDING", "message": "当前只能补充队列正在办理的任务卡。"}
    from ....integrations.bank_api import get_bank_api
    card_type = CARD_TYPES[arguments.card_type]
    handler = card_type.handler
    cc = CardContext(db=context.db, bank=context.bank_api or get_bank_api(), user_id=context.user_id,
                     session_id=context.session_id, request_id=context.request_id, actor="agent",
                     original_message=context.original_message,
                     reference_results=[*(context.current_tool_results or []), *(context.reference_results or [])])
    try:
        if arguments.action == "read":
            return await handler.read(cc, card_id=arguments.card_id)
        if arguments.action == "cancel":
            result = await handler.cancel(context=cc, card_id=arguments.card_id, expected_version=arguments.card_version)
            return {"reply": handler.reply(result, []), "mode": "model", "tool_calls": [], **result}
        changes, rejected = await handler.ground_agent_changes(cc, arguments.changes())
        if arguments.action == "update" and changes.empty():
            return {"error": "TASK_CARD_FIELDS_NOT_GROUNDED",
                    "message": "要修改的字段都未能确认（" + "、".join(rejected) + "），卡片未改动。" if rejected
                    else "没有提供要修改的字段，请补充具体内容。"}
        result = await handler.apply_changes(context=cc, card_id=arguments.card_id,
                                             expected_version=arguments.card_version, changes=changes)
        return {"reply": handler.reply(result, rejected), "mode": "model", "tool_calls": [], **result}
    except TaskCardError as error:
        await context.db.rollback()
        return {"error": error.code, "message": error.message}


def parse_user_changes(card_type: str, raw: dict) -> BaseModel:
    """本人卡片操作的修改内容，按与模型相同的 Schema 校验；号码位置引用只供模型使用。"""
    if card_type not in CARD_TYPES:
        raise TaskCardError("不支持的任务卡类型", "TASK_CARD_TYPE_UNKNOWN", 404)
    try:
        changes = CARD_TYPES[card_type].changes.model_validate_json(json.dumps(raw, ensure_ascii=False))
    except ValidationError as error:
        first = error.errors()[0]
        raise TaskCardError("卡片内容不合法：" + str(first.get("msg", "")).removeprefix("Value error, "),
                            "FORM_INVALID", 422) from error
    values = getattr(changes, "set", None)
    if values is not None and any(getattr(values, name, None) is not None
                                  for name in ("recipient_phone_ref", "recipient_card_ref")):
        raise TaskCardError("请直接填写完整号码", "FORM_INVALID", 422)
    return changes


async def user_change(cc: CardContext, card_type: str, card_id: str, card_version: int, raw: dict) -> dict:
    changes = parse_user_changes(card_type, raw)
    return await CARD_TYPES[card_type].handler.apply_changes(
        context=cc, card_id=card_id, expected_version=card_version, changes=changes)


async def user_cancel(cc: CardContext, card_type: str, card_id: str, card_version: int) -> dict:
    if card_type not in CARD_TYPES:
        raise TaskCardError("不支持的任务卡类型", "TASK_CARD_TYPE_UNKNOWN", 404)
    return await CARD_TYPES[card_type].handler.cancel(context=cc, card_id=card_id, expected_version=card_version)


async def user_read(cc: CardContext, card_type: str, card_id: str) -> dict:
    if card_type not in CARD_TYPES:
        raise TaskCardError("不支持的任务卡类型", "TASK_CARD_TYPE_UNKNOWN", 404)
    return await CARD_TYPES[card_type].handler.read(cc, card_id=card_id)


__all__ = ["CARD_TYPES", "CARD_TYPE_NAMES", "TOOL_NAME", "CardContext", "ManageTaskCardArguments",
           "TaskCardError", "is_card_call", "manage_task_card", "tool_registry",
           "user_cancel", "user_change", "user_read"]
