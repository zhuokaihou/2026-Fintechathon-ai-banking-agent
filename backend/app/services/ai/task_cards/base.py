"""统一任务卡层的公共类型。"""
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession


class TaskCardError(Exception):
    def __init__(self, message: str, code: str = "TASK_CARD_ERROR", status_code: int = 409):
        self.message, self.code, self.status_code = message, code, status_code
        super().__init__(message)


@dataclass(frozen=True)
class CardContext:
    """一次任务卡读写的可信上下文。actor 区分本人在卡片上操作与 NOVA 模型操作。"""

    db: AsyncSession
    bank: Any
    user_id: str
    session_id: str
    request_id: str
    actor: Literal["user", "agent"]
    original_message: str | None = None
    reference_results: list[dict] | None = None
    page: Any = None
    tool_context: Any = None  # 模型侧的完整工具上下文；理财卡交给既有理财写卡流程时需要


# --------------------------------------------------------------------------- 各业务共用的卡片存取

FINISHED_STATUSES = {"CANCELLED", "SUCCEEDED", "FAILED", "COMPLETED", "SENT", "EXPIRED", "REJECTED"}


def digest(value: object) -> str:
    import hashlib
    import json
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


async def load_session(cc: "CardContext", *, create: bool = False):
    """加锁读取本对话的任务卡会话。同一会话的卡片写入串行进行。"""
    from sqlalchemy import select
    from ....models.nova_task import NovaSessionORM
    row = (await cc.db.execute(select(NovaSessionORM).where(
        NovaSessionORM.session_id == cc.session_id).with_for_update())).scalar_one_or_none()
    if row is not None and row.user_id != cc.user_id:
        raise TaskCardError("聊天任务会话不存在", "SESSION_NOT_FOUND", 404)
    if row is None:
        if not create:
            raise TaskCardError("聊天任务会话不存在", "SESSION_NOT_FOUND", 404)
        row = NovaSessionORM(session_id=cc.session_id, user_id=cc.user_id, version=0, state={})
        cc.db.add(row)
        await cc.db.flush()
    return row


def copy_state(row) -> dict:
    import json
    return json.loads(json.dumps(row.state or {}))


def find_entry(state: dict, group: str, id_field: str, card_id: str, label: str) -> dict:
    entry = next((item for item in state.get(group, []) if item.get(id_field) == card_id), None)
    if entry is None:
        raise TaskCardError(f"指定的{label}任务卡不存在或不属于当前会话", "TASK_CARD_NOT_FOUND", 404)
    return entry


def check_version(cc: "CardContext", entry: dict, expected_version: int | None) -> None:
    if cc.actor == "agent" and entry.get("agent_released"):
        raise TaskCardError("这张任务卡已转交本人办理，NOVA 不能再修改", "TASK_RELEASED", 409)
    if expected_version is not None and expected_version != entry.get("card_version", 0):
        raise TaskCardError("任务卡已被更新，请按最新内容核对后再修改", "STALE_CARD_VERSION", 409)


def bump(entry: dict) -> None:
    entry["card_version"] = entry.get("card_version", 0) + 1


async def receipt(cc: "CardContext", payload: list):
    """同一请求编号重放同一操作时返回原结果；同一轮内对不同卡片的不同操作互不冲突。"""
    from ....models.nova_task import NovaMessageReceiptORM
    payload_digest = digest(payload)
    receipt_id = digest([cc.user_id, cc.request_id, payload_digest])
    return receipt_id, payload_digest, await cc.db.get(NovaMessageReceiptORM, receipt_id)


def record_receipt(cc: "CardContext", receipt_id: str, payload_digest: str, response: dict) -> None:
    from ....models.nova_task import NovaMessageReceiptORM
    cc.db.add(NovaMessageReceiptORM(receipt_id=receipt_id, user_id=cc.user_id, payload_digest=payload_digest,
                                    response={"session_id": cc.session_id, **response}))


async def card_result(cc: "CardContext", row, view_group: str, id_key: str, card_id: str, **extra) -> dict:
    """写入后的统一返回：整份会话视图（前端据此刷新）加上这张卡的统一视图。"""
    from ..nova_session_view import view_session
    view = await view_session(cc.db, row)
    card = next((item.get("card") for item in view.get(view_group, []) if item.get(id_key) == card_id), None)
    return {**extra, "card_id": card_id, "card": card, **view}


async def read_cards(cc: "CardContext", view_group: str, id_key: str, card_id: str | None, label: str) -> dict:
    from ..nova_session_view import get_session
    try:
        view = await get_session(cc.db, cc.user_id, cc.session_id)
    except Exception as error:
        if getattr(error, "code", None) == "SESSION_NOT_FOUND":
            return {"cards": []}
        raise
    cards = [item["card"] for item in view.get(view_group, []) if item.get("card")]
    if card_id is None:
        return {"cards": [card for card in cards if card["status"] not in FINISHED_STATUSES]}
    card = next((card for card in cards if card["card_id"] == card_id), None)
    if card is None:
        raise TaskCardError(f"指定的{label}任务卡不存在或不属于当前会话", "TASK_CARD_NOT_FOUND", 404)
    return {"card": card}
