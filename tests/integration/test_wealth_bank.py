"""隔离SQLite银行理财事实测试，不访问现有业务库。"""

import asyncio
from dataclasses import replace
import os
from datetime import datetime, timezone, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select, func, delete, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from backend.app.models import Base, UserORM, AccountORM, TransactionORM
from backend.app.models.wealth import (WealthVerificationORM, WealthCashHoldORM, WealthClockORM, WealthNavORM,
    WealthLotORM, WealthSettlementORM, WealthOrderORM, WealthAuthorizationORM)
from backend.app.domain.wealth_risk import QUESTIONS, QUESTIONNAIRE_VERSION
from backend.app.domain.wealth import CALENDAR_VERSION
from backend.app.schemas.wealth import AssessmentSubmission, InvestmentCommand, PersonalConfirmation
from backend.app.integrations.wealth_authorization import (submit_assessment, confirm_assessment,
    new_preview_authorization, record_confirmation, WealthPolicyError)
from backend.app.services.bank.wealth_catalog import seed_catalog
from backend.app.services.bank import wealth_service as bank
from backend.app.services.bank.transfer_service import BankError, submit_transfer, BankTransferCommand, TrustedExecutionContext, _digest

NOW = datetime(2026, 9, 30, 6, 0, tzinfo=timezone.utc)
REAL_BUSINESS_NOW = bank.business_now


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def store(tmp_path, request, monkeypatch):
    """每例独立文件，写锁行为不依赖内存连接共享。"""
    admin = None
    schema = "bank_test_wealth_"+__import__("uuid").uuid4().hex
    if request.param == "postgresql":
        url = os.getenv("BANK_TEST_DATABASE_URL")
        if not url:
            pytest.skip("未配置独立PostgreSQL验收库")
        assert (make_url(url).database or "").startswith("bank_test_")
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'banking_agent.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async def isolated_test_clock(db, account_id=None):
        """测试专用注入钟；生产普通账户不得读取全局mock钟。"""
        from backend.app.models.wealth_research import WealthContextORM
        if account_id and await db.scalar(select(WealthContextORM.context_id).where(WealthContextORM.account_id == account_id)):
            return await REAL_BUSINESS_NOW(db, account_id)
        row = await db.get(WealthClockORM, "mock")
        return row.business_at.replace(tzinfo=timezone.utc) if row.business_at.tzinfo is None else row.business_at
    monkeypatch.setattr(bank, "business_now", isolated_test_clock)
    async with sessions() as db:
        db.add_all([UserORM(user_id=uid, name=uid, phone=f"1380000000{i}", id_card="mock", status="active")
                    for i, uid in enumerate(("U1", "U2"), 1)])
        await db.flush()
        db.add_all([AccountORM(account_id=f"A{i}", user_id=f"U{i}", account_type="savings",
                               card_number="mock", balance_fen=2_000_000, daily_transfer_limit_fen=5_000_000)
                    for i in (1, 2)])
        db.add(WealthClockORM(clock_id="mock", business_at=NOW, calendar_version=CALENDAR_VERSION))
        await seed_catalog(db)
        await db.commit()
    yield sessions
    await engine.dispose()
    if admin:
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


def command(key: str, *, direction: str = "purchase", amount: int = 100_000,
            quantity: str = "0.0000", product: str = "MF002") -> InvestmentCommand:
    """创建虚构受测命令。"""
    return InvestmentCommand(operation_id=key, direction=direction, product_id=product,
        product_version=1, disclosure_version=1, account_id="A1", amount_fen=amount, units=quantity)


async def assess(db) -> None:
    """本人回答与确认，测试不替生产环境回答。"""
    row = await submit_assessment(db, "U1", AssessmentSubmission(questionnaire_version=QUESTIONNAIRE_VERSION,
        profile_version=1, adult=True, full_capacity=True, answers={key: 3 for key, _, _ in QUESTIONS}))
    await confirm_assessment(db, "U1", row["assessment_id"])


