"""Tie payments made in a started custom task's NOVA conversation to that task's locked cash."""
from sqlalchemy import select

from ...models.scheduled_task import ScheduledTaskFundingORM, ScheduledTaskORM, ScheduledTransferFundingORM
from ..bank import nova_conversations
from ..bank.transfer_service import BankError
from ..scheduled_tasks import dispatch_session_id


async def validate_dispatch_session(db, user_id: str, request_id: str | None,
                                    session_id: str | None, message: str) -> None:
    """Bind the first dispatched turn to its saved task and dedicated conversation."""
    if not request_id:
        return
    task = await db.scalar(select(ScheduledTaskORM).where(
        ScheduledTaskORM.user_id == user_id, ScheduledTaskORM.dispatch_request_id == request_id))
    if task is None:
        return
    funding = await db.get(ScheduledTaskFundingORM, task.task_id)
    expected = funding.session_id if funding and funding.session_id else dispatch_session_id(task)
    if task.status != "STARTED" or expected != session_id:
        raise BankError("请从原定时任务打开办理对话", "SCHEDULED_SESSION_MISMATCH", 409)
    description = nova_conversations.redact_proof(nova_conversations._decrypt(task.description_ciphertext))
    if description != message:
        raise BankError("任务启动内容与已保存的描述不一致，请从日历重新打开任务",
                        "SCHEDULED_DESCRIPTION_MISMATCH", 409)


async def running_funding(db, user_id: str, session_id: str | None) -> ScheduledTaskFundingORM | None:
    if not session_id:
        return None
    matches = (await db.scalars(select(ScheduledTaskFundingORM).join(
        ScheduledTaskORM, ScheduledTaskORM.task_id == ScheduledTaskFundingORM.task_id).where(
        ScheduledTaskFundingORM.session_id == session_id, ScheduledTaskORM.user_id == user_id,
        ScheduledTaskORM.status == "STARTED").limit(2))).all()
    if len(matches) > 1:
        raise BankError("此旧对话关联多笔锁定资金，请先在日历中核对并结束对应任务",
                        "SCHEDULED_FUNDING_AMBIGUOUS", 409)
    return matches[0] if matches else None


async def funding_for_payment(db, user_id: str, session_id: str | None) -> ScheduledTaskFundingORM | None:
    funding = await running_funding(db, user_id, session_id)
    if funding or not session_id:
        return funding
    ended = await db.scalar(select(ScheduledTaskORM.task_id).join(
        ScheduledTaskFundingORM, ScheduledTaskFundingORM.task_id == ScheduledTaskORM.task_id).where(
        ScheduledTaskFundingORM.session_id == session_id, ScheduledTaskORM.user_id == user_id,
        ScheduledTaskORM.status.in_(("FINISHED", "CANCELLED"))).limit(1))
    if ended:
        raise BankError("这个定时任务已结束，请在新的对话中办理其他付款", "SCHEDULED_HOLD_CLOSED", 409)
    return None


async def payment_budget(db, user_id: str, session_id: str | None) -> dict | None:
    """A read-only view of the budget applicable to this conversation's payments."""
    try:
        funding = await funding_for_payment(db, user_id, session_id)
    except BankError as error:
        if error.code not in {"SCHEDULED_HOLD_CLOSED", "SCHEDULED_FUNDING_AMBIGUOUS"}:
            raise
        return {"status": "unavailable", "remaining_fen": 0}
    if funding is None:
        return None
    from ..bank.scheduled_holds import holds_for
    holds = await holds_for(db, subject_user_id=user_id, purpose="custom_task", reference_ids=[funding.task_id])
    matched = next((hold for hold in holds.get(funding.task_id, []) if hold["hold_id"] == funding.hold_id), None)
    if matched is None or matched["status"] != "HELD":
        return {"status": "unavailable", "remaining_fen": 0}
    return {"status": "active", "account_id": funding.account_id, "remaining_fen": matched["remaining_fen"]}


async def fund_transfer_task(db, user_id: str, session_id: str | None, transfer_task_id: str) -> None:
    """Confirmation of this transfer will link it to the task's lock; caller commits."""
    funding = await funding_for_payment(db, user_id, session_id)
    if funding is not None and await db.get(ScheduledTransferFundingORM, transfer_task_id) is None:
        db.add(ScheduledTransferFundingORM(transfer_task_id=transfer_task_id, custom_task_id=funding.task_id))
