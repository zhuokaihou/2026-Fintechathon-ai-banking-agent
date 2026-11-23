"""NOVA 单次请求的分阶段耗时记录。只记录阶段名、毫秒数和数值统计，不记录对话内容。

每次 /chat 或 /chat/stream 请求结束后，向后端日志写一份按开始时间排序的耗时树：
    docker logs banking-backend 2>&1 | grep -A80 'NOVA 耗时'
"""
import contextvars
import logging
import time
from contextlib import contextmanager

logger = logging.getLogger("nova.timing")

_trace: contextvars.ContextVar[dict | None] = contextvars.ContextVar("nova_perf_trace", default=None)
_parent: contextvars.ContextVar[int | None] = contextvars.ContextVar("nova_perf_parent", default=None)


def new(request_id: str | None) -> dict:
    return {"request_id": request_id or "-", "t0": time.perf_counter(), "spans": []}


def activate(trace: dict):
    """在当前任务里启用 trace；asyncio 子任务会继承。返回值传给 deactivate。"""
    return _trace.set(trace), _parent.set(None)


def deactivate(tokens) -> None:
    _trace.reset(tokens[0])
    _parent.reset(tokens[1])


@contextmanager
def span(name: str, **info):
    """记录一个阶段；嵌套调用形成父子关系。info 可在阶段内继续补充数值统计。"""
    trace = _trace.get()
    if trace is None:
        yield info
        return
    start = time.perf_counter()
    item = {"name": name, "parent": _parent.get(), "start": start - trace["t0"], "ms": None, "info": info}
    trace["spans"].append(item)
    token = _parent.set(len(trace["spans"]) - 1)
    try:
        yield info
    except BaseException as error:
        info.setdefault("error", getattr(error, "code", type(error).__name__))
        raise
    finally:
        _parent.reset(token)
        item["ms"] = (time.perf_counter() - start) * 1000


def mark(name: str, **info) -> None:
    """记录一个瞬时事件（如向前端推送的首个事件）。"""
    trace = _trace.get()
    if trace is not None:
        trace["spans"].append({"name": name, "parent": _parent.get(),
                               "start": time.perf_counter() - trace["t0"], "ms": 0.0, "info": info, "mark": True})


def annotate(**info) -> None:
    """给当前所在阶段补充数值统计（如 token 数）。"""
    trace, parent = _trace.get(), _parent.get()
    if trace is not None and parent is not None:
        trace["spans"][parent]["info"].update(info)


def report(trace: dict) -> str:
    spans = trace["spans"]
    total = (time.perf_counter() - trace["t0"]) * 1000
    children: dict[int | None, list[int]] = {}
    for index, item in enumerate(spans):
        children.setdefault(item["parent"], []).append(index)
    lines = [f"NOVA 耗时 request_id={trace['request_id']} 总计 {total:.0f}ms",
             "  开始(ms)   耗时(ms)  阶段"]

    def walk(parent, depth):
        for index in sorted(children.get(parent, []), key=lambda i: spans[i]["start"]):
            item = spans[index]
            info = " ".join(f"{k}={v}" for k, v in item["info"].items())
            ms = "—" if item.get("mark") else f"{item['ms']:.0f}" if item["ms"] is not None else "未结束"
            lines.append(f"  {item['start'] * 1000:8.0f}  {ms:>9}  {'  ' * depth}{item['name']}"
                         + (f"  [{info}]" if info else ""))
            walk(index, depth + 1)

    walk(None, 0)
    llm = [item for item in spans if item["name"].startswith("LLM") and item["ms"] is not None]
    tools = [item for item in spans if item["name"].startswith("工具") and item["ms"] is not None]
    lines.append(f"  汇总：模型调用 {len(llm)} 次共 {sum(i['ms'] for i in llm):.0f}ms；"
                 f"业务工具 {len(tools)} 次共 {sum(i['ms'] for i in tools):.0f}ms（并行时可能重叠）")
    return "\n".join(lines)


def log(trace: dict) -> None:
    try:
        logger.info("%s", report(trace))
    except Exception:  # 计时不能影响业务回复
        logger.exception("NOVA 耗时报告生成失败")
