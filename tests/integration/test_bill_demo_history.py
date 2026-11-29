"""Real database acceptance tests for the fictional history and bill services."""
import os
import subprocess
import sys
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.models import AccountORM, Base, TransactionORM, UserORM
from backend.app.models.bill_features import BillBudgetORM
from backend.app.models.bill_foundation import BillMetadataEventORM
from backend.app.models.card import CardORM
from backend.app.schemas.bill_features import BudgetUpdate, ClassificationUpdate
from backend.app.schemas.bill_foundation import AnnotationUpdate
from backend.app.schemas.bill_insights import CashflowScenario
from backend.app.schemas.bills import BillQuery
from backend.app.services.bank import bill_budgets, bill_classification, seed_service
from backend.app.services.bank.bill_cashflow import project_cashflow
from backend.app.services.bank.bill_demo import MANIFEST_ID, import_history, preview_history
from backend.app.services.bank.bill_demo_data import AS_OF, PREFIX, PRIMARY, SHOP_ACCOUNT, USER_ID, demo_transactions
from backend.app.services.bank.bill_foundation import annotate, list_tags, metadata_views, sync_users
from backend.app.services.bank.bill_recurring import list_recurring
from backend.app.services.bank.bill_service import analyze
from backend.app.services.bank.bill_subscriptions import subscription_insights
from backend.app.services.bank.transfer_service import BankError

QUERY = BillQuery(date="2026-11")