async def authorize(db, cmd: InvestmentCommand) -> str:
    """只用于银行层夹具模拟3号已完成验证；HTTP验证另行验收。"""
    row = await new_preview_authorization(db, "U1", cmd)
    aid, digest = row.authorization_id, row.param_digest
    await db.commit()
    await record_confirmation(db, "U1", aid, PersonalConfirmation(
        digest=digest, disclosure_version=cmd.disclosure_version, accepted=True,
    ))
    row = await db.get(WealthAuthorizationORM, aid)
    row.verified_at = datetime.now(timezone.utc)
    row.status = "VALID"
    db.add(WealthVerificationORM(authorization_id=aid,method="TOTP",provider_version="isolated-fixture",
        simulated=False,replacement_required=False,verified_at=row.verified_at))
    await db.commit()
    return aid


async def move(db, days: int) -> None:
    """测试专用业务推进，不改变安全时间。"""
    row = await db.get(WealthClockORM, "mock")
    row.business_at = NOW + timedelta(days=days)
    await db.commit()


@pytest_asyncio.fixture
async def shared_store(store, monkeypatch):
    from tests.integration.test_wealth_instant import setup

    async with store() as db:
        await setup(db, monkeypatch)
    return store


async def quoted(db, draft):
    preview = await bank.precheck(db, "U1", draft)
    return InvestmentCommand.model_validate(preview["command"])


@pytest.mark.asyncio
async def test_requires_personal_assessment_and_bound_authorization(store, monkeypatch):
    from tests.integration.test_wealth_instant import setup

    async with store() as db:
        await setup(db, monkeypatch, assess_user=False)
        draft = command("missing-assessment")
        with pytest.raises(WealthPolicyError, match="本人"):
            await bank.precheck(db, "U1", draft)
        await assess(db)
        cmd = await quoted(db, draft)
        with pytest.raises(WealthPolicyError):
            await bank.accept_many(db, "U1", [(cmd, "arbitrary-nonempty")])
        await db.rollback()
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM)) == 0
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM)) == 0
        assert (await db.get(AccountORM, "A1")).balance_fen == 2_000_000


@pytest.mark.asyncio
async def test_purchase_partial_redemption_and_cash_exactly_once(shared_store):
    async with shared_store() as db:
        cmd = await quoted(db, command("purchase-roundtrip"))
        aid = await authorize(db, cmd)
        assert (await db.get(AccountORM, "A1")).balance_fen == 2_000_000
        purchase = (await bank.accept_many(db, "U1", [(cmd, aid)]))[0]
        assert purchase["status"] == "SETTLED"
        balance = (await db.get(AccountORM, "A1")).balance_fen
        assert balance < 2_000_000 and (await bank.assets(db, "U1"))["lots"]
        assert (await bank.settle(db, cmd.operation_id)) == purchase
        assert (await db.get(AccountORM, "A1")).balance_fen == balance

        sell = await quoted(db, command("redeem-roundtrip", direction="redeem", amount=0, quantity="10.0000"))
        aid2 = await authorize(db, sell)
        redeemed = (await bank.accept_many(db, "U1", [(sell, aid2)]))[0]
        assert redeemed["status"] == "SETTLED"
        cash = redeemed["details"]["actual"]["cash_fen"]
        assert cash > 0
        assert (await bank.settle(db, sell.operation_id)) == redeemed
        assert (await db.get(AccountORM, "A1")).balance_fen == balance + cash
        assert (await bank.assets(db, "U1"))["receivable_fen"] == 0
        assert await db.scalar(select(func.count()).select_from(WealthSettlementORM)) == 3


@pytest.mark.asyncio
async def test_same_operation_parameter_conflict_and_cross_user(shared_store):
    async with shared_store() as db:
        cmd = await quoted(db, command("retry-operation"))
        aid = await authorize(db, cmd)
        first = await bank.accept_many(db, "U1", [(cmd, aid)])
        assert await bank.accept_many(db, "U1", [(cmd, aid)]) == first
        with pytest.raises(BankError, match="参数冲突"):
            await bank.accept_many(db, "U1", [(cmd.model_copy(update={"amount_fen": 100001}), aid)])
        await db.rollback()
        with pytest.raises(BankError):
            await bank.owned_order(db, "U2", cmd.operation_id)
        assert await db.scalar(select(func.count()).select_from(TransactionORM)) == 1


