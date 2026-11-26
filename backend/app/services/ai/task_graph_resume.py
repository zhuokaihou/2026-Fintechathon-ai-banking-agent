"""Continue a task graph after the user finishes a card that a prepare node waited on.

A card reaching a terminal state (confirmed, cancelled, failed) happens outside any chat
turn, so nothing would run the nodes behind it. This module is that missing trigger:

- the bank-owned card state decides whether a waiting node moved, never a browser signal;
- the plan is not re-planned or re-interpreted: the stored graph continues as it is;
- each distinct card transition maps to one deterministic request id, and claiming its
  snapshot row makes the continuation run at most once.
"""
import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, replace

from . import graph_runner, history_scope, task_graph, task_graph_status
from .nova_tools import ToolContext

CONTINUATION_NOTE = ('本轮不是新的用户消息：本人已在任务卡上完成操作，各卡片的结果以任务图节点状态和卡片实时状态为准。'
                     'system_status.finished_cards 是本人刚完成或结束的任务卡的最新实时结果（状态、金额、对象等），以它为准；'
                     '最近对话里关于这些卡片“待补充、尚未执行”之类的说法已经过时。'
                     '按原任务图继续执行尚未完成的节点，不要重新规划或追问原需求；'
                     '前置的确认被取消或失败时，不要执行依赖它的业务，如实说明哪些步骤未执行。')


@dataclass
class Continuation:
    context: ToolContext
    space: dict
    messages: list[dict]


def plan(space: dict, states: dict) -> tuple[dict, list[str], list[str]]:
    """Sync waiting nodes with live card state and pick the graphs worth continuing.

    Returns the synced copy of the space, the graph ids to continue and a fingerprint of the
    node transitions. A graph continues when one of its waiting nodes moved and it still has
    planned nodes: ready ones run, and blocked ones (a cancelled confirmation) get explained.
    """
    synced = deepcopy(space)
    before = {task_graph._key(graph['graph_id'], node['id']): node.get('status')
              for graph in synced['graphs'] for node in graph['nodes']}
    graph_runner._sync_cards(synced, states)
    touched, marks = [], []
    for graph in synced['graphs']:
        if graph.get('execution_mode') != 'bound':
            continue
        moved = [node for node in graph['nodes']
                 if before[task_graph._key(graph['graph_id'], node['id'])] == 'waiting_user'
                 and node['status'] != 'waiting_user']
        if not moved or not any(node['status'] == 'planned' for node in graph['nodes']):
            continue
        touched.append(graph['graph_id'])
        marks.extend(f"{graph['graph_id']}/{node['id']}:{node['status']}" for node in moved)
    synced['baseline'] = before
    return synced, touched, sorted(marks)


def request_id_for(user_id: str, session_id: str, marks: list[str]) -> str:
    digest = hashlib.sha256(json.dumps([user_id, session_id, marks]).encode()).hexdigest()
    return 'resume-' + digest[:32]


def _origin_message(graph: dict, history: list[dict]) -> str:
    """The user request this graph serves; continuations carry it forward."""
    asked = next((item['content'] for item in history
                  if item.get('role') == 'user' and item.get('request_id') == graph.get('request_id')), None)
    return asked or graph.get('resume_message') or ''


async def prepare(context: ToolContext, history: list[dict]) -> Continuation | None:
    """Decide and claim a continuation; None when no waiting node moved or it already ran.

    `history` is the conversation's stored messages (role, content, request_id).
    """
    from ..bank import nova_task_graphs
    from .llm import get_mode
    if not task_graph.enabled() or get_mode() != 'model' or await _locked(context):
        return None
    space = await nova_task_graphs.space(context.db, context.user_id, context.session_id)
    if not space['graphs']:
        return None
    synced, touched, marks = plan(space, await task_graph_status.card_states(context))
    if not touched:
        return None
    request_id = request_id_for(context.user_id, context.session_id, marks)
    origins = []
    for graph_id in touched:
        graph = task_graph.graph_of(synced, graph_id)
        origin = _origin_message(graph, history)
        graph.update(request_id=request_id, outcome='planned', resume_message=origin)
        if origin and origin not in origins:
            origins.append(origin)
    synced.update(kind='space', version=synced.get('version', 0) + 1, request_id=request_id,
                  rationale='本人完成任务卡后继续执行原任务图', touched=touched, updated=[], dropped=[])
    claimed = await nova_task_graphs.claim(context.db, context.user_id, context.session_id, request_id, synced)
    if claimed is None:
        return None
    synced = claimed

    from . import nova_runtime as runtime
    from .nova_session_view import get_session
    from .transfer_manager import ManagerError
    try:
        session_version = (await get_session(context.db, context.user_id, context.session_id))['session_version']
    except ManagerError:
        session_version = 0
    context = replace(context, request_id=request_id, session_version=session_version,
                      original_message='\n'.join(origins) or None)
    # 与对话轮次一样：只带未结束任务图的对话，已结束的任务留索引
    _, context = await history_scope.apply(context, history)
    active_tasks = await runtime.inspect_active_tasks(context)
    # 本人刚完成的卡片：等待节点所关联卡片的最新结果，未完成任务列表里不会再出现它们。
    moved = {mark.rsplit(':', 1)[0] for mark in marks}
    finished_ids = [card for graph in synced['graphs'] for node in graph['nodes']
                    if f"{graph['graph_id']}/{node['id']}" in moved for card in node.get('task_ids', [])]
    status = {'server_time': runtime.server_time_status(),
              'recent_turns': context.conversation_history[-10:],
              'finished_cards': await graph_runner.card_results(context, finished_ids),
              'target_execute_task_ids': active_tasks['target_execute_task_ids'],
              'unfinished_execute_tasks': active_tasks['unfinished_execute_tasks']}
    if context.history_index:
        status['closed_task_index'] = context.history_index
    messages = [{'role': 'system', 'content': runtime.GRAPH_SYSTEM_PROMPT},
                {'role': 'user', 'content': json.dumps({
                    'system_status': status, 'message': '\n'.join(origins),
                    'page_context': context.page.model_dump(mode='json', exclude_none=True)}, ensure_ascii=False)},
                {'role': 'system', 'content': CONTINUATION_NOTE}]
    return Continuation(context=context, space=synced, messages=messages)


async def execute(continuation: Continuation, *, model=None, on_event=None) -> dict:
    """Run the claimed continuation through the same node runner as a chat turn."""
    from . import nova_runtime as runtime
    from .llm import llm
    from .nova import TOOL_REGISTRY, _stream_reply
    business_tools = runtime._phase_tools(TOOL_REGISTRY)
    catalog = runtime.describe_capabilities(business_tools)
    messages = [*continuation.messages,
                {'role': 'system', 'content': '业务能力目录：' + json.dumps(catalog, ensure_ascii=False)}]
    result = await graph_runner.run(continuation.context, model or llm, continuation.space, catalog,
                                    business_tools | {'describe_bank_capabilities', 'read_task_history'}, messages, on_event)
    from .grounding import ground_reply
    result = ground_reply(result, continuation.context.original_message or '', continuation.context.request_id)
    await _stream_reply(on_event, result)
    return result


async def _locked(context: ToolContext) -> bool:
    """A conversation whose agent operations are paused does not continue on its own either."""
    from ...models.security_state import SecurityStateORM
    from ...security import circuit_breaker as safety
    state = await context.db.get(SecurityStateORM, safety.agent_key(context.user_id, context.session_id),
                                 populate_existing=True)
    if state is None:
        return False
    try:
        safety.ensure_unlocked(state)
    except safety.SecurityError:
        return True
    return False