@pytest_asyncio.fixture
async def store(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(seed_service, "AsyncSessionLocal", sessions)
    monkeypatch.setenv("BANK_SEED_BILL_HISTORY", "false")
    await seed_service.seed_bank_data()
    yield sessions
    await engine.dispose()


async def imported(store):
    async with store() as db:
        async with db.begin():
            return await import_history(db, now=AS_OF)


def test_frozen_dataset():
    result = preview_history()
    assert result == preview_history()
    assert result["transactions"] == 351
    assert result["customer_transactions"] == 347
    assert result["november_consumption_count"] == 100
    assert result["november_consumption_fen"] == 1000000
    rows = demo_transactions()
    assert len({r.tx_id for r in rows}) == len(rows)
    assert all(r.amount_fen > 0 and len(r.tx_id) <= 32 and r.timestamp < AS_OF for r in rows)


@pytest.mark.asyncio
async def test_reports_refunds_transfers_and_ownership(store):
    result = await imported(store)
    async with store() as db:
        report = await analyze(db, USER_ID, QUERY, now=AS_OF)
        totals = report["totals"]
        expected = dict(consumption_fen=1000000, refund_fen=50000, net_consumption_fen=950000,
                        inflow_fen=1930000, outflow_fen=1150000, net_inflow_fen=780000, consumption_count=100)
        assert {k: totals[k] for k in expected} == expected
        assert totals["linked_refund_fen"] == 50000 and totals["unlinked_refund_fen"] == 0
        assert report["previous_totals"]["consumption_fen"] == 652500
        assert {c["category"]: c["amount_fen"] for c in report["categories"]} == result["november_categories_fen"]
        assert sum(p["consumption_fen"] for p in report["trend"]) == 1000000
        meta = await metadata_views(db, USER_ID, ["BD1-11-refund-full", "BD1-11-refund-part"])
        assert meta["BD1-11-refund-full"]["original_tx_id"] == "BD1-11-clothes"
        assert meta["BD1-11-refund-part"]["original_tx_id"] == "BD1-10-shoes"
        single = await analyze(db, USER_ID, QUERY.model_copy(update={"account_id": PRIMARY}), now=AS_OF)
        assert single["totals"]["transfer_out_fen"] == 150000
        assert totals["transfer_out_fen"] == 150000
        assert (await analyze(db, "U002", QUERY, now=AS_OF))["totals"]["count"] == 0
        assert (await db.get(AccountORM, PRIMARY)).balance_fen == 6000000
        assert (await db.get(AccountORM, SHOP_ACCOUNT)).balance_fen == 49800
        assert result["opening_balance_fen"]+result["demo_net_change_fen"] == result["closing_balance_fen"]
        first = report["anomalies"][0]
        assert first["priority"] == "check_first" and first["merchant_name"] == "腾讯视频"
        assert "BD1-11-sub-duplicate" in first["tx_ids"]
        ranks = {"check_first": 0, "attention": 1, "recurring": 2}
        priorities = [ranks[item["priority"]] for item in report["anomalies"]]
        assert priorities == sorted(priorities)
        large = {a["tx_ids"][0]: a for a in report["anomalies"] if a["kind"] == "large"}
        assert large["BD1-11-headphones"]["priority"] == "attention"
        assert large["BD1-11-rent"]["priority"] == "recurring"

        from backend.app.services.bank.bill_reviews import fingerprint
        rent = large["BD1-11-rent"]
        assert rent["fingerprint"] == fingerprint({
            field: rent[field] for field in ("kind", "title", "reason", "tx_ids")
        })


@pytest.mark.asyncio
async def test_budgets_tags_subscriptions_and_forecast(store):
    await imported(store)
    async with store() as db:
        budgets = {b["category"]: b for b in (await bill_budgets.summary(db, USER_ID, "2026-11", now=AS_OF))["items"]}
        assert budgets[None]["spent_fen"] == 950000
        assert budgets["dining"]["status"] == "exceeded"
        assert budgets["shopping"]["status"] == "warning"
        assert budgets["shopping"]["usage_percent"] == 82.67
        travel = next(t for t in await list_tags(db, USER_ID) if t["name"] == "周末出游")
        tagged = await analyze(db, USER_ID, QUERY.model_copy(update={"tag_id": travel["tag_id"]}), now=AS_OF)
        assert {c["category"] for c in tagged["categories"]} == {"transport", "entertainment"}
        subs = (await subscription_insights(db, USER_ID, QUERY, now=AS_OF))["items"]
        assert "possible_duplicate" in next(s for s in subs if s["merchant"] == "腾讯视频")["flags"]
        assert {"charge_increase", "unlinked_charge"} <= set(next(s for s in subs if s["merchant"] == "演示云存储")["flags"])
        cycles = (await list_recurring(db, USER_ID))["items"]
        assert any(c["merchant"] == "演示科技公司" and c["sample_count"] == 4 for c in cycles)
        assert any(c["merchant"] == "演示公寓租金" and c["sample_count"] == 4 for c in cycles)
        baseline = await project_cashflow(db, USER_ID, CashflowScenario(days=30), now=AS_OF)
        scenario = await project_cashflow(db, USER_ID, CashflowScenario(days=30,
            reductions=[{"category": "dining", "percent": 20}]), now=AS_OF)
        assert any(e["source"] == "salary_estimate" for e in baseline["events"])
        assert scenario["scenario_end_fen"] > baseline["baseline_end_fen"]
        assert (await db.get(AccountORM, PRIMARY)).balance_fen == 6000000


@pytest.mark.asyncio
async def test_reimport_preserves_existing_data_and_user_changes(store):
    async with store() as db:
        db.add(TransactionORM(tx_id="EXISTING-USER-TX", account_id=PRIMARY, type="purchase", category="dining",
            counterparty="已有商户", amount_fen=100, timestamp=AS_OF-timedelta(days=10), status="completed"))
        await bill_budgets.save(db, USER_ID, BudgetUpdate(month="2026-11", category="dining", amount_fen=333333))
        await db.commit()
    assert (await imported(store))["preserved_budgets"] == ["dining"]
    async with store() as db:
        count = await db.scalar(select(func.count()).select_from(TransactionORM))
        await bill_classification.correct(db, USER_ID, "BD1-11-book1", ClassificationUpdate(
            category="education", apply_to_merchant=True, expected_version=0))
        await annotate(db, USER_ID, "BD1-11-book1", AnnotationUpdate(tags=["我的学习账单"], expected_version=1))
        budget = await db.scalar(select(BillBudgetORM).where(BillBudgetORM.category == "shopping"))
        budget.amount_fen = 444444
        await db.commit()
    assert (await imported(store))["imported"] is False
    async with store() as db:
        await sync_users(db, [USER_ID], now=AS_OF)
        assert await db.scalar(select(func.count()).select_from(TransactionORM)) == count
        assert (await db.get(TransactionORM, "EXISTING-USER-TX")).amount_fen == 100
        meta = await metadata_views(db, USER_ID, ["BD1-11-book1", "BD1-11-book2"])
        assert all(v["effective_category"] == "education" for v in meta.values())
        assert [t["name"] for t in meta["BD1-11-book1"]["tags"]] == ["我的学习账单"]
        assert (await db.get(BillBudgetORM, budget.budget_id)).amount_fen == 444444


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["balance", "prefix", "phone", "future", "unknown_type"])
async def test_conflicts_roll_back(store, conflict):
    async with store() as db:
        if conflict == "balance":
            (await db.get(AccountORM, PRIMARY)).balance_fen = 1
        elif conflict in ("prefix", "unknown_type"):
            db.add(TransactionORM(tx_id=PREFIX+"unrelated" if conflict == "prefix" else "UNKNOWN", account_id=PRIMARY,
                type="purchase" if conflict == "prefix" else "unknown", category="other", counterparty="已有记录",
                amount_fen=100, timestamp=AS_OF, status="completed"))
        elif conflict == "phone":
            (await db.get(UserORM, "U002")).phone = "+8613800000990"
        await db.commit()
    async with store() as db:
        with pytest.raises(BankError):
            async with db.begin():
                await import_history(db, now=AS_OF-timedelta(days=1) if conflict == "future" else AS_OF)
    async with store() as db:
        assert await db.get(BillMetadataEventORM, MANIFEST_ID) is None
        assert await db.get(AccountORM, SHOP_ACCOUNT) is None
        assert await db.get(TransactionORM, "BD1-11-headphones") is None


