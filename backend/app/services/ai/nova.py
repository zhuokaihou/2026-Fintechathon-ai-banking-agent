"""NOVA 对话入口与工具注册表：安全检查后交给任务图运行时，工具统一经 execute_tool 执行。"""
from ..audit.spans import audited
from ..audit.writer import emit
import asyncio
import json
import re
import inspect
import logging
from datetime import datetime, timezone
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Literal

from fastapi.encoders import jsonable_encoder
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ...domain.time import BUSINESS_TIMEZONE, utc_iso, utc_now
from ..bank.nova_transfer_facts import known_recipients
from .llm import LLMError, get_mode
from .nova_tools import ToolContext, business_tools, OverviewArguments
from .nlu import PHONE, UnderstandingError, get_nlu
from .nlu import TransferTaskExtraction
from .transfer_manager import (
    ManagerError, cancel_chat_task, process_message,
)
from .nova_session_view import get_session
from .collection_manager import (
    CollectionError, ManageCollectionRequestArguments, manage_collection_request,
)
from .payment_request_tools import ManagePaymentRequestsArguments, manage_payment_requests
from ...integrations.bank_api import BankApiError, get_bank_api
from ..orchestration import TaskError
from ..bank.transfer_service import BankError
from ..calendar.events import CalendarError
from .card_subscription_tools import CardTaskError
from ..shop_reads import ShopReadError
from ...integrations.wealth_authorization import WealthPolicyError
from ...security.injection_detector import detect_injection
from ...security.agent_guard import safe_history, strict_json, MAX_ARGUMENT_BYTES
from .parameter_grounding import validate_tool_parameters
from .semantic_bindings import bind_tool_reference
from .capability_catalog import describe_capabilities

EventCallback = Callable[[dict], Awaitable[None]]
logger = logging.getLogger(__name__)


async def _stream_reply(on_event: EventCallback | None, result: dict) -> None:
    """非模型流式路径仍逐段发送最终正文。"""
    if on_event is None or result.get('mode') != 'model':
        return
    reply = result.get('reply') or ''
    for offset in range(0, len(reply), 18):
        await on_event({'type': 'delta', 'text': reply[offset:offset + 18]})
        if offset + 18 < len(reply):
            await asyncio.sleep(0.012)


class TimeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    timezone: str = Field(default=BUSINESS_TIMEZONE, max_length=80)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("请使用合法 IANA 时区，例如 Asia/Shanghai") from None
        return value


class ManageTransferTaskArguments(BaseModel):
    """One explicit card action; empty fields create an editable draft."""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["create", "update", "cancel"]
    chat_task_id: str | None = Field(default=None, min_length=1, max_length=64)
    candidate_id: str | None = Field(default=None, min_length=1, max_length=64,
        description="仅在用户回答同名账户追问时，从当前转账任务候选列表中选择对应 ID")
    recipient: str | None = Field(default=None, min_length=1, max_length=100)
    recipient_phone: str | None = Field(default=None, min_length=1, max_length=32)
    recipient_phone_ref: int | None = Field(default=None, ge=1, le=20)
    recipient_card: str | None = Field(default=None, pattern=r"^\d{16}$")
    recipient_card_ref: int | None = Field(default=None, ge=1, le=20)
    amount_fen: int | None = Field(default=None, ge=1)
    payer_account_id: str | None = Field(default=None, min_length=1, max_length=32)
    note: str | None = Field(default=None, max_length=256)
    clear_note: bool = False
    execution_mode: Literal["instant", "scheduled"] | None = Field(
        default=None, description="执行方式：instant 立即转账；scheduled 定时转账。新建省略时默认立即")
    scheduled_at: datetime | None = Field(
        default=None, description="定时执行的具体时刻，须为带时区的 ISO 8601 时间；例如 2026-10-28T09:00:00+08:00")

    @field_validator("scheduled_at")
    @classmethod
    def schedule_has_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("定时执行时间须包含时区")
        return value

    @model_validator(mode="after")
    def valid_action(self):
        if self.action == "create" and self.chat_task_id is not None:
            raise ValueError("新建转账卡不能指定现有任务 ID")
        if self.candidate_id is not None and self.action != "update":
            raise ValueError("候选账户只能用于补充现有转账任务")
        if self.action in {"update", "cancel"} and self.chat_task_id is None:
            raise ValueError("修改或取消时必须指定现有转账卡 ID")
        if self.clear_note and self.note is not None:
            raise ValueError("不能同时填写和清除备注")
        if self.recipient_phone is not None and not re.fullmatch(PHONE, self.recipient_phone):
            raise ValueError("收款手机号格式不正确")
        if self.recipient_phone is not None and self.recipient_phone_ref is not None:
            raise ValueError("收款手机号和手机号引用只能选择一种")
        if self.recipient_card is not None and self.recipient_card_ref is not None:
            raise ValueError("收款银行卡和银行卡引用只能选择一种")
        if self.execution_mode == "instant" and self.scheduled_at is not None:
            raise ValueError("立即转账不能填写定时执行时间")
        if self.action == "cancel" and (self.execution_mode is not None or self.scheduled_at is not None):
            raise ValueError("取消任务不需要执行方式或时间")
        return self


