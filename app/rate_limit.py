import re
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import get_settings
from app.redis_client import get_redis

RATE_LIMIT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return current
"""

_UUID_SEGMENT = re.compile(r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)")
EXEMPT_PATHS = {"/health", "/ready", "/metrics", "/openapi.json"}


def bucket_path(path: str) -> str:
    """Collapse IDs so `/wallets/<id>/balance` shares one bucket instead of one per wallet ID."""
    return _UUID_SEGMENT.sub("/{id}", path)


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path in EXEMPT_PATHS or request.url.path.startswith("/docs"):
            return await call_next(request)

        settings = get_settings()
        client = request.client.host if request.client else "unknown"
        key = f"ratelimit:{client}:{request.method}:{bucket_path(request.url.path)}"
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
