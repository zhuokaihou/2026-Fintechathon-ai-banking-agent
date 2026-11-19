"""Phase-one NOVA runtime: rebuilt context, scoped tools and durable task ledger."""
import asyncio
import json
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ...models.nova_agent_runtime import NovaAgentRuntimeORM
from ...models.nova_task import NovaSessionORM
from ...models.card import CardOperationORM
from .capability_catalog import describe_capabilities
from .llm import LLMError, get_mode, llm
from .nova_tools import ToolContext
from .transfer_manager import ManagerError
from .nova_session_view import get_session
from .skill_registry import load_skill
from . import debug_trace, task_graph, task_graph_status


class PlannedCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str
    arguments: dict = Field(default_factory=dict)


class ToolSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool_names: list[str] = Field(default_factory=list, max_length=12)


class ToolPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    calls: list[PlannedCall] = Field(default_factory=list, max_length=10)
    clarification: str | None = Field(default=None, max_length=300)


from .wealth_card_tools import CARD_TOOL_NAMES as WEALTH_CARD_TOOLS
WEALTH_TOOLS = {'assess_wealth_risk', *WEALTH_CARD_TOOLS}
# 只读理财工具不建卡，不计入 WEALTH_TOOLS（办理类工具），但同样需要理财业务规则。
from .wealth_read_tools import READ_TOOL_NAMES as WEALTH_READ_TOOLS

CALENDAR_READ_TOOLS = {'search_calendar_events', 'list_calendar_events', 'get_calendar_event'}
SKILL_CONTEXTS = (
    ('collection', '收款业务规则', {'manage_collection_request', 'manage_payment_requests'}),
    ('transfer', '转账业务规则', {'manage_task_card'}),
    ('wealth', '理财业务规则', WEALTH_TOOLS | WEALTH_READ_TOOLS),
    ('bills', '账单业务规则', {'get_bill_analysis', 'get_bill_catalog', 'list_bill_anomalies',
                            'preview_bill_merchant_change', 'prepare_bill_change', 'get_budget_status',
                            'list_forecast_reviews', 'list_recurring_records', 'project_cashflow'}),
    ('card', '卡片业务规则', {'preview_card_operation'}),
    ('subscription', '订阅业务规则', {'manage_subscription_task'}),
    ('calendar', '日历业务规则', {'manipulate_calender_event'}),
    ('shop', '店铺业务规则', {'prepare_shop_purchase'}),
    ('scheduled', '定时任务业务规则', {'manage_scheduled_task', 'list_scheduled_tasks'}),
    ('calendar_query', '日历信息查询规则', CALENDAR_READ_TOOLS),
)


def augment_tools(selected: set[str], selection: ToolSelection, allowed: set[str]) -> set[str]:
    """Merge this model selection with the tools needed by existing runtime rules."""
    # 每一轮选出来的都加进selected
    augmented = selected | (set(selection.tool_names) & allowed)
    if 'preview_card_operation' in augmented:
        augmented.add('list_cards')
    if 'prepare_shop_purchase' in augmented:
        augmented.add('list_shop_products')
    if augmented & CALENDAR_READ_TOOLS:
        augmented.update(CALENDAR_READ_TOOLS & allowed)
    return augmented


def append_tool_skills(messages: list[dict], selected: set[str], loaded: set[str]) -> None:
    """Add each relevant business Skill to the conversation once."""
    for skill, title, tools in SKILL_CONTEXTS:
        if skill in loaded or not selected & tools:
            continue
        messages.append({'role': 'system', 'content': title + '：' + load_skill(skill)})
        loaded.add(skill)


SYSTEM_PROMPT = """## 
你是Nova银行智能体。
1. 请先调用 `describe_bank_capabilities` 查看当前业务能力。
2. 使用当前可信任务摘要理解指代、修改或删除；明确新建另一张任务卡时保留已有任务。目标无法唯一确定时向用户询问。
3. 根据能力目录和用户目标选择所需工具，调用动态工具提供器，将这些工具加入后续 LLM 调用的可选工具集合。
4. 根据所选工具和用户目标生成工具使用计划并执行；执行过程中发现计划需要调整时重新生成计划。
5. 本轮处理结束时调用 `llm_finish_tool`，记录最终任务状态并完成收尾。"""
SYSTEM_PROMPT += "\n未完成任务卡可以同时保留，包括同一业务的多张卡。用户明确新建另一项操作时调用对应工具，不结束先前任务；修改或取消旧卡时用可信任务状态确定目标。引用先前卡片的日期或时间时先读取可信任务状态。"

GRAPH_SYSTEM_PROMPT = (
    "你是 NOVA 银行智能体。系统会提供业务能力目录和当前对话中的任务图状态。"
    "整个对话共享一个任务空间，每一轮都是对它的增量更新：继续已有任务图、更新已有节点、在旧图中新增节点或新建任务图；目标不明确时追问。"
    "继续旧任务时保留原图和已执行结果，只运行尚未完成的节点。"
    "每个节点只使用该节点允许的工具，读取真实工具结果后再决定下一步；本人确认、验证和付款只能由用户完成。"
    "未完成任务卡可以同时保留，包括同一业务的多张卡；引用旧卡时依据可信任务状态确认目标。")