@pytest.mark.asyncio
async def test_seed_opt_in_and_restarts(store, monkeypatch):
    monkeypatch.setenv("BANK_SEED_BILL_HISTORY", "true")
    await seed_service.seed_bank_data()
    await seed_service.seed_bank_data()
    async with store() as db:
        assert await db.scalar(select(func.count()).select_from(TransactionORM)) == 351


@pytest.mark.asyncio
async def test_demo_user_has_exactly_one_debit_and_one_credit_card(store, monkeypatch):
    """概览按账户列出卡片，卡片页按卡片列出；张三只有一个借记账户和一个信用账户，各一张卡，两处才能对上。"""
    monkeypatch.setenv("BANK_SEED_BILL_HISTORY", "true")
    await seed_service.seed_bank_data()
    await seed_service.seed_bank_data()
    async with store() as db:
        accounts = {a.account_id: a.card_number for a in
                    await db.scalars(select(AccountORM).where(AccountORM.user_id == USER_ID))}
        cards = list(await db.scalars(select(CardORM).where(CardORM.user_id == USER_ID)))
    assert sorted(accounts) == ["A001", "A002"]
    assert sorted((c.account_id, c.card_type) for c in cards) == [("A001", "DEBIT"), ("A002", "CREDIT")]
    assert all(c.card_number == accounts[c.account_id] for c in cards)


@pytest.mark.asyncio
async def test_late_failure_rolls_back_everything(store, monkeypatch):
    async with store() as db:
        before = {model: await db.scalar(select(func.count()).select_from(model))
                  for model in (TransactionORM, UserORM, AccountORM, BillMetadataEventORM)}
    async def fail(*args, **kwargs):
        raise RuntimeError("simulated failure after all ledger writes")
    monkeypatch.setattr(bill_budgets, "save", fail)
    async with store() as db:
        with pytest.raises(RuntimeError, match="simulated failure"):
            async with db.begin():
                await import_history(db, now=AS_OF)
    async with store() as db:
        for model, count in before.items():
            assert await db.scalar(select(func.count()).select_from(model)) == count
        assert (await db.get(AccountORM, PRIMARY)).balance_fen == 6000000