class GoalStep(BaseModel):
    """多目标请求中的一个可验证目标。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    goal_id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    objective: str = Field(min_length=1, max_length=200)
    depends_on: list[str] = Field(default_factory=list, max_length=8)
    completion_condition: str = Field(min_length=1, max_length=200)
    completion: Literal['result', 'selection', 'settled'] = 'result'


class GoalPlanArguments(BaseModel):
    """仅用于多目标或有条件依赖的请求；单一业务不生成计划。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    execution_mode: Literal["sequential", "parallel", "hybrid"]
    goals: list[GoalStep] = Field(min_length=2, max_length=8)

    @model_validator(mode="after")
    def valid_dag(self):
        ids = [goal.goal_id for goal in self.goals]
        if len(ids) != len(set(ids)):
            raise ValueError("goal_id 不能重复")
        known = set(ids)
        edges = {goal.goal_id: set(goal.depends_on) for goal in self.goals}
        if any(goal_id in dependencies or not dependencies <= known
               for goal_id, dependencies in edges.items()):
            raise ValueError("目标依赖无效")
        remaining = dict(edges)
        while remaining:
            ready = {goal_id for goal_id, dependencies in remaining.items() if not dependencies}
            if not ready:
                raise ValueError("目标依赖必须为无环图")
            remaining = {
                goal_id: dependencies - ready
                for goal_id, dependencies in remaining.items()
                if goal_id not in ready
            }
        return self


def declare_goal_plan(arguments: GoalPlanArguments) -> dict:
    """登记结构化执行意图，不执行任何银行业务。"""
    return {"accepted": True, "plan": arguments.model_dump()}


def get_current_time(arguments: TimeArguments) -> dict:
    now = utc_now()
    return {"server_time_utc": utc_iso(now), "timezone": arguments.timezone,
            "local_time": now.astimezone(ZoneInfo(arguments.timezone)).isoformat(timespec="seconds")}


