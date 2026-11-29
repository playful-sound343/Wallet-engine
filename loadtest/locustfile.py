import os
import random
import uuid
from decimal import Decimal

from gevent.lock import Semaphore
from locust import HttpUser, between, task

PAIRS = int(os.getenv("LOADTEST_WALLET_PAIRS", "1"))  # 1 = hot-wallet worst case; 50+ = parallel wallets
FUNDING = os.getenv("LOADTEST_FUNDING", "1000000")
AMOUNT = os.getenv("LOADTEST_AMOUNT", "1.00")

_setup_lock = Semaphore()
_shared: dict = {}


class WalletLoadUser(HttpUser):
    wait_time = between(0.01, 0.05)

    def on_start(self):
        # Log in and create/fund wallets ONCE; every simulated user reuses the token.
        # (Per-user login would run 500 Argon2 hashes and swamp the measurement.)
        with _setup_lock:
            if not _shared:
                login = self.client.post("/auth/token", name="setup: login", data={
                    "username": os.getenv("LOADTEST_USERNAME", "wallet-demo"),
                    "password": os.getenv("LOADTEST_PASSWORD", "wallet-demo-password"),
                })
                login.raise_for_status()
                headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
                pairs = []
                for _ in range(PAIRS):
                    src = self.client.post("/wallets", json={"currency": "USD"}, headers=headers, name="setup: wallet")
                    dst = self.client.post("/wallets", json={"currency": "USD"}, headers=headers, name="setup: wallet")
                    src.raise_for_status()
                    dst.raise_for_status()
                    src_id, dst_id = src.json()["id"], dst.json()["id"]
                    fund = self.client.post(f"/admin/wallets/{src_id}/credit", params={"amount": FUNDING},
                                            headers=headers, name="setup: fund")
                    fund.raise_for_status()  # abort instead of benchmarking an unfunded wallet
                    pairs.append((src_id, dst_id))
                _shared.update(headers=headers, pairs=pairs)
        self.client.headers.update(_shared["headers"])

    @task
    def transfer(self):
        src, dst = random.choice(_shared["pairs"])
        self.client.post(
            "/transfers",
            headers={"Idempotency-Key": str(uuid.uuid4())},
            json={"source_wallet_id": src, "destination_wallet_id": dst, "amount": AMOUNT, "currency": "USD"},
            name="POST /transfers",
        )

    def on_stop(self):
        # Sanity check at the end: no wallet may go negative.
        if not _shared or self.environment.runner is None or self.environment.runner.user_count > 1:
            return
        for src, dst in _shared["pairs"]:
            for wid in (src, dst):
                r = self.client.get(f"/wallets/{wid}/balance", name="GET /balance")
                if r.ok and Decimal(r.json()["balance"]) < 0:
                    raise AssertionError(f"negative balance in wallet {wid}")
