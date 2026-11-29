"""4号模拟银行的演示数据初始化。"""

import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update

from ...database.connection import AsyncSessionLocal
from ...models.account import AccountORM
from ...models.transaction import TransactionORM
from ...models.subscription import SubscriptionORM
from ...models.card import CardORM
from ...models.user import UserORM
from ...models.user_phone_registry import UserPhoneRegistryORM
from ...models.bill_foundation import (
    BillRecurringOccurrenceORM, BillTransactionMetaORM, BillTransactionTagORM,
    BillMetadataEventORM, BillTransferPairORM,
)
from ...models.bill_features import BillClassificationORM
from ...security.passwords import hash_password
from .phone import normalize_phone
from .transfer_service import BankError

logger = logging.getLogger(__name__)


LEGACY_SEED_TRANSACTION_IDS = (
    "TX20260901001", "TX20260905001", "TX20260908001", "TX20260910001",
    "TX20260912001", "TX20260914001", "TX20260918001",
)


async def remove_legacy_seed_transactions(session) -> None:
    """Remove only old fixed-ID sample rows and their dependent bill metadata."""
    seed_ids = (await session.scalars(select(TransactionORM.tx_id).where(
        TransactionORM.tx_id.in_(LEGACY_SEED_TRANSACTION_IDS),
        TransactionORM.operation_id.is_(None),
    ))).all()
    if not seed_ids:
        return
    pair_ids = (await session.scalars(select(BillTransferPairORM.pair_id).where(
        (BillTransferPairORM.debit_tx_id.in_(seed_ids)) |
        (BillTransferPairORM.credit_tx_id.in_(seed_ids)),
    ))).all()
    if pair_ids:
        await session.execute(update(BillTransactionMetaORM).where(
            BillTransactionMetaORM.transfer_pair_id.in_(pair_ids)).values(transfer_pair_id=None))
        await session.execute(delete(BillTransferPairORM).where(
            BillTransferPairORM.pair_id.in_(pair_ids)))
    await session.execute(update(BillTransactionMetaORM).where(
        BillTransactionMetaORM.original_tx_id.in_(seed_ids)).values(original_tx_id=None))
    await session.execute(delete(BillRecurringOccurrenceORM).where(
        BillRecurringOccurrenceORM.tx_id.in_(seed_ids)))
    await session.execute(delete(BillTransactionTagORM).where(
        BillTransactionTagORM.tx_id.in_(seed_ids)))
    await session.execute(delete(BillClassificationORM).where(
        BillClassificationORM.tx_id.in_(seed_ids)))
    await session.execute(delete(BillTransactionMetaORM).where(
        BillTransactionMetaORM.tx_id.in_(seed_ids)))
    await session.execute(update(SubscriptionORM).where(
        SubscriptionORM.source_transaction_id.in_(seed_ids)).values(source_transaction_id=None))
    await session.execute(delete(TransactionORM).where(TransactionORM.tx_id.in_(seed_ids)))
    logger.info("已移除 %d 条旧版默认演示流水", len(seed_ids))


# 张三早期版本另有两个储蓄账户：种子账户 A011，以及账单演示里"本人储蓄互转"建的 BD1-SAVINGS。
# 现在演示账户只保留一张借记卡（A001）和一张信用卡（A002）；旧库启动时把这两个账户并入 A001。
LEGACY_DEMO_ACCOUNTS = ("A011", "BD1-SAVINGS")
DEMO_PRIMARY_ACCOUNT, DEMO_USER = "A001", "U001"
LEGACY_INTERNAL_TX_IDS = ("BD1-11-internal-out", "BD1-11-internal-in")
LEGACY_INTERNAL_OPERATION_ID = "BD1-internal-op"
# 直接改挂到 A001 的账户引用列（含外键列与记录转账双方的字符串列）。
ACCOUNT_REFERENCE_COLUMNS = (
    ("transactions", "account_id"), ("transactions", "counterparty"),
    ("subscriptions", "debit_account_id"), ("bill_recurring_streams", "account_id"),
    ("bill_budgets", "account_id"), ("bill_forecast_snapshots", "account_id"),
    ("scheduled_cash_holds", "account_id"), ("payment_requests", "receive_account_id"),
    ("payment_request_payments", "payer_account_id"),
    ("merchant_refunds", "customer_account_id"), ("merchant_refunds", "merchant_account_id"),
    ("merchant_refund_parts", "customer_account_id"), ("merchant_refund_parts", "merchant_account_id"),
    ("wealth_cash_holds", "account_id"), ("wealth_ledger_reviews", "account_id"),
    ("wealth_lots", "account_id"), ("wealth_orders", "account_id"),
    ("bank_operations", "from_account"), ("bank_operations", "to_account"),
    ("transfer_operations", "from_account"), ("transfer_operations", "to_account"),
)