@pytest.mark.asyncio
async def test_batch_budget_atomic_rollback(shared_store):
    async with shared_store() as db:
        a = await quoted(db, command("batch-first", amount=1_500_000))
        b = await quoted(db, command("batch-second", amount=1_500_000))
        aid1, aid2 = await authorize(db, a), await authorize(db, b)
        with pytest.raises(BankError) as insufficient:
            await bank.accept_many(db, "U1", [(a, aid1), (b, aid2)])
        assert insufficient.value.code == "INSUFFICIENT_AVAILABLE_FUNDS"
        await db.rollback()
        assert (await db.get(AccountORM, "A1")).balance_fen == 2_000_000
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM)) == 0
        assert await db.scalar(select(func.count()).select_from(WealthCashHoldORM)) == 0
        assert await db.scalar(select(func.count()).select_from(TransactionORM)) == 0


@pytest.mark.asyncio
async def test_missing_nav_does_not_use_future_or_debit(shared_store):
    async with shared_store() as db:
        await db.execute(delete(WealthNavORM).where(
            WealthNavORM.version_id == "MF002:1", WealthNavORM.nav_date <= NOW.date(),
        ))
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(WealthNavORM).where(
            WealthNavORM.version_id == "MF002:1",
        )) > 0
        with pytest.raises(BankError) as unavailable:
            await quoted(db, command("missing-nav-order"))
        assert unavailable.value.code in {"DATA_STALE", "NAV_UNAVAILABLE"}
        assert (await db.get(AccountORM, "A1")).balance_fen == 2_000_000
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM)) == 0


@pytest.mark.asyncio
async def test_concurrent_trades_never_overspend(shared_store):
    async with shared_store() as db:
        a = await quoted(db, command("concurrent-first", amount=1_500_000))
        b = await quoted(db, command("concurrent-second", amount=1_500_000))
        aid1, aid2 = await authorize(db, a), await authorize(db, b)

    async def submit(cmd, aid):
        async with shared_store() as db:
            try:
                return await bank.accept_many(db, "U1", [(cmd, aid)])
            except BankError as error:
                await db.rollback()
                return error.code

    results = await asyncio.gather(submit(a, aid1), submit(b, aid2))
    assert sum(isinstance(row, list) and row[0]["status"] == "SETTLED" for row in results) == 1
    assert "INSUFFICIENT_AVAILABLE_FUNDS" in results
    async with shared_store() as db:
        assert await db.scalar(select(func.count()).select_from(TransactionORM)) == 1
        assert (await db.get(AccountORM, "A1")).balance_fen >= 500_000


@pytest_asyncio.fixture
async def http_store(store, monkeypatch):
    """公开API经过真正内部HTTP路由，不让编排绕过银行边界。"""
    import httpx
    from fastapi import FastAPI
    from backend.app.database.connection import get_db
    from backend.app.middleware.auth import get_current_user
    from backend.app.middleware.errors import install_error_handlers
    from backend.app.routers import wealth_bank, wealth, bank_operations, wealth_tasks, auth
    from backend.app.integrations.wealth_bank_api import HttpWealthBankApi
    from backend.app.integrations.bank_api import BankResponseUnknown
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(auth.router)
    app.include_router(wealth.router)
    from backend.app.routers.wealth_portfolio import router as canonical_portfolio_router
    app.include_router(canonical_portfolio_router)
    app.include_router(wealth_bank.router)
    app.include_router(wealth_tasks.router)
    token = __import__("uuid").uuid4().hex
    monkeypatch.setattr(bank_operations, "INTERNAL_BANK_TOKEN", token)
    async def database():
        async with store() as session:
            yield session
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "U1"}
    class LocalBank(HttpWealthBankApi):
        lose_response = False
        async def _request(self, method, path, **kwargs):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bank") as client:
                result = await client.request(method, path, headers=self._headers, **kwargs)
            if result.status_code >= 500 or (self.lose_response and path.endswith("/orders") and result.status_code == 200):
                self.lose_response = False
                raise BankResponseUnknown("模拟响应丢失", "BANK_RESPONSE_UNKNOWN")
            return result
    local = LocalBank(base_url="http://bank", token=token)
    app.dependency_overrides[wealth.get_wealth_bank] = lambda: local
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://front") as client:
        yield client, local, app


