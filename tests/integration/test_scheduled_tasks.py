"""Unified scheduled-task list and owner-scoped custom dispatch."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.database.connection import get_db
from backend.app.middleware.auth import get_current_user
from backend.app.models import Base, UserORM
from backend.app.models.scheduled_task import ScheduledTaskORM
from backend.app.models.workflow import TransferPlanORM, TransferTaskORM
from backend.app.routers.scheduled_tasks import router
from tests.integration.test_task_transfer_flow import db


@pytest.mark.asyncio
async def test_scheduled_tasks_list_transfer_create_custom_and_start_once(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scheduled-tasks.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    async with sessions() as db:
        db.add(UserORM(user_id="U1", name="张三", phone="13800000001", id_card="demo", password_hash="hash", status="active"))
        db.add(TransferTaskORM(task_id="TASK-SCHEDULED", user_id="U1", phase="WAITING_EXECUTION",
                               outcome="NONE", state_version=1, current_plan_version=1))
        db.add(TransferPlanORM(plan_id="PLAN-SCHEDULED", task_id="TASK-SCHEDULED", plan_version=1,
                               is_current=True, params={"scheduled_at": future.isoformat(),
                                                        "recipient_name": "李四", "amount_fen": 2500}))
        await db.commit()
    app = FastAPI()
    app.include_router(router)
    async def db_override():
        async with sessions() as db:
            yield db
    owner = {"user_id": "U1"}
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_current_user] = lambda: owner
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listed = (await client.get("/api/v1/scheduled-tasks")).json()["items"]
        assert len(listed) == 1
        assert listed[0]["task_type"] == "transfer"
        assert "李四" in listed[0]["description"]
        assert listed[0]["can_start"] is False
        assert listed[0]["completed"] is False
        created = (await client.post("/api/v1/scheduled-tasks", json={
            "description": " 查询本月支出并制定预算 ", "scheduled_at": future.isoformat()}))
        assert created.status_code == 201
        task = created.json()
        assert task["description"] == "查询本月支出并制定预算"
        assert task["status"] == "SCHEDULED" and not task["can_start"]
        assert (await client.post(f"/api/v1/scheduled-tasks/{task['task_id']}/start")).status_code == 409
        async with sessions() as db:
            stored = await db.get(ScheduledTaskORM, task["task_id"])
            assert "查询本月支出" not in stored.description_ciphertext
        assert (await client.post("/api/v1/scheduled-tasks", json={
            "description": "无效时区", "scheduled_at": future.replace(tzinfo=None).isoformat()})).status_code == 422
        assert (await client.post("/api/v1/scheduled-tasks", json={
            "description": "过去的时间", "scheduled_at": (datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()})).status_code == 422
        owner["user_id"] = "U2"
        assert (await client.get("/api/v1/scheduled-tasks")).json()["items"] == []
        assert (await client.post(f"/api/v1/scheduled-tasks/{task['task_id']}/start")).status_code == 404
        owner["user_id"] = "U1"
        async with sessions() as db:
            row = await db.get(ScheduledTaskORM, task["task_id"])
            row.scheduled_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
        ready = (await client.get("/api/v1/scheduled-tasks")).json()["items"]
        assert next(item for item in ready if item["task_id"] == task["task_id"])["can_start"]
        started = (await client.post(f"/api/v1/scheduled-tasks/{task['task_id']}/start")).json()
        repeated = (await client.post(f"/api/v1/scheduled-tasks/{task['task_id']}/start")).json()
        assert started["status"] == repeated["status"] == "STARTED"
        assert started["dispatch_request_id"] == repeated["dispatch_request_id"]
        assert started["started_at"] is not None
        assert started["completed"] is True
        later = (await client.post("/api/v1/scheduled-tasks", json={
            "description": "稍后处理", "scheduled_at": (future + timedelta(minutes=5)).isoformat()})).json()
        async with sessions() as db:
            db.add(TransferTaskORM(task_id="TASK-FINISHED", user_id="U1", phase="FINISHED",
                                   outcome="SUCCEEDED", state_version=1, current_plan_version=1))
            db.add(TransferPlanORM(plan_id="PLAN-FINISHED", task_id="TASK-FINISHED", plan_version=1,
                                   is_current=True, params={"scheduled_at": (future - timedelta(minutes=5)).isoformat(),
                                                            "recipient_name": "王五", "amount_fen": 1000}))
            await db.commit()
        grouped = (await client.get("/api/v1/scheduled-tasks")).json()["items"]
        assert [item["task_id"] for item in grouped] == ["TASK-SCHEDULED", later["task_id"],
                                                       task["task_id"], "TASK-FINISHED"]
        assert [item["completed"] for item in grouped] == [False, False, True, True]
    await engine.dispose()


@pytest.mark.asyncio
async def test_manual_create_retry_reads_original_task_and_hold_after_due(db, monkeypatch):
    from backend.app.services import scheduled_tasks
    from backend.app.services.bank.available_funds import held_cash

    now = datetime.now(timezone.utc)
    due = now + timedelta(minutes=2)
    clock = now

    class TestClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz) if tz else clock.replace(tzinfo=None)

    monkeypatch.setattr(scheduled_tasks, "datetime", TestClock)
    app = FastAPI()
    app.include_router(router)

    async def test_session():
        yield db

    app.dependency_overrides[get_db] = test_session
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "U1"}
    payload = {
        "description": "核对一次任务资金",
        "scheduled_at": due.isoformat(),
        "lock_amount": "6.78",
        "lock_account_id": "A1",
        "request_id": str(uuid4()),
    }
    path = "/api/v1/scheduled-tasks"
    before = await held_cash(db, "A1")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(path, json=payload)
        assert created.status_code == 201, created.text
        task = created.json()
        assert task["status"] == "SCHEDULED"
        assert await held_cash(db, "A1") == before + 678

        clock = due + timedelta(seconds=1)
        recovered = await client.post(path, json=payload)
        assert recovered.status_code == 201, recovered.text
        assert recovered.json()["task_id"] == task["task_id"]
        assert recovered.json()["status"] == "READY"
        assert await held_cash(db, "A1") == before + 678

        conflict = await client.post(path, json={**payload, "lock_amount": "7.00"})
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "SCHEDULE_REQUEST_CONFLICT"
        assert await held_cash(db, "A1") == before + 678
        assert len((await client.get(path)).json()["items"]) == 1

        cancelled = await client.post(f"{path}/{task['task_id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["lock"]["returned_fen"] == 678
        status = (await client.post(path, json=payload)).json()
        assert status["status"] == "CANCELLED"
        assert status["task_id"] == task["task_id"]
        assert await held_cash(db, "A1") == before


@pytest.mark.asyncio
async def test_custom_task_locks_cash_spent_only_by_its_conversation_and_returns_rest(db):
    """自定义任务可锁定活期资金；开始后只有该任务对话里的付款能用，结束后剩余退回。"""
    from tests.integration.test_task_transfer_flow import InProcessBankApi
    from backend.app.models import AccountORM
    from backend.app.services.ai.scheduled_funding import fund_transfer_task, validate_dispatch_session
    from backend.app.services.bank.available_funds import available_cash, held_cash
    from backend.app.services.orchestration import accept_task, confirm_task, create_transfer_task
    (await db.get(AccountORM, "A1")).balance_fen = 100000
    await db.commit()
    app = FastAPI()
    app.include_router(router)
    async def use_db():
        yield db
    app.dependency_overrides[get_db] = use_db
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "U1"}
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    bank = InProcessBankApi(db)
    task_session_id = None

    async def prepare_payment(suffix, amount=500.0, *, task_funding=False):
        task = await create_transfer_task(db, bank, user_id="U1", request_id=f"fund-create-{suffix}",
                                          operation_id=f"fund-operation-{suffix}", from_account="A1",
                                          to_account="A2", amount=amount)
        if task_funding:
            await fund_transfer_task(db, "U1", task_session_id, task["task_id"])
            await db.commit()
        return await confirm_task(db, task_id=task["task_id"], user_id="U1", request_id=f"fund-confirm-{suffix}",
                                  state_version=task["state_version"], plan_version=task["plan_version"], bank=bank)

    async def pay(ready, suffix):
        return await accept_task(db, bank, task_id=ready["task_id"], user_id="U1",
                                 request_id=f"fund-accept-{suffix}", state_version=ready["state_version"])

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/v1/scheduled-tasks", json={
            "description": "给李四转500元", "scheduled_at": future.isoformat(),
            "lock_amount": "600", "lock_account_id": "A1"})
        assert created.status_code == 201, created.text
        task = created.json()
        assert task["lock"]["amount_fen"] == 60000 and task["lock"]["remaining_fen"] == 60000
        assert await held_cash(db, "A1") == 60000
        short = await client.post("/api/v1/scheduled-tasks", json={
            "description": "再锁一笔", "scheduled_at": future.isoformat(), "lock_amount": "500", "lock_account_id": "A1"})
        assert short.status_code == 409 and short.json()["detail"]["code"] == "INSUFFICIENT_FUNDS"
        assert len((await client.get("/api/v1/scheduled-tasks")).json()["items"]) == 1
        foreign = await client.post("/api/v1/scheduled-tasks", json={
            "description": "锁别人的钱", "scheduled_at": future.isoformat(), "lock_amount": "1", "lock_account_id": "A2"})
        assert foreign.status_code == 404

        # Before starting, locked money cannot be spent even by the task's own conversation.
        assert (await pay(await prepare_payment("before-start"), "before-start"))["outcome"] == "FAILED"
        stored = await db.get(ScheduledTaskORM, task["task_id"])
        stored.scheduled_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
        started = (await client.post(f"/api/v1/scheduled-tasks/{task['task_id']}/start")).json()
        assert started["status"] == "RUNNING" and started["can_finish"] and not started["completed"]
        task_session_id = started["dispatch_session_id"]
        assert started["dispatch_pending"]
        await validate_dispatch_session(db, "U1", started["dispatch_request_id"], task_session_id, started["description"])

        # Free cash is 400; the task's own payment of 500 draws 500 from the lock.
        assert (await pay(await prepare_payment("in-task", task_funding=True), "in-task"))["outcome"] == "SUCCEEDED"
        account = await db.get(AccountORM, "A1", populate_existing=True)
        assert account.balance_fen == 50000 and await held_cash(db, "A1") == 10000
        # A payment outside the task still cannot touch the remaining lock.
        assert (await pay(await prepare_payment("outside"), "outside"))["outcome"] == "FAILED"

        over_budget = await prepare_payment("over-budget", 120, task_funding=True)
        assert (await pay(over_budget, "over-budget"))["operation"]["failure_code"] == "SCHEDULED_BUDGET_EXCEEDED"
        ready_before_finish = await prepare_payment("after-finish", 50, task_funding=True)

        finished = (await client.post(f"/api/v1/scheduled-tasks/{task['task_id']}/finish")).json()
        assert finished["status"] == "FINISHED" and finished["completed"]
        assert finished["lock"]["used_fen"] == 50000 and finished["lock"]["returned_fen"] == 10000
        assert await held_cash(db, "A1") == 0
        assert await available_cash(db, "A1", account.balance_fen) == 50000
        assert (await pay(ready_before_finish, "after-finish"))["operation"]["failure_code"] == "SCHEDULED_HOLD_CLOSED"
        assert (await db.get(AccountORM, "A1", populate_existing=True)).balance_fen == 50000
        assert (await client.post(f"/api/v1/scheduled-tasks/{task['task_id']}/cancel")).json()["status"] == "FINISHED"

        # Cancelling before the run returns the whole lock.
        pending = (await client.post("/api/v1/scheduled-tasks", json={
            "description": "备用金", "scheduled_at": future.isoformat(), "lock_amount": "300", "lock_account_id": "A1"})).json()
        assert await held_cash(db, "A1") == 30000
        cancelled = (await client.post(f"/api/v1/scheduled-tasks/{pending['task_id']}/cancel")).json()
        assert cancelled["status"] == "CANCELLED" and cancelled["lock"]["returned_fen"] == 30000
        assert await held_cash(db, "A1") == 0


@pytest.mark.asyncio
async def test_scheduled_tasks_open_separate_conversations_and_resume_without_redispatch(db):
    from backend.app.models.scheduled_task import ScheduledTaskORM
    from backend.app.services import scheduled_tasks
    from backend.app.services.ai.scheduled_funding import running_funding, validate_dispatch_session
    from backend.app.services.bank import nova_conversations
    from backend.app.services.bank.transfer_service import BankError

    now = datetime.now(timezone.utc)
    for task_id in ("SCT-gift", "SCT-travel"):
        await scheduled_tasks.create_custom_task(
            db, user_id="U1", description=task_id, scheduled_at=now + timedelta(minutes=10),
            lock_amount_fen=15000, lock_account_id="A1", task_id=task_id,
        )
        (await db.get(ScheduledTaskORM, task_id)).scheduled_at = now - timedelta(seconds=1)
        await db.commit()

    first = await scheduled_tasks.start_custom_task(db, user_id="U1", task_id="SCT-gift")
    second = await scheduled_tasks.start_custom_task(db, user_id="U1", task_id="SCT-travel")
    assert first["dispatch_session_id"] != second["dispatch_session_id"]
    for view in (first, second):
        key = view["dispatch_session_id"]
        conversation = await nova_conversations.get(db, "U1", key)
        assert conversation["messages"] == []
        assert (await running_funding(db, "U1", key)).task_id == view["task_id"]
        assert await running_funding(db, "U2", key) is None
    with pytest.raises(BankError) as wrong:
        await validate_dispatch_session(db, "U1", first["dispatch_request_id"], second["dispatch_session_id"], first["description"])
    assert wrong.value.code == "SCHEDULED_SESSION_MISMATCH"
    await validate_dispatch_session(db, "U1", first["dispatch_request_id"],
                                    first["dispatch_session_id"], first["description"])
    with pytest.raises(BankError) as changed:
        await validate_dispatch_session(db, "U1", first["dispatch_request_id"],
                                        first["dispatch_session_id"], second["description"])
    assert changed.value.code == "SCHEDULED_DESCRIPTION_MISMATCH"
    await nova_conversations.append_turn(db, "U1", first["dispatch_session_id"],
                                         first["dispatch_request_id"], first["description"], "等待本人选择")
    resumed = await scheduled_tasks.start_custom_task(db, user_id="U1", task_id="SCT-gift")
    assert resumed["dispatch_session_id"] == first["dispatch_session_id"]
    assert resumed["dispatch_pending"] is False


@pytest.mark.asyncio
async def test_nova_creates_scheduled_task_directly_or_opens_prefilled_form(db):
    import json
    from dataclasses import replace
    from backend.app.models import AccountORM
    from backend.app.schemas.nova import PageContext
    from backend.app.services.ai import nova, nova_runtime
    from backend.app.services.ai.nova_tools import ToolContext
    from backend.app.services.ai.nova_session_view import get_session
    from backend.app.services.bank import nova_conversations
    from backend.app.services.bank.available_funds import held_cash
    (await db.get(AccountORM, "A1")).balance_fen = 100000
    await db.commit()
    session_id = (await nova_conversations.create(db, "U1"))["session_id"]
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).astimezone(timezone(timedelta(hours=8)))
    day = tomorrow.date().isoformat()

    def call(payload, request_id, action="create", card_id=None):
        from tests.integration.test_task_transfer_flow import InProcessBankApi
        ctx = ToolContext("U1", db, PageContext(), session_id=session_id, request_id=request_id, original_message="x", bank_api=InProcessBankApi(db))
        args = {"card_type": "scheduled", "action": action, "scheduled": payload}
        if card_id:
            args["card_id"] = card_id
        return nova.execute_tool({"function": {"name": "manage_task_card", "arguments": json.dumps(args)}}, ctx)

    created = await call({"set": {"description": "查询本月支出并帮我制定预算", "run_date": day, "run_time": "09:00",
                                  "lock_amount_fen": 30000}, "submit": True}, "R1")
    from backend.app.services.ai import task_cards
    assert created["card"]["task"] is None
    assert created["submit_error"]["code"] == "USER_CONFIRMATION_REQUIRED"
    assert await held_cash(db, "A1") == 0
    created = await task_cards.user_change(task_cards.CardContext(
        db=db, bank=None, user_id="U1", session_id=session_id, request_id="user-confirm-1", actor="user"),
        "scheduled", created["card_id"], created["card"]["version"], {"submit": True})
    assert created["card"]["task"]["lock"]["amount_fen"] == 30000, created
    assert await held_cash(db, "A1") == 30000

    missing = await call({"set": {"description": "提醒我交房租"}, "submit": True}, "R2")
    assert missing["card"]["task"] is None and missing["card"]["missing_fields"] == ["执行日期", "执行时间"]
    past = await call({"set": {"description": "跑步", "run_date": "2020-01-01", "run_time": "07:00"}, "submit": True}, "R3")
    assert past["card"]["task"] is None and "晚于当前时间" in past["card"]["notice"]
    short = await call({"set": {"description": "买理财", "run_date": day, "run_time": "10:00", "lock_amount_fen": 90000},
                        "submit": True}, "R4")
    assert short["submit_error"]["code"] == "USER_CONFIRMATION_REQUIRED"
    short = await task_cards.user_change(task_cards.CardContext(
        db=db, bank=None, user_id="U1", session_id=session_id, request_id="user-short-1", actor="user"),
        "scheduled", short["card_id"], short["card"]["version"], {"submit": True})
    # 本人确认时核验可用余额；拒绝不创建任务，草稿字段保留。
    assert short["card"]["task"] is None and "余额不足" in short["card"]["notice"]
    assert short["card"]["fields"]["lock_amount_fen"] == 90000 and short["submit_error"]
    assert await held_cash(db, "A1") == 30000
    # 本人在卡上把锁定金额改小后保存：与 NOVA 提交走同一个处理器。
    from backend.app.services.ai import task_cards
    fixed = await task_cards.user_change(task_cards.CardContext(
        db=db, bank=None, user_id="U1", session_id=session_id, request_id="user-fix-1", actor="user"),
        "scheduled", short["card_id"], short["card"]["version"],
        {"set": {"lock_amount_fen": 20000}, "submit": True})
    assert fixed["card"]["task"]["lock"]["amount_fen"] == 20000
    assert await held_cash(db, "A1") == 50000

    listed = await nova.execute_tool({"function": {"name": "list_scheduled_tasks", "arguments": "{}"}},
                                     ToolContext("U1", db, PageContext()))
    task_id = listed["data"]["items"][0]["task_id"]
    shown = await call({"task_id": task_id}, "R5")
    assert shown["card"]["task"]["task_id"] == task_id
    cards = (await get_session(db, "U1", session_id))["scheduled_tasks"]
    assert [bool(card["task"]) for card in cards] == [False, False, True, True]
    assert cards[0]["prefill"] == {"description": "提醒我交房租"}
    assert cards[2]["card"]["fields"]["lock_account_id"] == "A1"
    assert "scheduled" in {skill for skill, *_ in nova_runtime.SKILL_CONTEXTS}