async def manage_transfer_task(
    arguments: ManageTransferTaskArguments, context: ToolContext,
) -> dict:
    """Apply one model-selected card action without another semantic model call."""
    if not all((context.original_message, context.request_id, context.session_id)):
        return {"error": "TRANSFER_CONTEXT_REQUIRED", "message": "缺少转账会话上下文"}
    if context.serial_focus_only and (
        arguments.action == "create" or arguments.chat_task_id != context.active_entry_id
    ):
        return {"error": "SERIAL_STEP_PENDING", "message": "当前只能补充队列正在办理的转账卡片。"}
    bank = context.bank_api or get_bank_api()
    if arguments.action != "create":
        view = await get_session(context.db, context.user_id, context.session_id)
        task = next((item for item in view["transfer_tasks"] if item["chat_task_id"] == arguments.chat_task_id), None)
        if task is None or task["status"] in {"CANCELLED", "SUCCEEDED", "FAILED"}:
            return {"error": "TRANSFER_TASK_NOT_FOUND",
                    "message": "指定的转账任务不存在、已结束或不属于当前会话"}
        if arguments.action == "cancel":
            cancelled = await cancel_chat_task(context.db, bank, user_id=context.user_id,
                session_id=context.session_id, chat_task_id=arguments.chat_task_id,
                session_version=context.session_version, request_id=context.request_id)
            return {"reply": "这笔转账任务已取消。", "mode": "model", "tool_calls": [], **cancelled}
        if arguments.candidate_id is not None:
            if any((arguments.recipient, arguments.recipient_phone, arguments.recipient_phone_ref,
                    arguments.recipient_card, arguments.recipient_card_ref, arguments.amount_fen,
                    arguments.payer_account_id, arguments.note, arguments.clear_note,
                    arguments.execution_mode, arguments.scheduled_at)):
                return {"error": "CANDIDATE_WITH_FIELDS", "message": "请单独选择候选账户，再补充其他字段。"}
            return await process_message(
                context.db, bank, get_nlu(), user_id=context.user_id,
                message=context.original_message, request_id=context.request_id,
                session_id=context.session_id, session_version=context.session_version,
                allowed_task_id=arguments.chat_task_id, candidate_id=arguments.candidate_id,
                create_session=True,
            )
        if not any((arguments.recipient, arguments.recipient_phone, arguments.recipient_phone_ref,
                    arguments.recipient_card, arguments.recipient_card_ref,
                    arguments.amount_fen, arguments.payer_account_id,
                    arguments.note, arguments.clear_note, arguments.execution_mode,
                    arguments.scheduled_at)):
            return {"reply": "没有提供要修改的信息，请补充具体字段。",
                    "mode": "model", "tool_calls": [], **view}
    if arguments.payer_account_id is not None:
        funding = await bank.transfer_funding_accounts(subject_user_id=context.user_id)
        if arguments.payer_account_id not in {item["account_id"] for item in funding["accounts"]}:
            return {"error": "PAYER_ACCOUNT_INVALID", "message": "付款账户不属于本人当前可转账账户"}
    if arguments.scheduled_at is not None and arguments.scheduled_at.astimezone(timezone.utc) <= utc_now():
        return {"error": "SCHEDULE_TIME_IN_PAST", "message": "定时执行时间必须晚于当前时间"}
    # A model may use a trusted contact query to resolve a reference. Names or
    # numbers with neither user-text nor bank-backed evidence are dropped alone.
    message = context.original_message
    phone_candidates = [match.group() for match in re.finditer(r"(?<!\d)" + PHONE + r"(?!\d)", message)]
    card_candidates = [match.group() for match in re.finditer(r"(?<!\d)\d{16}(?!\d)", message)]
    references = json.dumps([*(context.current_tool_results or []),
                             *(context.reference_results or [])], ensure_ascii=False)
    rejected = []
    recipient = arguments.recipient
    if recipient and recipient not in message and recipient not in references:
        rejected.append("收款人姓名")
        recipient = None
    known = await known_recipients(context.db, context.user_id, recipient) if recipient else []
    phone = arguments.recipient_phone
    if arguments.recipient_phone_ref is not None:
        index = arguments.recipient_phone_ref - 1
        phone = phone_candidates[index] if index < len(phone_candidates) else None
        if phone is None:
            rejected.append("收款手机号引用")
    if phone and phone not in message and not any(item["phone"] == phone for item in known):
        rejected.append("收款手机号")
        phone = None
    card = arguments.recipient_card
    if arguments.recipient_card_ref is not None:
        index = arguments.recipient_card_ref - 1
        card = card_candidates[index] if index < len(card_candidates) else None
        if card is None:
            rejected.append("收款银行卡引用")
    if card and card not in message and not any(item["card"] == card for item in known):
        rejected.append("收款银行卡")
        card = None
    note = arguments.note
    if note and note not in message:
        rejected.append("备注")
        note = None
    decision = TransferTaskExtraction(
        intent="transfer" if arguments.action == "create" else "modify",
        task_action=arguments.action, chat_task_id=arguments.chat_task_id,
    )
    fields = {"intent": decision.intent, "recipient": recipient, "phone": phone,
              "card": card, "amount_fen": arguments.amount_fen,
              "payer": arguments.payer_account_id,
              "note": note, "clear_note": arguments.clear_note,
              "execution_mode": (arguments.execution_mode or
                                 ("scheduled" if arguments.scheduled_at is not None else
                                  "instant" if arguments.action == "create" else None)),
              "scheduled_at": (arguments.scheduled_at.astimezone(timezone.utc).isoformat()
                               if arguments.scheduled_at is not None else None)}
    response = await process_message(
        context.db, bank, get_nlu(), user_id=context.user_id,
        message=message, request_id=context.request_id, session_id=context.session_id,
        session_version=context.session_version,
        allowed_task_id=context.active_entry_id if context.serial_focus_only else None,
        create_session=True, structured_tasks=[(decision, fields)],
        current_tool_results=context.current_tool_results or [],
        serial_only=context.execution_step or context.serial_focus_only,
        serial_focus_only=context.serial_focus_only,
        context=None,
    )
    if rejected:
        response["reply"] += "\n未能确认以下字段，未写入：" + "、".join(rejected) + "。"
    return response


