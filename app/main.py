from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from prometheus_client import make_asgi_app
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.api import router
from app.auth import ensure_bootstrap_user
from app.db import engine
from app.errors import pool_exhausted
from app.idempotency import IdempotencyMiddleware
from app.metrics import MetricsMiddleware
from app.observability import configure_tracing
from app.rate_limit import RateLimitMiddleware
from app.redis_client import get_redis


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await ensure_bootstrap_user()
    yield
    await get_redis().aclose()
    await engine.dispose()


app = FastAPI(title="Transactional Double-Entry Wallet Engine", version="1.0.0", lifespan=lifespan)
app.add_exception_handler(PoolTimeoutError, pool_exhausted)
# Last added = outermost: Metrics -> RateLimit -> Idempotency -> routes
app.add_middleware(IdempotencyMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(MetricsMiddleware)
app.include_router(router)


@app.get("/", include_in_schema=False)
async def home() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "index.html")


app.mount("/metrics", make_asgi_app())
configure_tracing(app)
