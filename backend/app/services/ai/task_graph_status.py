"""Read live business-card states and derive task-graph presentation states.

Bound execution graphs link cards when their node runs. Older snapshots retain the
domain-based link logic below so their saved history can still be displayed.
"""
import hashlib
import json

from . import task_adapters, task_graph
from .nova_tools import ToolContext

WAITING, DONE, CANCELLED, FAILED = task_adapters.WAITING, task_adapters.DONE, task_adapters.CANCELLED, task_adapters.FAILED
# 定时任务和账单卡片的状态由下方 _scheduled_states / _bill_states 直接给出，不经过任务卡适配器。
CARD_DOMAINS = {**{adapter.type: adapter.domain for adapter in task_adapters.ADAPTERS},
                "scheduled": "scheduled_tasks", "bill": "bills"}
CARD_KINDS = {"prepare"}
_record_state = task_adapters.record_state


async def card_states(context: ToolContext) -> dict[str, dict]:
    """Every task card of the conversation, in creation order within its type."""
    from . import perf_timing
    with perf_timing.span("读取任务卡状态 card_states"):
        return await _card_states(context)


async def _card_states(context: ToolContext) -> dict[str, dict]:
    states: dict[str, dict] = {}
    for record in await task_adapters.collect_records(context):
        states[record["id"]] = _card_state(record)
    states.update(await _scheduled_states(context))
    states.update(await _bill_states(context))
    return states


def _card_state(record: dict) -> dict:
    # The digest lets an edit that keeps the card's state (such as switching to AA) count as a change.
    digest = hashlib.sha256(json.dumps(record, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"type": record["type"], "state": _record_state(record), "digest": digest}


def public_states(states: dict[str, dict]) -> dict[str, dict]:
    """Card states without internal change digests, for model context and responses."""
    return {card_id: {key: value for key, value in state.items() if key != "digest"}
            for card_id, state in states.items()}


async def _scheduled_states(context: ToolContext) -> dict[str, dict]:
    from ...models.nova_task import NovaSessionORM
    from ..scheduled_tasks import owned_view
    row = await context.db.get(NovaSessionORM, context.session_id)
    if row is None or row.user_id != context.user_id:
        return {}
    states = {}
    for entry in (row.state or {}).get("scheduled_tasks", []):
        task = await owned_view(context.db, context.user_id, entry["task_id"]) if entry.get("task_id") else None
        if entry.get("closed") or (entry.get("task_id") and task is None):
            state = CANCELLED
        elif task is None:
            state = WAITING
        else:
            # Saving the task fulfils the goal of setting it up; cancelling it later undoes that.
            state = CANCELLED if task["status"] == "CANCELLED" else DONE
        states[entry["entry_id"]] = {"type": "scheduled", "state": state}
    return states


async def _bill_states(context: ToolContext) -> dict[str, dict]:
    from ..bank import nova_bills
    from ..bank.nova_conversations import ConversationError
    try:
        cards = await nova_bills.cards(context.db, context.user_id, context.session_id)
    except ConversationError:
        return {}
    return {card["action_id"]: {"type": "bill", "state": {"pending": WAITING, "completed": DONE}.get(
        card["status"], CANCELLED)} for card in cards}


def _ancestors(nodes: list[dict], node_id: str) -> set[str]:
    by_id = {node["id"]: node for node in nodes}
    seen, stack = set(), list(by_id[node_id]["depends_on"])
    while stack:
        current = stack.pop()
        if current not in seen:
            seen.add(current)
            stack.extend(by_id[current]["depends_on"])
    return seen


def for_client(graph: dict) -> dict:
    """Expose the display contract while keeping executable plans in the runtime."""
    graph_fields = ("graph_id", "version", "request_id", "rationale", "complex", "outcome", "state")
    node_fields = ("id", "goal", "kind", "domains", "domain_names", "depends_on", "done_when",
                   "level", "task_ids", "changed", "status")
    return {
        **{key: graph[key] for key in graph_fields if key in graph},
        "nodes": [{key: node[key] for key in node_fields if key in node} for node in graph["nodes"]],
    }


def derive(graph: dict, states: dict[str, dict] | None) -> dict:
    """Node and graph status from live card state; the stored plan itself is unchanged.

    `states=None` means card states were not read (streamed progress during a run): linked
    nodes keep their stored status instead of treating every unread card as cancelled.
    """
    if graph.get('execution_mode') == 'bound':
        nodes = [{**node} for node in graph['nodes']]
        if graph.get('outcome') == 'failed' and all(node['status'] == 'planned' for node in nodes):
            return {**graph, 'nodes': nodes, 'state': 'failed'}
        for node in nodes if states is not None else []:
            if not node.get('task_ids') or not (node['kind'] == 'prepare' and node['status'] == WAITING):
                continue
            card_states = [states.get(card_id, {}).get('state', CANCELLED) for card_id in node['task_ids']]
            node['status'] = (FAILED if FAILED in card_states else CANCELLED if CANCELLED in card_states else
                              DONE if all(state == DONE for state in card_states) else WAITING)
        if all(node['status'] == 'planned' for node in nodes):
            return {**graph, 'nodes': nodes, 'state': 'planned'}
        by_id = {node['id']: node for node in nodes}
        for node in nodes:
            if node['status'] == 'planned':
                deps = [by_id[dependency] for dependency in node['depends_on']]
                if any(task_graph.dependency_dropped(dep) or dep['status'] == 'skipped' for dep in deps):
                    node['status'] = 'skipped'
                elif any(not task_graph.dependency_satisfied(dep) for dep in deps):
                    node['status'] = 'blocked'
        values = {node['status'] for node in nodes}
        state = ('failed' if FAILED in values else
                 'partially_cancelled' if CANCELLED in values or 'skipped' in values else
                 WAITING if WAITING in values else
                 'completed' if values == {DONE} else 'incomplete')
        return {**graph, 'nodes': nodes, 'state': state}
    if graph.get("outcome") == "planned":
        return {**graph, "state": "planned"}
    states = states or {}
    turn_ok = graph.get("outcome") != "failed"
    nodes = sorted(graph["nodes"], key=lambda node: node["level"])
    status: dict[str, str] = {}
    for node in nodes:
        task_ids = node.get("task_ids") or []
        if task_ids:
            cards = [states.get(card_id, {}).get("state", CANCELLED) for card_id in task_ids]
            status[node["id"]] = (CANCELLED if all(card == CANCELLED for card in cards)
                                  else FAILED if FAILED in cards
                                  else WAITING if WAITING in cards else DONE)
            continue
        deps = [status[dep] for dep in node["depends_on"]]
        if any(dep in {CANCELLED, "skipped"} for dep in deps):
            status[node["id"]] = "skipped"
        elif any(dep in {WAITING, "blocked"} for dep in deps):
            status[node["id"]] = "blocked"
        elif any(dep in {FAILED, "not_started"} for dep in deps) or node["kind"] in CARD_KINDS or not turn_ok:
            status[node["id"]] = "not_started"
        else:
            status[node["id"]] = DONE
    values = set(status.values())
    linked = [status[node["id"]] for node in graph["nodes"] if node.get("task_ids")]
    state = ("failed" if FAILED in values else WAITING if values & {WAITING, "blocked"}
             else ("cancelled" if all(value == CANCELLED for value in linked) else "partially_cancelled")
             if CANCELLED in values
             else "incomplete" if "not_started" in values else "completed")
    return {**graph, "state": state,
            "nodes": [{**node, "status": status[node["id"]]} for node in graph["nodes"]]}
