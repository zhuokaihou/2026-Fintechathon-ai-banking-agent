"""NOVA 只读 DTO；所有银行 ORM 查询和归属检查保留在银行服务层。"""
from .account_scope import isolated_account_ids

import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, literal, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from ...domain.money import exact_fen
from ...domain.time import utc_iso, utc_now
from ...models.bank_operation import BankOperationORM
from ...models.user import UserORM
from ...models.account import AccountORM
from ...models.transaction import TransactionORM
from ...models.wealth_research import WealthContextORM
from .data_service import list_accounts
from .bill_service import transaction_view
from .transfer_service import BankError


async def financial_overview(db, user_id: str) -> dict:
    # NOVA may already have read other tools. Use a dedicated consistent snapshot,
    # just like the public AssetSummary endpoint, without resetting its transaction.
    from .wealth_asset_summary import begin_read
    async with async_sessionmaker(db.bind, expire_on_commit=False)() as snapshot_db:
        await begin_read(snapshot_db)
        return await _financial_overview(snapshot_db, user_id)


async def _financial_overview(db, user_id: str) -> dict:
    from .wealth_service import assets
    summary = (await assets(db, user_id))['asset_summary']
    rows = await list_accounts(user_id, session=db)
    accounts = [{
        "account_id": row["account_id"], "account_type": row["account_type"],
        "card_number_masked": "****" + re.sub(r"\D", "", row["card_number"])[-4:],
        "status": row["status"], "balance_fen": exact_fen(row["balance"]),
        "available_fen": row["available_fen"], "held_fen": row["held_fen"],
    } for row in rows]
    # Preserve the existing ordinary savings cash DTO; total assets have a
    # separate authoritative scope and must never be inferred from this subtotal.
    cash = [row for row in accounts if row["account_type"] == "savings"]
    return {"accounts": accounts, "cash_account_type": "savings", "asset_summary": summary,
            "totals": {key: sum(row[key] for row in cash)
                       for key in ("balance_fen", "available_fen", "held_fen")},
            "notices": ["totals 仅为普通储蓄账户现金小计，不是首页总资产，也不代表当前理财范围的全部可用现金。",
                        "首页和理财页总资产以 asset_summary 为准：当前授权借记账户现金＋持仓市值＋赎回应收；冻结已包含在现金中，不重复相加。",
                        "asset_summary 的 account_ids、asset_scope_id 和 snapshot_id 标明当前授权范围及快照；切换理财模拟上下文时，该范围可能与普通储蓄账户小计不同。",
                        "缺估值时总资产为 null，不能当成零；不包含未来收入或信用额度；全部为模拟银行数据。"]}


async def transaction_detail(db, user_id: str, tx_id: str) -> dict:
    row = await db.scalar(select(TransactionORM).join(
        AccountORM, TransactionORM.account_id == AccountORM.account_id).where(
        AccountORM.user_id == user_id,
        AccountORM.account_id.not_in(isolated_account_ids()),
        TransactionORM.tx_id == tx_id, TransactionORM.status == "completed"))
    if row is None:
        raise BankError("流水不存在或无权访问", "TRANSACTION_NOT_FOUND", 404)
    from .bill_foundation import metadata_views
    metadata = await metadata_views(db, user_id, [row.tx_id])
    from .transaction_display import transfer_counterparty_names
    names = await transfer_counterparty_names(db, [row])
    return transaction_view(row, metadata.get(row.tx_id), names)


