"""Bank-owned one-shot fictional history import; caller owns the transaction."""
import hashlib
import json
import secrets
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from ...models.account import AccountORM
from ...models.bank_operation import BankOperationORM
from ...models.bill_features import BillBudgetORM, MerchantRefundPartORM
from ...models.bill_foundation import BillMetadataEventORM
from ...models.merchant_refund import MerchantRefundORM
from ...models.payment_request import PaymentRequestORM
from ...models.payment_request_payment import PaymentRequestPaymentORM
from ...models.transaction import TransactionORM
from ...models.user import UserORM
from ...models.user_phone_registry import UserPhoneRegistryORM
from ...schemas.bill_features import BudgetUpdate
from ...schemas.bill_foundation import AnnotationUpdate
from ...security.passwords import hash_password
from . import bill_budgets
from .bill_demo_data import AS_OF, PREFIX, PRIMARY, RESERVE, SHOP_ACCOUNT, SHOP_NAME, SHOP_USER, USER_ID, demo_transactions
from .bill_foundation import annotate, key, lock_users, sync_users, utc
from .phone import normalize_phone
from .transfer_service import BankError

MANIFEST_ID = "BD1-IMPORT"
INCOMING = {"salary", "transfer_in", "refund", "merchant_sale", "investment_redemption", "simulation_credit"}
OUTGOING = {"purchase", "subscription", "transfer_out", "refund_out", "investment_purchase"}


def cash_delta(tx):
    if tx.status != "completed":
        return 0
    if tx.type in INCOMING:
        return tx.amount_fen
    if tx.type in OUTGOING:
        return -tx.amount_fen
    raise BankError("存在无法核对资金方向的流水，未导入演示历史", "BILL_DEMO_UNKNOWN_TYPE", 409)


def preview_history():
    rows = demo_transactions()
    current = [r for r in rows if r.account_id == PRIMARY and r.timestamp.astimezone(AS_OF.tzinfo).month == 11]
    consumption = [r for r in current if r.status == "completed" and r.type in ("purchase", "subscription")]
    return dict(version=1, as_of=AS_OF.isoformat(), user_id=USER_ID,
        transactions=len(rows), customer_transactions=sum(r.account_id != SHOP_ACCOUNT for r in rows),
        november_consumption_count=len(consumption),
        november_categories_fen={c: sum(r.amount_fen for r in consumption if r.category == c)
                                 for c in sorted({r.category for r in consumption})},
        november_consumption_fen=sum(r.amount_fen for r in consumption),
        november_refund_fen=sum(r.amount_fen for r in current if r.type == "refund"),
        dataset_sha256=hashlib.sha256(json.dumps([asdict(r) for r in rows], sort_keys=True,
                                                default=str, ensure_ascii=False).encode()).hexdigest())


def operation(tx, operation_id, receiver):
    payload = dict(from_account=tx.account_id, to_account=receiver,
                   amount_fen=tx.amount_fen, currency="CNY", note=tx.note)
    return BankOperationORM(operation_id=operation_id, status="SUCCEEDED",
        param_digest=hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        from_account=tx.account_id, to_account=receiver, amount_fen=tx.amount_fen,
        currency="CNY", bank_tx_id=tx.tx_id, created_at=tx.timestamp, updated_at=tx.timestamp)


async def payment_evidence(db, by_id):
    for original, refund_key, partial in [("11-clothes", "11-refund-full", False), ("10-shoes", "11-refund-part", True)]:
        tx, refund = by_id[PREFIX+original], by_id[PREFIX+refund_key]
        op_id, request_id = PREFIX+original+"-op", PREFIX+original+"-pr"
        tx.operation_id = op_id
        db.add(PaymentRequestORM(payment_request_id=request_id, requester_user_id=SHOP_USER,
            payer_user_id=USER_ID, receive_account_id=SHOP_ACCOUNT, amount_fen=tx.amount_fen,
            currency="CNY", note=tx.note, status="PAID", state_version=2, idempotency_key=request_id,
            expires_at=tx.timestamp+timedelta(days=1), responded_at=tx.timestamp,
            created_at=tx.timestamp, updated_at=tx.timestamp))
        db.add(operation(tx, op_id, SHOP_ACCOUNT))
        await db.flush()
        db.add(PaymentRequestPaymentORM(payment_request_id=request_id, operation_id=op_id,
            payer_account_id=PRIMARY, created_at=tx.timestamp, updated_at=tx.timestamp))
        refund_model = MerchantRefundPartORM if partial else MerchantRefundORM
        db.add(refund_model(payment_request_id=request_id, operation_id=PREFIX+refund_key+"-op",
            merchant_account_id=SHOP_ACCOUNT, customer_account_id=PRIMARY, amount_fen=refund.amount_fen,
            merchant_tx_id=refund.tx_id+"-m", customer_tx_id=refund.tx_id, status="SUCCEEDED",
            created_at=refund.timestamp, updated_at=refund.timestamp))
    tx = by_id[PREFIX+"11-internal-out"]
    tx.operation_id = PREFIX+"internal-op"
    db.add(operation(tx, tx.operation_id, RESERVE))
    await db.flush()


