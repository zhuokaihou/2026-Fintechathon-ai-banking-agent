"""In-process schedulers for due bank operations."""
from ..audit.spans import audited

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ...domain import TaskPhase
from ...integrations.bank_api import BankApi
from ...models.workflow import TransferPlanORM, TransferTaskORM
from ...models.subscription import SubscriptionORM
from .task_service import (
    EXPIRABLE_PHASES, SCHEDULE_EXPIRED_RELEASE_PENDING, TaskError, accept_task, expire_scheduled_task,
    release_expired_schedule_hold,
)
from ..bank.subscription_service import ACTIVE, simulate_subscription_charge
from ..bank.transfer_service import BankError
from ...domain.time import as_utc
import hashlib

logger = logging.getLogger(__name__)

# 重试也不可能成功的错误：到期即结束任务并退回锁定资金，不再每轮重试。
UNRECOVERABLE_TASK_ERRORS = {"OPERATION_MISSING"}
RETRY_BASE_SECONDS = 2.0
RETRY_MAX_SECONDS = 300.0


@dataclass
class RetryState:
    """调度循环内存中的单个任务退避状态；进程重启后从头计。"""
    failures: int
    next_attempt_at: datetime
    code: str


def _record_retry(retry_state: dict[str, RetryState] | None, task_id: str, code: str,
                  now: datetime) -> bool:
    """登记一次失败并计算下次重试时间；返回是否需要记录日志（首次或错误码变化）。"""
    if retry_state is None:
        return True
    previous = retry_state.get(task_id)
    failures = previous.failures + 1 if previous else 1
    delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * 2 ** (failures - 1))
    retry_state[task_id] = RetryState(failures, now + timedelta(seconds=delay), code)
    return previous is None or previous.code != code


def _scheduled_time(plan: TransferPlanORM) -> datetime | None:
    raw_value = plan.params.get("scheduled_at")
    if not raw_value:
        return None
    try:
        value = datetime.fromisoformat(raw_value)
    except (TypeError, ValueError):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


@audited("transfer", skip_empty=True)
async def execute_due_scheduled_transfers(
    db: AsyncSession,
    bank: BankApi,
    *,
    now: datetime | None = None,
    retry_state: dict[str, RetryState] | None = None,
) -> int:
    """Execute due tasks through the existing acceptance and bank pipeline.

    retry_state 由调度循环持有：执行失败的任务按指数退避重试，同一错误只记一次日志；
    不可恢复的错误直接结束任务。不传时每轮都重试（单次调用与测试场景）。
    """
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    executed = 0

    task_ids = (
        await db.execute(
            select(TransferTaskORM.task_id).where(
                TransferTaskORM.phase == TaskPhase.WAITING_EXECUTION,
                TransferTaskORM.cancel_requested.is_(False),
            )
        )
    ).scalars().all()
    if retry_state is not None:
        for stale in set(retry_state) - set(task_ids):
            del retry_state[stale]

    for task_id in task_ids:
        backoff = retry_state.get(task_id) if retry_state is not None else None
        if backoff is not None and backoff.next_attempt_at > current_time:
            continue
        # A denied task rolls back its session. Load each subsequent task afresh
        # rather than implicitly reading expired ORM objects after that rollback.
        task = await db.get(TransferTaskORM, task_id, populate_existing=True)
        if task is None or task.phase != TaskPhase.WAITING_EXECUTION or task.cancel_requested:
            continue
        plan = (
            await db.execute(
                select(TransferPlanORM).where(
                    TransferPlanORM.task_id == task.task_id,
                    TransferPlanORM.plan_version == task.current_plan_version,
                    TransferPlanORM.is_current.is_(True),
                )
            )
        ).scalar_one_or_none()
        if task.error_code in {"SECURITY_LOCKED", "SECURITY_RECONFIRM_REQUIRED"}:
            continue
        execute_at = _scheduled_time(plan) if plan else None
        if execute_at is None or execute_at > current_time:
            continue

        try:
            await accept_task(
                db,
                bank,
                task_id=task.task_id,
                user_id=task.user_id,
                request_id=f"scheduled-{task.task_id}",
                state_version=task.state_version,
                execution_time=current_time,
            )
            executed += 1
            if retry_state is not None:
                retry_state.pop(task_id, None)
        except TaskError as error:
            await db.rollback()
            if error.code in {"SECURITY_LOCKED", "SECURITY_RECONFIRM_REQUIRED"}:
                blocked = await db.get(TransferTaskORM, task_id)
                blocked.error_code = error.code
                await db.commit()
            elif error.code in UNRECOVERABLE_TASK_ERRORS and await _end_unrecoverable(
                    db, bank, task_id, error.code, current_time):
                continue
            if _record_retry(retry_state, task_id, error.code, current_time):
                logger.warning(
                    "Scheduled transfer %s was not executed: %s (%s)",
                    task_id,
                    error.message,
                    error.code,
                )
        except Exception as error:
            await db.rollback()
            if _record_retry(retry_state, task_id, type(error).__name__, current_time):
                logger.exception("Scheduled transfer %s failed unexpectedly", task_id)

    return executed


