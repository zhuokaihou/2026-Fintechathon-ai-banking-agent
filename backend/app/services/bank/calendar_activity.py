"""Owner-scoped bank movements and subscription schedules for the calendar."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...domain.time import as_utc
from ...models.account import AccountORM
from ...models.subscription import SubscriptionORM
from ...models.transaction import TransactionORM
from .account_scope import isolated_account_ids
from .bill_schedules import occurrences
from .transaction_display import display_counterparty, transfer_counterparty_names

INFLOW = {"transfer_in", "merchant_sale", "refund", "salary", "investment_redemption", "simulation_credit"}
OUTFLOW = {"transfer_out", "purchase", "refund_out", "subscription", "investment_purchase"}
CYCLES = {"WEEKLY", "MONTHLY", "QUARTERLY", "YEARLY"}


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
            [anchor] if start <= anchor < end else []
        for at in dates:
            at = at.astimezone(timezone.utc)
            items.append({"item_id": f"sub-{sub.subscription_id}-{at.date().isoformat()}", "kind": "subscription",
                          "type": "subscription", "at": at, "title": sub.merchant_name,
                          "detail": "订阅自动扣款", "status": sub.status,
                          "amount_fen": -sub.amount_fen, "money": "expected"})
    return items


async def read_activity(db: AsyncSession, user_id: str, start: datetime,
                        end: datetime) -> tuple[set[str], list[dict]]:
    """Return the owner's eligible account ids and projected calendar facts."""
    account_ids = list((await db.scalars(select(AccountORM.account_id).where(
        AccountORM.user_id == user_id, AccountORM.account_id.not_in(isolated_account_ids())))).all())
    items = await _transactions(db, account_ids, start, end) if account_ids else []
    items.extend(await _subscriptions(db, user_id, start, end))
    return set(account_ids), items
