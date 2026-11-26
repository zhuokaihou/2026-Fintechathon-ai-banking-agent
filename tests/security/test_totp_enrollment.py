"""Verify that enrollment and MFA protect the active authenticator."""

import asyncio

import pyotp
import pytest

from backend.app.models import UserORM
from backend.app.security import totp
from backend.app.services.bank import BankError, data_service
from tests.integration.test_bank_readiness import bank_store


TEST_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


@pytest.mark.asyncio
@pytest.mark.parametrize("clock_drift", [-1, 0, 1])
async def test_enrollment_consumes_matched_step_and_preserves_active_authenticator(
    bank_store, monkeypatch, clock_drift,
):
    _, sessions = bank_store
    monkeypatch.setattr(data_service, "AsyncSessionLocal", sessions)
    current = 60_000_000
    monkeypatch.setattr(totp, "current_timestep", lambda: current)
    monkeypatch.setattr(data_service, "generate_secret", lambda: TEST_SECRET)

    enrollment = await data_service.begin_totp_enrollment("U1")
    authenticator = pyotp.TOTP(enrollment["secret"], interval=totp.TIME_STEP)
    matched = current + clock_drift
    assert await data_service.confirm_totp_enrollment(
        "U1", authenticator.generate_otp(matched),
    ) == {"enabled": True}

    with pytest.raises(BankError) as enroll_error:
        await data_service.begin_totp_enrollment("U1")
    assert enroll_error.value.code == "TOTP_ALREADY_ENROLLED"
    assert enroll_error.value.status_code == 409
    with pytest.raises(BankError) as confirm_error:
        await data_service.confirm_totp_enrollment("U1", authenticator.generate_otp(current))
    assert confirm_error.value.code == "TOTP_ALREADY_ENROLLED"

    async with sessions() as session:
        user = await session.get(UserORM, "U1")
        assert user.totp_enabled
        assert user.totp_secret == enrollment["secret"]
        assert user.totp_last_timestep == matched

    current += 2
    async with sessions() as session:
        await data_service.verify_totp_for_operation(session, "U1", authenticator.generate_otp(current))
        await session.commit()
    async with sessions() as session:
        user = await session.get(UserORM, "U1")
        assert user.totp_last_timestep == current


@pytest.mark.asyncio
async def test_postgres_consumes_one_code_once_across_transactions(bank_store, monkeypatch):
    engine, sessions = bank_store
    if engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL row locks")
    current = 60_000_000
    monkeypatch.setattr(totp, "current_timestep", lambda: current)
    async with sessions() as session:
        user = await session.get(UserORM, "U1")
        user.totp_secret = TEST_SECRET
        user.totp_enabled = True
        await session.commit()
    code = pyotp.TOTP(TEST_SECRET).generate_otp(current)

    async def verify():
        async with sessions() as session:
            try:
                await data_service.verify_totp_for_operation(session, "U1", code)
                await session.commit()
            except BankError as error:
                return error.code
            return "accepted"

    assert sorted(await asyncio.gather(verify(), verify())) == ["TOTP_REPLAY", "accepted"]
