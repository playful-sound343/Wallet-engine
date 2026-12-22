import re
from collections.abc import Awaitable, Callable

import jwt
from fastapi import Request, Response
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware

from app.auth import decode_user_id
from app.config import get_settings
from app.redis_client import get_redis

RATE_LIMIT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return current
"""

_UUID_SEGMENT = re.compile(r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)")
EXEMPT_PATHS = {"/", "/health", "/ready", "/metrics", "/openapi.json"}


def bucket_path(path: str) -> str:
    """Collapse IDs so `/wallets/<id>/balance` shares one bucket instead of one per wallet ID."""
    return _UUID_SEGMENT.sub("/{id}", path)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limit_key(request: Request) -> str:
    settings = get_settings()
    if settings.sandbox_mode:
        # Registration is open, so a per-user limit could be dodged by registering again. Railway's
        # edge sets X-Real-IP; only run sandbox mode behind a proxy that overwrites that header.
        return f"ratelimit:sandbox:{request.headers.get('X-Real-IP') or client_ip(request)}"
    return f"ratelimit:{rate_limit_identity(request)}:{request.method}:{bucket_path(request.url.path)}"


def rate_limit_identity(request: Request) -> str:
    """Authenticated callers are limited per user, so many users behind one NAT/proxy don't share a bucket.

    Anonymous callers fall back to the client IP. Behind a load balancer, start uvicorn with
    `--forwarded-allow-ips=<proxy IPs>` (or FORWARDED_ALLOW_IPS) so `request.client` is the real
    client from X-Forwarded-For rather than the proxy; only trust headers set by your own proxy.
    """
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        try:
            return f"user:{decode_user_id(token)}"
        except (jwt.InvalidTokenError, KeyError, ValueError):
            pass
    return f"ip:{client_ip(request)}"


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path in EXEMPT_PATHS or request.url.path.startswith("/docs"):
            return await call_next(request)

        settings = get_settings()
        key = rate_limit_key(request)
        try:
            count = int(await get_redis().eval(RATE_LIMIT_SCRIPT, 1, key, 60))
        except RedisError:
            return Response('{"detail":"rate limiter unavailable"}', status_code=503, media_type="application/json")

        remaining = max(settings.rate_limit_per_minute - count, 0)
        headers = {"X-RateLimit-Limit": str(settings.rate_limit_per_minute), "X-RateLimit-Remaining": str(remaining)}
        if count > settings.rate_limit_per_minute:
            headers["Retry-After"] = "60"
            return Response('{"detail":"rate limit exceeded"}', status_code=429, headers=headers, media_type="application/json")

        response = await call_next(request)
        response.headers.update(headers)
        return response