TOOL_SELECTION_PROMPT = """依据能力目录选择本轮需要的业务工具名称。
用户明确要办理转账，或要读取、修改、勾选、撤销已有转账任务卡时选择 manage_task_card（card_type=transfer）；收款人、金额等尚未提供也可打开空白转账草稿。
理财规划知识问答或规划邀请选 discuss_wealth_planning；只问产品信息、持仓、收益、资产或评估状态时选对应的只读理财工具；想理财、要推荐或想买选 manage_wealth_recommendation_task；本人明确启动规划选 manage_wealth_planning_task；要赎回选 manage_wealth_redemption_task；风险评估选 assess_wealth_risk。
宽泛投资愿望不等于启动规划；未选产品或缺金额仍可由推荐、申购等现有功能承接。
查看或处理现有收款申请使用 manage_payment_requests；新建、修改或撤销向别人收款的草稿时选择 manage_collection_request，查联系人后本轮仍须调用该办理工具。
仅查看或处理已发出的收款申请使用 manage_payment_requests。
打开或修改银行卡片任务时同时选择 list_cards 和 preview_card_operation；取消已有卡片任务可直接使用 preview_card_operation。
用户要添加、修改或删除日程时必须选择 manipulate_calender_event；字段不全也可打开任务卡，不要只选择 get_current_time。
用户要让 NOVA 到某个时间再办理一件事，或要为这类任务锁定、预留资金时选择 manage_scheduled_task；查看定时任务选择 list_scheduled_tasks；只在日历记一条安排才用日历工具，到时自动转账用 manage_task_card 的定时转账。
用户要在花店或蛋糕店购买商品时选择 prepare_shop_purchase；商品或数量未确定也可打开订单表单，不要查完商品就结束。
日历事件搜索无结果时继续选择 list_calendar_events 查看相关日期的活动。
可选："""


def _phase_tools(registry: dict) -> set[str]:
    # The catalog is the source of business read tools. No other execute tool
    # can enter this allowlist even if a model requests its name.
    catalog = describe_capabilities(set(registry))
    reads = {entry["tool"] for business in catalog["businesses"]
             for entry in business["queries"]}
    return (reads | {"manage_task_card", "manage_collection_request",
                     "manage_payment_requests",
                     "preview_card_operation", "prepare_bill_change", "manage_subscription_task", "manipulate_calender_event",
                     "prepare_shop_purchase", "manage_scheduled_task", *WEALTH_TOOLS}) & set(registry)


def _task_description(task: dict) -> dict:
    form = task.get("form") or {}
    card = task.get("card")
    if card:
        # 模型看到的就是卡片上展示给本人的内容：字段、可选项（含付款账户）、缺失项和银行计划信息。
        return {key: card[key] for key in ("version", "fields", "options", "missing_fields", "bank_plan",
                                           "editable", "cancellable")}
    return {
        "recipient": task.get("recipient"),
        "card_masked": form.get("card_masked"),
        "phone_masked": form.get("phone_masked"),
        "amount_fen": task.get("amount_fen"),
        "payer_account_id": form.get("payer_account_id") or None,
        "note": form.get("note") or None,
        "execution_mode": form.get("execution_mode", "instant"),
        "scheduled_at": form.get("scheduled_at"),
        "missing_fields": task.get("missing_fields") or [],
    }


async def _collection_records(context: ToolContext, cards: list[dict] | None = None) -> list[dict]:
    if cards is None:
        row = await context.db.get(NovaSessionORM, context.session_id)
        if row is None:
            return []
        if row.user_id != context.user_id:
            raise ValueError("CONVERSATION_OWNER_MISMATCH")
        cards = (row.state or {}).get("collection_cards", [])
    return [{"id": card["collection_id"], "type": "collection", "status": card["status"],
             "completed": card["status"] != "DRAFT",
             "description": {"payer_names": card.get("requested_names", []),
                             "payer_count": len(card.get("selected_payer_user_ids", [])),
                             "amount_fen": card.get("amount_fen"),
                             "split_equally": card.get("split_equally", False)}}
            for card in cards]


async def _card_records(context: ToolContext, cards: list[dict] | None = None) -> list[dict]:
    if cards is None:
        row = await context.db.get(NovaSessionORM, context.session_id)
        if row is None:
            return []
        if row.user_id != context.user_id:
            raise ValueError("CONVERSATION_OWNER_MISMATCH")
        cards = (row.state or {}).get("card_operations", [])
    records = []
    for entry in cards:
        operation = entry.get("operation")
        if operation is None and entry.get("operation_id"):
            operation = await context.db.get(CardOperationORM, entry["operation_id"])
            if operation is None or operation.user_id != context.user_id:
                continue
        if operation is None:
            status, action, card_id = "FORM", None, None
        elif isinstance(operation, dict):
            status = operation.get("status")
            action = operation.get("action")
            card_id = operation.get("card_id")
        else:
            status, action, card_id = operation.status, operation.action, operation.card_id
        records.append({"id": entry.get("entry_id") or entry["operation_id"],
                        "type": "card", "status": status,
                        "completed": bool(entry.get("closed")) or status in {"COMPLETED", "CANCELLED", "EXPIRED", "FAILED"},
                        "description": {"action": entry.get("action") or action,
                                        "card_id": entry.get("card_id") or card_id,
                                        "prefill": entry.get("prefill") or {},
                                        "notice": entry.get("notice")}})
    return records