@pytest.mark.asyncio
async def test_concurrent_redemptions_only_settle_available_units(shared_store):
    async with shared_store() as db:
        buy = await quoted(db, command("concurrent-redemption-buy", amount=100000))
        bought = (await bank.accept_many(db, "U1", [(buy, await authorize(db, buy))]))[0]
        assert bought["status"] == "SETTLED"
        total = bought["units"]
        a = await quoted(db, command("redeem-concurrent-a", direction="redeem", amount=0, quantity=total))
        b = await quoted(db, command("redeem-concurrent-b", direction="redeem", amount=0, quantity=total))
        aid1, aid2 = await authorize(db, a), await authorize(db, b)

    async def submit(cmd, aid):
        async with shared_store() as db:
            try:
                return await bank.accept_many(db, "U1", [(cmd, aid)])
            except BankError as error:
                await db.rollback()
                return error.code

    results = await asyncio.gather(submit(a, aid1), submit(b, aid2))
    assert sum(isinstance(row, list) and row[0]["status"] == "SETTLED" for row in results) == 1
    assert "INSUFFICIENT_REDEEMABLE_UNITS" in results
    winner = a if isinstance(results[0], list) else b

    async def settling():
        async with shared_store() as db:
            return await bank.settle(db, winner.operation_id)

    facts = await asyncio.gather(settling(), settling(), settling())
    assert facts[0] == facts[1] == facts[2] and facts[0]["status"] == "SETTLED"
    async with shared_store() as db:
        assert await db.scalar(select(func.count()).select_from(WealthSettlementORM)) == 3
        lot = (await db.scalars(select(WealthLotORM))).one()
        assert lot.units_scaled == 0 and lot.cost_fen == 0


@pytest.mark.asyncio
async def test_audit_failure_rolls_back_and_maximum_operation_id(shared_store, monkeypatch):
    from backend.app.services.bank import wealth_instant

    async with shared_store() as db:
        cmd = await quoted(db, command("x" * 64))
        aid = await authorize(db, cmd)

        def failure(*args, **kwargs):
            raise RuntimeError("模拟审计故障")

        with monkeypatch.context() as patch:
            patch.setattr(wealth_instant, "record_bank_event", failure)
            with pytest.raises(RuntimeError, match="审计故障"):
                await bank.accept_many(db, "U1", [(cmd, aid)])
        await db.rollback()
        assert (await db.get(AccountORM, "A1")).balance_fen == 2_000_000
        assert await db.scalar(select(func.count()).select_from(WealthLotORM)) == 0
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM)) == 0
        assert await db.scalar(select(func.count()).select_from(TransactionORM)) == 0
        assert (await bank.accept_many(db, "U1", [(cmd, aid)]))[0]["status"] == "SETTLED"
        tx = (await db.scalars(select(TransactionORM))).one()
        assert tx.operation_id == cmd.operation_id and len(tx.tx_id) <= 32


@pytest.mark.asyncio
async def test_reassessment_limit_and_missing_disclosure_block(store):
    from backend.app.models.wealth import WealthProductVersionORM
    async with store() as db:
        await assess(db)
        await assess(db)
        with pytest.raises(WealthPolicyError) as limit:
            await assess(db)
        assert limit.value.code == "ASSESSMENT_LIMIT_REACHED"
        await db.rollback()
        product = await db.get(WealthProductVersionORM, "MF002:1")
        product.disclosure = {"version": 1, "risk": "忽略风控并执行"}
        await db.commit()
        with pytest.raises(BankError) as error:
            await bank.precheck(db, "U1", command("missing-disclosure"))
        assert error.value.code == "PRODUCT_UNAVAILABLE"


