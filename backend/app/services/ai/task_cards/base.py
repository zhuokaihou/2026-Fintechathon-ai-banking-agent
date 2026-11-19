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