def test_cli_requires_explicit_database():
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    result = subprocess.run([sys.executable, "-m", "scripts.import_bill_demo", "--apply"], env=env,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode != 0 and "DATABASE_URL" in result.stderr


@pytest.mark.asyncio
async def test_seed_merges_legacy_savings_accounts_into_primary(store, monkeypatch):
    """旧库里张三的 A011 与账单演示储蓄账户 BD1-SAVINGS 在启动时并入 A001，资金总额不变。"""
    from backend.app.models.subscription import SubscriptionORM
    monkeypatch.setenv("BANK_SEED_BILL_HISTORY", "true")
    await seed_service.seed_bank_data()
    async with store() as db:
        primary = await db.get(AccountORM, PRIMARY)
        manifest = await db.get(BillMetadataEventORM, MANIFEST_ID)
        old_after = dict(manifest.after)
        manifest.after = {**old_after, "dataset_sha256": "legacy", "demo_net_change_fen": old_after["demo_net_change_fen"] - 200000}
        primary.balance_fen -= 200000
        for account_id, card, balance in (("A011", "6222****8843", 800000), ("BD1-SAVINGS", "6222****9901", 200000)):
            db.add(AccountORM(account_id=account_id, user_id=USER_ID, account_type="savings", card_number=card,
                              balance_fen=balance, daily_transfer_used_fen=0, daily_transfer_limit_fen=5000000,
                              status="active"))
        await db.flush()
        db.add(CardORM(card_id="CARD003", user_id=USER_ID, account_id="A011", card_type="DEBIT", is_virtual=False,
                       card_number="6222****8843", status="ACTIVE", single_txn_limit_fen=1, daily_txn_limit_fen=1,
                       single_txn_cap_fen=1, daily_txn_cap_fen=1, used_credit_fen=0, state_version=1))
        (await db.get(SubscriptionORM, "SUB004")).debit_account_id = "A011"
        at = AS_OF - timedelta(days=6)
        db.add_all([
            TransactionORM(tx_id="BD1-11-internal-out", account_id=PRIMARY, type="transfer_out", amount_fen=200000,
                           counterparty="BD1-SAVINGS", category="transfer", timestamp=at, status="completed", channel="app"),
            TransactionORM(tx_id="BD1-11-internal-in", account_id="BD1-SAVINGS", type="transfer_in", amount_fen=200000,
                           counterparty=PRIMARY, category="transfer", timestamp=at, status="completed", channel="app"),
            TransactionORM(tx_id="LEGACY-A011-TX", account_id="A011", type="transfer_out", amount_fen=200000,
                           counterparty="A003", category="transfer", timestamp=at, status="completed", channel="app"),
        ])
        await db.commit()
        before_total = await db.scalar(select(func.sum(AccountORM.balance_fen)).where(AccountORM.user_id == USER_ID))

    await seed_service.seed_bank_data()
    await seed_service.seed_bank_data()
    async with store() as db:
        accounts = list(await db.scalars(select(AccountORM).where(AccountORM.user_id == USER_ID)))
        assert sorted(a.account_id for a in accounts) == ["A001", "A002"]
        assert sum(a.balance_fen for a in accounts) == before_total
        assert (await db.get(AccountORM, PRIMARY)).balance_fen == 6000000 + 800000
        assert (await db.get(SubscriptionORM, "SUB004")).debit_account_id == PRIMARY
        assert (await db.get(TransactionORM, "LEGACY-A011-TX")).account_id == PRIMARY
        assert await db.get(TransactionORM, "BD1-11-internal-out") is None
        assert await db.get(CardORM, "CARD003") is None
        assert (await db.get(BillMetadataEventORM, MANIFEST_ID)).after == old_after
    async with store() as db:
        async with db.begin():
            assert (await import_history(db, now=AS_OF))["imported"] is False
