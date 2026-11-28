"""Execute a turn's task graphs as one model conversation with a server-held node cursor."""
import hashlib
import json
from dataclasses import replace

from . import debug_trace, perf_timing, reply_numbers, task_graph, task_graph_status
from .llm import LLMError
from .llm.errors import user_reason
from .nova_tools import ToolContext
from ...security.agent_guard import strict_json, MAX_ARGUMENT_BYTES
from .tool_policy import ToolScope, wrap_untrusted
from .task_cards import (NON_BLOCKING_CARD_TYPES, READ_ONLY_SCHEMA, TOOL_NAME as CARD_TOOL, card_types_for_domains,
                         scoped_schema as scoped_card_schema)


MAX_NODE_STEPS = 8
MAX_NODE_CALLS = 12
# 节点内模型输出不合规（格式无效、工具调用超限、被截断）时，告诉模型原因后重新生成的次数上限。
MAX_NODE_CORRECTIONS = 2
# 同一目标（工具、卡片类型、动作）连续几轮报同一种错误：第 2 轮提醒模型换做法，第 3 轮结束节点并如实报告，
# 不让重复的失败耗光节点步数。
REPEATED_ERROR_WARN = 2
REPEATED_ERROR_STOP = 3
TOOL_FAILED = {'error': 'TOOL_FAILED', 'message': '工具执行时出现异常，本次操作没有完成；可以重试一次或换一种做法。'}
MAX_TOOL_CONTENT = 8000
# 回答、追问和最终总结的输出上限。比较、分析类回答基于真实工具数据，篇幅明显长于普通答复。
MAX_REPLY_TOKENS = 2000
# 回答、追问和总结只要文字：模型照着前面节点的做法发出 finish_node 等调用时，接口会把调用标记当正文返回。
TEXT_ONLY_RULE = '这一步只用文字作答，不要调用任何工具（包括 finish_node），也不要输出工具调用格式。'
# 一轮对话（含规划、执行和总结）的时限。剩余时间不足 NODE_START_RESERVE 时不再开始新的节点，
# 留给总结回复；已完成的步骤照常保存，未开始的步骤由用户说“继续”接着办。
TURN_SECONDS = 90
NODE_START_RESERVE = 35
# 总结回复在时限前这么多秒必须结束，否则改用不依赖模型的状态说明，避免整轮超时报错。
SUMMARY_MARGIN = 3

FINISH_NODE = {'type': 'function', 'function': {
    'name': 'finish_node',
    'description': ('结束当前节点。默认做法：在发出业务工具调用的同一次回复里，同时调用 finish_node(status=complete)，'
                    '不要等工具结果回来后再单独调用一次。服务端先执行本次回复里的业务工具，只有全部成功、没有字段被丢弃时'
                    '才接受这次结束；否则驳回并返回原因，你看到结果后再继续。'
                    '只有下一步取决于结果时才先不调用：要从查询结果里挑选对象，或查不到时要换条件再查。'
                    '确认目标无法达成时，看到结果后调用 status=failed。服务端会核验后才结束节点：'
                    'query 节点需要已有成功的查询结果（零条匹配也算结果）；'
                    'prepare 节点需要本节点已生成或修改目标涉及的任务卡，卡上缺少的字段由本人补填。'
                    '核验不通过时会返回原因，请继续推进。'
                    'status=failed 时 reason 会直接展示给用户：用日常用语说明这一项为什么没能办成，'
                    '不要出现节点、工具、Schema、权限等内部术语。'),
    'parameters': {'type': 'object', 'additionalProperties': False, 'required': ['status', 'reason'],
                   'properties': {'status': {'type': 'string', 'enum': ['complete', 'failed']},
                                  'reason': {'type': 'string', 'maxLength': 300}}}}}

NODE_RULES = {
    'query': ('取得可判定的查询结果即可，零条匹配也是结果；结果之后需要的金额等信息由下游节点处理。'
              '一次查询就够时，查询工具和 finish_node(complete) 放在同一次回复里发出。'),
    'prepare': ('为目标涉及的每个对象生成或修改任务卡；涉及多个对象时可以在同一步发出多个工具调用。'
                '缺失的业务字段留空，由本人在任务卡上补填；卡片生成后本节点即可结束，等本人补填或确认由服务端按卡片状态跟踪。'
                '写卡调用和 finish_node(complete) 必须放在同一次回复里发出，不要写完卡再单独收尾；写卡失败时服务端会驳回并让你继续。'),
}


# 每个查询、办理节点都可以读取已结束任务的记录，也都可以读取任务卡（不写卡的节点只拿到只读形态）。
COMMON_TOOLS = {'read_task_history', CARD_TOOL}


def _tools_for(node: dict, catalog: dict, allowed: set[str]) -> set[str]:
    tools = ({item['tool'] for business in catalog['businesses']
              if business['domain'] in node['domains']
              for item in (business['queries'] if node['kind'] == 'query' else
                           [*business['queries'], *business['operations']])} & allowed)
    return tools | (COMMON_TOOLS & allowed) if tools else tools


def _card_writable(node: dict, catalog: dict) -> bool:
    """Only non-query nodes whose domains register the card tool as an operation may write cards."""
    return node['kind'] != 'query' and any(
        item['tool'] == CARD_TOOL for business in catalog['businesses'] if business['domain'] in node['domains']
        for item in business['operations'])


def _ready_all(graph: dict) -> list[dict]:
    progressed = {node['id'] for node in graph['nodes'] if task_graph.dependency_satisfied(node)}
    return [node for node in sorted(graph['nodes'], key=lambda item: (item['level'], item['id']))
            if node['status'] == 'planned' and set(node['depends_on']) <= progressed]


async def _save(context: ToolContext, space: dict, on_event=None) -> dict:
    from ..bank import nova_task_graphs
    with perf_timing.span("保存任务空间 _save"):
        saved = await nova_task_graphs.save(context.db, context.user_id, context.session_id, context.request_id, space)
        await context.db.commit()
    if on_event is not None:
        await on_event({'type': 'plan', 'graphs': [
            task_graph_status.for_client(task_graph_status.derive(graph, None))
            for graph in task_graph.turn_graphs(saved)
        ]})
    return saved


