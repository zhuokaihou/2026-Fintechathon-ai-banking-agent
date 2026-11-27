"""所有文本生成和结构化提取共用的异步模型客户端。"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from .config import LLMSettings, get_mode, get_settings
from .errors import LLMError
from .. import debug_trace, perf_timing
from ....security.agent_guard import (
    protect_messages, strict_json, MAX_ARGUMENT_BYTES, MAX_RESPONSE_BYTES,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")
ModelT = TypeVar("ModelT", bound=BaseModel)
DeltaCallback = Callable[[str], Awaitable[None]]

# 快速失败的临时故障（限流、服务端 5xx、连接失败）自动退避重试；等满总超时的 MODEL_TIMEOUT 不重试，
# 以免一次请求的等待翻倍。流式请求只在尚未推送任何正文时重试，避免前端收到重复内容。
RETRYABLE_CODES = frozenset({'MODEL_HTTP_429', 'MODEL_NETWORK_ERROR'})
RETRY_DELAYS = (0.6, 1.8)


def _retryable(error: LLMError) -> bool:
    return error.code in RETRYABLE_CODES or (error.code.startswith('MODEL_HTTP_5') and len(error.code) == len('MODEL_HTTP_500'))


def _validate_messages(messages: list[dict[str, Any]]) -> None:
    if (not isinstance(messages, list) or not messages
            or any(not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant", "developer")
                   or not isinstance(m.get("content"), str) for m in messages)):
        raise LLMError("MODEL_REQUEST_INVALID")


# 一次回复里的工具调用上限：一个节点最多 12 次业务调用，再加同轮发出的 finish_node。
# 原先是 4，“给每位联系人建一张卡”这类一次发出多张卡、再同轮收尾的回复会被整体判为无效。
MAX_TOOL_CALLS_PER_RESPONSE = 13


MAX_SCHEMA_ISSUES = 6


def _schema_issues(error: ValidationError) -> str:
    """把结构校验错误写成给模型看的纠正提示：只含字段位置和错误说明，不含模型输出原文。"""
    issues = []
    for item in error.errors(include_url=False, include_input=False, include_context=False)[:MAX_SCHEMA_ISSUES]:
        location = ".".join(str(part) for part in item.get("loc", ())) or "（整体）"
        issues.append(f"{location}: {item.get('msg', item.get('type', 'invalid'))}")
    more = error.error_count() - len(issues)
    return "；".join(issues) + (f"；另有 {more} 处错误" if more > 0 else "")


def _validate_tool_calls(calls: Any, code: str) -> None:
    if isinstance(calls, list) and len(calls) > MAX_TOOL_CALLS_PER_RESPONSE:
        raise LLMError(code, detail=f'一次回复最多 {MAX_TOOL_CALLS_PER_RESPONSE} 个工具调用，上一次发出了 {len(calls)} 个；请分批发出。')
    if not isinstance(calls, list) or not calls:
        raise LLMError(code)
    ids = set()
    for call in calls:
        if not isinstance(call, dict):
            raise LLMError(code)
        function = call.get("function")
        if (call.get("type") != "function" or not isinstance(call.get("id"), str)
                or not call["id"] or call["id"] in ids or not isinstance(function, dict)
                or not isinstance(function.get("name"), str)
                or not isinstance(function.get("arguments"), str)
                or len(function['arguments'].encode()) > MAX_ARGUMENT_BYTES):
            raise LLMError(code)
        ids.add(call["id"])


async def _bounded_lines(response: httpx.Response):
    """Bound bytes before line splitting, including an attacker-controlled huge line."""
    received = 0
    pending = bytearray()
    async for chunk in response.aiter_bytes():
        received += len(chunk)
        if received > MAX_RESPONSE_BYTES:
            raise LLMError('MODEL_RESPONSE_LIMIT')
        pending.extend(chunk)
        while b'\n' in pending:
            line, _, rest = pending.partition(b'\n')
            pending = bytearray(rest)
            yield line.decode('utf-8')
    if pending:
        yield pending.decode('utf-8')


async def _read_stream(response: httpx.Response, on_delta: DeltaCallback) -> dict[str, Any]:
    """把 SSE 增量拼回与非流式相同的 payload，正文片段实时交给回调；工具参数只在拼完后整体校验。"""
    content: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    finish_reason = None
    usage: dict[str, Any] = {}
    async for line in _bounded_lines(response):
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        chunk = strict_json(data)
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        choices = chunk.get("choices") or []
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta") or {}
        text = delta.get("content")
        if text:
            if not isinstance(text, str):
                raise LLMError("MODEL_RESPONSE_INVALID")
            content.append(text)
            await on_delta(text)
        for part in delta.get("tool_calls") or []:
            slot = calls.setdefault(part.get("index", 0), {"type": "function", "function": {"name": "", "arguments": ""}})
            if part.get("id"):
                slot["id"] = part["id"]
            if part.get("type"):
                slot["type"] = part["type"]
            function = part.get("function") or {}
            for key in ("name", "arguments"):
                if function.get(key) is not None:
                    if not isinstance(function[key], str):
                        raise LLMError("MODEL_RESPONSE_INVALID")
                    slot["function"][key] += function[key]
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content) if content else None}
    if calls:
        message["tool_calls"] = [calls[index] for index in sorted(calls)]
    return {"choices": [{"finish_reason": finish_reason, "message": message}], "usage": usage}


@dataclass(frozen=True)
class LLMResult(Generic[T]):
    data: T
    evidence: dict[str, Any]


class LLMService:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """transport 支持离线协议测试，不影响业务调用方式。"""
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._pool_config: tuple[float, float, int] | None = None
        self._slots: asyncio.Semaphore | None = None
        self._active = 0
        self._idle: asyncio.Event | None = None
        self._closing = False
        self._close_done: asyncio.Event | None = None

    async def aclose(self) -> None:
        """等待已接入请求结束后释放连接；关闭期间拒绝新请求。"""
        if self._closing:
            assert self._close_done is not None
            await self._close_done.wait()
            if self._client is not None:
                await self.aclose()
            return
        self._closing = True
        self._close_done = asyncio.Event()
        try:
            if self._idle is not None:
                await self._idle.wait()
            if self._client is not None:
                await self._client.aclose()
            self._client = None
            self._pool_config = None
            self._slots = None
            self._idle = None
        finally:
            self._closing = False
            self._close_done.set()

    async def _connection(self, settings: LLMSettings) -> httpx.AsyncClient:
        pool_config = (settings.timeout, settings.connect_timeout, settings.max_connections)
        if self._closing:
            raise LLMError("MODEL_CLOSING")
        if self._client is not None and not self._client.is_closed and self._pool_config != pool_config:
            # 运行期不替换池，避免关闭其他请求正在使用的连接。
            raise LLMError("MODEL_CONFIGURATION_CHANGED")
        if self._client is None or self._client.is_closed:
            try:
                self._client = httpx.AsyncClient(
                    timeout=httpx.Timeout(settings.timeout, connect=settings.connect_timeout),
                    limits=httpx.Limits(max_connections=settings.max_connections,
                                       max_keepalive_connections=settings.max_connections),
                    transport=self._transport,
                    trust_env=False, follow_redirects=False,
                )
            except (ValueError, httpx.InvalidURL):
                raise LLMError("MODEL_CONFIGURATION_INVALID") from None
            self._slots = asyncio.Semaphore(settings.max_connections)
            self._pool_config = pool_config
            self._idle = asyncio.Event()
            self._idle.set()
        return self._client

    async def _generate(self, messages: list[dict[str, Any]], **kwargs) -> LLMResult[Any]:
        kind = "结构化" if kwargs.get("structured") else "工具调用" if kwargs.get("tools") is not None else "文本"
        # 耗时统计不能先于请求校验出错：messages 不合法时交给 _generate_raw 报 MODEL_REQUEST_INVALID。
        listed = messages if isinstance(messages, list) else []
        size = sum(len(str(m.get("content") or "")) for m in listed if isinstance(m, dict))
        on_delta = kwargs.get("on_delta")
        emitted = False

        async def relay(text: str) -> None:
            nonlocal emitted
            emitted = True
            await on_delta(text)

        if on_delta is not None:
            kwargs = {**kwargs, "on_delta": relay}
        with perf_timing.span(f"LLM {kind}", 输入字符=size, 消息数=len(listed),
                              工具数=len(kwargs.get("tools") or [])):
            for attempt in range(len(RETRY_DELAYS) + 1):
                try:
                    result = await self._generate_raw(messages, **kwargs)
                    break
                except LLMError as error:
                    if attempt == len(RETRY_DELAYS) or emitted or not _retryable(error):
                        raise
                    logger.warning("模型临时故障 %s，%.1f 秒后第 %d 次重试", error.code, RETRY_DELAYS[attempt], attempt + 1)
                    perf_timing.mark(f"临时故障 {error.code}，重试")
                    await asyncio.sleep(RETRY_DELAYS[attempt])
            usage = (result.evidence or {}).get("usage") or {}
            perf_timing.annotate(输入token=usage.get("prompt_tokens"), 输出token=usage.get("completion_tokens"))
            return result

    async def _generate_raw(
        self, messages: list[dict[str, Any]], *, structured: bool,
        max_tokens: int | None, temperature: float | None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        on_delta: DeltaCallback | None = None,
    ) -> LLMResult[Any]:
        if get_mode() == "offline":
            raise LLMError("MODEL_DISABLED")
        settings = get_settings()
        if tools is None:
            _validate_messages(messages)
        else:
            if (not isinstance(messages, list) or not messages
                    or not isinstance(tools, list) or not tools
                    or any(not isinstance(m, dict) for m in messages)
                    or any(not isinstance(t, dict) or t.get("type") != "function"
                           or not isinstance(t.get("function"), dict) for t in tools)):
                raise LLMError("MODEL_REQUEST_INVALID")
            for message in messages:
                role = message.get("role")
                if role == "tool":
                    if not isinstance(message.get("content"), str) or not message.get("tool_call_id"):
                        raise LLMError("MODEL_REQUEST_INVALID")
                elif role == "assistant" and message.get("tool_calls"):
                    _validate_tool_calls(message["tool_calls"], "MODEL_REQUEST_INVALID")
                else:
                    _validate_messages([message])
        if (max_tokens is not None and (type(max_tokens) is not int or max_tokens < 1)
                or temperature is not None and (type(temperature) not in {int, float}
                                                or not 0 <= temperature <= 2)
                or tool_choice not in {"auto", "required", "none"}):
            raise LLMError("MODEL_REQUEST_INVALID")
        messages = protect_messages(messages)
        body: dict[str, Any] = {
            "model": settings.model, "messages": messages,
            "temperature": settings.temperature if temperature is None else temperature,
            "max_tokens": settings.max_tokens if max_tokens is None else min(max_tokens, settings.max_tokens),
        }
        if tools is not None:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        if structured:
            body["response_format"] = {"type": "json_object"}
        if settings.provider == "deepseek":
            body["thinking"] = {"type": "disabled"}
        if on_delta is not None:
            body["stream"] = True
            if settings.provider == "deepseek":
                body["stream_options"] = {"include_usage": True}
        debug_trace.record('model_request', {'provider': settings.provider, 'message_count': len(messages),
                                             'tool_count': len(tools or []), 'structured': structured})
        client = await self._connection(settings)
        slots, idle = self._slots, self._idle
        assert slots is not None and idle is not None
        self._active += 1
        idle.clear()
        try:
            # 总超时包括并发排队和网络等待（流式还包括读完全部增量）；单次请求的重试由 _generate 负责。
            async with asyncio.timeout(settings.timeout):
                async with slots:
                    perf_timing.mark("拿到并发槽")
                    if on_delta is None:
                        async with client.stream(
                            'POST', settings.base_url + '/chat/completions', json=body,
                            headers={'Authorization': 'Bearer ' + settings.api_key},
                        ) as response:
                            perf_timing.mark("收到响应头")
                            if response.status_code != 200:
                                raise LLMError('MODEL_HTTP_' + str(response.status_code))
                            raw = bytearray()
                            async for chunk in response.aiter_bytes():
                                raw.extend(chunk)
                                if len(raw) > MAX_RESPONSE_BYTES:
                                    raise LLMError('MODEL_RESPONSE_LIMIT')
                            payload = strict_json(raw.decode('utf-8'))
                    else:
                        async with client.stream(
                            "POST", settings.base_url + "/chat/completions", json=body,
                            headers={"Authorization": "Bearer " + settings.api_key},
                        ) as response:
                            if response.status_code != 200:
                                raise LLMError("MODEL_HTTP_" + str(response.status_code))
                            payload = await _read_stream(response, on_delta)
            choice = payload["choices"][0]
            if choice.get("finish_reason") not in ({None, "stop", "tool_calls"} if tools is not None else {None, "stop"}):
                reason = choice.get("finish_reason")
                safe_reason = reason if reason in {"length", "content_filter", "insufficient_system_resource", "aborted"} else "unknown"
                usage = payload.get("usage")
                completion = usage.get("completion_tokens") if isinstance(usage, dict) else None
                logger.warning("模型输出未完成：reason=%s max_tokens=%s completion_tokens=%s",
                               safe_reason, body["max_tokens"], completion if type(completion) is int else None)
                raise LLMError("MODEL_OUTPUT_INCOMPLETE", finish_reason=safe_reason)
            message = choice["message"]
            content = message.get("content")
            calls = message.get("tool_calls") if tools is not None else None
            if tools is not None and choice.get("finish_reason") == "tool_calls" and not calls:
                raise LLMError("MODEL_RESPONSE_INVALID")
            if calls:
                _validate_tool_calls(calls, "MODEL_RESPONSE_INVALID")
                if content is not None and not isinstance(content, str):
                    raise LLMError("MODEL_RESPONSE_INVALID")
            elif not isinstance(content, str) or not content.strip():
                raise LLMError("MODEL_RESPONSE_INVALID")
            data = {"role": "assistant", "content": content}
            if calls:
                data["tool_calls"] = calls
            # 仅保留数值 token 统计，避免服务商扩展字段泄露输入或凭据。
            usage = payload.get("usage")
            if not isinstance(usage, dict):
                usage = {}
            usage = {key: value for key, value in usage.items()
                     if key in {"prompt_tokens", "completion_tokens", "total_tokens"}
                     and type(value) is int and value >= 0}
            debug_trace.record('model_response', {'tool_count': len(calls or []), 'usage': usage,
                                                  'finish_reason': choice.get('finish_reason')})
            return LLMResult(data if tools is not None else content, {"provider": settings.provider, "model": settings.model,
                                       "usage": usage, "live": True})
        except LLMError:
            debug_trace.record('model_error', {'type': 'LLMError'})
            raise
        except (TimeoutError, httpx.TimeoutException):
            debug_trace.record('model_error', {'code': 'MODEL_TIMEOUT'})
            raise LLMError("MODEL_TIMEOUT") from None
        except httpx.HTTPError:
            debug_trace.record('model_error', {'code': 'MODEL_NETWORK_ERROR'})
            raise LLMError("MODEL_NETWORK_ERROR") from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            debug_trace.record('model_error', {'code': 'MODEL_RESPONSE_INVALID'})
            raise LLMError("MODEL_RESPONSE_INVALID") from None
        finally:
            self._active -= 1
            if self._active == 0:
                idle.set()

    async def generate_with_tools(
        self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
        max_tokens: int = 800, tool_choice: str = "auto",
        on_delta: DeltaCallback | None = None,
    ) -> LLMResult[dict[str, Any]]:
        """返回 assistant 消息，保留原生 tool_calls 供 Agent 回传。

        传入 on_delta 时以流式请求模型，正文片段到达即回调；返回值与校验规则同非流式。
        """
        return await self._generate(messages, structured=False, tools=tools,
                                    max_tokens=max_tokens, temperature=0,
                                    tool_choice=tool_choice, on_delta=on_delta)

    async def generate_text(
        self, *, messages: list[dict[str, Any]], max_tokens: int | None = None,
        temperature: float | None = None,
        on_delta: DeltaCallback | None = None,
    ) -> LLMResult[str]:
        """生成文本并返回服务商、模型及 token 使用记录；可逐段回调正文。"""
        return await self._generate(messages, structured=False, max_tokens=max_tokens,
                                    temperature=temperature, on_delta=on_delta)

    async def generate_structured(
        self, *, messages: list[dict[str, Any]], schema: type[ModelT],
        max_tokens: int | None = None, temperature: float | None = 0,
    ) -> LLMResult[ModelT]:
        """JSON 输出必须通过调用方提供的 Pydantic 结构校验。"""
        _validate_messages(messages)
        if not isinstance(schema, type) or not issubclass(schema, BaseModel):
            raise LLMError("MODEL_REQUEST_INVALID")
        schema_message = {"role": "system", "content": "Return one JSON object matching this schema: "
                          + json.dumps(schema.model_json_schema(), ensure_ascii=False)}
        result = await self._generate([schema_message, *messages], structured=True,
                                      max_tokens=max_tokens, temperature=temperature)
        try:
            strict_json(result.data)
            data = schema.model_validate_json(result.data)
        except ValidationError as error:
            failure = LLMError("MODEL_SCHEMA_INVALID", detail=_schema_issues(error))
            # 仅供调用方在服务端按条目抢救合规部分（如任务规划逐节点校验）；不进入日志、不发给模型。
            failure.raw_output = result.data
            raise failure from None
        except (ValueError, RecursionError):
            raise LLMError("MODEL_SCHEMA_INVALID") from None
        return LLMResult(data, result.evidence)


llm = LLMService()
