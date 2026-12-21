"""Redis failing around a transfer must never turn a committed transfer into an error."""
import uuid

import jwt
import pytest
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app import idempotency
from app.config import get_settings


class FlakyRedis:
    """Accepts the claim, then drops the connection on the operations named in ``fail``."""

    def __init__(self, fail: set[str]):
        self.fail = fail

    async def set(self, key, value, nx=False, ex=None):
        if ("claim" if nx else "store") in self.fail:
            raise RedisConnectionError("redis down")
        return True

    async def get(self, key):
        return None

    async def delete(self, key):
        if "delete" in self.fail:
            raise RedisConnectionError("redis down")


def _post(monkeypatch, fail: set[str], status_code: int):
    monkeypatch.setattr(idempotency, "get_redis", lambda: FlakyRedis(fail))
    app = FastAPI()
    app.add_middleware(idempotency.IdempotencyMiddleware)
    calls = []

    @app.post("/transfers", status_code=status_code)
    async def transfer():
        calls.append(1)
        return {"ok": True}

    token = jwt.encode({"sub": str(uuid.uuid4()), "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
                       get_settings().jwt_secret, algorithm="HS256")
    response = TestClient(app, raise_server_exceptions=False).post(
        "/transfers", headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "k"}, json={})
    return response, calls


@pytest.mark.parametrize("fail", [{"store"}, {"store", "delete"}])
def test_committed_transfer_still_succeeds_when_redis_dies_afterwards(monkeypatch, fail):
    response, calls = _post(monkeypatch, fail, 201)
    assert response.status_code == 201 and response.json() == {"ok": True}
    assert calls == [1]


def test_server_error_is_preserved_when_releasing_the_claim_fails(monkeypatch):
    response, _ = _post(monkeypatch, {"delete"}, 503)
    assert response.status_code == 503


def test_nothing_runs_when_redis_is_down_before_the_claim(monkeypatch):
    response, calls = _post(monkeypatch, {"claim"}, 201)
    assert response.status_code == 503 and calls == []