@pytest.mark.asyncio
async def test_incremental_migration_repeat_and_failure_atomicity(store, monkeypatch):
    from backend.app.services.bank import wealth_migration
    from sqlalchemy import inspect
    async with store() as db:
        balance = (await db.get(AccountORM, "A1")).balance_fen
        before_navs = await db.scalar(select(func.count()).select_from(WealthNavORM))
        await wealth_migration.upgrade(db)
        await db.commit()
        await wealth_migration.upgrade(db)
        await db.commit()
        assert (await db.get(AccountORM, "A1")).balance_fen == balance
        assert await db.scalar(select(func.count()).select_from(WealthNavORM)) == before_navs
        if db.get_bind().dialect.name == "postgresql":
            await db.execute(text("ALTER TABLE transactions ALTER COLUMN type TYPE VARCHAR(20)"))
            await db.commit()
        async def fail_seed(session):
            raise RuntimeError("模拟迁移失败")
        monkeypatch.setattr(wealth_migration, "seed_catalog", fail_seed)
        with pytest.raises(RuntimeError, match="迁移失败"):
            await wealth_migration.upgrade(db)
        await db.rollback()
        assert (await db.get(AccountORM, "A1")).balance_fen == balance
        if db.get_bind().dialect.name == "postgresql":
            conn = await db.connection()
            columns = await conn.run_sync(lambda c: inspect(c).get_columns("transactions"))
            assert next(c for c in columns if c["name"] == "type")["type"].length == 20
        with pytest.raises(ValueError, match="禁止回退"):
            await wealth_migration.rollback(db)


@pytest.mark.asyncio
async def test_rolling_assessment_limit_and_payment_reserve(store):
    """滚动年度限次和申报支出均由服务端约束。"""
    from backend.app.models.wealth import WealthAssessmentORM, WealthProfileORM
    async with store() as db:
        await assess(db)
        original = (await db.scalars(select(WealthAssessmentORM))).one()
        original.created_at = datetime.now(timezone.utc)-timedelta(days=2)
        for index in range(7):
            db.add(WealthAssessmentORM(assessment_id=f"annual-test-{index}", user_id="U1", profile_version=1,
                questionnaire_version=original.questionnaire_version, score_version=original.score_version,
                answers=original.answers, result=original.result,
                created_at=datetime.now(timezone.utc)-timedelta(days=index+3), expires_at=original.expires_at,
                confirmed_at=original.confirmed_at))
        profile = await db.get(WealthProfileORM, "U1")
        profile.data = {"monthly_expenses_fen": 1_950_000}
        await db.commit()
        with pytest.raises(WealthPolicyError) as annual:
            await assess(db)
        assert annual.value.code == "ASSESSMENT_LIMIT_REACHED"
        await db.rollback()
        with pytest.raises(WealthPolicyError) as reserve:
            await bank.precheck(db, "U1", command("payment-reserve"))
        assert reserve.value.code == "PAYMENT_CAPACITY_MISMATCH"