async def _end_unrecoverable(db: AsyncSession, bank: BankApi, task_id: str, code: str,
                             now: datetime) -> bool:
    """结束重试也无法执行的到期任务（作废授权、退回锁定资金）；结束失败时交回退避重试。"""
    try:
        ended = await expire_scheduled_task(db, bank, task_id=task_id, now=now,
                                            grace=timedelta(0), reason=code)
    except Exception:
        await db.rollback()
        logger.exception("Scheduled transfer %s could not be ended after %s", task_id, code)
        return False
    if ended:
        logger.warning("Scheduled transfer %s cannot be executed (%s); ended as failed and released its hold",
                       task_id, code)
    return ended


async def expire_overdue_scheduled_transfers(
    db: AsyncSession,
    bank: BankApi,
    *,
    now: datetime | None = None,
) -> int:
    """预定时间过后宽限期内仍未执行的定时转账标记为过期并退回锁定资金；重试上次未退回成功的锁定。"""
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    expired = 0
    task_ids = (await db.execute(select(TransferTaskORM.task_id).where(
        TransferTaskORM.phase.in_(EXPIRABLE_PHASES)))).scalars().all()
    for task_id in task_ids:
        try:
            expired += await expire_scheduled_task(db, bank, task_id=task_id, now=current_time)
        except Exception:
            await db.rollback()
            logger.exception("Scheduled transfer %s expiry failed", task_id)
    pending = (await db.execute(select(TransferTaskORM).where(
        TransferTaskORM.phase == TaskPhase.FINISHED,
        TransferTaskORM.error_code == SCHEDULE_EXPIRED_RELEASE_PENDING))).scalars().all()
    for task in pending:
        try:
            await release_expired_schedule_hold(db, bank, task)
        except Exception:
            await db.rollback()
            logger.exception("Scheduled transfer %s hold release failed", task.task_id)
    return expired


async def scheduled_transfer_loop(
    session_factory: async_sessionmaker[AsyncSession],
    bank: BankApi,
    *,
    interval_seconds: float = 2.0,
    expiry_interval_seconds: float = 60.0,
) -> None:
    """Scan due transfers while the FastAPI process is running; one failed scan never stops the loop."""
    loop = asyncio.get_running_loop()
    next_expiry = 0.0
    retry_state: dict[str, RetryState] = {}
    while True:
        try:
            async with session_factory() as db:
                await execute_due_scheduled_transfers(db, bank, retry_state=retry_state)
                if loop.time() >= next_expiry:
                    next_expiry = loop.time() + expiry_interval_seconds
                    await expire_overdue_scheduled_transfers(db, bank)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled transfer scan failed; retrying next round")
        await asyncio.sleep(interval_seconds)


def _subscription_cycle_key(subscription_id: str, due_at: datetime) -> str:
    digest = hashlib.sha256(f"{subscription_id}:{due_at.isoformat()}".encode()).hexdigest()[:40]
    return f"subscription-renewal-{digest}"


async def execute_due_subscription_charges(
    db: AsyncSession, *, now: datetime | None = None,
    reported_failures: set[tuple[str, int, str]] | None = None,
) -> int:
    """Charge each due monthly cycle through the bank's locked, idempotent path."""
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    due = (await db.execute(select(SubscriptionORM.subscription_id, SubscriptionORM.user_id,
                                   SubscriptionORM.state_version, SubscriptionORM.next_charge_at).where(
        SubscriptionORM.status == ACTIVE,
        SubscriptionORM.billing_cycle == "MONTHLY",
        SubscriptionORM.next_charge_at <= current_time,
    ).order_by(SubscriptionORM.next_charge_at, SubscriptionORM.subscription_id).limit(1000))).all()
    charged = 0
    for subscription_id, user_id, version, raw_due_at in due:
        due_at = as_utc(raw_due_at, legacy_utc=True)
        try:
            result = await simulate_subscription_charge(
                subscription_id=subscription_id, user_id=user_id, state_version=version,
                idempotency_key=_subscription_cycle_key(subscription_id, due_at),
                due_only=True, execution_time=current_time)
            charged += not result["duplicate"]
        except BankError as error:
            if error.code not in {"STALE_STATE_VERSION", "SUBSCRIPTION_NOT_ACTIVE", "SUBSCRIPTION_NOT_DUE"}:
                failure = (subscription_id, version, error.code)
                if reported_failures is None or failure not in reported_failures:
                    logger.warning("Subscription renewal %s was not charged: %s", subscription_id, error.code)
                    if reported_failures is not None:
                        reported_failures.add(failure)
        except Exception:
            logger.exception("Subscription renewal %s failed unexpectedly", subscription_id)
    return charged


async def subscription_charge_loop(session_factory: async_sessionmaker[AsyncSession], *, interval_seconds: float = 15.0) -> None:
    reported_failures: set[tuple[str, int, str]] = set()
    while True:
        try:
            async with session_factory() as db:
                await execute_due_subscription_charges(db, reported_failures=reported_failures)
        except Exception:
            logger.exception("Subscription renewal scan failed")
        await asyncio.sleep(interval_seconds)