# 核心工具。下方 build_tool_registry() 合并各业务模块，形成完整注册表。
_CORE_TOOLS = {
    "declare_goal_plan": {
        "schema": {"type": "function", "function": {
            "name": "declare_goal_plan",
            "description": (
                "仅当本轮请求包含多个独立目标（包括同一业务的多个操作对象），"
                "或后一步必须依赖前一步结果/条件判断时，"
                "先用此工具提交结构化 Goal Plan。它必须是本轮第一次且唯一一次工具调用；"
                "计划登记后再继续 ReAct 调用业务工具。单一业务请求禁止调用，直接使用业务工具。"
            ),
            "parameters": GoalPlanArguments.model_json_schema(),
        }},
        "arguments": GoalPlanArguments,
        "execute": declare_goal_plan,
    },
    "get_current_time": {
        "schema": {"type": "function", "function": {
            "name": "get_current_time",
            "description": "查询现实世界当前时间。默认北京时间；其他地点使用 IANA 时区。",
            "parameters": TimeArguments.model_json_schema(),
        }},
        "arguments": TimeArguments, "execute": get_current_time,
    },
    "manage_transfer_task": {
        "schema": {"type": "function", "function": {
            "name": "manage_transfer_task",
            "description": (
                "在涉及到从自己账户向他人转账时调用，支持操作：新建转账任务卡，修改、取消某张转账任务卡。"
                "action=create 新建，update 修改指定 chat_task_id，"
                "cancel 取消指定 chat_task_id。新建时收款人、号码、金额、付款账户和备注都可留空，生成待填写草稿；"
                "execution_mode 省略时新建默认为 instant 立即转账；用户指定定时转账时填 scheduled，"
                "并用带时区的 scheduled_at 表示执行时间。用户只要求定时但未给具体时间时仍创建草稿，"
                "由本人在任务卡选择时间。update 可以调整立即/定时方式和定时执行时间。"
                "修改时只填写要变更的字段。用户回答账户候选追问时，update 指定当前任务的 chat_task_id "
                "及候选 candidate_id，单独调用，不同时填写其他字段。amount_fen 是确定的整数分；按余额比例转账时，"
                "先用 get_financial_overview 查询所选账户可用余额，计算出具体分金额后再填写；"
                "本工具不接受比例参数。"
                "用户消息中的手机号/银行卡号会对模型隐藏；可用 recipient_phone_ref/recipient_card_ref "
                "指定本轮原文中第几处对应号码（从1开始），服务端只按模型指定位置核对原值。"
                "一次调用只操作一张任务卡；多位任务卡操作应分别调用。"
                "收款申请是请求别人向本人付款，不能调用本工具。"
            ),
            "parameters": ManageTransferTaskArguments.model_json_schema(),
        }},
        "arguments": ManageTransferTaskArguments,
        "execute": manage_transfer_task,
        "requires_identity": True,
    },
    "manage_collection_request": {
        "schema": {"type": "function", "function": {
            "name": "manage_collection_request",
            "description": (
                "在本人向别人请求付款、向别人收款时调用。钱将进入本人的收款账户；"
                "本人从自己账户向别人付款是转账，应调用 manage_transfer_task；别人向本人发起收款也不属于本工具。"
                "一次调用只操作一张收款任务卡，但一张卡可包含多个付款人。"
                "action=create 新建，target_card_id 留空；action=update 修改、action=cancel 撤销时，"
                "必须传入已有草稿的 target_card_id。多张草稿时先确定用户指的是哪张卡，无法确定就询问。"
                "新建时付款人、金额、AA 方式、收款账户和备注均可留空，生成待填写草稿；"
                "修改时只传要变更的字段，未传字段保留原值。"
                "payers.names 填用户点名的一个或多个付款人姓名/备注名，change=set/add/remove 表示替换、增加或移除；"
                "payers.scope=all_saved_contacts 表示全部已保存联系人，范围词不能填成人名。"
                "amount_fen 是确定的整数分；"
                "split_equally=true 表示所填总额由付款人 AA 均分，false 表示每人各付所填金额；"
                "用户要求平摊总额时必须显式填 true，未提及方式时留空。"
                "去掉或改变卡上的某项设置（如不再均分、去掉某人）用 update 修改该字段，"
                "只有用户不再需要整张收款单时才用 cancel。"
                "一张卡只有一个金额：付款人各自金额不同时，按金额分成多张卡分别处理。"
                "工具核对联系人后自动勾选已保存的姓名或备注名；未知姓名生成预填姓名的新增联系人卡，"
                "手机号、银行卡号和备注名留空。收款账户默认本人第一张可收款银行卡，"
                "可用 receive_account_id 指定本人其他可用账户；"
                "note 可填写备注，clear_note 可清空备注。"
                "本工具只创建或修改草稿；发出收款申请仍须本人在任务卡上操作，不直接扣款。"
            ),
            "parameters": ManageCollectionRequestArguments.model_json_schema(),
        }},
        "arguments": ManageCollectionRequestArguments,
        "execute": manage_collection_request,
        "requires_identity": True,
    },
    "manage_payment_requests": {
        "schema": {"type": "function", "function": {
            "name": "manage_payment_requests",
            "description": ("查看本人可见的现有收款申请，或按对方姓名、金额、创建时间、可信申请 ID 筛选申请。"
                            "action=list 返回当前申请内容；action=cancel 对本人发出的待处理申请打开单笔或批量取消任务卡；"
                            "action=respond 对别人向本人发出的申请打开支付或拒绝任务卡。"
                            "未指定筛选条件时选中该方向所有可处理申请。工具仅打开任务卡，不取消、不支付、不拒绝；"
                            "最终操作必须由本人点击卡片按钮。金额用整数分，时间用带时区的 ISO 8601 边界；"
                            "相对日期先调用 get_current_time 确定时间范围。"),
            "parameters": ManagePaymentRequestsArguments.model_json_schema(),
        }},
        "arguments": ManagePaymentRequestsArguments,
        "execute": manage_payment_requests,
        "requires_identity": True,
    },
}
from .wealth_agent import wealth_tools


