"""Transfer form recipients are resolved by the bank at submission time and return its reason."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.main import app
from backend.app.middleware.auth import get_current_user
from backend.app.services.bank import contacts
from backend.app.services.bank.transfer_cards import transfer_card_number
from tests.integration.test_task_transfer_flow import db


@pytest.mark.asyncio
async def test_recipient_resolution_returns_bank_reason_for_wrong_name(db, monkeypatch):
    from backend.app.services.bank import data_service
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    monkeypatch.setattr(contacts, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(data_service, "AsyncSessionLocal", sessions)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "U1"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            wrong = await client.post("/api/v1/users/recipients/resolve", json={
                "name": "张三", "mode": "card", "number": transfer_card_number("A2"),
            })
            assert wrong.status_code == 409
            assert wrong.json()["detail"]["code"] == "RECIPIENT_MISMATCH"
            right = await client.post("/api/v1/users/recipients/resolve", json={
                "name": "李四", "mode": "phone", "number": "13900000002",
            })
            assert right.status_code == 200
            assert right.json()["account_id"] == "A2"
            missing_phone = await client.post("/api/v1/users/recipients/resolve", json={
                "name": "李四", "mode": "phone", "number": "",
            })
            assert missing_phone.status_code == 422
            assert missing_phone.json()["detail"]["message"] == "请输入完整手机号"
    finally:
        app.dependency_overrides.clear()