async def verify_outgoing_transfer(db, user_id: str, recipient: str, amount: int, *,
                                   start: date | None, end: date | None,
                                   account_id: str | None, recipient_card_last4: str | None = None) -> dict:
    """Check the owner's outgoing ledger and bank-side operation status."""
    now = utc_now()
    zone = ZoneInfo("Asia/Shanghai")
    day = now.astimezone(zone).date()
    if (start and start > day) or (end and end > day) or (start and end and start > end):
        raise BankError("请选择有效的查询日期范围", "INVALID_TRANSFER_PERIOD", 422)
    lower = datetime.combine(start, time.min, zone).astimezone(timezone.utc) if start else None
    upper = datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(timezone.utc) if end and end < day else now

    accounts = select(AccountORM.account_id).where(
        AccountORM.user_id == user_id, AccountORM.account_id.not_in(isolated_account_ids()))
    if account_id is not None:
        accounts = accounts.where(AccountORM.account_id == account_id)
        if not await db.scalar(accounts):
            raise BankError("账户不存在或无权访问", "ACCOUNT_NOT_FOUND", 404)

    def interval(column):
        return and_(column >= lower, column < upper) if lower else column < upper

    recipients = select(AccountORM.account_id, AccountORM.user_id, AccountORM.card_number).join(
        UserORM, UserORM.user_id == AccountORM.user_id).where(UserORM.name == recipient,
        AccountORM.account_id.not_in(isolated_account_ids()))
    if recipient_card_last4:
        recipients = recipients.where(AccountORM.card_number.endswith(recipient_card_last4, autoescape=True))
    receivers = recipients.subquery()
    tx = TransactionORM
    ledger_filters = (tx.account_id.in_(accounts), tx.type == "transfer_out", tx.amount_fen == amount,
        tx.status.in_(("completed", "pending", "failed", "cancelled")), interval(tx.timestamp))
    ledger = select(receivers.c.user_id.label("party"), receivers.c.card_number.label("card"),
                    tx.status.label("status")).join_from(
        tx, receivers, tx.counterparty == receivers.c.account_id).where(*ledger_filters)
    operation = BankOperationORM
    # A posted operation uses its ledger status. Unposted BANK receipts cannot prove success.
    unposted = select(receivers.c.user_id, receivers.c.card_number, operation.status).join_from(
        operation, receivers, operation.to_account == receivers.c.account_id).where(
        operation.from_account.in_(accounts), operation.amount_fen == amount, operation.currency == "CNY",
        operation.status.in_(("ACCEPTED", "PROCESSING", "FAILED")), interval(operation.created_at),
        ~select(tx.tx_id).where(tx.operation_id == operation.operation_id).exists())
    queries = [unposted]
    if not recipient_card_last4:
        # Earlier records can carry a display name instead of an account ID.
        # Keep these results distinct from identity-bound transfers.
        queries.append(select(literal(None), literal(None), tx.status).where(
            *ledger_filters, tx.counterparty == recipient,
            ~select(AccountORM.account_id).where(AccountORM.account_id == tx.counterparty).exists()))
    matches = ledger.union_all(*queries).subquery()
    rows = (await db.execute(
        select(matches.c.party, matches.c.card, matches.c.status, func.count())
        .group_by(matches.c.party, matches.c.card, matches.c.status)
    )).all()

    parties: dict[str | None, dict[str, int]] = {}
    tails: set[str] = set()
    statuses = {"completed": "completed", "pending": "pending",
                "ACCEPTED": "pending", "PROCESSING": "pending",
                "failed": "failed", "FAILED": "failed", "cancelled": "cancelled"}
    for party, card, status, count in rows:
        by_status = parties.setdefault(party, {})
        normalized = statuses[status]
        by_status[normalized] = by_status.get(normalized, 0) + count
        tail = re.sub(r"\D", "", card or "")[-4:]
        if len(tail) == 4:
            tails.add(tail)
    return {"recipient": recipient, "amount_fen": amount, "account_scope": "selected" if account_id else "owned",
            "payer_account_id": account_id,
            "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
            "checked_through": utc_iso(upper), "as_of": utc_iso(now),
            "recipient_card_last4": recipient_card_last4,
            "ambiguous": len(parties) > 1, "legacy_name_only": None in parties,
            "candidate_card_tails": sorted(tails)[:10] if len(parties) > 1 else [],
            "counts": next(iter(parties.values()), {}) if len(parties) == 1 else {}}
