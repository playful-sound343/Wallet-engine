import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from celery import Celery
import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.models import OutboxEvent, OutboxStatus
from app.services.reconciliation import reconcile
from app.webhooks import sign_webhook

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
settings = get_settings()
celery_app = Celery("wallet-worker", broker=settings.celery_broker_url)
celery_app.conf.beat_schedule = {
    "poll-transfer-outbox": {
        "task": "app.worker.process_outbox",
        "schedule": settings.outbox_poll_seconds,
        # drop ticks that queue up while workers are busy instead of piling them up
        "options": {"expires": settings.outbox_poll_seconds},
    },
    "reconcile-ledger": {
        "task": "app.worker.reconcile_ledger",
        "schedule": settings.reconcile_interval_seconds,
        "options": {"expires": settings.reconcile_interval_seconds},
    },
}

LEASE = timedelta(minutes=5)


@asynccontextmanager
async def _task_sessions():
    # Celery runs each synchronous task through ``asyncio.run`` (fresh event loop), so use a
    # task-owned, unpooled engine to keep every connection on the loop that created it.
    worker_engine = create_async_engine(settings.database_url, pool_pre_ping=True, poolclass=NullPool)
    try:
        yield async_sessionmaker(worker_engine, expire_on_commit=False, class_=AsyncSession)
    finally:
        await worker_engine.dispose()


async def _dispatch_pending() -> int:
    max_attempts = settings.outbox_max_attempts
    processed = 0
    async with _task_sessions() as worker_sessions:
        while processed < 100:
            async with worker_sessions() as session:
                async with session.begin():
                    now = datetime.now(timezone.utc)
                    event = (await session.execute(
                        select(OutboxEvent)
                        .where(
                            or_(
                                OutboxEvent.status.in_([OutboxStatus.PENDING, OutboxStatus.PROCESSING]),
                                and_(OutboxEvent.status == OutboxStatus.FAILED, OutboxEvent.attempts < max_attempts),
                            ),
                            OutboxEvent.available_at <= now,
                        )
                        .order_by(OutboxEvent.created_at)
                        .with_for_update(skip_locked=True)
                        .limit(1)
                    )).scalar_one_or_none()
                    if event is None:
                        return processed
                    if event.attempts >= max_attempts:  # lease expired repeatedly: park it as dead
                        event.status = OutboxStatus.FAILED
                        event.last_error = event.last_error or "exceeded max delivery attempts"
                        continue
                    event.status = OutboxStatus.PROCESSING
                    event.attempts += 1
                    event.available_at = now + LEASE  # lease: another worker may retry if we crash
                    event_id, event_type, payload, attempts = event.id, event.event_type, event.payload, event.attempts
            try:
                await deliver_event(event_id, event_type, payload)
            except Exception as exc:
                logger.exception("outbox delivery failed id=%s attempt=%s", event_id, attempts)
                delay = min(300, 2 ** min(attempts, 8))
                values = {"status": OutboxStatus.FAILED, "available_at": datetime.now(timezone.utc) + timedelta(seconds=delay), "last_error": str(exc)[:2000]}
            else:
                values = {"status": OutboxStatus.DISPATCHED, "dispatched_at": datetime.now(timezone.utc), "last_error": None}
            async with worker_sessions() as session:
                await session.execute(update(OutboxEvent).where(OutboxEvent.id == event_id).values(**values))
                await session.commit()
            processed += 1
        return processed


async def _reconcile() -> bool:
    async with _task_sessions() as worker_sessions, worker_sessions() as session:
        report = await reconcile(session)
    if report.ok:
        logger.info("ledger reconciliation ok")
    else:
        logger.error("ledger reconciliation FAILED balance_drift=%s unbalanced_transactions=%s",
                     report.balance_drift, report.unbalanced_transactions)
    return report.ok


async def deliver_event(event_id, event_type: str, payload: dict) -> None:
    """Deliver an outbox event (at-least-once) to an HTTP webhook with a timestamped HMAC signature.

    Receivers must de-duplicate on X-Webhook-Id.
    """
    if not settings.webhook_url:
        if settings.is_production:
            raise RuntimeError("WEBHOOK_URL is not configured")
        logger.warning("WEBHOOK_URL is not configured; event id=%s was acknowledged locally", event_id)
        return
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Id": str(event_id),
        "X-Webhook-Type": event_type,
        "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature": sign_webhook(settings.webhook_signing_secret, timestamp, body),
    }
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(settings.webhook_url, content=body, headers=headers)
        response.raise_for_status()


@celery_app.task(name="app.worker.process_outbox")
def process_outbox() -> int:
    return asyncio.run(_dispatch_pending())


@celery_app.task(name="app.worker.reconcile_ledger")
def reconcile_ledger() -> bool:
    return asyncio.run(_reconcile())
