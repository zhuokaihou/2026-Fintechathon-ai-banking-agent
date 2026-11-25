"""默认演示客户不预存联系人。"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.models import AccountORM, Base, ContactORM, SubscriptionORM, TransactionORM, UserORM
from backend.app.models.bill_foundation import BillTransactionMetaORM
from backend.app.services.bank import seed_service
from backend.app.security.passwords import verify_password


@pytest.fixture(autouse=True)
def empty_history_seed(monkeypatch):
    """These tests verify basic seeding, independently of deployment opt-in."""
    monkeypatch.setenv("BANK_SEED_BILL_HISTORY", "false")


@pytest.mark.asyncio
async def test_seed_has_contacts_and_shop_merchants(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(seed_service, "AsyncSessionLocal", sessions)

    started_at = datetime.now(timezone.utc)
    await seed_service.seed_bank_data()
    await seed_service.seed_bank_data()

    async with sessions() as session:
        users = (
            await session.execute(select(UserORM).order_by(UserORM.user_id))
        ).scalars().all()
        contacts = (await session.execute(select(ContactORM))).scalars().all()
        account_count = await session.scalar(select(func.count()).select_from(AccountORM))
        subscriptions = (
            await session.execute(
                select(SubscriptionORM).order_by(SubscriptionORM.subscription_id)
            )
        ).scalars().all()
        transaction_count = await session.scalar(select(func.count()).select_from(TransactionORM))
    assert [user.phone for user in users] == [
        "13800000001",
        "13800000002",
        "13800000003",
        "13800000004",
        "13800000005",
        "13800000006",
        "13800000007",
        "13800000008",
    ]
    assert contacts == []
    assert account_count == 11
    assert transaction_count == 0
    assert all(subscription.source_transaction_id is None for subscription in subscriptions)
    assert users[-1].name == "甜时光蛋糕店"
    assert len(subscriptions) == 12
    assert [(item.merchant_name, item.status) for item in subscriptions[:2]] == [
        ("网易云音乐", "ACTIVE"),
        ("腾讯视频", "ACTIVE"),
    ]
    added = subscriptions[2:]
    assert len({item.merchant_name for item in added}) == 10
    assert sum(item.status == "ACTIVE" for item in added) == 8
    assert sum(item.status == "CANCELLED" for item in added) == 2
    assert {item.debit_account_id for item in added} == {"A001", "A011"}
    assert all(item.user_id == "U001" and item.billing_cycle == "MONTHLY"
               and item.currency == "CNY" and item.amount_fen > 0 for item in added)
    assert len({item.next_charge_at for item in added}) == 10
    assert all(item.next_charge_at.replace(tzinfo=timezone.utc) > started_at for item in added)
    assert all((item.cancelled_at is not None) == (item.status == "CANCELLED") for item in added)
    assert all(verify_password("password123", user.password_hash) for user in users)
    await engine.dispose()


@pytest.mark.asyncio
async def test_subscription_seed_preserves_existing_state_and_dates(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(seed_service, "AsyncSessionLocal", sessions)
    clock = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)

    class SeedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz) if tz else clock.replace(tzinfo=None)

    monkeypatch.setattr(seed_service, "datetime", SeedClock)
    await seed_service.seed_bank_data()
    async with sessions() as session:
        for subscription_id in ("SUB001", "SUB003"):
            subscription = await session.get(SubscriptionORM, subscription_id)
            subscription.status = "CANCELLED"
            subscription.cancelled_at = clock
            subscription.state_version = 5
        # 已经模拟扣费的订阅日期、金额及版本同样不能被启动初始化覆盖。
        charged = await session.get(SubscriptionORM, "SUB004")
        charged.next_charge_at = clock + timedelta(days=60)
        charged.amount_fen = 2600
        charged.state_version = 2
        await session.commit()

    async def snapshot():
        async with sessions() as session:
            return [dict(row) for row in (await session.execute(
                SubscriptionORM.__table__.select().order_by(SubscriptionORM.subscription_id)
            )).mappings()]

    before = await snapshot()
    clock += timedelta(days=45)
    await seed_service.seed_bank_data()
    assert await snapshot() == before
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(TransactionORM)) == 0
        assert (await session.get(AccountORM, "A001")).balance_fen == 5_000_000
        assert (await session.get(AccountORM, "A011")).balance_fen == 1_000_000
    await engine.dispose()


@pytest.mark.asyncio
async def test_seed_removes_only_legacy_sample_transactions(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(seed_service, "AsyncSessionLocal", sessions)
    await seed_service.seed_bank_data()
    async with sessions() as session:
        session.add_all([
            TransactionORM(tx_id="TX20260901001", account_id="A001", type="salary",
                           amount_fen=100, counterparty="旧版演示", category="salary",
                           status="completed", channel="app"),
            TransactionORM(tx_id="USER-TRANSFER", account_id="A001", type="transfer_out",
                           amount_fen=200, counterparty="A003", category="transfer",
                           status="completed", channel="app"),
        ])
        await session.flush()
        session.add_all([BillTransactionMetaORM(tx_id="TX20260901001"),
                         BillTransactionMetaORM(tx_id="USER-TRANSFER")])
        subscription = await session.get(SubscriptionORM, "SUB001")
        subscription.source_transaction_id = "TX20260901001"
        await session.commit()
    await seed_service.seed_bank_data()
    async with sessions() as session:
        assert await session.get(TransactionORM, "TX20260901001") is None
        assert await session.get(BillTransactionMetaORM, "TX20260901001") is None
        assert await session.get(TransactionORM, "USER-TRANSFER") is not None
        assert await session.get(BillTransactionMetaORM, "USER-TRANSFER") is not None
        assert (await session.get(SubscriptionORM, "SUB001")).source_transaction_id is None
    await engine.dispose()

