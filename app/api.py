from decimal import Decimal
import hmac
import json
import logging
import time
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import OAuth2PasswordRequestForm
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, issue_token, password_hash
from app.config import get_settings
from app.db import get_session
from app.models import User, Wallet
from app.redis_client import get_redis
from app.schemas import (
    BalanceResponse, ReconciliationResponse, TokenResponse, TransferCreate, TransferResponse, UserCreate, UserResponse,
    WalletCreate, WalletResponse,
)
from app.services.reconciliation import reconcile
from app.services.transfer import execute_transfer, fund_from_mint
from app.webhooks import sign_webhook

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(response: Response, session: AsyncSession = Depends(get_session)) -> dict[str, str]:
    """Readiness probe: unlike /health, this fails when PostgreSQL or Redis is unreachable."""
    checks = {"database": "ok", "redis": "ok"}
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        checks["database"] = "unavailable"
    try:
        await get_redis().ping()
    except RedisError:
        checks["redis"] = "unavailable"
    if "unavailable" in checks.values():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return checks


@router.post("/auth/token", response_model=TokenResponse)
async def login(form_data: OAuth2PasswordRequestForm = Depends(), session: AsyncSession = Depends(get_session)) -> dict[str, str]:
    return await issue_token(form_data, session)


@router.post("/auth/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(command: UserCreate, session: AsyncSession = Depends(get_session)) -> User:
    if not get_settings().allow_registration:
        raise HTTPException(status_code=404, detail="not found")
    hashed = await run_in_threadpool(password_hash.hash, command.password)
    user = User(username=command.username, password_hash=hashed)
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="username already taken") from None
    return user


@router.post("/wallets", response_model=WalletResponse, status_code=status.HTTP_201_CREATED)
async def create_wallet(command: WalletCreate, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user)) -> Wallet:
    wallet = Wallet(owner_id=user.id, currency=command.currency)
    session.add(wallet)
    await session.commit()
    await session.refresh(wallet)
    return wallet


@router.post("/admin/wallets/{wallet_id}/credit", response_model=BalanceResponse)
async def seed_wallet(
    wallet_id: uuid.UUID,
    amount: Decimal = Query(gt=0, max_digits=20, decimal_places=8),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> BalanceResponse:
    """Demo funding (development, or sandbox mode with a cap): a balanced transfer from the currency's mint wallet."""
    settings = get_settings()
    if settings.is_production and not settings.sandbox_mode:
        raise HTTPException(status_code=404, detail="not found")
    if settings.sandbox_mode and amount > settings.sandbox_max_credit:
        raise HTTPException(status_code=422, detail=f"sandbox credit is capped at {settings.sandbox_max_credit}")
    await fund_from_mint(session, wallet_id, amount, user)
    return await get_balance(wallet_id, session, user)


@router.get("/admin/reconcile", response_model=ReconciliationResponse)
async def reconcile_ledger(session: AsyncSession = Depends(get_session), _user: User = Depends(get_current_user)) -> ReconciliationResponse:
    """Development and sandbox: compare stored balances with the ledger and list unbalanced transactions."""
    settings = get_settings()
    if settings.is_production and not settings.sandbox_mode:
        raise HTTPException(status_code=404, detail="not found")
    report = await reconcile(session)
    return ReconciliationResponse(ok=report.ok, balance_drift=report.balance_drift, unbalanced_transactions=report.unbalanced_transactions)


@router.get("/wallets/{wallet_id}/balance", response_model=BalanceResponse)
async def get_balance(wallet_id: uuid.UUID, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user)) -> BalanceResponse:
    # Select columns, not the ORM object, so a Wallet already in the session's identity map can't serve a stale balance.
    row = (await session.execute(
        select(Wallet.id, Wallet.currency, Wallet.balance).where(Wallet.id == wallet_id, Wallet.owner_id == user.id)
    )).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="wallet not found")
    return BalanceResponse(wallet_id=row.id, currency=row.currency, balance=row.balance)


@router.post("/transfers", response_model=TransferResponse, status_code=status.HTTP_201_CREATED)
async def transfer(
    command: TransferCreate,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=255),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> TransferResponse:
    result, replayed = await execute_transfer(session, command, user, idempotency_key)
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return result


@router.post("/webhooks/dev-receiver", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
async def dev_webhook_receiver(request: Request) -> Response:
    """Local receiver used to prove the worker performs real signed HTTP delivery."""
    settings = get_settings()
    if settings.is_production:
        raise HTTPException(status_code=404, detail="not found")
    body = await request.body()
    timestamp = request.headers.get("X-Webhook-Timestamp", "")
    try:
        fresh = abs(time.time() - int(timestamp)) <= settings.webhook_tolerance_seconds
    except ValueError:
        fresh = False
    expected = sign_webhook(settings.webhook_signing_secret, timestamp, body)
    if not fresh or not hmac.compare_digest(expected, request.headers.get("X-Webhook-Signature", "")):
        raise HTTPException(status_code=401, detail="invalid webhook signature")
    logger.info("received webhook event_id=%s payload=%s", request.headers.get("X-Webhook-Id"), json.loads(body))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