async def _subscription_records(context: ToolContext, entries: list[dict] | None = None) -> list[dict]:
    from_view = entries is not None
    if entries is None:
        row = await context.db.get(NovaSessionORM, context.session_id)
        if row is None:
            return []
        if row.user_id != context.user_id:
            raise ValueError("CONVERSATION_OWNER_MISMATCH")
        entries = (row.state or {}).get('subscription_tasks', [])
    if not entries:
        return []
    if not from_view:
        from .card_subscription_tools import subscription_rows
        subscriptions = {item['subscription_id']: item for item in await subscription_rows(context)}
    records = []
    for entry in entries:
        subscription = entry.get('subscription') if from_view else subscriptions.get(entry.get('subscription_id'))
        status = subscription['status'] if subscription else 'FORM'
        records.append({'id': entry['entry_id'], 'type': 'subscription', 'status': status,
                        'completed': bool(entry.get('closed')) or status == 'CANCELLED',
                        'description': {'subscription_id': entry.get('subscription_id'),
                                        'merchant_name': subscription['merchant_name'] if subscription else
                                                         entry.get('merchant_name_hint')}})
    return records


async def _calendar_records(context: ToolContext, entries: list[dict] | None = None) -> list[dict]:
    if entries is None:
        row = await context.db.get(NovaSessionORM, context.session_id)
        if row is None:
            return []
        if row.user_id != context.user_id:
            raise ValueError('CONVERSATION_OWNER_MISMATCH')
        entries = (row.state or {}).get('calendar_tasks', [])
    return [{'id': entry['entry_id'], 'type': 'calendar', 'status': entry.get('status', 'PENDING'),
             'completed': entry.get('closed', False) or entry.get('status') == 'COMPLETED',
             'description': {'action': entry.get('action'), 'targets': entry.get('targets', []),
                             'changes': entry.get('changes', {})}}
            for entry in entries if entry.get('kind') == 'mutation']


async def _shop_records(context: ToolContext, entries: list[dict] | None = None) -> list[dict]:
    from_view = entries is not None
    if entries is None:
        row = await context.db.get(NovaSessionORM, context.session_id)
        if row is None:
            return []
        if row.user_id != context.user_id:
            raise ValueError('CONVERSATION_OWNER_MISMATCH')
        entries = (row.state or {}).get('shop_tasks', [])
    records = []
    for entry in entries:
        order = entry.get('order') if from_view else None
        if not from_view and entry.get('shop') and entry.get('order_id'):
            from .. import shop_reads
            try:
                order = (await shop_reads.orders(context.db, context.user_id, entry['shop'],
                                                order_id=entry['order_id']))[0]
            except shop_reads.ShopReadError:
                pass
        status = order['status'] if order else 'FORM'
        records.append({'id': entry['entry_id'], 'type': 'shop', 'status': status,
                        'completed': bool(entry.get('closed')) or status in {
                            'COMPLETED', 'PAYMENT_CLOSED', 'REFUNDED', 'PARTIALLY_REFUNDED'},
                        'description': {'shop': entry.get('shop'), 'prefill': entry.get('prefill') or {},
                                        'order_id': entry.get('order_id') or (order or {}).get('order_id'),
                                        'product_name': order['product_name'] if order else None}})
    return records


async def _payment_request_records(context: ToolContext, cards: list[dict] | None = None) -> list[dict]:
    if cards is None:
        row = await context.db.get(NovaSessionORM, context.session_id)
        if row is None:
            return []
        if row.user_id != context.user_id:
            raise ValueError("CONVERSATION_OWNER_MISMATCH")
        from .payment_request_tools import chat_payment_request_tasks
        cards = await chat_payment_request_tasks(context.user_id, row.state or {})
    return [{'id': card['entry_id'], 'type': 'payment_request', 'status': card['action'],
             'completed': not any(request['status'] == 'PENDING' if card['action'] == 'cancel' else
                                  request['status'] in {'PENDING', 'ACCEPTED'}
                                  for request in card['requests']),
             'description': {'action': card['action'], 'request_count': len(card['requests']),
                             'request_ids': [request['payment_request_id'] for request in card['requests']]}}
            for card in cards]


async def _wealth_records(context: ToolContext) -> list[dict]:
    from .wealth_agent import task_records
    return await task_records(context)


async def _load(context: ToolContext) -> tuple[NovaAgentRuntimeORM | None, dict]:
    row = await context.db.get(NovaAgentRuntimeORM, context.session_id)
    if row and row.user_id != context.user_id:
        raise ValueError("CONVERSATION_OWNER_MISMATCH")
    return row, dict(row.state or {}) if row else {"execute_tasks": [], "read_tasks": [], "target_execute_task_ids": []}