def build_tool_registry() -> dict:
    """注册全部可执行工具；每轮实际开放的工具由运行时另行筛选。"""
    registry = dict(_CORE_TOOLS)
    for group in (business_tools(), wealth_tools()):
        duplicate_names = registry.keys() & group.keys()
        if duplicate_names:
            raise ValueError(f"重复注册工具：{', '.join(sorted(duplicate_names))}")
        registry.update(group)
    registry["describe_bank_capabilities"] = {
        "schema": {"type": "function", "function": {
            "name": "describe_bank_capabilities",
            "description": ("返回当前 BankAgent 已接入的业务目录，列出每项业务可查询的信息、"
                            "可发起的操作及对应工具。用户询问支持哪些业务或能做什么时调用。"),
            "parameters": OverviewArguments.model_json_schema(),
        }},
        "arguments": OverviewArguments,
        "execute": lambda arguments: describe_capabilities(set(registry)),
    }
    return registry


TOOL_REGISTRY = build_tool_registry() # 返回全部工具


@audited("assistant")
async def execute_tool(call: dict, context: ToolContext | None = None) -> dict:
    name = call["function"]["name"]
    tool = TOOL_REGISTRY.get(name)
    if tool is None:
        return {"error": "UNKNOWN_TOOL"}
    try:
        raw = call['function']['arguments']
        if not isinstance(raw, str) or len(raw.encode()) > MAX_ARGUMENT_BYTES or not isinstance(strict_json(raw), dict):
            raise ValueError('INVALID_ARGUMENTS')
        arguments = tool["arguments"].model_validate_json(raw)
    except (ValueError, TypeError, KeyError, RecursionError):
        return {"error": "INVALID_ARGUMENTS", "message": "参数不符合工具 Schema；请检查字段、类型和取值"}
    if tool.get("requires_identity") and (context is None or not context.user_id):
        return {"error": "AUTH_CONTEXT_REQUIRED"}
    try:
        if context:
            original=arguments.model_dump(mode='json')
            values=bind_tool_reference(name,original,context.original_message or '',
                [*(context.current_tool_results or []),*(context.reference_results or [])],page=context.page)
            changes={k:v for k,v in values.items() if original.get(k)!=v}
            if changes:
                # Preserve field presence: omitted filters inherit page context;
                # explicit null clears it. Revalidating defaults would erase it.
                arguments=tool['arguments'].model_validate({**arguments.model_dump(exclude_unset=True),**changes})
        validate_tool_parameters(name, arguments.model_dump(mode='json'), context.original_message if context else None,
                                 context.current_tool_results if context else None)
    except ValueError as error:
        if str(error).startswith('REFERENCE_'):
            return {'error':'MISSING_SELECTION','message':'所指对象不唯一、已过期或与当前列表不一致，请重新查看列表并选择具体对象。'}
        return {'error': 'PARAMETER_NOT_GROUNDED', 'message': '参数缺少本轮原文依据，请明确金额或情景假设。'}
    try:
        if context and name == "manage_transfer_task":
            from ...security.circuit_breaker import check_trade
            await check_trade(context.db, context.user_id)
        if tool.get("requires_identity"):
            result = await tool["execute"](arguments, context)
        else:
            result = tool["execute"](arguments)
            if inspect.isawaitable(result):
                result = await result
        return jsonable_encoder(result)
    except WealthPolicyError as error:
        if context is not None:
            await context.db.rollback()
        return {"error": error.code, "message": error.message}
    except LLMError:
        if context is not None:
            await context.db.rollback()
        raise
    except ShopReadError as error:
        return {"error": error.code, "message": error.message}
    except CalendarError as error:
        return {"error": "CALENDAR_EVENT_NOT_FOUND" if error.status_code == 404 else "CALENDAR_QUERY_INVALID",
                "message": error.message}
    except UnderstandingError as error:
        return {"error": "TRANSFER_UNDERSTANDING_FAILED", "message": str(error)}
    except (ManagerError, CollectionError, CardTaskError, TaskError, BankApiError, BankError) as error:
        return {"error": error.code, "message": error.message}
    except Exception:
        return {"error": "TOOL_EXECUTION_FAILED"}


