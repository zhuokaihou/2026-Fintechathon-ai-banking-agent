"""Phase-one NOVA runtime: rebuilt context, scoped tools and durable task ledger."""
import asyncio
import json
from uuid import uuid4


from ...models.nova_agent_runtime import NovaAgentRuntimeORM
from .capability_catalog import catalog_tools, describe_capabilities, skill_domains, skill_tools, task_tools
from .llm import LLMError, get_mode, llm
from .grounding import PLAN_UNAVAILABLE_MESSAGE
from .nova_tools import ToolContext
from .transfer_manager import ManagerError
from .nova_session_view import get_session
from .skill_registry import load_skill
from . import debug_trace, task_adapters, task_graph, task_graph_status


# 工具分类和 Skill 触发工具都从 capability_catalog 推导，这里只保留 Skill 的注入顺序和标题。
_SKILL_TITLES = (
    ('collection', '收款业务规则'),
    ('transfer', '转账业务规则'),
    ('wealth', '理财业务规则'),
    ('bills', '账单业务规则'),
    ('card', '卡片业务规则'),
    ('subscription', '订阅业务规则'),
    ('calendar', '日历业务规则'),
    ('shop', '店铺业务规则'),
    ('scheduled', '定时任务业务规则'),
    ('calendar_query', '日历信息查询规则'),
    ('contact', '联系人业务规则'),
)
_SKILL_TOOLS = skill_tools()
if set(_SKILL_TOOLS) != {skill for skill, _ in _SKILL_TITLES}:
    raise RuntimeError("capability_catalog 中的 skill 与 _SKILL_TITLES 不一致")
_SKILL_DOMAINS = skill_domains()
# (Skill, 标题, 触发工具, 业务域)。统一任务卡工具服务所有业务，选中它时只加载当前节点业务域的 Skill。
SKILL_CONTEXTS = tuple((skill, title, frozenset(_SKILL_TOOLS[skill]), frozenset(_SKILL_DOMAINS[skill]))
                       for skill, title in _SKILL_TITLES)
TASK_TOOLS = frozenset(task_tools())
from .task_cards import TOOL_NAME as TASK_CARD_TOOL


def append_tool_skills(messages: list[dict], selected: set[str], loaded: set[str],
                       domains: set[str] | None = None) -> None:
    """Add each relevant business Skill to the conversation once.

    业务专属工具直接触发对应 Skill；统一任务卡工具只触发当前节点业务域的 Skill（未提供业务域时视为全部）。
    """
    for skill, title, tools, skill_scope in SKILL_CONTEXTS:
        own = selected & (tools - {TASK_CARD_TOOL})
        shared = TASK_CARD_TOOL in selected & tools and (domains is None or bool(domains & skill_scope))
        if skill in loaded or not (own or shared):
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
CARD_FOLLOWUP_PROMPT = (
    "用户用语音或文字补充已有任务卡的信息时，依据未完成任务和当前卡片的必填缺项确定目标；"
    "目标不唯一时先追问，不猜卡片。明确提供的字段使用 manage_task_card 读取并更新同一张卡，"
    "已填写的字段保留；可选字段未提供就留空。回复应如实说明刚写入的内容和仍缺的必填项。"
    "口头说确认、支付、验证码等不能绕过必须由本人在页面卡片完成的验证或交易确认。"
    "用户纠正已有任务卡上的人名、商户名等对象名称时（包括用读音、字形或举例说明某个字怎么写，"
    "或指出上一轮语音识别成了同音字），属于修改该卡的对应字段，应把卡上的名称改成纠正后的写法；"
    "这类说明里出现的数字、词语是在解释字怎么写，不是要填写的号码、金额或其他字段。")
SPOKEN_NUMBER_RULES = (
    "手机号、银行卡号只由本人在任务卡上填写，NOVA 不接收、不处理号码：不要把用户说的号码（包括口语或零散数字）"
    "写入任何字段、拼写、还原或在回复中复述；用户在对话里说了号码时，说明号码请在卡片上填写。"
    "用户（尤其是语音）常用口语说金额、日期和时间，填写前先按含义还原成规范写法："
    "幺读作1、两读作2，零和〇是0，“N个X”表示把数字X连续写N次；"
    "金额里“一千二”指一千二百、“两万五”指两万五千、“三块五”指三元五角、“五毛”指五角，再换算成整数分；"
    "时间里“一刻”是15分、“半”是30分、“差N分M点”是M点前N分钟，“上午/下午/晚上”按24小时制换算，"
    "相对日期（明天、下周三、月底等）按 system_status.server_time 的北京时间换算成具体日期。")