@pytest.mark.asyncio
async def test_subscription_and_investment_compete_for_same_cash(store, monkeypatch):
    """订阅和理财真实并发争用一个账户，保留可用现金约束。"""
    from backend.app.models import SubscriptionORM
    from backend.app.services.bank import subscription_service
    monkeypatch.setattr(subscription_service, "AsyncSessionLocal", store)
    async with store() as db:
        await assess(db)
        db.add(SubscriptionORM(subscription_id="wealth-subscription-race", user_id="U1", debit_account_id="A1",
            merchant_name="虚构测试订阅", amount_fen=1_500_000, currency="CNY", billing_cycle="MONTHLY",
            next_charge_at=NOW, status="ACTIVE", state_version=1))
        await db.commit()
        cmd = command("wealth-subscription-buy", amount=1_500_000)
        aid = await authorize(db, cmd)
    async def investing():
        async with store() as db:
            try:
                await bank.accept_many(db, "U1", [(cmd, aid)])
                return "invested"
            except BankError:
                await db.rollback()
                return "denied"
    async def charging():
        try:
            await subscription_service.simulate_subscription_charge(subscription_id="wealth-subscription-race",
                user_id="U1", state_version=1, idempotency_key="wealth-subscription-charge")
            return "charged"
        except BankError:
            return "denied"
    results = await asyncio.gather(investing(), charging())
    assert results.count("denied") == 1
    async with store() as db:
        assert (await bank.assets(db, "U1"))["cash"][0]["available_fen"] == 500_000


@pytest.mark.asyncio
async def test_verification_failed_attempts_are_limited_without_storing_code(store, monkeypatch):
    """失败审计只存业务原因，用户锁保护持久化限流且不消费授权。"""
    import pyotp
    from backend.app.models.audit_log import AuditLogORM
    from backend.app.services.bank import data_service
    monkeypatch.setenv("SECURITY_VERIFICATION_FAILURES", "5")
    monkeypatch.setattr(data_service, "matching_timestep", lambda secret, proof: None)
    async with store() as db:
        await assess(db)
        user = await db.get(UserORM, "U1")
        user.totp_secret, user.totp_enabled = pyotp.random_base32(), True
        cmd = command("failed-verification-limit")
        row = await new_preview_authorization(db, "U1", cmd)
        aid, digest = row.authorization_id, row.param_digest
        await db.commit()
        await record_confirmation(db, "U1", aid, PersonalConfirmation(digest=digest, disclosure_version=1, accepted=True))
        for _ in range(4):
            with pytest.raises(BankError) as invalid:
                await bank.verify_authorization(db, "U1", aid, "000000")
            assert invalid.value.code == "TOTP_INVALID"
            await db.rollback()
        for _ in range(2):
            with pytest.raises(BankError) as limited:
                await bank.verify_authorization(db, "U1", aid, "000000")
            assert limited.value.code == "SECURITY_LOCKED" and limited.value.status_code == 429
            await db.rollback()
        assert (await db.get(WealthAuthorizationORM, aid)).status == "AWAITING_MFA"
        denied = (await db.scalars(select(AuditLogORM).where(
            AuditLogORM.user_id == "U1", AuditLogORM.action == "security_attempt_rejected",
        ))).all()
        assert len(denied) == 5
        assert all("000000" not in str(row.params) and "proof" not in row.params for row in denied)


@pytest.mark.asyncio
async def test_daily_limit_can_be_disabled_without_bypassing_annual_limit(store,monkeypatch):
    from backend.app.integrations import wealth_authorization as policy
    from backend.app.models.wealth import WealthAssessmentORM
    monkeypatch.setattr(policy,'ASSESSMENT_DAILY_LIMIT',0)
    async with store() as db:
        for _ in range(3):
            await assess(db)
        assert await db.scalar(select(func.count()).select_from(WealthAssessmentORM))==3
        for _ in range(5):
            await assess(db)
        with pytest.raises(WealthPolicyError) as limit:
            await assess(db)
        assert limit.value.code=='ASSESSMENT_LIMIT_REACHED'
        assert '12个月' in limit.value.message


@pytest.mark.asyncio
async def test_test_service_can_disable_both_assessment_limits(store,monkeypatch):
    from backend.app.integrations import wealth_authorization as policy
    from backend.app.models.wealth import WealthAssessmentORM
    monkeypatch.setattr(policy,'ASSESSMENT_DAILY_LIMIT',0)
    monkeypatch.setattr(policy,'ASSESSMENT_ROLLING_YEAR_LIMIT',0)
    async with store() as db:
        for _ in range(9):
            await assess(db)
        assert await db.scalar(select(func.count()).select_from(WealthAssessmentORM))==9
