import hashlib
import json
import logging
from collections.abc import Awaitable, Callable

import jwt
from fastapi import Request, Response
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware

from app.auth import decode_user_id
from app.config import get_settings
from app.redis_client import get_redis

logger = logging.getLogger(__name__)

PROCESSING = "processing:"
UNCACHEABLE = {401, 403, 429}


def _json(detail: str, status_code: int) -> Response:
    return Response(json.dumps({"detail": detail}), status_code=status_code, media_type="application/json")


class IdempotencyMiddleware(BaseHTTPMiddleware):
    """Claim transfer requests in Redis (scoped per user) and replay completed responses."""

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.method != "POST" or request.url.path.rstrip("/") != "/transfers":
            return await call_next(request)

        key = request.headers.get("Idempotency-Key")
        if not key or len(key) > 255:
            return _json("Idempotency-Key header is required (max 255 chars)", 400)

        # Scope keys per authenticated user so one user can never replay or block another's key.
        # Invalid/missing tokens fall through so the endpoint returns 401 without claiming anything.
        try:
            token = request.headers.get("Authorization", "").split(" ", 1)[1]
            user_id = decode_user_id(token)
        except (IndexError, jwt.InvalidTokenError, KeyError, ValueError):
            return await call_next(request)

        settings = get_settings()
        body = await request.body()
        fingerprint = hashlib.sha256(body).hexdigest()
        redis = get_redis()
        redis_key = f"idempotency:transfer:{user_id}:{hashlib.sha256(key.encode()).hexdigest()}"

        try:
            claimed = await redis.set(redis_key, PROCESSING + fingerprint, nx=True, ex=settings.idempotency_lock_seconds)
            cached = None if claimed else await redis.get(redis_key)
        except RedisError:
            return _json("idempotency store unavailable", 503)

        if not claimed:
            if cached is None:
                return _json("request with this Idempotency-Key is already in progress", 409)
            if cached.startswith(PROCESSING):
                if cached[len(PROCESSING):] != fingerprint:
                    return _json("Idempotency-Key reused with a different request body", 422)
                return _json("request with this Idempotency-Key is already in progress", 409)
            data = json.loads(cached)
            if data["fingerprint"] != fingerprint:
                return _json("Idempotency-Key reused with a different request body", 422)
            return Response(content=data["body"], status_code=data["status_code"],
                            headers={"Idempotent-Replayed": "true"}, media_type=data["content_type"])

        try:
            response = await call_next(request)
            body_out = b"".join([chunk async for chunk in response.body_iterator])
            content_type = response.headers.get("content-type", "application/json")
            # The handler has finished (and may have committed), so a Redis failure from here on
            # must not replace its response. The database constraint still stops a duplicate.
            try:
                if response.status_code < 500 and response.status_code not in UNCACHEABLE:
                    await redis.set(redis_key, json.dumps({
                        "fingerprint": fingerprint,
                        "status_code": response.status_code,
                        "content_type": content_type,
                        "body": body_out.decode("utf-8"),
                    }), ex=settings.idempotency_ttl_seconds)
                else:
                    await redis.delete(redis_key)
            except RedisError:
                logger.warning("could not record idempotency result; the claim will expire", exc_info=True)
            # Keep the endpoint's headers (e.g. Idempotent-Replayed); content-length is recomputed.
            headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            return Response(content=body_out, status_code=response.status_code, headers=headers)
        except BaseException:  # includes CancelledError (client disconnect) so the claim isn't stuck
            try:
                await redis.delete(redis_key)
            except RedisError:
                pass
            raise
