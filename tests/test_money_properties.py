"""Property and failure tests against a running stack."""
import asyncio
import os
import uuid
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.skipif(not os.getenv("RUN_INTEGRATION_TESTS"), reason="set RUN_INTEGRATION_TESTS=1 to run against a live stack")

API_URL = os.getenv("API_URL", "http://localhost:8000")
# (source wallet, destination wallet, amount in cents, replay it?). Amounts above the balance must be refused.
operation = st.tuples(st.integers(0, 2), st.integers(0, 2), st.integers(1, 1500), st.booleans()).filter(lambda op: op[0] != op[1])


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(operations=st.lists(operation, min_size=1, max_size=8))
def test_money_is_conserved_under_random_transfers_and_retries(operations):
    async def scenario():
        import httpx
        from tests.test_ledger_integration import _assert_reconciled, _balance, _new_user, _wallet

        async with httpx.AsyncClient(base_url=API_URL, timeout=30) as client:
            user = await _new_user(client)
            wallets = [await _wallet(client, user, fund="10") for _ in range(3)]
            expected = [Decimal("10")] * 3
            for source, destination, cents, replay in operations:
                amount = Decimal(cents) / 100
                payload = {"source_wallet_id": wallets[source], "destination_wallet_id": wallets[destination],
                           "amount": str(amount), "currency": "USD"}
                headers = {**user, "Idempotency-Key": str(uuid.uuid4())}
                allowed = expected[source] >= amount
                for _ in range(2 if replay else 1):
                    response = await client.post("/transfers", headers=headers, json=payload)
                    assert response.status_code == (201 if allowed else 422), response.text
                if allowed:
                    expected[source] -= amount
                    expected[destination] += amount
            assert [await _balance(client, user, wallet) for wallet in wallets] == expected
            await _assert_reconciled(client, user)

    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_event_claimed_by_a_dead_worker_is_delivered_after_its_lease():
    """Recreate what a killed worker leaves behind: a PROCESSING row whose lease has run out."""
    import httpx
    from sqlalchemy import text

    from app.db import SessionLocal, engine
    from tests.test_ledger_integration import _new_user, _wallet

    async with httpx.AsyncClient(base_url=API_URL, timeout=30) as client:
        user = await _new_user(client)
        source, destination = await _wallet(client, user, fund="5"), await _wallet(client, user)
        sent = await client.post("/transfers", headers={**user, "Idempotency-Key": str(uuid.uuid4())},
                                 json={"source_wallet_id": source, "destination_wallet_id": destination, "amount": "1", "currency": "USD"})
        assert sent.status_code == 201
    transfer_id = sent.json()["transfer_id"]

    async def status() -> str:
        async with SessionLocal() as session:
            return await session.scalar(text("SELECT status::text FROM outbox WHERE aggregate_id = :id"), {"id": transfer_id})

    async def wait_for_dispatch() -> None:
        for _ in range(60):
            if await status() == "dispatched":
                return
            await asyncio.sleep(0.5)
        pytest.fail(f"event still {await status()}")

    try:
        await wait_for_dispatch()
        async with SessionLocal() as session:
            await session.execute(text(
                "UPDATE outbox SET status = 'processing', dispatched_at = NULL, available_at = now() - interval '1 second' "
                "WHERE aggregate_id = :id"), {"id": transfer_id})
            await session.commit()
        await wait_for_dispatch()
    finally:
        await engine.dispose()