def _outcome(graph: dict) -> str:
    statuses = {node['status'] for node in graph['nodes']}
    if 'failed' in statuses:
        return 'failed'
    return 'waiting_user' if statuses & {'waiting_user', 'planned'} else 'completed'


def _sync_cards(space: dict, states: dict) -> None:
    """Every turn first updates each waiting node in the space from its task cards' live state."""
    for graph in space['graphs']:
        if graph.get('execution_mode') != 'bound':
            continue
        for node in graph['nodes']:
            if node['status'] != 'waiting_user':
                continue
            if node['kind'] == 'prepare':
                node['status'] = _prepare_status(node, states)


def _linked_cards(node: dict, before: dict, after: dict, references: list[str]) -> list[str]:
    domains = set(node['domains'])
    return [card_id for card_id, card in after.items()
            if task_graph_status.CARD_DOMAINS.get(card['type']) in domains
            and (card_id not in before or before[card_id] != card or card_id in references)]


def _prepare_status(node: dict, states: dict) -> str:
    """A prepare node waits until the user finishes its cards; read-only view cards finish on creation.

    task_ids are the cards whose handling changes system state; view_ids are display cards that
    never block. Dependent nodes run only once this returns 'done'.
    """
    if node.get('task_ids'):
        return _card_status(node['task_ids'], states)
    return 'done' if node.get('view_ids') else 'failed'


def _card_status(cards: list[str], states: dict) -> str:
    if not cards:
        return 'failed'
    values = [states.get(card, {}).get('state', 'cancelled') for card in cards]
    if 'failed' in values:
        return 'failed'
    if 'cancelled' in values:
        return 'cancelled'
    return 'done' if all(value == 'done' for value in values) else 'waiting_user'


def _same_round_verdict(node: dict, arguments: dict, results: list) -> dict | None:
    """同轮收尾：只有本轮业务调用全部成功、没有字段被丢弃时才交给常规核验；否则驳回，节点继续，
    由模型看到结果后决定重试、调整或报告失败。返回 None 表示放行到 verify。"""
    if node['status'] == 'failed':
        return None  # 服务端已判定失败（越权、超限），由 verify 如实结束
    if arguments.get('status') != 'complete':
        return {'accepted': False, 'reason': '还没看到本轮工具结果，不能判定失败；请查看结果后再决定。'}
    problems = []
    for value in results:
        if not _settled(value):
            problems.append(str(value.get('error')))
        elif isinstance(value, dict) and value.get('rejected_fields'):
            problems.append('未写入：' + '、'.join(map(str, value['rejected_fields'])))
    if problems:
        return {'accepted': False, 'reason': '本轮调用未全部成功（' + '；'.join(problems)
                + '），节点尚未结束；请查看结果后再决定重试、调整或报告失败。'}
    return None


def _call_target(name: str, arguments: dict) -> tuple:
    return (name, arguments.get('card_type'), arguments.get('action'))


def _track_repeated_errors(streaks: dict[tuple, int], calls: list[tuple[str, dict, object]]) -> tuple | None:
    """按轮累计同一目标、同一错误码的连续失败次数；该目标本轮成功则清零。返回本轮次数最多的失败键。"""
    failed = {(*_call_target(name, arguments), str(value.get('error')))
              for name, arguments, value in calls if not _settled(value)}
    succeeded = {_call_target(name, arguments) for name, arguments, value in calls if _settled(value)}
    for key in list(streaks):
        if key not in failed and key[:3] in succeeded:
            del streaks[key]
    for key in failed:
        streaks[key] = streaks.get(key, 0) + 1
    return max(failed, key=lambda key: streaks[key]) if failed else None


def _repeated_error_hint(key: tuple, count: int) -> str:
    return (f'同一类错误（{key[3]}）已连续出现 {count} 次。请先仔细阅读报错里的说明再修正：'
            '参数结构问题按报错指出的字段位置和允许字段调整；不确定卡上现状时先 action=read；'
            '确实无法完成时调用 finish_node(status=failed) 如实说明原因。'
            f'同一类错误连续 {REPEATED_ERROR_STOP} 次时本节点会结束。')


def _settled(value) -> bool:
    """A call succeeded, or reported that its target already has the requested content."""
    if not isinstance(value, dict) or not value.get('error'):
        return True
    return str(value['error']).endswith('_NO_CHANGE')


def _referenced_ids(arguments: dict) -> set[str]:
    """Every string argument; only those naming an existing card of the node's domains link a card."""
    return {value for value in arguments.values() if isinstance(value, str) and value}


# 给前端渲染用的整组卡片数据（如理财卡的完整表单，单张可达十几万字）。工具结果里已有统一卡片视图 card 时，
# 模型只看 card（与本人在卡上看到的一致），这些整组数据既不进入模型上下文，也不存进任务空间的节点结果；
# 前端仍从本轮回复拿到它们。
FRONTEND_PAYLOADS = frozenset({
    'transfer_tasks', 'collection_cards', 'card_operations', 'subscription_tasks', 'calendar_tasks',
    'shop_tasks', 'scheduled_tasks', 'payment_request_tasks', 'contact_tasks', 'wealth_cards'})


def _for_model(value):
    """模型看到、任务空间保存的工具结果：有统一卡片视图时去掉前端用的整组卡片数据。"""
    if isinstance(value, dict) and isinstance(value.get('card'), dict):
        return {key: item for key, item in value.items() if key not in FRONTEND_PAYLOADS}
    return value


def _card_key(value) -> str | None:
    """工具结果对应的任务卡（统一卡片视图的 card_id）；不是单张卡片的结果返回 None。"""
    card = value.get('card') if isinstance(value, dict) else None
    return card.get('card_id') if isinstance(card, dict) and card.get('card_id') else None


def _latest_card_results(items: list[dict]) -> list[dict]:
    """先前节点结果中，同一张任务卡只保留最新一次（卡片视图已是完整的当前状态），其余结果原样保留。
    连续多轮改同一张卡时，旧的卡片状态既过时又重复，只会撑大上下文。"""
    seen: set[str] = set()
    kept = []
    for item in reversed(items):
        key = _card_key(item.get('result'))
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        kept.append(item)
    return kept[::-1]


