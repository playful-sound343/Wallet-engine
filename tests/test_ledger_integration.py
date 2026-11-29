"""Integration tests for cross-user transfers, DB-level idempotency, mint funding, and reconciliation."""
import asyncio
import hashlib
import os
import uuid
from decimal import Decimal

import httpx
import pytest
from redis.asyncio import Redis

pytestmark = pytest.mark.skipif(not os.getenv("RUN_INTEGRATION_TESTS"), reason="set RUN_INTEGRATION_TESTS=1 to run against a live stack")

API_URL = os.getenv("API_URL", "http://localhost:8000")


async def _new_user(client: httpx.AsyncClient) -> dict[str, str]:
    username, password = f"user-{uuid.uuid4().hex[:12]}", f"pw-{uuid.uuid4().hex}"
    assert (await client.post("/auth/register", json={"username": username, "password": password})).status_code == 201
    token = (await client.post("/auth/token", data={"username": username, "password": password})).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def _wallet(client: httpx.AsyncClient, headers: dict, fund: str | None = None) -> str:
    wallet_id = (await client.post("/wallets", headers=headers, json={"currency": "USD"})).json()["id"]
    if fund:
        assert (await client.post(f"/admin/wallets/{wallet_id}/credit", headers=headers, params={"amount": fund})).status_code == 200
    return wallet_id


async def _balance(client: httpx.AsyncClient, headers: dict, wallet_id: str) -> Decimal:
    return Decimal((await client.get(f"/wallets/{wallet_id}/balance", headers=headers)).json()["balance"])


async def _assert_reconciled(client: httpx.AsyncClient, headers: dict) -> None:
    report = (await client.get("/admin/reconcile", headers=headers)).json()
    assert report["ok"], report


@pytest.mark.asyncio
async def test_transfer_to_another_users_wallet():
    async with httpx.AsyncClient(base_url=API_URL, timeout=30) as client:
        alice, bob = await _new_user(client), await _new_user(client)
        alice_wallet = await _wallet(client, alice, fund="50")
        bob_wallet = await _wallet(client, bob)
        payload = {"source_wallet_id": alice_wallet, "destination_wallet_id": bob_wallet, "amount": "20", "currency": "USD"}

        sent = await client.post("/transfers", headers={**alice, "Idempotency-Key": str(uuid.uuid4())}, json=payload)
        assert sent.status_code == 201, sent.text
        assert await _balance(client, alice, alice_wallet) == Decimal("30")
        assert await _balance(client, bob, bob_wallet) == Decimal("20")

        # Bob can't spend from Alice's wallet, and still can't read its balance.
        stolen = await client.post("/transfers", headers={**bob, "Idempotency-Key": str(uuid.uuid4())}, json=payload)
        assert stolen.status_code == 404
        assert (await client.get(f"/wallets/{alice_wallet}/balance", headers=bob)).status_code == 404
        await _assert_reconciled(client, alice)


@pytest.mark.asyncio
async def test_database_blocks_duplicate_when_redis_forgets_the_key():
    async with httpx.AsyncClient(base_url=API_URL, timeout=30) as client:
        user = await _new_user(client)
        source, destination = await _wallet(client, user, fund="10"), await _wallet(client, user)
        payload = {"source_wallet_id": source, "destination_wallet_id": destination, "amount": "3", "currency": "USD"}
        key = f"redis-loss-{uuid.uuid4()}"
        headers = {**user, "Idempotency-Key": key}

        first = await client.post("/transfers", headers=headers, json=payload)
        assert first.status_code == 201

        # Simulate Redis losing the idempotency record (eviction, flush, failover).
        redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"))
        try:
            async for redis_key in redis.scan_iter(f"idempotency:transfer:*:{hashlib.sha256(key.encode()).hexdigest()}"):
                await redis.delete(redis_key)
        finally:
            await redis.aclose()

        retry = await client.post("/transfers", headers=headers, json=payload)
        assert retry.status_code == 201
        assert retry.json() == first.json()
        assert retry.headers.get("Idempotent-Replayed") == "true"
        assert await _balance(client, user, source) == Decimal("7")

        # Same key with a different body is rejected (served from Redis or, after a loss, by the database).
        changed = await client.post("/transfers", headers=headers, json={**payload, "amount": "4"})
        assert changed.status_code == 422


@pytest.mark.asyncio
async def test_concurrent_cross_user_transfers_keep_books_balanced():
    async with httpx.AsyncClient(base_url=API_URL, timeout=60) as client:
        alice, bob = await _new_user(client), await _new_user(client)
        a, b = await _wallet(client, alice, fund="100"), await _wallet(client, bob, fund="100")

        async def send(headers, src, dst):
            return await client.post("/transfers", headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
                                     json={"source_wallet_id": src, "destination_wallet_id": dst, "amount": "1", "currency": "USD"})

        # Opposite directions at once: exercises the deterministic lock order (no deadlocks).
        responses = await asyncio.gather(*[send(alice, a, b) for _ in range(60)], *[send(bob, b, a) for _ in range(60)])
        assert all(r.status_code == 201 for r in responses), {r.status_code for r in responses}
        assert await _balance(client, alice, a) + await _balance(client, bob, b) == Decimal("200")
        await _assert_reconciled(client, alice)


@pytest.mark.asyncio
async def test_registration_rejects_duplicate_username_and_weak_password():
    async with httpx.AsyncClient(base_url=API_URL, timeout=30) as client:
        username = f"user-{uuid.uuid4().hex[:12]}"
        assert (await client.post("/auth/register", json={"username": username, "password": "x" * 16})).status_code == 201
        assert (await client.post("/auth/register", json={"username": username, "password": "y" * 16})).status_code == 409
        assert (await client.post("/auth/register", json={"username": f"{username}-2", "password": "short"})).status_code == 422
