"""Encrypted per-request snapshots of a conversation's NOVA task space.

Each row holds the whole space after one turn. Rows written before the task space
existed hold a single graph; they are imported into the space on first use.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from ...models.nova_task_graph import NovaTaskGraphORM as Snapshot
from ...models.nova_conversation import NovaConversationMessageORM
from ..ai import task_graph
from . import nova_conversations as conversations
from .nova_conversations import owned

SPACE_ROW = 'SPACE'
# 续接执行中途中断（如页面关闭）后，超过这个时间的未完成认领可以被重新认领。
CLAIM_STALE_SECONDS = 180


def _redacted_graph(graph: dict) -> dict:
    return {**graph, "rationale": conversations.redact(graph.get("rationale", "")),
            "nodes": [{**node, "goal": conversations.redact(node["goal"]),
                       "done_when": conversations.redact(node["done_when"])} for node in graph["nodes"]]}


def _redacted(payload: dict) -> dict:
    if task_graph.is_space(payload):
        return {**payload, "rationale": conversations.redact(payload.get("rationale", "")),
                "graphs": [_redacted_graph(graph) for graph in payload["graphs"]]}
    return _redacted_graph(payload)


def _row_key(user_id: str, session_id: str, request_id: str) -> str:
    return "TG-" + hashlib.sha256(f"{user_id}:{session_id}:{request_id}".encode()).hexdigest()[:32]


def _decode(row: Snapshot) -> dict:
    return json.loads(conversations._decrypt(row.payload_ciphertext))


async def save(db, user_id: str, session_id: str, request_id: str | None, payload: dict | None) -> dict | None:
    """Persist the space (or, for older callers, one graph) as this request's snapshot."""
    if not (request_id and payload):
        return None
    await owned(db, user_id, session_id)
    key = _row_key(user_id, session_id, request_id)
    payload = {**_redacted(payload), "request_id": request_id}
    space = task_graph.is_space(payload)
    ciphertext = conversations._encrypt(json.dumps(payload, ensure_ascii=False))
    stored = await db.get(Snapshot, key)
    if stored is None:
        db.add(Snapshot(snapshot_id=key, user_id=user_id, session_id=session_id, request_id=request_id,
                        graph_id=SPACE_ROW if space else payload["graph_id"], version=payload["version"],
                        created_at=datetime.now(timezone.utc), payload_ciphertext=ciphertext))
    else:
        stored.payload_ciphertext = ciphertext
        stored.version = payload["version"]
    await db.flush()
    return payload


async def snapshots(db, user_id: str, session_id: str) -> list[dict]:
    """Every persisted snapshot of the conversation, oldest first."""
    await owned(db, user_id, session_id)
    rows = (await db.scalars(select(Snapshot).where(Snapshot.user_id == user_id, Snapshot.session_id == session_id)
                             .order_by(Snapshot.created_at, Snapshot.snapshot_id))).all()
    return [_decode(row) for row in rows]


async def graphs(db, user_id: str, session_id: str) -> list[dict]:
    """Per-turn graph history for display: the graphs each turn touched, tagged with its request."""
    history = []
    for payload in await snapshots(db, user_id, session_id):
        history.extend(task_graph.turn_graphs(payload) if task_graph.is_space(payload) else [payload])
    return history


async def _recorded_requests(db, session_id: str) -> set[str]:
    """Requests with a recorded message; a graph continuation records only NOVA's reply."""
    return set((await db.scalars(select(NovaConversationMessageORM.request_id).where(
        NovaConversationMessageORM.conversation_id == session_id))).all())


async def space(db, user_id: str, session_id: str) -> dict:
    """The conversation's current task space, backed by a visible conversation turn.

    A failed turn whose message was never recorded does not replace the space a user saw.
    """
    stored = await snapshots(db, user_id, session_id)
    recorded = await _recorded_requests(db, session_id)
    visible = [payload for payload in stored if payload.get('request_id') in recorded]
    latest_space = next((payload for payload in reversed(visible) if task_graph.is_space(payload)), None)
    if latest_space is not None:
        return {**latest_space, 'touched': [], 'baseline': {}, 'updated': [], 'dropped': []}
    seen, legacy = set(), []
    for graph in reversed(visible):
        if graph['graph_id'] not in seen:
            seen.add(graph['graph_id'])
            legacy.append(graph)
    return task_graph.from_graphs(legacy)


async def for_request(db, user_id: str, session_id: str, request_id: str | None) -> dict | None:
    """The space saved by this exact request, so a retried request resumes instead of replanning."""
    if not request_id:
        return None
    row = await db.get(Snapshot, _row_key(user_id, session_id, request_id))
    if row is None or row.user_id != user_id or row.session_id != session_id or row.request_id != request_id:
        return None
    payload = _decode(row)
    return payload if task_graph.is_space(payload) else None


async def claim(db, user_id: str, session_id: str, request_id: str, payload: dict) -> dict | None:
    """Claim a new continuation, or recover its own checkpoint after an interrupted run."""
    await owned(db, user_id, session_id)
    key = _row_key(user_id, session_id, request_id)
    now = datetime.now(timezone.utc)
    row = await db.get(Snapshot, key)
    try:
        if row is None:
            # A concurrent first claim must fail on the unique key, even if it commits before this insert.
            reserved = {**_redacted(payload), "request_id": request_id}
            db.add(Snapshot(snapshot_id=key, user_id=user_id, session_id=session_id, request_id=request_id,
                            graph_id=SPACE_ROW, version=reserved["version"], created_at=now,
                            payload_ciphertext=conversations._encrypt(json.dumps(reserved, ensure_ascii=False))))
        else:
            recorded = select(NovaConversationMessageORM.message_id).where(
                NovaConversationMessageORM.conversation_id == session_id,
                NovaConversationMessageORM.request_id == request_id,
            ).exists()
            # The update arbitrates concurrent recoveries and keeps already-saved node outcomes.
            ciphertext = await db.scalar(update(Snapshot).where(
                Snapshot.snapshot_id == key, Snapshot.user_id == user_id,
                Snapshot.session_id == session_id, Snapshot.request_id == request_id,
                Snapshot.created_at <= now - timedelta(seconds=CLAIM_STALE_SECONDS),
                ~recorded,
            ).values(created_at=now).returning(Snapshot.payload_ciphertext))
            if ciphertext is None:
                return None
            reserved = json.loads(conversations._decrypt(ciphertext))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return None
    return reserved
