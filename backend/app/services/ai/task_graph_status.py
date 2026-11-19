"""Read live business-card states and derive task-graph presentation states.

Bound execution graphs link cards when their node runs. Older snapshots retain the
domain-based link logic below so their saved history can still be displayed.
"""
import hashlib
import json

from . import task_graph
from .nova_tools import ToolContext

WAITING, DONE, CANCELLED, FAILED = "waiting_user", "done", "cancelled", "failed"
CARD_DOMAINS = {"execute": "transfer", "collection": "collection", "payment_request": "collection",
                "card": "cards", "subscription": "subscriptions", "calendar": "calendar",
                "shop": "shops", "wealth": "wealth", "scheduled": "scheduled_tasks", "bill": "bills"}
CARD_KINDS = {"prepare", "await_user"}


def _record_state(record: dict) -> str:
    kind, status, completed = record["type"], record["status"], record["completed"]
    if kind == "execute":
        if status == "CANCELLED":
            return CANCELLED
        if status == "FAILED":
            return FAILED
        return DONE if completed else WAITING
    if kind == "collection":
        return CANCELLED if status == "CANCELLED" else WAITING if status == "DRAFT" else DONE
    if kind == "card":
        if status == "COMPLETED":
            return DONE
        if status == "FAILED":
            return FAILED
        return CANCELLED if completed else WAITING
    if kind == "subscription":
        return DONE if status == "CANCELLED" else CANCELLED if completed else WAITING
    if kind == "calendar":
        return DONE if status == "COMPLETED" else CANCELLED if completed else WAITING
    if kind == "shop":
        if status in {"COMPLETED", "PARTIALLY_REFUNDED"}:
            return DONE
        return CANCELLED if completed else WAITING
    return DONE if completed else WAITING


async def card_states(context: ToolContext) -> dict[str, dict]:
    """Every task card of the conversation, in creation order within its type."""
    from . import nova_runtime as runtime
    from .transfer_manager import ManagerError
    from .nova_session_view import get_session
    states: dict[str, dict] = {}
    try:
        transfers = (await get_session(context.db, context.user_id, context.session_id))["transfer_tasks"]
    except ManagerError as error:
        if error.code != "SESSION_NOT_FOUND":
            raise
        transfers = []
    for record in runtime._transfer_records(transfers):
        states[record["id"]] = _card_state(record)
    for records in (runtime._collection_records, runtime._card_records, runtime._subscription_records,
                    runtime._calendar_records, runtime._shop_records, runtime._payment_request_records,
                    runtime._wealth_records):
        for record in await records(context):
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


def link(graph: dict, before: set[str], after: dict[str, dict]) -> dict:
    """Attach the cards created in this turn to the nodes whose domain produced them."""
    created: dict[str, list[str]] = {}
    for card_id, card in after.items():
        if card_id not in before and card["type"] in CARD_DOMAINS:
            created.setdefault(CARD_DOMAINS[card["type"]], []).append(card_id)
    nodes = [{**node, "task_ids": list(node.get("task_ids", []))} for node in graph["nodes"]]
    for domain, card_ids in created.items():
        owners = ([n for n in nodes if n["kind"] == "prepare" and domain in n["domains"]]
                  or [n for n in nodes if n["kind"] == "await_user" and domain in n["domains"]])
        if len(owners) == len(card_ids):
            for owner, card_id in zip(owners, card_ids):
                owner["task_ids"].append(card_id)
        else:
            for owner in owners:
                owner["task_ids"].extend(card_ids)
    by_id = {node["id"]: node for node in nodes}
    for node in nodes:
        if node["kind"] == "await_user" and not node["task_ids"]:
            # Confirming is the user's step on the card an earlier node prepared.
            node["task_ids"] = list(dict.fromkeys(card for ancestor in sorted(_ancestors(nodes, node["id"]))
                                                  for card in by_id[ancestor]["task_ids"]))
    return {**graph, "nodes": nodes}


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
            if not node.get('task_ids') or (node['kind'] != 'await_user' and
                    not (node['kind'] == 'prepare' and node['status'] == WAITING)):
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
                if any(dep['kind'] == 'await_user' and dep['status'] in {CANCELLED, 'skipped'}
                       for dep in deps):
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
            confirmed_later = node["kind"] == "prepare" and any(
                other["kind"] == "await_user" and set(task_ids) & set(other.get("task_ids") or [])
                and node["id"] in _ancestors(graph["nodes"], other["id"]) for other in graph["nodes"])
            status[node["id"]] = (CANCELLED if all(card == CANCELLED for card in cards)
                                  else FAILED if FAILED in cards
                                  else DONE if confirmed_later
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
