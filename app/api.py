from decimal import Decimal
import hmac
import json
import logging
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, issue_token
from app.config import get_settings
from app.db import get_session
from app.models import EntryType, LedgerEntry, User, Wallet
from app.redis_client import get_redis
from app.schemas import BalanceResponse, TokenResponse, TransferCreate, TransferResponse, WalletCreate, WalletResponse
from app.services.transfer import execute_transfer, wallet_balance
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
    """Development-only funding endpoint; disabled in production (it mints money)."""
    if get_settings().is_production:
        raise HTTPException(status_code=404, detail="not found")
    # get_current_user already began a transaction on this session, so session.begin() would raise.
    wallet = await session.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.owner_id == user.id).with_for_update())
    if wallet is None:
        raise HTTPException(status_code=404, detail="wallet not found")
    session.add(LedgerEntry(transaction_id=uuid.uuid4(), wallet_id=wallet.id, entry_type=EntryType.CREDIT, amount=amount))
    await session.commit()
    return await get_balance(wallet_id, session, user)


@router.get("/wallets/{wallet_id}/balance", response_model=BalanceResponse)
async def get_balance(wallet_id: uuid.UUID, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user)) -> BalanceResponse:
    wallet = await session.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.owner_id == user.id))
    if wallet is None:
        raise HTTPException(status_code=404, detail="wallet not found")
    return BalanceResponse(wallet_id=wallet.id, currency=wallet.currency, balance=await wallet_balance(session, wallet.id))


@router.post("/transfers", response_model=TransferResponse, status_code=status.HTTP_201_CREATED)
async def transfer(command: TransferCreate, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user)) -> TransferResponse:
    return await execute_transfer(session, command, user)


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