CARD_FOLLOWUP_PROMPT += SPOKEN_NUMBER_RULES
VOICE_INPUT_NOTE = ("本轮消息来自语音识别：人名、地名、商户名可能被识别成读音相同或相近的字，数字和单位也可能识别有误。"
                    "结合任务卡、卡片候选和上下文理解；对象名称拿不准时，以卡片候选和本人的选择为准；"
                    "金额、日期和时间按口语规则还原；手机号、银行卡号不处理，请本人在卡片上填写。")
SYSTEM_PROMPT += "\n" + CARD_FOLLOWUP_PROMPT

GRAPH_SYSTEM_PROMPT = (
    "你是 NOVA 银行智能体。系统会提供业务能力目录和当前对话中的任务图状态。"
    "整个对话共享一个任务空间，每一轮都是对它的增量更新：继续已有任务图、更新已有节点、在旧图中新增节点或新建任务图；目标不明确时追问；"
    "与任何任务都无关的问候、能力介绍或银行金融常识等一般问答不更新任务空间，直接回答；"
    "与银行和已接入生活服务都无关的独立任务（如文学创作、写代码）不代为完成，说明服务范围即可。"
    "继续旧任务时保留原图和已执行结果，只运行尚未完成的节点。"
    "每个节点只使用该节点允许的工具，读取真实工具结果后再决定下一步；本人确认、验证和付款只能由用户完成。"
    "未完成任务卡可以同时保留，包括同一业务的多张卡；引用旧卡时依据可信任务状态确认目标。"
    "上下文默认只有未结束的任务和最近几条对话；已结束的任务在 system_status.closed_task_index 中各留一行索引。"
    "用户提到不在当前任务里的过去事项、需要其中细节时，调用 read_task_history 读取，不凭记忆或索引猜测。"
    + CARD_FOLLOWUP_PROMPT)
PLANNER_SYSTEM_PROMPT = (
    "你是 NOVA 的任务规划器，只规划已接入的银行和生活服务。需本人确认、验证或付款时保留任务卡。"
    + SPOKEN_NUMBER_RULES)


def _phase_tools(registry: dict) -> set[str]:
    # 只有能力目录中登记过的工具能进入白名单，即使模型请求其他已注册工具的名字也不行。
    return catalog_tools(set(registry))


async def _load(context: ToolContext) -> tuple[NovaAgentRuntimeORM | None, dict]:
    row = await context.db.get(NovaAgentRuntimeORM, context.session_id)
    if row and row.user_id != context.user_id:
        raise ValueError("CONVERSATION_OWNER_MISMATCH")
    return row, dict(row.state or {}) if row else {"execute_tasks": [], "read_tasks": [], "target_execute_task_ids": []}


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
    records = await task_adapters.collect_records(context, {"transfer_tasks": [], **session_view})
    from .task_flow import load as load_task_flow
    _, task_flow_state = await load_task_flow(context)
    saved_drafts = task_flow_state.get('input_drafts') or {}
    collection_by_id = {card['collection_id']: card for card in session_view.get('collection_cards', [])}
    # unfinished，现在存放着所有业务的未完成任务卡
    unfinished = [{key: record[key] for key in ("id", "type", "status", "description")}
                  for record in records if not record["completed"]]
    # The model sees the same required-field labels as the user's current cards.
    card_views = {}
    for entries in session_view.values():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            card = entry.get('card')
            if isinstance(card, dict) and card.get('card_id'):
                card_views[card['card_id']] = card
    from .wealth_cards import cards as wealth_cards
    from .task_cards.wealth import card_view as wealth_card_view
    for entry in await wealth_cards(context.db, context.user_id, context.session_id):
        card = wealth_card_view(entry)
        card_views[card['card_id']] = card
    for task in unfinished:
        card = card_views.get(task['id'])
        if card:
            task['description'] = {**task['description'],
                                   'required_fields': card.get('missing_fields') or [],
                                   'waiting_for_user': card.get('awaiting_user') or []}
        adapter = task_adapters.BY_TYPE.get(task['type'])
        draft = saved_drafts.get(f"{adapter.draft_key}:{task['id']}") if adapter else None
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
    new_tasks = await task_adapters.collect_records(context, {"transfer_tasks": current})
    new_ids = {t["id"] for t in new_tasks if t["id"] not in previous and not t["completed"]}
    unfinished = {t["id"] for t in new_tasks if not t["completed"]}
    # A read-only or failed turn retains target. New cards in this turn become
    # the entire target set, including a batch of cards.
    target = ([t["id"] for t in new_tasks if t["id"] in new_ids] if new_ids else
              [t for t in state.get("target_execute_task_ids", []) if t in unfinished])
    reads = list(state.get("read_tasks", []))
    from .nova import TOOL_REGISTRY
    execute_names = TASK_TOOLS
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


WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def server_time_status() -> dict:
    """每轮写入 system_status 的服务端当前北京时间，供换算相对日期和时间。"""
    from ...domain.time import BEIJING, BUSINESS_TIMEZONE, utc_now
    now = utc_now().astimezone(BEIJING)
    return {"beijing_time": now.isoformat(timespec="seconds"), "weekday": WEEKDAYS[now.weekday()],
            "timezone": BUSINESS_TIMEZONE}


# 不规划任务节点时也可使用的基础工具：无副作用、不读取本人账户或业务数据。
DIRECT_TOOLS = ('get_current_time',)
MAX_DIRECT_STEPS = 3


async def _direct_reply(client, messages: list[dict], context: ToolContext, trace: list[dict],
                        on_event=None, result: dict | None = None) -> str:
    """Answer a turn that touches no task. Only the basic tools are offered; nothing is changed."""
    from .graph_runner import MAX_REPLY_TOKENS, _delta_sink, _reply_failure, _tool_content
    from .nova import TOOL_REGISTRY, execute_tool
    tools = [TOOL_REGISTRY[name]['schema'] for name in DIRECT_TOOLS if name in TOOL_REGISTRY]
    conversation = [*messages, {'role': 'system', 'content':
        '本轮不涉及办理或查询业务，直接回答用户。介绍 NOVA 能做什么时依据业务能力目录；'
        '需要现实当前时间等基础信息时调用提供的基础工具，不要凭空推测。'
        '本轮不能查询或修改本人账户与业务，不得声称已查询、办理或修改任何业务，也不要编造账户数据。'}]
    try:
        for step in range(MAX_DIRECT_STEPS + 1):
            assistant = (await client.generate_with_tools(
                messages=conversation, tools=tools, max_tokens=MAX_REPLY_TOKENS,
                tool_choice='auto' if step < MAX_DIRECT_STEPS else 'none',
                on_delta=_delta_sink(result, on_event) if result is not None else None)).data
            calls = assistant.get('tool_calls') or []
            if not calls:
                return assistant.get('content') or ''
            conversation.append({key: assistant[key] for key in ('role', 'content', 'tool_calls') if key in assistant})
            for call in calls:
                function = call.get('function') or {}
                name = function.get('name') or ''
                if name not in DIRECT_TOOLS:
                    value = {'error': 'DIRECT_TOOL_NOT_ALLOWED', 'message': '本轮只能使用基础工具'}
                else:
                    if on_event is not None:
                        await on_event({'type': 'tool', 'name': name})
                    value = await execute_tool({'function': {'name': name,
                                                             'arguments': function.get('arguments') or '{}'}}, context)
                trace.append({'name': name, 'arguments': function.get('arguments') or '{}', 'result': value})
                debug_trace.record('tool_call', {'name': name, 'arguments': function.get('arguments'), 'result': value})
                conversation.append({'role': 'tool', 'tool_call_id': call.get('id'), 'content': _tool_content(value)})
        return ''
    except LLMError as error:
        task_graph.logger.warning('NOVA direct reply unavailable: %s', error.code)
        return _reply_failure(error)


