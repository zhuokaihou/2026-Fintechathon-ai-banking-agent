"""Persisted proposal bridge. Only orchestration creates/modifies tasks; never executes."""
import json
import time

from sqlalchemy.ext.asyncio import AsyncSession

from ...models.conversation import ConversationORM
from ...schemas.tasks import ChatReply
from ..orchestration import TaskError, task_snapshot


def public_candidates(state: dict) -> list[dict]:
    if state.get("candidate_expires", 0) < time.time(): return []
    return [{k: c[k] for k in ("candidate_id", "kind", "label")} for c in state.get("candidates", [])]


async def read_conversation(db: AsyncSession, session_id: str, user_id: str) -> dict:
    row = await db.get(ConversationORM, session_id)
    if row is None or row.user_id != user_id:
        raise TaskError("会话不存在", 404, "SESSION_NOT_FOUND")
    state = row.state
    task = await task_snapshot(db, state["task_id"], user_id) if state.get("task_id") else None
    return ChatReply(session_id=session_id, session_version=row.version,
        kind="status" if task and not state.get("editing") else "clarification", mode=state.get("mode", "offline"),
        message=task["message"] if task and not state.get("editing") else state.get("message", "请描述即时转账"),
        candidates=public_candidates(state), task=task).model_dump(mode="json")