def _transfer_chat_completed(task: dict) -> bool:
    """A confirmed reservation finishes the chat workflow before bank execution."""
    status = task["status"]
    bank_task = task.get("task") or {}
    actions = bank_task.get("allowed_actions")
    return (status in {"CANCELLED", "SUCCEEDED", "FAILED"}
            or (bank_task.get("phase") == "WAITING_EXECUTION" and bool(bank_task.get("scheduled_at")))
            or (actions is not None and not any(action in actions for action in ("modify", "cancel"))))


def _transfer_records(tasks: list[dict]) -> list[dict]:
    return [{"id": task["chat_task_id"], "type": "execute", "status": task["status"],
             "completed": _transfer_chat_completed(task), "description": _task_description(task)}
            for task in tasks]

# 返回所有未完成任务卡+target_tasks_ids
async def inspect_active_tasks(context: ToolContext) -> dict:
    """Show unfinished work across business domains."""
    # state包含execute_tasks, read_tasks, target_execute_task_ids（最近一轮未完成的那一批任务）,last_finish
    _, state = await _load(context)
    try:
        # 返回所有业务的任务卡（除了理财），转账和收款返回所有卡（除了closed，即用户主动关掉的卡）
        session_view = await get_session(context.db, context.user_id, context.session_id)
    except ManagerError as error:
        if error.code != "SESSION_NOT_FOUND":
            raise
        session_view = {}
    sources = (
        _transfer_records(session_view.get("transfer_tasks", [])),
        await _collection_records(context, session_view.get("collection_cards")),
        await _card_records(context, session_view.get("card_operations")),
        await _subscription_records(context, session_view.get("subscription_tasks")),
        await _calendar_records(context, session_view.get("calendar_tasks")),
        await _shop_records(context, session_view.get("shop_tasks")),
        await _payment_request_records(context, session_view.get("payment_request_tasks")),
        await _wealth_records(context),
    )
    from .task_flow import load as load_task_flow
    _, task_flow_state = await load_task_flow(context)
    saved_drafts = task_flow_state.get('input_drafts') or {}
    collection_by_id = {card['collection_id']: card for card in session_view.get('collection_cards', [])}
    draft_prefix = {'execute': 'transfer', 'collection': 'collection',
                    'card': 'card', 'subscription': 'subscription',
                    'calendar': 'calendar', 'shop': 'shop',
                    'payment_request': 'payment_request', 'wealth': 'wealth'}
    # unfinished，现在存放着所有业务的未完成任务卡
    unfinished = [{key: record[key] for key in ("id", "type", "status", "description")}
                  for records in sources for record in records if not record["completed"]]
    for task in unfinished:
        prefix = draft_prefix.get(task['type'])
        draft = saved_drafts.get(f"{prefix}:{task['id']}") if prefix else None
        if isinstance(draft, dict):
            # Full recipient identifiers stay inside the bank application.
            visible = {key: value for key, value in draft.items() if key not in {'phone', 'card'}}
            for field in ('phone', 'card'):
                if draft.get(field):
                    visible[field + '_entered'] = True
            if task['type'] == 'collection' and isinstance(draft.get('selected'), list):
                card = collection_by_id.get(task['id'], {})
                contacts = {person['user_id']: person.get('label') or person.get('name')
                            for person in card.get('contacts', [])}
                visible['selected_payer_labels'] = [contacts[user_id] for user_id in draft['selected']
                                                   if user_id in contacts]
            if visible:
                task['description'] = {**task['description'], 'unsubmitted_form': visible}
    ids = {task["id"] for task in unfinished}
    return {"unfinished_execute_tasks": unfinished,
            "target_execute_task_ids": [t for t in state.get("target_execute_task_ids", []) if t in ids]}