SCOPE_NOTE_PROMPT = (
    '范围核对结果（护栏模型的结构化判断，仅供参考）：用户所问的内容与银行业务相关，但其中有当前未接入的服务。'
    '回答时先用一句话如实说明哪部分暂不支持，再介绍可以提供的相关服务；不要把替代服务说成用户所问的东西本身，'
    '也不要编造未接入的功能。如果查询结果表明用户所问其实已经支持，以工具结果为准。判断：')
MIXED_SCOPE_NOTE_PROMPT = (
    '范围核对结果（护栏模型的结构化判断，仅供参考）：本轮同时包含 NOVA 能办理的目标（allowed_goals）'
    '和超出 NOVA 服务范围或当前未接入的另一目标。只办理并回答 allowed_goals 对应的部分；'
    '另一目标不要代为完成，也不要给出它的内容或部分内容，只用一句话说明这部分不在 NOVA 的服务范围内'
    '（若属于语义相关但未接入的服务，说明暂未接入），再回到可以办理的部分。'
    '如果查询结果表明另一目标其实已经支持，以工具结果为准。判断：')
SCOPE_NOTE_PROMPTS = {'mixed': MIXED_SCOPE_NOTE_PROMPT}


class ScopeBlocked(Exception):
    """护栏判定本轮不交给 NOVA：携带护栏的回复；运行时在此之前没有保存任何状态、没有推送任何事件。"""

    def __init__(self, reply: dict):
        super().__init__("SCOPE_BLOCKED")
        self.reply = reply


