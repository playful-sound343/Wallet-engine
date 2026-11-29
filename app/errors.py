from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

RETRY_AFTER_SECONDS = 1


async def pool_exhausted(_request: Request, _exc: PoolTimeoutError) -> JSONResponse:
    """No database connection became free in time (e.g. many transfers queued on one hot wallet).

    Nothing was written, so this is a retryable 503 rather than a 500. The idempotency middleware
    releases the key on any 5xx, so retrying with the same Idempotency-Key is safe.
    """
    return JSONResponse(
        status_code=503,
        content={"detail": "server busy: retry with the same Idempotency-Key"},
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
    )
