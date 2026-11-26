"""NOVA 对话入口与工具注册表：安全检查后交给任务图运行时，工具统一经 execute_tool 执行。"""
from ..audit.spans import audited
from ..audit.writer import emit
import asyncio
import json
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Literal

from fastapi.encoders import jsonable_encoder
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ...domain.time import BUSINESS_TIMEZONE, utc_iso, utc_now
from .llm import LLMError, get_mode
from .nova_tools import ToolContext, business_tools, OverviewArguments
from .transfer_manager import ManagerError
from .collection_manager import CollectionError
from .payment_request_tools import ListPaymentRequestsArguments, list_payment_requests
from ...integrations.bank_api import BankApiError
from ..orchestration import TaskError
from ..bank.transfer_service import BankError
from ..calendar.events import CalendarError
from .card_subscription_tools import CardTaskError
from ..shop_reads import ShopReadError
from ...integrations.wealth_authorization import WealthPolicyError
from ...security.injection_detector import detect_injection
from .history_scope import history_tools
from ...security.agent_guard import safe_history, strict_json, MAX_ARGUMENT_BYTES
from .semantic_bindings import bind_tool_reference
from .capability_catalog import describe_capabilities
from .tool_argument_errors import describe_invalid_arguments
from .grounding import ground_reply
from .tool_policy import deny_tool, permits_call

EventCallback = Callable[[dict], Awaitable[None]]
logger = logging.getLogger(__name__)