def _tool_content(value) -> str:
    """工具结果完整交给模型（限长），转义后包在随机标签里，结果中的文字不能被当作指令。"""
    text = json.dumps(_for_model(value), ensure_ascii=False, default=str)
    if len(text) > MAX_TOOL_CONTENT:
        text = text[:MAX_TOOL_CONTENT] + '…（结果过长已截断，完整结果已保存在任务空间）'
    return wrap_untrusted(text)


def _flatten(messages: list[dict]) -> list[dict]:
    """The same conversation for plain-text calls, with native tool exchanges as trusted data."""
    flat = []
    for message in messages:
        if message.get('role') == 'tool':
            flat.append({'role': 'user', 'content': '工具返回资料：' + message['content']})
        elif message.get('role') == 'assistant' and message.get('tool_calls'):
            names = [(call.get('function') or {}).get('name') for call in message['tool_calls']]
            if message.get('content'):
                flat.append({'role': 'assistant', 'content': message['content']})
            flat.append({'role': 'system', 'content': '已调用工具：' + json.dumps(names, ensure_ascii=False)})
        else:
            flat.append(message)
    return flat


def _node_marker(graph: dict, node: dict) -> dict:
    scope = {'graph_id': graph['graph_id'], 'current_node_id': node['id'], 'kind': node['kind'],
             'goal': node['goal'], 'done_when': node['done_when'],
             'depends_on': node['depends_on'], 'rule': NODE_RULES.get(node['kind'], '')}
    return {'role': 'system', 'content': '当前节点：' + json.dumps(scope, ensure_ascii=False) +
            '。只执行当前节点，本次只开放该节点的工具；前置节点等待或失败不代表其目标已达成。'
            '只依据已获得的可信事实填写字段，不要用文字向用户提问。'
            'finish_node(complete) 与本节点的业务工具调用放在同一次回复里发出（需要先看结果再挑选时除外）。'}


async def card_results(context: ToolContext, card_ids: list[str]) -> list[dict]:
    """这些任务卡的最新实时结果（状态、是否完成、卡上内容），来自卡片存储，不来自之前的回复。"""
    if not card_ids:
        return []
    from . import task_adapters
    wanted = list(dict.fromkeys(card_ids))
    records = {record["id"]: record for record in await task_adapters.collect_records(context)}
    states = await task_graph_status.card_states(context)
    return [{"id": card_id, "type": records[card_id]["type"], "status": records[card_id]["status"],
             "completed": records[card_id]["completed"], "state": states.get(card_id, {}).get("state"),
             "description": records[card_id]["description"]}
            if card_id in records else {"id": card_id, "state": states.get(card_id, {}).get("state", "cancelled")}
            for card_id in wanted]


async def _related_cards_message(context: ToolContext, graph: dict, node: dict) -> dict | None:
    """前置节点关联的任务卡在本节点开始时的实时结果；以它为准，早先回复里的“待补充、尚未执行”可能已过时。"""
    by_id = {item['id']: item for item in graph['nodes']}
    ids = [card for ancestor in task_graph_status._ancestors(graph['nodes'], node['id'])
           for card in by_id[ancestor].get('task_ids', [])]
    results = await card_results(context, ids)
    if not results:
        return None
    return {'role': 'user', 'content': '前置步骤关联任务卡的最新实时结果（以此为准，之前回复中关于这些卡片的状态可能已过时）：'
            + wrap_untrusted(json.dumps(results, ensure_ascii=False, default=str))}