async def merge_legacy_demo_accounts(session) -> None:
    """把张三的旧储蓄账户并入 A001：余额相加，流水、订阅等引用改挂，审计记录保持原样。"""
    from sqlalchemy import bindparam, text
    from .bill_demo import MANIFEST_ID, preview_history

    primary = await session.get(AccountORM, DEMO_PRIMARY_ACCOUNT)
    legacy = [account for account in (await session.scalars(select(AccountORM).where(
        AccountORM.account_id.in_(LEGACY_DEMO_ACCOUNTS)))).all() if account.user_id == DEMO_USER]
    if primary is None or primary.user_id != DEMO_USER or not legacy:
        return
    legacy_ids = [account.account_id for account in legacy]
    # 旧账单演示里 A001 → BD1-SAVINGS 的互转在两个账户之间正负抵消，合并后直接移除这对流水。
    internal = (await session.scalars(select(TransactionORM.tx_id).where(
        TransactionORM.tx_id.in_(LEGACY_INTERNAL_TX_IDS)))).all()
    if internal:
        pair_ids = (await session.scalars(select(BillTransferPairORM.pair_id).where(
            BillTransferPairORM.debit_tx_id.in_(internal) | BillTransferPairORM.credit_tx_id.in_(internal)))).all()
        if pair_ids:
            await session.execute(update(BillTransactionMetaORM).where(
                BillTransactionMetaORM.transfer_pair_id.in_(pair_ids)).values(transfer_pair_id=None))
            await session.execute(delete(BillTransferPairORM).where(BillTransferPairORM.pair_id.in_(pair_ids)))
        for model in (BillRecurringOccurrenceORM, BillTransactionTagORM, BillClassificationORM, BillTransactionMetaORM):
            await session.execute(delete(model).where(model.tx_id.in_(internal)))
        await session.execute(delete(TransactionORM).where(TransactionORM.tx_id.in_(internal)))
    await session.execute(text("DELETE FROM bank_operations WHERE operation_id = :op"),
                          {"op": LEGACY_INTERNAL_OPERATION_ID})
    ids = bindparam("ids", expanding=True)
    for table, column in ACCOUNT_REFERENCE_COLUMNS:
        await session.execute(text(f"UPDATE {table} SET {column} = :primary WHERE {column} IN :ids")
                              .bindparams(ids), {"primary": DEMO_PRIMARY_ACCOUNT, "ids": legacy_ids})
    # A001 已有自己的理财上下文与卡片；旧账户上的这两类记录不再需要。
    legacy_cards = (await session.scalars(select(CardORM.card_id).where(CardORM.account_id.in_(legacy_ids)))).all()
    if legacy_cards:
        for table in ("card_authorizations", "card_operations"):
            await session.execute(text(f"DELETE FROM {table} WHERE card_id IN :ids").bindparams(ids),
                                  {"ids": list(legacy_cards)})
        await session.execute(delete(CardORM).where(CardORM.card_id.in_(legacy_cards)))
    await session.execute(text("DELETE FROM wealth_contexts WHERE account_id IN :ids").bindparams(ids),
                          {"ids": legacy_ids})
    primary.balance_fen += sum(account.balance_fen for account in legacy)
    for account in legacy:
        await session.delete(account)
    # 账单演示数据集去掉了互转流水，导入记录同步为新数据集，避免下次启动判定为不匹配。
    manifest = await session.get(BillMetadataEventORM, MANIFEST_ID)
    if manifest is not None and internal:
        preview = preview_history()
        manifest.after = {**manifest.after, **{k: preview[k] for k in (
            "transactions", "customer_transactions", "dataset_sha256")},
            "demo_net_change_fen": manifest.after.get("demo_net_change_fen", 0) + 200000}
    await session.flush()
    logger.info("已将旧演示账户 %s 并入 %s", "、".join(legacy_ids), DEMO_PRIMARY_ACCOUNT)


