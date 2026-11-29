"""500-request smoke test for a running stack; balances must never go negative."""
import asyncio
import os
import uuid
from decimal import Decimal

import httpx
import pytest


@pytest.mark.asyncio
async def test_500_concurrent_transfers_are_serialized():
    if not os.getenv("RUN_INTEGRATION_TESTS"):
        pytest.skip("set RUN_INTEGRATION_TESTS=1 to run against a live stack")
    async with httpx.AsyncClient(base_url=os.getenv("API_URL", "http://localhost:8000"), timeout=30) as client:
        token = (await client.post("/auth/token", data={"username": os.getenv("TEST_USERNAME", "wallet-demo"), "password": os.getenv("TEST_PASSWORD", "wallet-demo-password")})).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        source = (await client.post("/wallets", headers=headers, json={"currency": "USD"})).json()
        destination = (await client.post("/wallets", headers=headers, json={"currency": "USD"})).json()
        await client.post(f"/admin/wallets/{source['id']}/credit", headers=headers, params={"amount": "500"})
        payload = {"source_wallet_id": source["id"], "destination_wallet_id": destination["id"], "amount": "1", "currency": "USD"}

        async def send(i: int):
            return await client.post("/transfers", headers={**headers, "Idempotency-Key": f"pytest-load-{uuid.uuid4()}-{i}"}, json=payload)

        responses = await asyncio.gather(*(send(i) for i in range(500)))
        assert all(response.status_code in (201, 409, 422) for response in responses)
        source_balance = Decimal((await client.get(f"/wallets/{source['id']}/balance", headers=headers)).json()["balance"])
        destination_balance = Decimal((await client.get(f"/wallets/{destination['id']}/balance", headers=headers)).json()["balance"])
        assert source_balance >= 0
        assert destination_balance >= 0
        assert source_balance + destination_balance == Decimal("500")