async def chat(message: str, history: list[dict], *, model=None,
               context: ToolContext, on_event=None, card_edits: list[dict] | None = None,
               scope_gate=None) -> dict:
    """scope_gate：与规划并行运行的护栏结果。规划模型调用可以先行，但保存任务空间、执行节点、
    推送事件、给出任何回复（包括澄清与直接回答）以及收尾落库，都必须在护栏放行之后。"""
    from .nova import TOOL_REGISTRY
    blocked = False
    noted = False
    messages: list[dict] = []  # 下文重新赋值；离线分支提前过护栏时说明写进这个空列表即可。

    async def pass_gate() -> None:
        nonlocal blocked, noted
        reply = await scope_gate() if scope_gate is not None else None
        if reply is not None and 'scope_note' in reply and 'reply' not in reply:
            # 护栏放行但判断有未接入或超范围的部分：从这里起的节点执行与回复都看到这条说明（只加一次）。
            if not noted:
                noted = True
                prompt = SCOPE_NOTE_PROMPTS.get(reply['scope_note'].get('reason'), SCOPE_NOTE_PROMPT)
                messages.append({'role': 'system', 'content': prompt
                                 + json.dumps(reply['scope_note'], ensure_ascii=False)})
                debug_trace.record('scope_note', reply['scope_note'])
            return
        if reply is not None:
            blocked = True
            raise ScopeBlocked(reply)

    from .execution_queue import focus as queue_focus
    from . import perf_timing
    with perf_timing.span("执行队列聚焦 queue_focus"):
        context = await queue_focus(context)

    trace: list[dict] = []
    result: dict = {"reply": "", "mode": "model", "tool_calls": trace}
    if get_mode() != "model" and model is None:
        await pass_gate()
        result.update(reply="当前为离线模式，请启用模型后重试此业务请求。", mode="offline")
        await llm_finish_tool(context, trace)
        return result
    client = model or llm
    business_tools = _phase_tools(TOOL_REGISTRY)
    allowed = business_tools | {"describe_bank_capabilities", "read_task_history"}
    # 面向用户，回答“你能做什么”这类问题的目录
    catalog = describe_capabilities(business_tools)
    trace.append({"name": "describe_bank_capabilities", "result": catalog, "internal": True})
    debug_trace.record("capability_catalog", catalog)
    with perf_timing.span("读取未完成任务 inspect_active_tasks"):
        active_tasks = await inspect_active_tasks(context)
    status = {"server_time": server_time_status(),
              "recent_turns": history[-10:],
              "target_execute_task_ids": active_tasks["target_execute_task_ids"],
              "unfinished_execute_tasks": active_tasks["unfinished_execute_tasks"]}
    if context.history_index:
        status["closed_task_index"] = context.history_index
    if context.input_mode == "voice":
        status["input_mode"] = "voice"
        status["input_note"] = VOICE_INPUT_NOTE
    from .card_edits import context_message
    edit_message = context_message(card_edits or [])
    messages = [{"role": "system", "content": GRAPH_SYSTEM_PROMPT if task_graph.enabled() else SYSTEM_PROMPT},
                *([edit_message] if edit_message else []),
                {"role": "user", "content": json.dumps({"system_status": status,
                    "message": message, "page_context": context.page.model_dump(mode="json", exclude_none=True)}, ensure_ascii=False)}]
    if edit_message:
        debug_trace.record("user_card_edits", card_edits)
    debug_trace.record("runtime_context", {"system_status": status, "allowed_business_tools": sorted(business_tools),
                                           "page_context": context.page.model_dump(mode="json", exclude_none=True)})
    waiting_user = False
    runtime_failed = False
    graph_handled = False
    try:
        async with asyncio.timeout(90):
            messages.append({"role": "system", "content": "业务能力目录：" +
                             json.dumps(catalog, ensure_ascii=False, separators=(',', ':'))})
            if task_graph.enabled():
                # 整个对话维护一个任务空间：本轮先由模型给出对空间的增量更新并持久化，再由节点调度器执行。
                from ..bank import nova_task_graphs
                # 检查当前这一次request_id有没有自己的快照（如果是请求重试，这里就会有，否则是None）
                with perf_timing.span("读取任务空间"):
                    space = await nova_task_graphs.for_request(context.db, context.user_id,
                                                               context.session_id, context.request_id)
                if space is None:
                    # 读取上一轮存的space
                    with perf_timing.span("读取上一轮任务空间与卡片状态"):
                        space = await nova_task_graphs.space(context.db, context.user_id, context.session_id)
                        # 读取所有任务卡的状态
                        live_states = ((context.card_states_cache if context.card_states_cache is not None
                                        else await task_graph_status.card_states(context)) if space['graphs'] else {})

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
                    try:
                        with perf_timing.span("任务规划 task_graph.update"):
                            planning_messages = [{"role": "system", "content": PLANNER_SYSTEM_PROMPT}, *messages[1:]]
                            updated, clarification, direct = await task_graph.update(
                                client, planning_messages, catalog, view, context.request_id)
                    except Exception:
                        # 规划失败时，若护栏本就拦截，按护栏回复处理，而不是报规划错误。
                        await pass_gate()
                        raise
                    # 规划只返回结构化结果、不落库；从这里开始的回复与执行都要等护栏放行。
                    with perf_timing.span("等待护栏放行"):
                        await pass_gate()
                    if clarification:
                        waiting_user = True
                        result['reply'] = clarification
                        return result
                    if direct:
                        # 本轮与任何任务无关（问候、问能力、一般问答）：不动任务空间，直接回答。
                        with perf_timing.span("直接回答 direct_reply"):
                            result['reply'] = await _direct_reply(client, messages, context, trace, on_event, result)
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
                await pass_gate()
                if space is None:
                    runtime_failed = True
                    result.update(reply=PLAN_UNAVAILABLE_MESSAGE, _planning_unavailable=True)
                    return result
                from .graph_runner import run as run_graph
                graph_handled = True
                try: #按照规划图执行：
                    with perf_timing.span("执行任务图 graph_runner"):
                        return await run_graph(context, client, space, catalog, allowed, messages, on_event)
                except Exception:
                    graph_handled = False
                    raise
            await pass_gate()
    except TimeoutError:
        runtime_failed = True
        raise LLMError("AGENT_TIMEOUT") from None
    except Exception:
        runtime_failed = True
        raise
    finally:
        # 护栏拦截的一轮不落任何运行时状态，与护栏串行时一致。
        if not graph_handled and not blocked:
            with perf_timing.span("收尾 llm_finish_tool"):
                finish = await llm_finish_tool(context, trace, waiting_user=waiting_user,
                                               failed=runtime_failed)
            trace.append({"name": "llm_finish_tool", "result": finish})
            debug_trace.record("runtime_finish", finish)
    return result
