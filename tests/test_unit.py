"""Fast unit tests that need no running stack (run in the CI `quality` job)."""
import uuid
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.rate_limit import bucket_path
from app.schemas import TransferCreate, WalletCreate
from app.webhooks import sign_webhook


def _transfer(**overrides):
    data = {"source_wallet_id": uuid.uuid4(), "destination_wallet_id": uuid.uuid4(), "amount": "10.5", "currency": "usd"}
    return TransferCreate(**{**data, **overrides})


def test_currency_is_normalized_to_upper_case():
    assert WalletCreate(currency="eur").currency == "EUR"
    assert _transfer().currency == "USD"


@pytest.mark.parametrize("currency", ["US", "USDT", "U$D", "12A"])
def test_invalid_currency_is_rejected(currency):
    with pytest.raises(ValidationError):
        WalletCreate(currency=currency)


@pytest.mark.parametrize("amount", ["0", "-1", "0.000000001", "1" * 13 + ".00000001"])
def test_invalid_amount_is_rejected(amount):
    with pytest.raises(ValidationError):
        _transfer(amount=amount)


def test_amount_keeps_exact_decimal_precision():
    assert _transfer(amount="0.00000001").amount == Decimal("0.00000001")


def test_transfer_to_same_wallet_is_rejected():
    wallet_id = uuid.uuid4()
    with pytest.raises(ValidationError):
        _transfer(source_wallet_id=wallet_id, destination_wallet_id=wallet_id)


def test_webhook_signature_is_stable_and_bound_to_timestamp_and_body():
    sig = sign_webhook("secret", "1700000000", b'{"a":1}')
    assert sig == sign_webhook("secret", "1700000000", b'{"a":1}')
    assert sig != sign_webhook("secret", "1700000001", b'{"a":1}')
    assert sig != sign_webhook("secret", "1700000000", b'{"a":2}')
    assert sig != sign_webhook("other", "1700000000", b'{"a":1}')


def test_rate_limit_bucket_collapses_ids():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert bucket_path(f"/wallets/{a}/balance") == bucket_path(f"/wallets/{b}/balance") == "/wallets/{id}/balance"
    assert bucket_path("/transfers") == "/transfers"


def test_production_rejects_insecure_defaults():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="production")


def test_production_rejects_short_jwt_secret():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="production", jwt_secret="short", bootstrap_password="pw-x", webhook_signing_secret="whs-x")


def test_production_accepts_strong_config():
    settings = Settings(_env_file=None, environment="production", jwt_secret="x" * 32, bootstrap_password="pw-x", webhook_signing_secret="whs-x")
    assert settings.is_production


def _request(headers: dict[str, str]):
    from starlette.requests import Request

    scope = {"type": "http", "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()], "client": ("203.0.113.7", 1234)}
    return Request(scope)


def test_rate_limit_identity_uses_user_id_for_valid_tokens_and_ip_otherwise():
    import jwt
    from datetime import datetime, timedelta, timezone

    from app.config import get_settings
    from app.rate_limit import rate_limit_identity

    user_id = uuid.uuid4()
    token = jwt.encode({"sub": str(user_id), "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}, get_settings().jwt_secret, algorithm="HS256")
    assert rate_limit_identity(_request({"Authorization": f"Bearer {token}"})) == f"user:{user_id}"
    assert rate_limit_identity(_request({"Authorization": "Bearer not-a-jwt"})) == "ip:203.0.113.7"
    assert rate_limit_identity(_request({})) == "ip:203.0.113.7"


@pytest.mark.parametrize("username,password", [("ab", "x" * 12), ("bad name", "x" * 12), ("alice", "short")])
def test_registration_input_is_validated(username, password):
    from app.schemas import UserCreate

    with pytest.raises(ValidationError):
        UserCreate(username=username, password=password)


def test_transfer_response_amount_uses_ledger_scale():
    from app.schemas import TransferResponse

    ids = {k: uuid.uuid4() for k in ("transfer_id", "transaction_id", "source_wallet_id", "destination_wallet_id")}
    assert str(TransferResponse(**ids, amount=Decimal("3"), currency="USD").amount) == "3.00000000"


def test_sandbox_limit_is_one_bucket_per_ip(monkeypatch):
    from app import rate_limit

    monkeypatch.setattr(rate_limit, "get_settings", lambda: Settings(_env_file=None, sandbox_mode=True))

    def key(path: str, ip: str, token: str) -> str:
        from starlette.requests import Request

        headers = [(b"x-real-ip", ip.encode()), (b"authorization", f"Bearer {token}".encode())]
        return rate_limit.rate_limit_key(Request({"type": "http", "method": "POST", "path": path, "headers": headers}))

    assert key("/auth/register", "198.51.100.1", "a") == key("/transfers", "198.51.100.1", "b")
    assert key("/transfers", "198.51.100.1", "a") != key("/transfers", "198.51.100.2", "a")


def test_connection_pool_exhaustion_is_a_retryable_503():
    import asyncio
    import json

    from sqlalchemy.exc import TimeoutError as PoolTimeoutError

    from app.errors import pool_exhausted

    response = asyncio.run(pool_exhausted(None, PoolTimeoutError("QueuePool limit reached")))
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert "Idempotency-Key" in json.loads(response.body)["detail"]


def test_home_page_is_served_and_names_the_docs():
    from fastapi.testclient import TestClient

    from app.main import app

    response = TestClient(app).get("/")  # no `with`, so startup (and its database) is not needed
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Create account and wallets" in response.text