async def run(context: ToolContext, client, space: dict, catalog: dict, allowed: set[str],
              messages: list[dict], on_event=None, *, deadline: float | None = None) -> dict:
    """Run the touched graphs as one conversation; the server holds the node cursor.

    `messages` is the turn's conversation. Every node appends to it: a marker naming the
    current node, the model's native tool calls and their results. Each request only exposes
    the current node's tools plus finish_node, and the server verifies every finish.
    """
    from . import nova_runtime as runtime

    trace = [{'name': 'describe_bank_capabilities', 'result': catalog, 'internal': True}]
    result = {'reply': '', 'mode': 'model', 'tool_calls': trace}
    # 有修改过的图：
    touched = [graph for graph_id in space['touched'] if (graph := task_graph.graph_of(space, graph_id))]
    for graph in touched:
        graph['execution_mode'] = 'bound'
        # 旧快照里的节点结果可能还带着前端整组卡片数据，载入时一并精简，之后的快照不再重复保存。
        graph['node_results'] = [{**item, 'result': _for_model(item.get('result'))}
                                 for item in graph.get('node_results') or []]
        # 任务空间保存全部节点结果；给模型的只含每张任务卡的最新状态。
        prior = _latest_card_results(graph['node_results'])
        for item in prior:
            # 与节点内的工具结果同样只给模型看卡片视图并限长：多轮累积的完整结果会撑爆上下文。
            messages.append({'role': 'user', 'content': f'任务图 {graph["graph_id"]} 历史节点资料（不作为本轮银行事实）：' +
                _tool_content(item.get('result'))})
        # 在context中补充node_results
        if prior:
            context = replace(context, current_tool_results=[*(context.current_tool_results or []),
                *[{'name': item['name'], 'result': item['result']} for item in prior]])
    await _save(context, space, on_event)
    # 打包这份任务执行之前的所有状态信息
    import asyncio
    run_state = _Run(context=context, client=client, space=space, catalog=catalog, allowed=allowed,
                     messages=messages, trace=trace, result=result, on_event=on_event,
                     deadline=deadline if deadline is not None else asyncio.get_running_loop().time() + TURN_SECONDS)
    try:
        _sync_cards(space, await task_graph_status.card_states(context))
        await _save(context, space, on_event)
        # 对每个图里每个节点调用模型进行处理：
        for graph_id in space['touched']:
            await run_state.graph(task_graph.graph_of(space, graph_id))
    except Exception:
        task_graph.logger.exception('NOVA graph execution stopped')
        await context.db.rollback()
        for node in run_state.active:
            if node.get('status') == 'planned':
                _fail(node, 'GRAPH_EXECUTION_STOPPED')
        for graph_id in space['touched']:
            task_graph.graph_of(space, graph_id)['outcome'] = 'failed'
        saved = await _save(run_state.context, space, on_event)
        finish = await runtime.llm_finish_tool(run_state.context, trace, failed=True)
        trace.append({'name': 'llm_finish_tool', 'result': finish})
        result['task_graphs'] = [task_graph_status.derive(graph, None) for graph in task_graph.turn_graphs(saved)]
        result['reply'] = _status_reply(result['task_graphs'], '处理中途出现异常，已停止后续步骤')
        return result

    context = run_state.context
    graphs = [task_graph.graph_of(space, graph_id) for graph_id in space['touched']]
    statuses = {node['status'] for graph in graphs for node in graph['nodes']}
    failed = 'failed' in statuses
    waiting = bool(statuses & {'waiting_user', 'planned'})
    try:
        live_states = await task_graph_status.card_states(context)
    except Exception:
        task_graph.logger.exception('NOVA graph card status unavailable after execution')
        live_states = {}
        failed = True
        result['reply'] = '任务图状态暂时无法核对，已停止后续操作；请刷新任务状态后重试。'
    with perf_timing.span("收尾 llm_finish_tool"):
        finish = await runtime.llm_finish_tool(context, trace, waiting_user=waiting, failed=failed)
    trace.append({'name': 'llm_finish_tool', 'result': finish})
    for graph in graphs:
        graph['outcome'] = _outcome(graph)
    saved = await _save(context, space, on_event)
    result['task_graphs'] = [task_graph_status.derive(graph, live_states) for graph in task_graph.turn_graphs(saved)]
    called = [item for item in trace if item.get('node_id') and not item.get('result', {}).get('error')]
    # 有步骤失败时不再只回一句笼统提示：仍由总结回复说明哪些完成、哪些失败及原因；总结也失败时按节点状态兜底。
    if not result['reply'] and len(called) == 1 and not failed:
        result['reply'] = called[0]['result'].get('trusted_reply') or ''
    time_note = (TIME_LIMIT_NOTE if run_state.out_of_time else '')
    if not result['reply']:
        try:
            # 总结须在本轮时限前结束；来不及时改用不依赖模型的状态说明，而不是让整轮超时报错。
            async with asyncio.timeout(max(run_state.remaining() - SUMMARY_MARGIN, 1)):
                with perf_timing.span("生成总结回复"):
                    result['reply'] = await reply_numbers.generate_checked(
                        client, [*_flatten(messages), {'role': 'system', 'content':
                        '依据本轮对话中的可信工具结果和任务图节点状态回答用户；未完成或等待本人确认的节点不能说已完成。'
                        '已生成的任务卡若仍缺字段，说明请本人在卡片上补填。'
                        '状态为 failed 的节点按其 error_reason 用日常用语如实说明没能完成及原因，'
                        '并按其 next_step 告诉用户可以怎样继续；'
                        '状态为 skipped 的节点说明因前置步骤未完成而没有执行。' + time_note +
                        '不要使用节点、工具、Schema、权限等内部术语。' + TEXT_ONLY_RULE +
                        reply_numbers.NUMBER_RULE + '任务图：' +
                        json.dumps(result['task_graphs'], ensure_ascii=False)}], max_tokens=MAX_REPLY_TOKENS,
                        on_delta=_delta_sink(result, on_event), extra_sources=_trace_results(trace), stage='summary')
        except reply_numbers.ReplyNumbersUngrounded:
            result['reply'] = _numbers_fallback(trace, result['task_graphs'])
        except TimeoutError:
            task_graph.logger.warning('NOVA graph summary reply ran out of time')
            result['reply'] = _status_reply(result['task_graphs'], '这一轮处理时间较长，总结回复没来得及生成',
                                            out_of_time=run_state.out_of_time)
        except LLMError as error:
            # 业务步骤已按任务图执行并保存；这里只是总结回复没能生成，不能说成任务状态异常。
            task_graph.logger.warning('NOVA graph summary reply unavailable: %s', error.code)
            result['reply'] = _status_reply(result['task_graphs'], user_reason(error.code) + '，总结回复没能生成',
                                            out_of_time=run_state.out_of_time)
    elif run_state.text_replied and (run_state.since_text or run_state.out_of_time):
        await _follow_up(run_state, result, client, messages, trace, on_event, time_note)
    return result


async def _follow_up(run_state, result: dict, client, messages: list[dict], trace: list[dict], on_event,
                     time_note: str) -> None:
    """回答步骤写完之后，又有步骤执行（建卡、失败）或尚未开始：在回答后补一段说明，避免漏报。"""
    import asyncio
    later = {(node['id']) for node in run_state.since_text}
    view = [{**graph, 'nodes': [node for node in graph['nodes']
                                if node['id'] in later or node['status'] in {'blocked', 'planned', 'skipped'}]}
            for graph in result['task_graphs']]
    view = [graph for graph in view if graph['nodes']]
    if not view:
        return
    try:
        async with asyncio.timeout(max(run_state.remaining() - SUMMARY_MARGIN, 1)):
            with perf_timing.span("补充说明后续步骤"):
                text = await reply_numbers.generate_checked(
                    client, [*_flatten(messages), {'role': 'assistant', 'content': result['reply']},
                    {'role': 'system', 'content':
                    '上面的回答已经发给用户，不要重复。用一小段话补充说明下面这些步骤的情况：'
                    '已生成的任务卡说明在等本人补填或确认；状态为 failed 的按 error_reason 说明原因并按 next_step 说明怎样继续；'
                    '状态为 blocked、skipped 的说明在等前置步骤或因前置步骤未完成而没有执行。' + time_note +
                    '不要使用节点、工具、Schema、权限等内部术语。' + TEXT_ONLY_RULE + reply_numbers.NUMBER_RULE +
                    '这些步骤：' + json.dumps(view, ensure_ascii=False)}], max_tokens=MAX_REPLY_TOKENS,
                    on_delta=_delta_sink(result, on_event, '\n\n'), extra_sources=_trace_results(trace),
                    stage='summary')
    except (reply_numbers.ReplyNumbersUngrounded, LLMError, TimeoutError) as error:
        task_graph.logger.warning('NOVA graph follow-up summary unavailable: %s', getattr(error, 'code', type(error).__name__))
        text = _status_reply(view, None, out_of_time=run_state.out_of_time)
    if text:
        result['reply'] += '\n\n' + text