async def import_history(db, *, now=None):
    """Atomic, idempotent import. Preserve cash, existing history and user decisions."""
    now = utc(now or datetime.now(timezone.utc))
    await lock_users(db, [USER_ID, SHOP_USER])
    manifest = await db.get(BillMetadataEventORM, MANIFEST_ID)
    summary = preview_history()
    if manifest:
        if (manifest.user_id != USER_ID or manifest.action != "demo_history_import"
                or manifest.after.get("dataset_sha256") != summary["dataset_sha256"]):
            raise BankError("演示导入记录不匹配，未修改账本", "BILL_DEMO_MANIFEST_CONFLICT", 409)
        return {**manifest.after, "imported": False}
    if now < AS_OF:
        raise BankError("演示账本截至2026年11月24日，不能提前导入未来流水", "BILL_DEMO_FUTURE", 422)
    primary = await db.scalar(select(AccountORM).where(AccountORM.account_id == PRIMARY).with_for_update())
    if primary is None or primary.user_id != USER_ID or primary.account_type != "savings":
        raise BankError("请先初始化张三的演示储蓄账户", "BILL_DEMO_ACCOUNT_REQUIRED", 409)
    for field in (TransactionORM.tx_id, AccountORM.account_id, UserORM.user_id,
                  BankOperationORM.operation_id, PaymentRequestORM.payment_request_id):
        if await db.scalar(select(field).where(field.startswith(PREFIX)).limit(1)) is not None:
            raise BankError("演示标识已存在但缺少完整导入记录，请先核对", "BILL_DEMO_ID_CONFLICT", 409)
    phone = "13800000990"
    for existing_phone in (await db.scalars(select(UserORM.phone))).all():
        try:
            canonical = normalize_phone(existing_phone)
        except ValueError:
            continue
        if canonical == phone:
            raise BankError("演示商户手机号已占用", "BILL_DEMO_PHONE_CONFLICT", 409)
    if await db.get(UserPhoneRegistryORM, phone):
        raise BankError("演示商户手机号已占用", "BILL_DEMO_PHONE_CONFLICT", 409)
    rows, net = demo_transactions(), Counter()
    for row in rows:
        net[row.account_id] += cash_delta(row)
    existing = list((await db.scalars(select(TransactionORM).where(
        TransactionORM.account_id == PRIMARY, TransactionORM.timestamp >= rows[0].timestamp))).all())
    opening = primary.balance_fen-net[PRIMARY]-sum(cash_delta(tx) for tx in existing)
    running = opening
    minimum = opening
    for tx in sorted([r for r in rows if r.account_id == PRIMARY]+existing, key=lambda t: (utc(t.timestamp), t.tx_id)):
        running += cash_delta(tx)
        minimum = min(minimum, running)
    if minimum < 0:
        raise BankError("当前余额和已有流水无法与演示历史衔接，未修改账本", "BILL_DEMO_BALANCE_CONFLICT", 409)
    db.add(UserORM(user_id=SHOP_USER, name=SHOP_NAME, phone=phone, id_card="DEMO-BILL-SHOP",
        password_hash=hash_password(secrets.token_urlsafe(32)), risk_level="stable", status="active"))
    await db.flush()
    db.add(UserPhoneRegistryORM(canonical_phone=phone, user_id=SHOP_USER))
    for account_id, owner, card in [(RESERVE, USER_ID, "6222****9901"), (SHOP_ACCOUNT, SHOP_USER, "6222****9902")]:
        db.add(AccountORM(account_id=account_id, user_id=owner, account_type="savings", card_number=card,
            balance_fen=net[account_id], daily_transfer_used_fen=0, daily_transfer_limit_fen=5000000, status="active"))
    await db.flush()
    by_id = {}
    for row in rows:
        values = asdict(row)
        values.pop("tags")
        tx = TransactionORM(**values, channel="app")
        db.add(tx)
        by_id[tx.tx_id] = tx
    await db.flush()
    await payment_evidence(db, by_id)
    await sync_users(db, [SHOP_USER, USER_ID], now=now, changed_tx_ids=list(by_id))
    for row in rows:
        if row.tags:
            await annotate(db, USER_ID, row.tx_id, AnnotationUpdate(tags=list(row.tags), expected_version=0))
    preserved = []
    for category, amount in [(None, 1200000), ("dining", 200000), ("shopping", 300000)]:
        if await db.get(BillBudgetORM, key("B-", f"{USER_ID}:2026-11:None:{category}")):
            preserved.append(category or "total")
        else:
            await bill_budgets.save(db, USER_ID, BudgetUpdate(month="2026-11", category=category,
                amount_fen=amount, warning_percent=80))
    summary.update(opening_balance_fen=opening, closing_balance_fen=primary.balance_fen,
                   demo_net_change_fen=net[PRIMARY], preserved_budgets=preserved)
    db.add(BillMetadataEventORM(event_id=MANIFEST_ID, user_id=USER_ID, action="demo_history_import",
        subject_id=MANIFEST_ID, before={"balance_fen": primary.balance_fen}, after=summary))
    await db.flush()
    return {**summary, "imported": True}
