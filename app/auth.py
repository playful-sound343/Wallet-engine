from datetime import datetime, timedelta, timezone
from typing import Annotated
import uuid

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.models import User

password_hash = PasswordHash.recommended()
# Verified against when the username is unknown, so response time doesn't reveal valid usernames.
_DUMMY_HASH = password_hash.hash("timing-equalizer")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")


async def ensure_bootstrap_user() -> None:
    from app.db import SessionLocal

    settings = get_settings()
    async with SessionLocal() as session:
        if await session.scalar(select(User.id).where(User.username == settings.bootstrap_username)):
            return
        hashed = await run_in_threadpool(password_hash.hash, settings.bootstrap_password)
        session.add(User(username=settings.bootstrap_username, password_hash=hashed))
        try:
            await session.commit()
        except IntegrityError:  # another replica created it first
            await session.rollback()


async def issue_token(form_data: OAuth2PasswordRequestForm, session: AsyncSession) -> dict[str, str]:
    user = await session.scalar(select(User).where(User.username == form_data.username))
    stored = user.password_hash if user else _DUMMY_HASH
    valid = await run_in_threadpool(password_hash.verify, form_data.password, stored)  # CPU-heavy: keep off the event loop
    if user is None or not valid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials", headers={"WWW-Authenticate": "Bearer"})
    settings = get_settings()
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {"sub": str(user.id), "iat": now, "exp": now + timedelta(minutes=settings.access_token_expire_minutes)},
        settings.jwt_secret,
        algorithm="HS256",
    )
    return {"access_token": token, "token_type": "bearer"}


def decode_user_id(token: str) -> uuid.UUID:
    payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"], options={"require": ["sub", "exp"]})
    return uuid.UUID(payload["sub"])


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    session: AsyncSession = Depends(get_session),
) -> User:
    try:
        user_id = decode_user_id(token)
    except (jwt.InvalidTokenError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="invalid or expired token", headers={"WWW-Authenticate": "Bearer"}) from exc
    user = await session.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise HTTPException(status_code=401, detail="user not found", headers={"WWW-Authenticate": "Bearer"})
    # End the read-only transaction that the SELECT above autobegan, so handlers and services can
    # open their own explicit `session.begin()` block. expire_on_commit=False keeps `user` usable.
    await session.commit()
    return user