@audited("assistant")
async def chat(message: str, history: list[dict], *, model=None, context: ToolContext | None = None,
               on_event: EventCallback | None = None) -> dict:
    """受控工具执行后返回 Agent 的自然语言回复。"""
    # 对历史信息进行一些基础检查
    history = safe_history(history)
    # context里面的历史也要检查
    if context and context.conversation_history:
        context = replace(context, conversation_history=safe_history(context.conversation_history))
    from ...security import circuit_breaker as safety
    # 用户id+session_id做哈希得到session_key
    session_key = safety.agent_key(context.user_id, context.session_id) if context and context.session_id else None
    blocked_code, blocked_message = None, None
    if session_key:
        from ...models.security_state import SecurityStateORM
        # 检查当前对话是否被锁:
        state = await context.db.get(SecurityStateORM, session_key, populate_existing=True)
        if state:
            try:
                safety.ensure_unlocked(state)
            except safety.SecurityError as error:
                blocked_code, blocked_message = error.code, error.message
    # 根据关键词检测是否有提示词注入：
    if blocked_code is None and detect_injection(message):
        logger.warning('NOVA security_event=PROMPT_INJECTION_BLOCKED')
        blocked_code = 'PROMPT_INJECTION_BLOCKED'
        blocked_message = '本次请求包含覆盖系统或安全规则的指令，已停止处理。请重新描述业务需求。'
        if session_key:
            await context.db.rollback()
            state = await safety.record_failure(context.db, key=session_key, user_id=context.user_id,
                scope="agent", category="injection", reason=blocked_code)
            if state.locked_until:
                blocked_code = 'AGENT_SESSION_LOCKED'
                blocked_message = '本会话智能操作已暂停5分钟；仍可在业务页面查询本人账户及任务状态。'
    # 对页面内容等信息做提示词注入检测：
    if blocked_code is None and context:
        # Scan data before task focus or any business tool can mutate state.
        untrusted = json.dumps({'page': context.page.model_dump(mode='json'),
                                'references': context.reference_results,
                                'prior_tool_results': context.current_tool_results}, ensure_ascii=False)
        if detect_injection(untrusted):
            from ...security.agent_guard import security_event
            security_event('UNTRUSTED_CONTEXT_INJECTION_BLOCKED')
            blocked_code = 'UNTRUSTED_CONTEXT_INJECTION_BLOCKED'
            blocked_message = '页面或引用资料包含覆盖安全规则的指令，已停止本轮处理。请刷新相关资料后重试。'
    # 如果前面检测到非法的，进入这里：
    if blocked_code:
        emit(action="agent.security", phase="decision", outcome="blocked", domain="assistant",
             source_module="ai.nova", error_code=blocked_code,
             facts={"rule_id": "nova-security-v1", "error_code": blocked_code})
        result = {'reply': blocked_message,
                  'mode': 'offline' if get_mode() == 'offline' and model is None else 'model',
                  'tool_calls': [], 'grounding': {'version': 'grounding-v1', 'status': 'blocked',
                      'reason_codes': [blocked_code], 'sources': []}}
        await _stream_reply(on_event, result)
        return result
    # 业务对话只走任务图运行时；它需要会话来保存任务空间。HTTP 入口会在缺少会话时先创建。
    if context is None or not context.session_id:
        raise ValueError("NOVA_SESSION_REQUIRED")
    from .nova_runtime import chat as runtime_chat
    result = await runtime_chat(message, history, model=model, context=context, on_event=on_event)
    if not result.pop('_reply_streamed', False):
        await _stream_reply(on_event, result)
    return result
