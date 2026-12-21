from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_DEFAULTS = {"replace-with-a-long-random-secret", "change-me-in-production", "replace-with-webhook-secret"}


class Settings(BaseSettings):
    environment: str = "development"  # set ENVIRONMENT=production in prod
    database_url: str = "postgresql+asyncpg://wallet:wallet@localhost:5432/wallet"
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "amqp://wallet:wallet@localhost:5672//"
    idempotency_ttl_seconds: int = 86_400
    idempotency_lock_seconds: int = 60  # how long an in-flight claim blocks retries
    outbox_poll_seconds: int = 5
    outbox_max_attempts: int = 10
    jwt_secret: str = "replace-with-a-long-random-secret"
    access_token_expire_minutes: int = 60
    bootstrap_username: str = "wallet-demo"
    bootstrap_password: str = "change-me-in-production"
    rate_limit_per_minute: int = 120
    allow_registration: bool = True  # open self-service sign-up; set ALLOW_REGISTRATION=false to disable
    reconcile_interval_seconds: int = 300
    webhook_url: str | None = None
    webhook_signing_secret: str = "replace-with-webhook-secret"
    webhook_tolerance_seconds: int = 300
    otel_service_name: str = "wallet-engine"
    otel_exporter_otlp_endpoint: str | None = None
    # Public demo: production checks stay on, but visitors can fund their own wallets (capped),
    # and every request from one IP shares a single rate-limit bucket.
    sandbox_mode: bool = False
    sandbox_max_credit: int = 1000
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @field_validator("database_url")
    @classmethod
    def _use_async_driver(cls, v: str) -> str:
        # Hosted Postgres hands out libpq-style URLs: plain postgresql:// loads the sync psycopg2
        # driver, and params like sslmode/channel_binding are rejected by asyncpg.
        for prefix in ("postgresql://", "postgres://"):
            if v.startswith(prefix):
                v = "postgresql+asyncpg://" + v[len(prefix):]
                break
        if not v.startswith("postgresql+asyncpg://") or "?" not in v:
            return v
        base, query = v.split("?", 1)
        kept = []
        for pair in query.split("&"):
            key, _, val = pair.partition("=")
            if key in ("channel_binding", "gssencmode", "target_session_attrs"):
                continue
            if key == "sslmode":
                key = "ssl"
            kept.append(f"{key}={val}")
        return base + ("?" + "&".join(kept) if kept else "")

    @model_validator(mode="after")
    def _reject_insecure_production_config(self) -> "Settings":
        if self.is_production:
            bad = [n for n in ("jwt_secret", "bootstrap_password", "webhook_signing_secret") if getattr(self, n) in _INSECURE_DEFAULTS]
            if bad:
                raise ValueError(f"insecure default values for {', '.join(bad)} are not allowed in production")
            if len(self.jwt_secret) < 32:
                raise ValueError("jwt_secret must be at least 32 characters in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
