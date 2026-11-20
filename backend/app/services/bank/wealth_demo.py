"""本人disposable轮次管理；普通银行账户永远不能进入测试写工具。"""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from ...models import AuditLogORM
from ...models.wealth_research import WealthContextORM
from .transfer_service import BankError


async def require_active(db: AsyncSession, account_id: str) -> None:
    """旧worker/API记账前重验归档屏障，不伪造订单取消。"""
    context = await db.scalar(select(WealthContextORM).where(WealthContextORM.account_id == account_id))
    if context and context.data.get("run_state", "ACTIVE") != "ACTIVE":
        raise BankError("测试轮次已归档，不可继续写入", "ARCHIVED_RUN", 409)