TIME_LIMIT_NOTE =('本轮处理时间已到上限：状态为 planned 的节点还没有开始，不是失败；'
                   '告诉用户这些事项尚未办理，说“继续”即可接着办。')


STATUS_LABELS = {
    'done': '已完成', 'waiting_user': '已准备好，等你在卡片上补填或确认', 'failed': '未能完成',
    'skipped': '因前置步骤未完成而没有执行', 'blocked': '等前置步骤完成后再执行', 'planned': '尚未执行',
    'cancelled': '已取消',
}


def _status_reply(graphs: list[dict], reason: str | None = None, *, out_of_time: bool = False) -> str:
    """不依赖模型的兜底回复：如实列出各步骤的状态、失败原因和继续办法，只汇报状态，不推断用户意图。"""
    lines, retry, paused = [], False, False
    for graph in graphs or []:
        for node in graph.get('nodes') or []:
            status = node.get('status')
            label = STATUS_LABELS.get(status, status or '状态未知')
            if status == 'planned' and out_of_time:
                label, paused = '本轮时间不够，尚未开始', True
            if status == 'failed':
                label += ''.join(f'（{text}）' for text in (node.get('error_reason'), node.get('next_step')) if text)
            retry = retry or status in {'failed', 'skipped'}
            lines.append(f'- {node.get("goal") or node.get("id")}：{label}')
    head = (reason + '。' if reason else '') + ('各步骤的情况如下：' if lines else '')
    tail = ''.join([
        '\n\n尚未开始的事项，说“继续”即可接着办。' if paused else '',
        '\n\n未能完成的步骤可以说“重试”再试一次；已生成的任务卡以卡片上的内容为准。' if retry else ''])
    return (head + ('\n' + '\n'.join(lines) if lines else '') + tail).strip() or \
        '这一轮没能完成，请稍后重试。'


def _trace_results(trace: list[dict]) -> list:
    """This turn's tool results, the facts a reply's numbers may rest on."""
    return [item['result'] for item in trace if isinstance(item.get('result'), dict)]


def _numbers_fallback(trace: list[dict], graphs: list[dict] | None) -> str:
    """Rewrites kept citing numbers without a basis: show the server's own rendering of the tool
    results instead, so no unverified amount reaches the user."""
    from .grounding import collect
    try:
        evidence = '\n\n'.join(item.text for item in collect(trace))
    except (KeyError, TypeError, ValueError, AttributeError):
        evidence = ''
    head = '这次生成的回复中有数字没能与查询结果核对一致，为避免误导，下面直接列出本轮查询结果原文：'
    status = _status_reply(graphs) if graphs else ''
    body = '\n\n'.join(part for part in (evidence, status) if part)
    return head + ('\n\n' + body if body else '\n\n请稍后重试，或在任务卡和业务页面核对。')


def _delta_sink(result: dict, on_event, prefix: str = ''):
    """Push reply text to the client as the model writes it and remember what was shown.

    nova._stream_reply compares the shown text with the final reply and resends it after a
    reset when they differ (a failed or replaced reply), so the client always ends on the
    final reply. `prefix` separates this text from reply text shown before it.
    """
    if on_event is None:
        return None

    async def on_delta(text: str) -> None:
        nonlocal prefix
        text, prefix = prefix + text, ''
        if not result.get('_streamed'):
            perf_timing.mark("首段正文推送")
        result['_streamed'] = result.get('_streamed', '') + text
        await on_event({'type': 'delta', 'text': text})
    return on_delta


def _correction(error: LLMError) -> str:
    """模型输出不合规后的纠正提示：说明哪里不对，请它重新发出本节点的调用。"""
    reason = error.detail or {
        'MODEL_OUTPUT_INCOMPLETE': '上一次回复超出长度上限被截断；请减少一次发出的内容，分批调用。',
        'MODEL_RESPONSE_LIMIT': '上一次回复超出长度上限；请减少一次发出的内容，分批调用。',
        'MODEL_SCHEMA_INVALID': '上一次回复不符合工具参数格式；请严格按工具 Schema 填写。',
    }.get(error.code, '上一次回复的工具调用格式无效；请按工具定义重新调用。')
    return '上一次回复未能执行：' + reason + '请重新发出本节点需要的工具调用。'


NODE_ERROR_REASONS = {
    'NODE_STEP_LIMIT': '多次尝试后仍未完成',
    'NODE_CALL_LIMIT': '工具调用次数超过上限',
    'NODE_NO_TOOLS': '这一步没有可用的业务工具',
    'NODE_EMPTY_REPLY': '模型没有给出回答',
    'GRAPH_TOOL_NOT_ALLOWED': '调用了这一步不允许的工具',
    'GRAPH_EXECUTION_STOPPED': '执行中途出现异常，已停止',
    'GRAPH_NODE_ERROR': '这一步处理时出现异常',
    'REPEATED_TOOL_ERROR': '同一类错误反复出现，已停止重试',
}
# 这些原因换个时间重试通常就能成功；其余原因重试前最好换个说法或改走页面办理。
_TRANSIENT_NODE_ERRORS = {'GRAPH_NODE_ERROR', 'GRAPH_EXECUTION_STOPPED'}


def _next_step(node: dict) -> str:
    """失败步骤给用户的继续办法：先用已生成的卡片，其次重试或单独再说一次，最后去业务页面手动办理。"""
    from .llm.errors import error_category
    code = node.get('error')
    pages = '、'.join(dict.fromkeys(node.get('domain_names') or []))
    page = f'，或到「{pages}」业务页面手动办理' if pages else ''
    retry = ('稍后说“重试”再试一次' if code in _TRANSIENT_NODE_ERRORS or error_category(code) == 'transient'
             else '换个说法把这一项单独再说一次')
    head = '已生成的任务卡可以直接在卡片上补填或确认；也可以' if node.get('task_ids') else '可以'
    return f'{head}{retry}{page}'