async def llm_finish_tool(context: ToolContext, trace: list[dict], *, waiting_user: bool = False,
                          failed: bool = False) -> dict:
    """Reconcile with the bank, never with model claims; persist every exit."""
    row, state = await _load(context)
    try:
        bank = await get_session(context.db, context.user_id, context.session_id)
        current = bank["transfer_tasks"]
    except ManagerError as error:
        if error.code != "SESSION_NOT_FOUND":
            raise
        current = []
    previous = {t["id"]: t for t in state.get("execute_tasks", [])}
    new_tasks = _transfer_records(current)
    new_tasks.extend(await _collection_records(context))
    new_tasks.extend(await _card_records(context))
    new_tasks.extend(await _subscription_records(context))
    new_tasks.extend(await _calendar_records(context))
    new_tasks.extend(await _shop_records(context))
    new_tasks.extend(await _payment_request_records(context))
    new_tasks.extend(await _wealth_records(context))
    new_ids = {t["id"] for t in new_tasks if t["id"] not in previous and not t["completed"]}
    unfinished = {t["id"] for t in new_tasks if not t["completed"]}
    # A read-only or failed turn retains target. New cards in this turn become
    # the entire target set, including a batch of cards.
    target = ([t["id"] for t in new_tasks if t["id"] in new_ids] if new_ids else
              [t for t in state.get("target_execute_task_ids", []) if t in unfinished])
    reads = list(state.get("read_tasks", []))
    from .nova import TOOL_REGISTRY
    execute_names = {"manage_task_card", "manage_collection_request", "prepare_bill_change",
                     "manage_payment_requests", *WEALTH_TOOLS,
                     "preview_card_operation", "manage_subscription_task", "manipulate_calender_event",
                     "prepare_shop_purchase", "manage_scheduled_task"}
    read_names = _phase_tools(TOOL_REGISTRY) - execute_names
    for item in trace:
        if item.get("name") in read_names:
            reads.append({"id": uuid4().hex, "type": "read",
                          "status": "failed" if item.get("result", {}).get("error") else "completed",
                          "description": {"tool": item["name"], "arguments": item.get("arguments", "{}")}})
    state = {"execute_tasks": new_tasks, "read_tasks": reads,
             "target_execute_task_ids": target,
             "last_finish": {"request_id": context.request_id,
                             "outcome": ("tool_failed" if failed or any(t.get("result", {}).get("error") for t in trace)
                                         else "waiting_user" if waiting_user or
                                         (any(t.get("name") in execute_names and not t.get("result", {}).get("error")
                                              for t in trace) and bool(unfinished))
                                         else "completed")}}
    if row is None:
        row = NovaAgentRuntimeORM(conversation_id=context.session_id,
                                  user_id=context.user_id, state=state)
        context.db.add(row)
    else:
        row.state = state
    await context.db.commit()
    return {"execute_tasks": new_tasks,
            "target_execute_task_ids": target,
            "read_task_count": len(reads), "outcome": state["last_finish"]["outcome"]}


async def chat(message: str, history: list[dict], *, model=None,
               context: ToolContext, on_event=None) -> dict:
    from .nova import TOOL_REGISTRY

    from .execution_queue import focus as queue_focus
    context = await queue_focus(context)

    trace: list[dict] = []
    result: dict = {"reply": "", "mode": "model", "tool_calls": trace}
    if get_mode() != "model" and model is None:
        result.update(reply="当前为离线模式，请启用模型后重试此业务请求。", mode="offline")
        await llm_finish_tool(context, trace)
        return result
    client = model or llm
    business_tools = _phase_tools(TOOL_REGISTRY)
    allowed = business_tools | {"describe_bank_capabilities"}
    # 面向用户，回答“你能做什么”这类问题的目录
    catalog = describe_capabilities(business_tools)
    trace.append({"name": "describe_bank_capabilities", "result": catalog, "internal": True})
    debug_trace.record("capability_catalog", catalog)
    active_tasks = await inspect_active_tasks(context)
    status = {"recent_turns": history[-10:],
              "target_execute_task_ids": active_tasks["target_execute_task_ids"],
              "unfinished_execute_tasks": active_tasks["unfinished_execute_tasks"]}
    messages = [{"role": "system", "content": GRAPH_SYSTEM_PROMPT if task_graph.enabled() else SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"system_status": status,
                    "message": message, "page_context": context.page.model_dump(mode="json", exclude_none=True)}, ensure_ascii=False)}]
    debug_trace.record("runtime_context", {"system_status": status, "allowed_business_tools": sorted(business_tools),
                                           "page_context": context.page.model_dump(mode="json", exclude_none=True)})
    waiting_user = False
    runtime_failed = False
    graph_handled = False
    try:
        async with asyncio.timeout(90):
            messages.append({"role": "system", "content": "业务能力目录：" + json.dumps(catalog, ensure_ascii=False)})
            if task_graph.enabled():
                # 整个对话维护一个任务空间：本轮先由模型给出对空间的增量更新并持久化，再由节点调度器执行。
                from ..bank import nova_task_graphs
                # 检查当前这一次request_id有没有自己的快照（如果是请求重试，这里就会有，否则是None）
                space = await nova_task_graphs.for_request(context.db, context.user_id,
                                                           context.session_id, context.request_id)
                if space is None:
                    # 读取上一轮存的space
                    space = await nova_task_graphs.space(context.db, context.user_id, context.session_id)
                    # 读取所有任务卡的状态
                    live_states = await task_graph_status.card_states(context) if space['graphs'] else {}

                    view = {**space, 'graphs': []}
                    for item in space['graphs']:
                        # 重算节点状态（主要是关联了任务卡的节点+waiting_user的节点）
                        derived = {**task_graph_status.derive(task_graph.public(item), live_states),
                                   'node_results': item.get('node_results', [])}
                        # 这个graph关联的所有任务卡编号
                        linked_ids = {card_id for node in derived['nodes'] for card_id in node.get('task_ids', [])}
                        derived['card_states'] = task_graph_status.public_states({
                            card_id: live_states.get(card_id, {'state': 'missing'}) for card_id in linked_ids})
                        view['graphs'].append(derived)
                    
                    # 返回更新后的图； 如果用户意思模糊不知道怎么更新，写clarification
                    updated, clarification = await task_graph.update(client, messages, catalog, view,
                                                                     context.request_id)
                    if clarification:
                        waiting_user = True
                        result['reply'] = clarification
                        return result
                    if updated is not None:
                        #对于space中这一轮没做修改的graphs，会换回原来数据库中储存的版本
                        stored = {item['graph_id']: item for item in space['graphs']}
                        for graph_view in updated['graphs']:
                            original = stored.get(graph_view['graph_id'])
                            if original is None or graph_view['graph_id'] in updated['touched']:
                                continue
                            graph_view.clear()
                            graph_view.update(original)
                    space = updated
                    if space is not None and space.get('dropped'):
                        messages.append({'role': 'system', 'content': '本轮有部分任务更新未被采纳，回答时如实告知用户这些项未能办理：'
                                         + json.dumps(space['dropped'], ensure_ascii=False)})
                if space is None:
                    runtime_failed = True
                    result['reply'] = '任务空间更新暂时无法完成，尚未执行任何业务操作；请重试。'
                    return result
                from .graph_runner import run as run_graph
                graph_handled = True
                try: #按照规划图执行：
                    return await run_graph(context, client, space, catalog, allowed, messages, on_event)
                except Exception:
                    graph_handled = False
                    raise
            # NOVA_TASK_GRAPH 默认开启，下面的旧选工具循环走不到，先停用。