async def seed_bank_data() -> None:
    """初始化客户账户；显式启用时一次性补入虚构账单历史。"""
    history_mode = os.getenv("BANK_SEED_BILL_HISTORY", "false").lower()
    if history_mode not in {"true", "false"}:
        raise ValueError("BANK_SEED_BILL_HISTORY must be true or false")
    async with AsyncSessionLocal() as session:
        logger.info("正在同步模拟银行种子客户...")

        user_specs = [
            ("U001", "张三", "13800000001", "balanced"),
            ("U002", "李四", "13800000002", "stable"),
            ("U003", "王五", "13800000003", "balanced"),
            ("U004", "赵六", "13800000004", "balanced"),
            ("U005", "孙七", "13800000005", "stable"),
            ("U006", "周八", "13800000006", "balanced"),
            ("U007", "花语鲜花店", "13800000007", "stable"),
            ("U008", "甜时光蛋糕店", "13800000008", "stable"),
        ]
        existing_users = (await session.execute(select(UserORM))).scalars().all()
        mapped_phones = {}
        for existing_user in existing_users:
            try:
                canonical = normalize_phone(existing_user.phone)
            except ValueError:
                continue
            owner = mapped_phones.setdefault(canonical, existing_user.user_id)
            if owner != existing_user.user_id:
                raise BankError("历史手机号存在等价冲突，种子初始化已停止", "PHONE_CONFLICT", 409)
        for user_id, name, phone, risk_level in user_specs:
            owner = mapped_phones.get(phone)
            if owner is not None and owner != user_id:
                raise BankError("演示手机号已被其他客户占用", "PHONE_CONFLICT", 409)
            user = await session.get(UserORM, user_id)
            if user is None:
                session.add(
                    UserORM(
                        user_id=user_id,
                        name=name,
                        phone=phone,
                        id_card=f"310***********{user_id[-3:]}0",
                        password_hash=hash_password("password123"),
                        risk_level=risk_level,
                        status="active",
                    )
                )
        await session.flush()
        for user_id, _, phone, _ in user_specs:
            registry = await session.get(UserPhoneRegistryORM, phone)
            if registry is None:
                session.add(UserPhoneRegistryORM(canonical_phone=phone, user_id=user_id))
            elif registry.user_id != user_id:
                raise BankError("演示手机号映射冲突", "PHONE_CONFLICT", 409)
        await session.flush()

        account_specs = [
            ("A001", "U001", "savings", "6222****8842", 60000.0),
            ("A002", "U001", "credit", "6225****3301", 20000.0),
            ("A003", "U002", "savings", "6222****7756", 30000.0),
            ("A004", "U003", "savings", "6222****7757", 30000.0),
            ("A005", "U004", "savings", "6222****7758", 30000.0),
            ("A006", "U005", "savings", "6222****7759", 30000.0),
            ("A007", "U006", "savings", "6222****7760", 30000.0),
            ("A008", "U007", "savings", "6222****7788", 10000.0),
            ("A009", "U008", "savings", "6222****7799", 10000.0),
            ("A010", "U002", "savings", "6222****7761", 10000.0),
        ]
        for account_id, user_id, kind, card_number, balance in account_specs:
            if await session.get(AccountORM, account_id) is None:
                session.add(
                    AccountORM(
                        account_id=account_id,
                        user_id=user_id,
                        account_type=kind,
                        card_number=card_number,
                        balance=balance,
                        daily_transfer_used=0.0,
                        daily_transfer_limit=50000.0,
                        status="active",
                    )
                )
        await session.flush()
        await merge_legacy_demo_accounts(session)

        await remove_legacy_seed_transactions(session)

        if await session.get(SubscriptionORM, "SUB001") is None:
            session.add(
                SubscriptionORM(
                    subscription_id="SUB001",
                    user_id="U001",
                    debit_account_id="A001",
                    merchant_name="网易云音乐",
                    amount_fen=1500,
                    currency="CNY",
                    billing_cycle="MONTHLY",
                    next_charge_at=datetime(2026, 10, 12, 2, 0, tzinfo=timezone.utc),
                    status="ACTIVE",
                    state_version=1,
                    source_transaction_id=None,
                )
            )
        if await session.get(SubscriptionORM, "SUB002") is None:
            session.add(
                SubscriptionORM(
                    subscription_id="SUB002",
                    user_id="U001",
                    debit_account_id="A001",
                    merchant_name="腾讯视频",
                    amount_fen=2500,
                    currency="CNY",
                    billing_cycle="MONTHLY",
                    next_charge_at=datetime(2026, 10, 20, 2, 0, tzinfo=timezone.utc),
                    status="ACTIVE",
                    state_version=1,
                    source_transaction_id=None,
                )
            )
        # 固定编号仅补缺；价格为演示金额，不代表商户实际定价。
        # 新增记录首次扣费相对初始化日期错开，避免旧日期触发补扣；已有状态和日期不重置。
        subscription_specs = [
            ("SUB003", "A001", "爱奇艺", 2500, 1, "ACTIVE"),
            ("SUB004", "A001", "优酷视频", 2500, 3, "ACTIVE"),
            ("SUB005", "A001", "哔哩哔哩大会员", 2500, 5, "ACTIVE"),
            ("SUB006", "A001", "QQ音乐", 1500, 7, "ACTIVE"),
            ("SUB007", "A001", "百度网盘", 3000, 10, "ACTIVE"),
            ("SUB008", "A001", "WPS办公", 1500, 14, "ACTIVE"),
            ("SUB009", "A001", "喜马拉雅", 1800, 21, "ACTIVE"),
            ("SUB010", "A001", "Keep健身", 2900, 28, "ACTIVE"),
            ("SUB011", "A001", "微信读书", 1900, 30, "CANCELLED"),
            ("SUB012", "A001", "芒果TV", 2200, 35, "CANCELLED"),
        ]
        seeded_at = datetime.now(timezone.utc)
        charge_anchor = seeded_at.replace(hour=2, minute=0, second=0, microsecond=0)
        for subscription_id, account_id, merchant, amount_fen, days, status in subscription_specs:
            if await session.get(SubscriptionORM, subscription_id) is None:
                session.add(SubscriptionORM(
                    subscription_id=subscription_id, user_id="U001", debit_account_id=account_id,
                    merchant_name=merchant, amount_fen=amount_fen, currency="CNY",
                    billing_cycle="MONTHLY", next_charge_at=charge_anchor + timedelta(days=days),
                    status=status, state_version=1, source_transaction_id=None,
                    cancelled_at=seeded_at - timedelta(days=3) if status == "CANCELLED" else None,
                ))
        card_specs = [
            # 卡号沿用对应账户的脱敏卡号；信用卡锁定用于演示解锁后再调额，已用额度用于演示降额下限。
            ("CARD001", "U001", "A001", "DEBIT", "6222****8842", "ACTIVE", None, None, None, 0,
             1_000_000, 5_000_000, 5_000_000, 10_000_000, "2029-08"),
            ("CARD002", "U001", "A002", "CREDIT", "6225****3301", "LOCKED", "连续输错密码已被风控锁定",
             2_000_000, 5_000_000, 320_000, 500_000, 2_000_000, 2_000_000, 5_000_000, "2028-12"),
        ]
        for (card_id, user_id, account_id, card_type, card_number, card_status, lock_reason,
             credit_limit_fen, credit_cap_fen, used_credit_fen, single_fen, daily_fen, single_cap_fen,
             daily_cap_fen, valid_thru) in card_specs:
            if await session.get(CardORM, card_id) is None:
                session.add(CardORM(
                    card_id=card_id, user_id=user_id, account_id=account_id, card_type=card_type,
                    is_virtual=False, card_number=card_number, status=card_status,
                    lock_reason=lock_reason, credit_limit_fen=credit_limit_fen,
                    credit_limit_cap_fen=credit_cap_fen, single_txn_limit_fen=single_fen,
                    daily_txn_limit_fen=daily_fen, single_txn_cap_fen=single_cap_fen,
                    daily_txn_cap_fen=daily_cap_fen, used_credit_fen=used_credit_fen,
                    valid_thru=valid_thru, state_version=1,
                ))
        if history_mode == "true":
            from .bill_demo import import_history
            result = await import_history(session)
            logger.info("虚构账单历史：imported=%s transactions=%s", result["imported"], result["transactions"])
        await session.commit()
        logger.info("模拟银行种子数据同步完成")

