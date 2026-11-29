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