#             selected: set[str] = set()
#             transfer_call_index = 0
#             loaded_skills: set[str] = set()
#             calendar_search_empty = False
#             calendar_list_after_search = False
#             calendar_list_replanned = False
#             for _ in range(3):
#                 # 输出可能要用的工具名称
#                 selection = (await client.generate_structured(messages=[*messages,
#                     {"role": "system", "content": TOOL_SELECTION_PROMPT + json.dumps(sorted(allowed))}],
#                     schema=ToolSelection, max_tokens=400)).data
#                 debug_trace.record("tool_selection", selection.model_dump(mode="json"))
#                 invalid = [n for n in selection.tool_names if n not in allowed]
#                 if invalid:
#                     messages.append({"role": "system", "content": "所选工具不在开放范围：" + json.dumps(invalid)})
#                     trace.append({"name": "agent_tool_policy", "result": {
#                         "error": "TOOL_NOT_ALLOWED", "message": "尚未开放该写入业务，请到对应工作台办理。"}})
#                 selected = augment_tools(selected, selection, allowed)
#                 append_tool_skills(messages, selected, loaded_skills)
#                 trace.append({"name": "inject_agent_tools", "result": {"tool_names": sorted(selected)}})
#                 debug_trace.record("tool_injection", {"tool_names": sorted(selected), "rejected": invalid})
# 
#                 schemas = [TOOL_REGISTRY[n]["schema"] for n in sorted(selected)]
#                 plan = (await client.generate_structured(messages=[*messages,
#                     {"role": "system", "content": "现在规划工具调用。仅使用已动态提供的工具 Schema：" +
#                      json.dumps(schemas, ensure_ascii=False) +
#                      "。按依赖顺序列出 calls；用户要办理转账时调用 manage_transfer_task，明确 action。新建转账即使收款人和金额都未知也调用 action=create，省略未知字段以打开空白任务卡；能力目录查询不能替代任务卡。新建向别人收款时调用 manage_collection_request(action=create)，把已知付款人和金额填入参数；缺少字段也要打开可补全的草稿卡。查联系人后仍须继续调用该工具。修改或撤销收款草稿时调用 manage_collection_request 并指定可信卡片 ID。理财由主模型直接填写工具参数：评估用 assess_wealth_risk，规划或推荐用 plan_wealth，持仓或赎回用 manage_wealth_positions，整体收益用 show_wealth_returns。缺少预算或产品仍打开卡片，交易由本人核对确认。查看或处理现有收款申请调用 manage_payment_requests，取消/支付/拒绝只打开待本人操作的卡片。打开或修改银行卡片任务时先调用 list_cards，再根据返回的卡片内部 ID 调用 preview_card_operation；取消已有任务时使用 task_action=cancel 和未完成任务的 entry_id。日历添加即使缺少事件名称或具体时间也要调用 manipulate_calender_event(action=add) 打开可补全的任务卡；若先查当前时间，本轮查完后继续规划并调用日历操作工具。新建自定义定时任务即使缺少日期或时间也调用 manage_scheduled_task(action=create) 打开可补全的表单；要开始、完成或取消已有定时任务时先 list_scheduled_tasks，再用 action=show 打开其卡片。花店或蛋糕店购买时先查 list_shop_products，再按可信商品 ID 调用 prepare_shop_purchase；缺商品或数量仍须打开可补全订单表单。日历事件按名称或地点搜索无结果时，使用 list_calendar_events 查看相关日期范围的活动，再根据列表规划下一步。arguments 是工具 JSON 参数对象。工具失败可下一轮重新规划。"}],
#                     schema=ToolPlan, max_tokens=3000)).data
#                 debug_trace.record("tool_plan", plan.model_dump(mode="json"))
#                 if plan.clarification and not plan.calls:
#                     result["reply"] = plan.clarification
#                     waiting_user = True
#                     break
#                 if not plan.calls and "manage_collection_request" in selected and not plan.clarification:
#                     messages.append({"role": "system", "content": "已选择收款草稿办理工具，但尚未生成任务卡。请继续规划 manage_collection_request；新建可使用 action=create 并省略未知字段。"})
#                     continue
#                 if not plan.calls:
#                     waiting_user = True
#                     break
#                 calls = plan.calls
#                 if selected and hasattr(client, "generate_with_tools"):
#                     native = (await client.generate_with_tools(
#                         messages=[*messages, {"role": "system", "content":
#                             "已批准的工具使用计划（可依据当前事实调整，但只能调用本次提供的工具）：" +
#                             plan.model_dump_json()}],
#                         tools=schemas, tool_choice="required", max_tokens=1300)).data
#                     debug_trace.record("native_tool_decision", native)
#                     native_calls = native.get("tool_calls") or []
#                     if native_calls:
#                         calls = []
#                         for item in native_calls[:10]:
#                             function = item.get("function") or {}
#                             try:
#                                 arguments = json.loads(function.get("arguments") or "{}")
#                                 if not isinstance(arguments, dict):
#                                     raise ValueError("arguments must be object")
#                             except (ValueError, TypeError):
#                                 arguments = {"_invalid_arguments": True}
#                             calls.append(PlannedCall(name=function.get("name") or "", arguments=arguments))
#                         if (any(item.name == 'manage_transfer_task' for item in plan.calls)
#                                 and not any(item.name == 'manage_transfer_task' for item in calls)):
#                             calls = plan.calls
#                         if (any(item.name == 'manage_collection_request' for item in plan.calls)
#                                 and not any(item.name == 'manage_collection_request' for item in calls)):
#                             calls = plan.calls
#                 # The model must see the current owner-scoped card list before it
#                 # chooses a card ID. Run that read alone, then let it replan.
#                 if (any(call.name == "preview_card_operation" and
#                         call.arguments.get("task_action") != "cancel" for call in calls)
#                         and not any(item["name"] == "list_cards" and not item["result"].get("error")
#                                     for item in trace)):
#                     calls = [next((call for call in calls if call.name == "list_cards"),
#                                   PlannedCall(name="list_cards", arguments={}))]
#                 purchase = next((call for call in calls if call.name == 'prepare_shop_purchase'), None)
#                 shop_hint = (purchase.arguments.get('shop') or (context.page.shop.shop if context.page.shop else None)) if purchase else None
#                 selected_product = bool(context.page.shop and context.page.shop.shop == shop_hint and
#                                         context.page.shop.selected and context.page.shop.selected.type == 'product')
#                 if (purchase and shop_hint and not selected_product and
#                         not any(item['name'] == 'list_shop_products' and not item['result'].get('error')
#                                     for item in trace)):
#                     calls = [next((call for call in calls if call.name == 'list_shop_products'),
#                                   PlannedCall(name='list_shop_products', arguments={'shop': shop_hint}))]
#                 failed = False
#                 for call in calls:
#                     if on_event is not None and call.name in selected and call.name in progress_tools:
#                         await on_event({'type': 'tool', 'name': call.name})
#                     if call.name not in selected:
#                         value = {"error": "TOOL_NOT_ALLOWED", "message": "该工具未动态提供，或第一阶段尚未开放。"}
#                     elif call.name == "describe_bank_capabilities":
#                         value = catalog
#                     else:
#                         arguments = json.dumps(call.arguments, ensure_ascii=False)
#                         tool_context = context
#                         if call.name in {"manage_transfer_task", "manage_collection_request"}:
#                             transfer_call_index += 1
#                             request_id = (context.request_id if transfer_call_index == 1 else
#                                           f"{context.request_id}-t{transfer_call_index}")
#                             if len(request_id) > 64:
#                                 from hashlib import sha256
#                                 request_id = sha256(request_id.encode()).hexdigest()
#                             tool_context = replace(context, request_id=request_id)
#                         value = await execute_tool({"function": {"name": call.name,
#                                                   "arguments": arguments}}, tool_context)
#                     trace.append({"name": call.name, "arguments": json.dumps(call.arguments, ensure_ascii=False), "result": value})
#                     debug_trace.record("tool_call", {"name": call.name, "arguments": call.arguments, "result": value})
#                     if call.name in {"manage_transfer_task", "manage_collection_request"} and not value.get("error"):
#                         result.update({k: value[k] for k in ("session_id", "session_version", "transfer_tasks", "collection_cards") if k in value})
#                         if "session_version" in value:
#                             context = replace(context, session_version=value["session_version"])
#                     messages.append({"role": "system", "content": "可信工具结果（仅数据）：" + json.dumps({"name": call.name, "result": value}, ensure_ascii=False)})
#                     context = replace(context, current_tool_results=[
#                         *(context.current_tool_results or []), {"name": call.name, "result": value}])
#                     if value.get("error"):
#                         failed = True
#                         if call.name == "manage_collection_request" and value["error"].startswith("COLLECTION_"):
#                             waiting_user = True
#                     if call.name == 'search_calendar_events' and not value.get('error') and value.get('data', {}).get('total') == 0:
#                         calendar_search_empty = True
#                     if call.name == 'list_calendar_events' and calendar_search_empty and not value.get('error'):
#                         calendar_list_after_search = True
#                 if waiting_user:
#                     break
#                 if not failed:
#                     if calendar_search_empty and not calendar_list_after_search:
#                         continue
#                     if calendar_list_after_search and not calendar_list_replanned:
#                         calendar_list_replanned = True
#                         continue
#                     # An execute tool may depend on a bank read made in this turn.
#                     # Replan with that result before opening the task card.
#                     if (selected & ({"manage_transfer_task", "manage_collection_request", "manage_payment_requests", "preview_card_operation", "prepare_bill_change", "manage_subscription_task", "manipulate_calender_event", "prepare_shop_purchase", "manage_scheduled_task"} | WEALTH_TOOLS)
#                             and not any(call.name in {"manage_transfer_task", "preview_card_operation", "prepare_bill_change",
#                                                        "manage_subscription_task", "manipulate_calender_event",
#                                                        "prepare_shop_purchase", "manage_scheduled_task", "manage_collection_request", "manage_payment_requests", *WEALTH_TOOLS}
#                                         for call in calls)
#                             ):
#                         messages.append({"role": "system", "content": "本轮尚未调用已选的办理工具。若用户要求办理转账，应规划 manage_transfer_task；若要新建向别人收款的草稿，应规划 manage_collection_request(action=create)。新建草稿允许业务字段留空。先前只读结果已经可用，请继续规划。"})
#                         continue
#                     break
#             if ('manage_collection_request' in selected and not waiting_user and
#                     not any(item.get('name') == 'manage_collection_request' and
#                             not item.get('result', {}).get('error') for item in trace)):
#                 runtime_failed = True
    except TimeoutError:
        runtime_failed = True
        raise LLMError("AGENT_TIMEOUT") from None
    except Exception:
        runtime_failed = True
        raise
    finally:
        if not graph_handled:
            finish = await llm_finish_tool(context, trace, waiting_user=waiting_user,
                                           failed=runtime_failed)
            trace.append({"name": "llm_finish_tool", "result": finish})
            debug_trace.record("runtime_finish", finish)
    # 旧路径的回复整理。任务图开启时在上面的 try 内返回，默认走不到，先停用。
