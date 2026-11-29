"""Contract test for the Redis middleware against a running stack."""
import os
import uuid

import httpx
import pytest


@pytest.mark.asyncio
async def test_same_idempotency_key_replays_response():
    if not os.getenv("RUN_INTEGRATION_TESTS"):
        pytest.skip("set RUN_INTEGRATION_TESTS=1 to run against a live stack")
    async with httpx.AsyncClient(base_url=os.getenv("API_URL", "http://localhost:8000")) as client:
        token = (await client.post("/auth/token", data={"username": os.getenv("TEST_USERNAME", "wallet-demo"), "password": os.getenv("TEST_PASSWORD", "wallet-demo-password")})).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        source = (await client.post("/wallets", headers=headers, json={"currency": "USD"})).json()
        destination = (await client.post("/wallets", headers=headers, json={"currency": "USD"})).json()
        await client.post(f"/admin/wallets/{source['id']}/credit", headers=headers, params={"amount": "10"})
        payload = {"source_wallet_id": source["id"], "destination_wallet_id": destination["id"], "amount": "3", "currency": "USD"}
        key = f"pytest-replay-{uuid.uuid4()}"
        transfer_headers = {**headers, "Idempotency-Key": key}
        first = await client.post("/transfers", headers=transfer_headers, json=payload)
        second = await client.post("/transfers", headers=transfer_headers, json=payload)
        assert first.status_code == second.status_code == 201
        assert first.json() == second.json()