async def _stream_reply(on_event: EventCallback | None, result: dict) -> None:
    """Make the client end on the final reply.

    Model text already streamed as it was generated (`_streamed`) is skipped when it equals
    the final reply; otherwise a reset clears it and the final reply is sent in segments,
    as for replies that were not generated as a stream.
    """
    streamed = result.pop('_streamed', '')
    if on_event is None or result.get('mode') != 'model':
        return
    reply = result.get('reply') or ''
    if streamed:
        if streamed == reply:
            return
        await on_event({'type': 'reset'})
    from . import perf_timing
    perf_timing.mark("开始逐段推送正文", 字数=len(reply), 段数=-(-len(reply) // 18))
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


class GoalTool(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str = Field(min_length=1, max_length=64)
    arguments: dict = Field(default_factory=dict)


class GoalStep(BaseModel):
    """多目标请求中的一个可验证目标。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    goal_id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    objective: str = Field(min_length=1, max_length=200)
    depends_on: list[str] = Field(default_factory=list, max_length=8)
    completion_condition: str = Field(min_length=1, max_length=200)
    completion: Literal['result', 'selection', 'settled'] = 'result'
    tools: list[GoalTool] = Field(default_factory=list, max_length=12)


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
    "list_payment_requests": {
        "schema": {"type": "function", "function": {
            "name": "list_payment_requests",
            "description": ("只读查询本人可见的现有收款申请：本人发出的（outgoing）和别人向本人发起的（incoming），"
                            "可按对方姓名、整数分金额、带时区的创建时间范围筛选；相对日期先调用 get_current_time。"
                            "要取消、支付或拒绝申请时用 manage_task_card（card_type=payment_request）打开任务卡。"),
            "parameters": ListPaymentRequestsArguments.model_json_schema(),
        }},
        "arguments": ListPaymentRequestsArguments,
        "execute": list_payment_requests,
        "requires_identity": True,
    },
}
from .wealth_agent import wealth_tools
from .task_cards import is_card_call, tool_registry as task_card_tools


def build_tool_registry() -> dict:
    """注册全部可执行工具；每轮实际开放的工具由运行时另行筛选。"""
    registry = dict(_CORE_TOOLS)
    for group in (task_card_tools(), business_tools(), wealth_tools()):
        duplicate_names = registry.keys() & group.keys()
        if duplicate_names:
            raise ValueError(f"重复注册工具：{', '.join(sorted(duplicate_names))}")
        registry.update(group)
    registry.update(history_tools())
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
    from . import perf_timing
    with perf_timing.span(f"工具 {call['function']['name']}"):
        return await _execute_tool(call, context)


async def _execute_tool(call: dict, context: ToolContext | None = None) -> dict:
    name = call["function"]["name"]
    tool = TOOL_REGISTRY.get(name)
    if tool is None:
        return {"error": "UNKNOWN_TOOL"}
    try:
        raw = call['function']['arguments']
        if not isinstance(raw, str):
            raise ValueError('ARGUMENTS_NOT_OBJECT')
        if len(raw.encode()) > MAX_ARGUMENT_BYTES:
            raise ValueError('ARGUMENTS_TOO_LARGE')
        if not isinstance(strict_json(raw), dict):
            raise ValueError('ARGUMENTS_NOT_OBJECT')
        arguments = tool["arguments"].model_validate_json(raw)
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        # 校验原因如实交给模型（不含提交的取值），让它据此修正参数后重试。
        return {"error": "INVALID_ARGUMENTS", "message": describe_invalid_arguments(tool["arguments"], error)}
    if tool.get("requires_identity") and (context is None or not context.user_id):
        return {"error": "AUTH_CONTEXT_REQUIRED"}
    if context and context.tool_scope:
        scope = context.tool_scope
        if not permits_call(scope, name, arguments, context.current_tool_results or []):
            return deny_tool()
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
    except ValueError as error:
        if str(error).startswith('REFERENCE_'):
            return {'error':'MISSING_SELECTION','message':'所指对象不唯一、已过期或与当前列表不一致，请重新查看列表并选择具体对象。'}
        return {'error': 'PARAMETER_NOT_GROUNDED', 'message': '参数缺少本轮原文依据，请明确金额或情景假设。'}
    # Resolve references first, then check again so a binding cannot widen the approved call.
    if context and context.tool_scope and not permits_call(
            context.tool_scope, name, arguments, context.current_tool_results or []):
        return deny_tool()
    try:
        if context and is_card_call(name, arguments.model_dump(mode="json"), "transfer") and arguments.action != "read":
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
    except (ManagerError, CollectionError, CardTaskError, TaskError, BankApiError, BankError) as error:
        return {"error": error.code, "message": error.message}
    except Exception:
        # 意外异常：记录日志并回滚本次未提交的写入，免得半截事务留在会话里；告诉模型这次没有生效、可以怎么做。
        logger.exception('NOVA tool %s failed unexpectedly', name)
        if context is not None:
            await context.db.rollback()
        return {"error": "TOOL_EXECUTION_FAILED",
                "message": "工具执行时出现意外异常，本次操作没有生效；可以重试一次，仍失败时换一种做法或如实告知用户。"}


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
    from . import scope_guard
    from . import perf_timing
    from .nova_runtime import ScopeBlocked, chat as runtime_chat
    from . import card_edits

    async def guarded_check():
        with perf_timing.span("安全护栏 scope_guard"):
            return await scope_guard.check(message, history, context=context, model=model)

    # 护栏与规划并行：护栏不读写数据库，规划模型调用也不落库；运行时在保存任务空间、执行节点、
    # 推送事件或给出任何回复之前会等护栏放行（scope_gate）。护栏拦截时规划结果整体丢弃。
    guard = asyncio.create_task(guarded_check())
    try:
        edits = await card_edits.pending(context)
        with perf_timing.span("Agent 运行时"):
            result = await runtime_chat(message, history, model=model, context=context, on_event=on_event,
                                        card_edits=edits, scope_gate=lambda: guard)
    except ScopeBlocked as stop:
        # 本人改卡记录保持未消费，留到下一轮。
        stop.reply.setdefault('grounding', {'version': 'grounding-v1', 'status': 'abstained',
                                           'reason_codes': ['SCOPE_RESTRICTED'], 'sources': []})
        await _stream_reply(on_event, stop.reply)
        return stop.reply
    finally:
        # 运行时先失败或连接断开时取消护栏，并等它记完审计（SCOPE_CANCELLED）再离开。
        if not guard.done():
            guard.cancel()
        await asyncio.gather(guard, return_exceptions=True)
    # 本人改卡记录已在这一轮交给模型；之后再改的会在下一轮出现。
    await card_edits.consume(context, edits)
    result = ground_reply(result, message, context.request_id)
    # 模型实时推送过的正文不会重复发送；没推送过或与最终回复不一致时在这里补发。
    with perf_timing.span("补发正文"):
        await _stream_reply(on_event, result)
    return result