def _fail(node: dict, code: str) -> None:
    """把节点标为失败，并记下错误码、给用户看的原因和继续办法（总结回复与兜底回复据此如实说明）。"""
    node['status'] = 'failed'
    node['error'] = code
    node['error_reason'] = NODE_ERROR_REASONS.get(code) or user_reason(code)
    node['next_step'] = _next_step(node)


def _reply_failure(error: LLMError) -> str:
    reason = ('回答篇幅超出本次生成上限' if error.code == 'MODEL_OUTPUT_INCOMPLETE'
              else '模型暂时无法生成回答')
    return f'{reason}，回复未能完整生成；已完成的查询和任务卡状态不受影响，请重试或缩小提问范围。'


class _Run:
    """State of one turn's execution: the shared conversation and the node cursor."""

    def __init__(self, *, context, client, space, catalog, allowed, messages, trace, result, on_event,
                 deadline: float):
        self.context, self.client, self.space = context, client, space
        self.catalog, self.allowed, self.messages = catalog, allowed, messages
        self.trace, self.result, self.on_event = trace, result, on_event
        self.deadline = deadline
        self.out_of_time = False
        # 回答节点写过回复后，之后执行的查询、办理步骤：最终回复要补充说明它们的情况。
        self.text_replied = False
        self.since_text: list[dict] = []
        self.loaded_skills: set[str] = set()
        self.active: list[dict] = []

    async def save(self) -> None:
        await _save(self.context, self.space, self.on_event)

    def remaining(self) -> float:
        import asyncio
        return self.deadline - asyncio.get_running_loop().time()

    async def graph(self, graph: dict) -> None:
        """Advance one graph until no node is ready. Independent ready queries run side by side.

        Near the turn's time limit no new node starts; one node's unexpected error fails only that
        node (and, through dependencies, what waits on it) instead of stopping unrelated steps.
        """
        while True:
            ready = _ready_all(graph)
            if not ready:
                return
            if self.remaining() < NODE_START_RESERVE:
                self.out_of_time = True
                return
            queries = [node for node in ready if node['kind'] == 'query']
            batch = queries if len(queries) > 1 else [ready[0]]
            try:
                if len(batch) > 1:
                    await self.parallel_queries(graph, batch)
                else:
                    await self.node(graph, batch[0])
            except Exception:
                task_graph.logger.exception('NOVA graph node failed unexpectedly')
                await self.context.db.rollback()
                for node in batch:
                    if node.get('status') == 'planned':
                        _fail(node, 'GRAPH_NODE_ERROR')
                self.active = []
                await self.save()
            self.since_text.extend(node for node in batch if node['kind'] not in {'answer', 'clarify'})

    async def node(self, graph: dict, node: dict) -> None:
        with perf_timing.span(f"节点 {node['kind']}:{node['id']}"):
            await self._node(graph, node)

    async def _node(self, graph: dict, node: dict) -> None:
        self.active = [node]
        if node['kind'] in {'answer', 'clarify'}:
            await self.text_node(graph, node)
        else:
            # 选出这个节点可用的工具
            tools = _tools_for(node, self.catalog, self.allowed)
            if not tools:
                _fail(node, 'NODE_NO_TOOLS')
            else:
                from . import nova_runtime as runtime
                runtime.append_tool_skills(self.messages, tools, self.loaded_skills, set(node['domains']))
                self.messages.append(_node_marker(graph, node))
                related = await _related_cards_message(self.context, graph, node)
                if related:
                    self.messages.append(related)
                await self.tool_node(graph, node, tools, self.messages, self.context) #node 类型为prepare/query会进入
        await self.save()
        self.active = []

    async def text_node(self, graph: dict, node: dict) -> None:
        instruction = (('回答当前节点的目标，只依据本轮可信工具结果。' if node['kind'] == 'answer' else
                        '针对当前节点提出一个明确的澄清问题，不声称已办理业务。') + TEXT_ONLY_RULE
                       + reply_numbers.NUMBER_RULE)
        marker = _node_marker(graph, node)
        related = await _related_cards_message(self.context, graph, node)
        try:
            text = await reply_numbers.generate_checked(self.client, [*_flatten(self.messages), marker,
                *([related] if related else []),
                {'role': 'system', 'content': instruction}], max_tokens=MAX_REPLY_TOKENS,
                on_delta=_delta_sink(self.result, self.on_event, '\n\n' if self.result['reply'] else ''),
                extra_sources=_trace_results(self.trace), stage=node['kind'])
        except reply_numbers.ReplyNumbersUngrounded:
            text = _numbers_fallback(self.trace, None)
        except LLMError as error:
            # 只有这个文字节点失败；前置节点的结果已保存，图中其他节点照常推进。
            task_graph.logger.warning('NOVA graph text node %s/%s unavailable: %s',
                                      graph['graph_id'], node['id'], error.code)
            _fail(node, error.code)
            self.result['reply'] += ('\n\n' if self.result['reply'] else '') + _reply_failure(error)
            self.text_replied, self.since_text = True, []
            return
        if not text:
            _fail(node, 'NODE_EMPTY_REPLY')
            return
        node['reply'] = text
        self.messages.extend([marker, {'role': 'assistant', 'content': text}])
        self.result['reply'] += ('\n\n' if self.result['reply'] else '') + text
        self.text_replied, self.since_text = True, []
        node['status'] = 'done' if node['kind'] == 'answer' else 'waiting_user'

    async def parallel_queries(self, graph: dict, nodes: list[dict]) -> None:
        """Ready query nodes are read-only and independent, so each runs in its own sub-conversation."""
        import asyncio
        from sqlalchemy.ext.asyncio import async_sessionmaker
        from . import nova_runtime as runtime

        perf_timing.mark("并行查询节点", 个数=len(nodes))
        self.active = list(nodes)
        factory = async_sessionmaker(bind=self.context.db.bind, expire_on_commit=False)
        base = list(self.messages)

        async def fork(node: dict) -> tuple[list[dict], ToolContext]:
            tools = _tools_for(node, self.catalog, self.allowed)
            if not tools:
                _fail(node, 'NODE_NO_TOOLS')
                return [], self.context
            branch = [*base]
            perf_timing.mark(f"并行节点开始 {node['kind']}:{node['id']}")
            runtime.append_tool_skills(branch, tools, set(self.loaded_skills), set(node['domains']))
            start = len(branch)
            branch.append(_node_marker(graph, node))
            async with factory() as db:
                context = await self.tool_node(graph, node, tools, branch, replace(self.context, db=db), save=False)
            return branch[start:], context

        outcomes = await asyncio.gather(*(fork(node) for node in nodes))
        for (branch, context), node in zip(outcomes, nodes):
            # Branch exchanges join the shared conversation in node order, each one a complete
            # assistant-call/tool-result sequence.
            self.messages.extend(branch)
            fresh = [item for item in (context.current_tool_results or [])
                     if item not in (self.context.current_tool_results or [])]
            self.context = replace(self.context, current_tool_results=[
                *(self.context.current_tool_results or []), *fresh])
        await self.save()
        self.active = []

    async def tool_node(self, graph: dict, node: dict, tools: set[str], messages: list[dict],
                        context: ToolContext, *, save: bool = True) -> ToolContext:
        """Run a query or prepare node inside `messages` until the server accepts finish_node."""
        from .nova import TOOL_REGISTRY, execute_tool
        # 节点相关的工具+finish_node工具
        read_only_card = CARD_TOOL in tools and not _card_writable(node, self.catalog)
        # 写卡节点只拿到本节点业务域的卡片类型与字段定义；读卡节点拿只读形态。
        card_types = card_types_for_domains(node['domains'])
        # 节点只能用本业务域的工具和卡片类型；参数由模型在执行时决定，出错可自行修正重试。
        scope = ToolScope(frozenset(tools), frozenset(tools - {CARD_TOOL}),
                          read_only=node['kind'] == 'query',
                          card_types=card_types, parent=context.tool_scope)
        schemas = [(READ_ONLY_SCHEMA if read_only_card else scoped_card_schema(card_types)) if name == CARD_TOOL
                   else TOOL_REGISTRY[name]['schema'] for name in sorted(tools)] + [FINISH_NODE]
        prepare = node['kind'] == 'prepare'
        before = await task_graph_status.card_states(self.context) if prepare else {}
        node_results = [item for item in graph['node_results'] if item['node_id'] == node['id']]
        call_count, tool_choice, corrections = 0, 'auto', 0
        error_streaks: dict[tuple, int] = {}
        for _ in range(MAX_NODE_STEPS):
            try:
                assistant = (await self.client.generate_with_tools(
                    messages=messages, tools=schemas, tool_choice=tool_choice, max_tokens=1300)).data
            except LLMError as error:
                # 只影响当前节点：输出不合规时说明原因让模型重来；其余情况只把本节点标为失败，
                # 不让整张任务图停下，互不依赖的节点照常执行。
                if error.category == 'invalid_output' and corrections < MAX_NODE_CORRECTIONS:
                    corrections += 1
                    debug_trace.record('graph_node_correction', {'graph_id': graph['graph_id'], 'node_id': node['id'],
                                                                 'error': error.code})
                    messages.append({'role': 'system', 'content': _correction(error)})
                    continue
                task_graph.logger.warning('NOVA graph node %s/%s model call failed: %s',
                                          graph['graph_id'], node['id'], error.code)
                debug_trace.record('graph_node_error', {'graph_id': graph['graph_id'], 'node_id': node['id'],
                                                        'error': error.code})
                _fail(node, error.code)
                break
            calls = assistant.get('tool_calls') or []
            messages.append({key: assistant[key] for key in ('role', 'content', 'tool_calls') if key in assistant})
            if not calls:
                # Questions belong to clarify nodes; a text-only round must act next.
                messages.append({'role': 'system', 'content': '当前节点尚未结束：请调用工具推进，完成后调用 finish_node；'
                                 '缺失的业务字段留空，由本人在任务卡上补填。'})
                tool_choice = 'required'
                continue
            tool_choice = 'auto'
            finish, referenced, round_results, round_calls = None, [], [], []
            for call in calls:
                function = call.get('function') or {}
                name = function.get('name') or ''
                try:
                    raw = function.get('arguments') or '{}'
                    if not isinstance(raw, str) or len(raw.encode()) > MAX_ARGUMENT_BYTES:
                        raise ValueError('invalid tool arguments')
                    arguments = strict_json(raw)
                    if not isinstance(arguments, dict):
                        raise ValueError('tool arguments must be an object')
                except (ValueError, TypeError):
                    arguments = {'_invalid_arguments': True}
                if name == 'finish_node':
                    finish = (call, arguments)
                    continue
                call_count += 1
                if arguments.get('_invalid_arguments') is True and len(arguments) == 1:
                    # 参数本身不是合法 JSON 对象：直接告诉模型原因，不拿占位参数去执行，免得报错指向不存在的字段。
                    value = {'error': 'INVALID_ARGUMENTS', 'message': (
                        '参数不符合工具 Schema，本次调用未执行。请按以下说明修正后重新调用：'
                        '参数无法解析为合法 JSON 对象，请检查引号、括号和逗号，并确保顶层是对象')}
                elif call_count > MAX_NODE_CALLS:
                    value = {'error': 'NODE_CALL_LIMIT'}
                    _fail(node, 'NODE_CALL_LIMIT')
                elif name not in tools:
                    value = {'error': 'GRAPH_TOOL_NOT_ALLOWED'}
                    _fail(node, 'GRAPH_TOOL_NOT_ALLOWED')
                elif read_only_card and name == CARD_TOOL and arguments.get('action') != 'read':
                    value = {'error': 'CARD_READ_ONLY', 'message': (
                        '本节点只能读取任务卡，不能新建或修改。'
                        + ('本节点所属业务在对话中没有可新建的任务卡；目标需要办理时，调用 finish_node(status=failed)，'
                           '用日常用语说明这一项暂时无法在对话中办理。' if node['kind'] == 'prepare' else
                           '新建或修改任务卡属于 prepare 节点。'))}
                elif (name == CARD_TOOL and arguments.get('action') != 'read'
                      and arguments.get('card_type') is not None and arguments.get('card_type') not in card_types):
                    value = {'error': 'CARD_TYPE_NOT_IN_NODE', 'message': '本节点只能新建或修改这些类型的任务卡：'
                             + '、'.join(sorted(card_types)) + '；其他业务的卡片属于其他节点。'}
                else:
                    argument_text = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
                    request_id = hashlib.sha256(
                        f'{context.user_id}:{graph["graph_id"]}:{node["id"]}:{call_count}:{argument_text}'.encode()
                    ).hexdigest()
                    if self.on_event is not None:
                        await self.on_event({'type': 'tool', 'name': name})
                    try:
                        value = await execute_tool({'function': {'name': name,
                            'arguments': json.dumps(arguments, ensure_ascii=False)}},
                            replace(context, request_id=request_id, tool_scope=scope))
                    except Exception:
                        # 业务错误本来就以 {'error': ...} 返回；这里是意外异常：回滚后作为工具错误交给模型处理。
                        task_graph.logger.exception('NOVA graph tool %s failed in %s/%s', name,
                                                    graph['graph_id'], node['id'])
                        await context.db.rollback()
                        value = dict(TOOL_FAILED)
                round_results.append(value)
                round_calls.append((name, arguments, value))
                item = {'name': name, 'node_id': node['id'], 'graph_id': graph['graph_id'],
                        'arguments': json.dumps(arguments, ensure_ascii=False), 'result': value}
                self.trace.append(item)
                # 任务空间只存精简结果：前端整组卡片数据由本轮回复带给前端，之后以卡片存储为准，
                # 不必在每一版任务图快照里重复保存（理财卡单张约十几万字）。
                stored = {**item, 'result': _for_model(value)}
                node_results.append(stored)
                graph['node_results'].append(stored)
                debug_trace.record('tool_call', {'graph_id': graph['graph_id'], 'node_id': node['id'],
                                                 'name': name, 'arguments': arguments, 'result': value})
                messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': _tool_content(value)})
                context = replace(context, current_tool_results=[*(context.current_tool_results or []),
                    {'name': name, 'result': value}])
                if 'session_version' in value:
                    context = replace(context, session_version=value['session_version'])
                self.result.update({key: value[key] for key in ('session_id', 'session_version', 'transfer_tasks',
                    'collection_cards', 'wealth_cards', 'calendar_tasks', 'shop_tasks') if key in value})
                if _settled(value) and not (read_only_card and name == CARD_TOOL):
                    referenced.extend(_referenced_ids(arguments))
                    if (prepare and name == CARD_TOOL and arguments.get('card_type') in NON_BLOCKING_CARD_TYPES
                            and isinstance(value.get('card_id'), str)):
                        # 只读展示卡不进入任务卡状态，按工具返回的卡片 ID 记下，生成即算完成。
                        node['view_ids'] = list(dict.fromkeys([*node.get('view_ids', []), value['card_id']]))
            if save:
                self.context = context
            states = {}
            if prepare:
                states = await task_graph_status.card_states(context)
                node['task_ids'] = list(dict.fromkeys([*node.get('task_ids', []),
                    *_linked_cards(node, before, states, referenced)]))
                before = states
            repeated, hint = _track_repeated_errors(error_streaks, round_calls), None
            if repeated is not None and node['status'] == 'planned':
                count = error_streaks[repeated]
                if count >= REPEATED_ERROR_STOP:
                    debug_trace.record('graph_node_repeated_error', {'graph_id': graph['graph_id'],
                                       'node_id': node['id'], 'error': repeated[3], 'count': count})
                    _fail(node, 'REPEATED_TOOL_ERROR')
                elif count >= REPEATED_ERROR_WARN:
                    hint = _repeated_error_hint(repeated, count)
            if finish is not None:
                call, arguments = finish
                # 与业务工具同轮发出的 finish_node 是模型在看到结果之前的预判，先按本轮结果核验。
                verdict = (_same_round_verdict(node, arguments, round_results) if round_results else None) \
                    or self.verify(graph, node, arguments, node_results, states)
                debug_trace.record('graph_node_finish', {'graph_id': graph['graph_id'], 'node_id': node['id'],
                                                         'request': arguments, 'same_round': bool(round_results),
                                                         **verdict})
                messages.append({'role': 'tool', 'tool_call_id': call['id'],
                                 'content': json.dumps(verdict, ensure_ascii=False)})
            if hint is not None and node['status'] == 'planned':
                # 放在本轮全部工具结果之后，保持 assistant → tool 消息顺序。
                messages.append({'role': 'system', 'content': hint})
            if save:
                await self.save()
            if node['status'] != 'planned':
                break
        if node['status'] == 'planned':
            _fail(node, 'NODE_STEP_LIMIT')
        return context

    @staticmethod
    def verify(graph: dict, node: dict, arguments: dict, node_results: list[dict], states: dict) -> dict:
        """The server decides whether a node may finish; the model only asks."""
        if node['status'] == 'failed':
            return {'accepted': True, 'status': 'failed'}
        if arguments.get('status') == 'failed':
            node['status'] = 'failed'
            node['error'] = 'NODE_REPORTED_FAILED'
            node['error_reason'] = str(arguments.get('reason') or '目标无法达成')[:300]
            node['next_step'] = _next_step(node)
            return {'accepted': True, 'status': 'failed'}
        if not any(_settled(item['result']) for item in node_results):
            return {'accepted': False, 'reason': '本节点还没有成功的工具结果，请继续调用工具。'}
        if node['kind'] == 'query':
            node['status'] = 'done'
        elif not node.get('task_ids') and not node.get('view_ids'):
            return {'accepted': False, 'reason': '本节点还没有生成或修改任务卡；缺失的字段可以留空，由本人在卡片上补填。'}
        else:
            node['status'] = _prepare_status(node, states)
        return {'accepted': True, 'status': node['status'], 'task_ids': node.get('task_ids', [])}
