"""日历里的资金与任务事件：已发生流水（实际资金流）、订阅与已确认定时转账（预计资金流）、定时任务。

只把金额确定、且已由本人确认会发生的变动计入预计资金；自定义定时任务描述里提到的金额、
锁定资金和尚未确认的转账草稿都不参与计算。
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...database.connection import AsyncSessionLocal
from ...domain.time import as_utc
from ...models.account import AccountORM
from ...models.scheduled_task import ScheduledTaskORM
from ...models.subscription import SubscriptionORM
from ...models.transaction import TransactionORM
from ...models.workflow import TransferPlanORM, TransferTaskORM
from .. import scheduled_tasks
from ..bank import scheduled_holds
from ..bank.account_scope import isolated_account_ids
from ..bank.bill_schedules import occurrences
from ..bank.transaction_display import display_counterparty, transfer_counterparty_names
from .events import CalendarError

INFLOW = {"transfer_in", "merchant_sale", "refund", "salary", "investment_redemption", "simulation_credit"}
OUTFLOW = {"transfer_out", "purchase", "refund_out", "subscription", "investment_purchase"}
# 本人已确认、等待或正在自动执行的定时转账才计入预计资金变动。
CONFIRMED_TRANSFER = {"WAITING_EXECUTION", "EXECUTING", "RECONCILING"}
CYCLES = {"WEEKLY", "MONTHLY", "QUARTERLY", "YEARLY"}
# 定时转账在日历中不可修改，只能在执行前撤销；执行前前端仍按最新任务快照的 allowed_actions 核对。
CANCELLABLE_TRANSFER = {"WAITING_CONFIRMATION", "WAITING_VERIFICATION", "READY", "WAITING_EXECUTION"}


def _in_range(at: datetime, start: datetime, end: datetime) -> bool:
    return start <= at < end


async def _transactions(db: AsyncSession, account_ids: list[str], start: datetime, end: datetime) -> list[dict]:
    rows = (await db.scalars(select(TransactionORM).where(
        TransactionORM.account_id.in_(account_ids), TransactionORM.status == "completed",
        TransactionORM.timestamp >= start, TransactionORM.timestamp < end))).all()
    names = await transfer_counterparty_names(db, rows)
    items = []
    for tx in rows:
        sign = 1 if tx.type in INFLOW else -1 if tx.type in OUTFLOW else 0
        items.append({"item_id": f"tx-{tx.tx_id}", "kind": "transaction", "type": tx.type,
                      "at": as_utc(tx.timestamp, legacy_utc=True), "title": display_counterparty(tx, names),
                      "detail": tx.note or None, "status": tx.status,
                      "amount_fen": sign * tx.amount_fen if sign else None, "money": "actual" if sign else None})
    return items


async def _subscriptions(db: AsyncSession, user_id: str, start: datetime, end: datetime) -> list[dict]:
    rows = (await db.scalars(select(SubscriptionORM).join(
        AccountORM, AccountORM.account_id == SubscriptionORM.debit_account_id).where(
        SubscriptionORM.user_id == user_id, AccountORM.user_id == user_id,
        SubscriptionORM.status == "ACTIVE"))).all()
    items = []
    for sub in rows:
        anchor = as_utc(sub.next_charge_at, legacy_utc=True)
        dates = list(occurrences(anchor, sub.billing_cycle, start, end)) if sub.billing_cycle in CYCLES else \
            [anchor] if _in_range(anchor, start, end) else []
        for at in dates:
            at = at.astimezone(timezone.utc)
            items.append({"item_id": f"sub-{sub.subscription_id}-{at.date().isoformat()}", "kind": "subscription",
                          "type": "subscription", "at": at, "title": sub.merchant_name,
                          "detail": "订阅自动扣款", "status": sub.status,
                          "amount_fen": -sub.amount_fen, "money": "expected"})
    return items


async def _scheduled_transfers(db: AsyncSession, user_id: str, own_accounts: set[str],
                               start: datetime, end: datetime) -> list[dict]:
    rows = (await db.execute(select(TransferTaskORM, TransferPlanORM).join(
        TransferPlanORM, TransferPlanORM.task_id == TransferTaskORM.task_id).where(
        TransferTaskORM.user_id == user_id,
        TransferPlanORM.plan_version == TransferTaskORM.current_plan_version,
        TransferPlanORM.is_current.is_(True)))).all()
    items = []
    for task, plan in rows:
        params = plan.params or {}
        if not params.get("scheduled_at"):
            continue
        at = as_utc(datetime.fromisoformat(params["scheduled_at"]), legacy_utc=True)
        status = scheduled_tasks.transfer_status(task)
        if status == "CANCELLED" or not _in_range(at, start, end):
            continue
        amount = params.get("amount_fen") if isinstance(params.get("amount_fen"), int) else None
        # 转到本人其他账户不改变总资金；未确认或已完成的转账不计入预计（完成后的流水另行计入实际）。
        internal = params.get("to_account") in own_accounts
        counted = amount is not None and status in CONFIRMED_TRANSFER and not internal
        items.append({"item_id": f"st-{task.task_id}", "kind": "scheduled_transfer", "type": "transfer_out",
                      "task_id": task.task_id, "actions": ["cancel"] if status in CANCELLABLE_TRANSFER else [], "at": at, "title": f"向{params.get('recipient_name') or '收款账户'}定时转账",
                      "detail": params.get("note") or None, "status": status,
                      "amount_fen": -amount if amount is not None else None,
                      "money": "expected" if counted else None})
    return items


async def _custom_tasks(db: AsyncSession, user_id: str, start: datetime, end: datetime) -> list[dict]:
    rows = (await db.scalars(select(ScheduledTaskORM).where(
        ScheduledTaskORM.user_id == user_id, ScheduledTaskORM.status != "CANCELLED",
        ScheduledTaskORM.scheduled_at >= start, ScheduledTaskORM.scheduled_at < end))).all()
    locks = await scheduled_holds.holds_for(db, subject_user_id=user_id, purpose="custom_task",
                                            reference_ids=[task.task_id for task in rows])
    now = datetime.now(timezone.utc)
    items = []
    for task in rows:
        view = scheduled_tasks.custom_view(task, now, scheduled_tasks.lock_view(locks.get(task.task_id)))
        actions = [name for name, allowed in (("start", view["can_start"]), ("resume", view["can_resume"]), ("finish", view["can_finish"]),
                                              ("cancel", view["can_cancel"]), ("edit", task.status == "SCHEDULED"))
                   if allowed]
        items.append({"item_id": f"ct-{task.task_id}", "kind": "custom_task", "type": "custom_task",
                      "task_id": task.task_id, "actions": actions, "lock": view["lock"],
                      "at": view["scheduled_at"], "title": view["description"], "detail": None,
                      "status": view["status"], "amount_fen": None, "money": None})
    return items


async def list_activity(user_id: str, start: datetime, end: datetime,
                        *, session: AsyncSession | None = None) -> list[dict]:
    if start.tzinfo is None or end.tzinfo is None or not timedelta(0) < end - start <= timedelta(days=62):
        raise CalendarError("查询时间必须包含时区，范围须大于零且不超过 62 天")
    if session is None:
        async with AsyncSessionLocal() as owned:
            return await list_activity(user_id, start, end, session=owned)
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    account_ids = list((await session.scalars(select(AccountORM.account_id).where(
        AccountORM.user_id == user_id, AccountORM.account_id.not_in(isolated_account_ids())))).all())
    items = await _transactions(session, account_ids, start, end) if account_ids else []
    items += await _subscriptions(session, user_id, start, end)
    items += await _scheduled_transfers(session, user_id, set(account_ids), start, end)
    items += await _custom_tasks(session, user_id, start, end)
    items.sort(key=lambda item: (item["at"], item["item_id"]))
    return items