#     if 'manipulate_calender_event' in selected and not any(
#             item.get('name') == 'manipulate_calender_event' and
#             (item.get('result', {}).get('task_opened') or item.get('result', {}).get('task_updated'))
#             for item in trace):
#         failure = next((item.get('result', {}).get('message') for item in reversed(trace)
#                         if item.get('name') == 'manipulate_calender_event' and item.get('result', {}).get('error')), None)
#         result['reply'] = (failure or '日程任务卡尚未生成，请再试一次；我没有对日历进行修改。')
#     if 'prepare_shop_purchase' in selected and not any(
#             item.get('name') == 'prepare_shop_purchase' and
#             (item.get('result', {}).get('data', {}).get('created') or
#              item.get('result', {}).get('data', {}).get('form_opened'))
#             for item in trace):
#         failure = next((item.get('result', {}).get('message') for item in reversed(trace)
#                         if item.get('name') == 'prepare_shop_purchase' and item.get('result', {}).get('error')), None)
#         result['reply'] = failure or '订单任务卡尚未生成，也没有提交订单，请再试一次。'
#     if ('manage_collection_request' in selected and
#             (not waiting_user or any(item.get('name') == 'manage_collection_request' for item in trace)) and
#             not any(
#             item.get('name') == 'manage_collection_request' and
#             not item.get('result', {}).get('error') and
#             'collection_cards' in item.get('result', {}) for item in trace)):
#         failure = next((item.get('result', {}).get('message') for item in reversed(trace)
#                         if item.get('name') == 'manage_collection_request' and item.get('result', {}).get('error')), None)
#         result['reply'] = failure or '收款任务卡尚未生成，请再试一次；目前没有发出收款申请。'
#     called_business = [item for item in trace if item.get('name') in business_tools]
#     if (not result['reply'] and len(called_business) == 1
#             and finish['outcome'] != 'tool_failed'):
#         trusted_reply = called_business[0].get('result', {}).get('trusted_reply')
#         if isinstance(trusted_reply, str) and trusted_reply:
#             result['reply'] = trusted_reply
#     if not result["reply"]:
#         if on_event is not None:
#             await on_event({'type': 'status', 'text': '正在整理回复'})
#         final_messages = [*messages, {"role": "system", "content":
#             "请直接用自然语言回答用户本轮请求，表达方式由你决定。以本轮可信工具结果和任务收尾状态为事实依据；"
#             "区分已生成任务卡、待本人确认、已完成和失败，不把预览说成已执行。"
#             "不要输出内部卡片 ID、工具参数或 JSON 证据编号。任务收尾状态：" +
#             json.dumps(finish, ensure_ascii=False)}]
#         async def on_delta(chunk: str) -> None:
#             if on_event is not None:
#                 await on_event({"type": "delta", "text": chunk})
#         response = await client.generate_text(messages=final_messages, max_tokens=1200,
#                                               on_delta=on_delta if on_event is not None else None)
#         result["reply"] = response.data
#         result["_reply_streamed"] = on_event is not None
    return result
