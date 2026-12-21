import os
import random
import uuid
from decimal import Decimal

import gevent
import requests
from locust import HttpUser, between, events, task

PAIRS = int(os.getenv("LOADTEST_WALLET_PAIRS", "1"))  # 1 = hot-wallet worst case; 50+ = parallel wallets
FUNDING = os.getenv("LOADTEST_FUNDING", "1000000")
AMOUNT = os.getenv("LOADTEST_AMOUNT", "1.00")
# Skewed mode: transfers between WALLETS wallets, a few of them much busier than the rest.
# 0 keeps the pair mode above.
WALLETS = int(os.getenv("LOADTEST_WALLETS", "0"))
PARETO_ALPHA = float(os.getenv("LOADTEST_PARETO_ALPHA", "1.16"))  # about 80/20

# Stop this many seconds after the last user has spawned. Unlike --run-time, setup doesn't count. 0 = off.
MEASURE_SECONDS = int(os.getenv("LOADTEST_MEASURE_SECONDS", "0"))

_shared: dict = {}


@events.spawning_complete.add_listener
def stop_after_measuring(**_kwargs):
    if MEASURE_SECONDS and _shared.get("environment"):
        gevent.spawn_later(MEASURE_SECONDS, _shared["environment"].runner.quit)


@events.test_start.add_listener
def set_up_wallets(environment, **_kwargs):
    """Log in and create/fund wallets before any user starts, so setup is not part of the measurement."""
    api = requests.Session()

    def post(path: str, **kwargs) -> dict:
        response = api.post(f"{environment.host}{path}", timeout=30, **kwargs)
        response.raise_for_status()  # abort instead of benchmarking an unfunded wallet
        return response.json()

    token = post("/auth/token", data={
        "username": os.getenv("LOADTEST_USERNAME", "wallet-demo"),
        "password": os.getenv("LOADTEST_PASSWORD", "wallet-demo-password"),
    })["access_token"]  # one token for every user: 500 Argon2 logins would swamp the measurement
    headers = {"Authorization": f"Bearer {token}"}
    api.headers.update(headers)

    def new_wallet(fund: bool) -> str:
        wallet_id = post("/wallets", json={"currency": "USD"})["id"]
        if fund:
            post(f"/admin/wallets/{wallet_id}/credit", params={"amount": FUNDING})
        return wallet_id

    wallets, weights, pairs = [], [], []
    if WALLETS:
        wallets = [new_wallet(fund=True) for _ in range(WALLETS)]
        # Weight of the k-th busiest wallet follows a Pareto (Zipf) curve.
        weights = [1 / (rank ** PARETO_ALPHA) for rank in range(1, WALLETS + 1)]
    else:
        pairs = [(new_wallet(fund=True), new_wallet(fund=False)) for _ in range(PAIRS)]
    _shared.update(environment=environment, headers=headers, pairs=pairs, wallets=wallets, weights=weights)


class WalletLoadUser(HttpUser):
    wait_time = between(0.01, 0.05)

    def on_start(self):
        self.client.headers.update(_shared["headers"])

    @task
    def transfer(self):
        if WALLETS:
            src = dst = None
            while src == dst:
                src, dst = random.choices(_shared["wallets"], weights=_shared["weights"], k=2)
        else:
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
        for pair in _shared["pairs"] or [_shared["wallets"]]:
            for wid in pair:
                r = self.client.get(f"/wallets/{wid}/balance", name="GET /balance")
                if r.ok and Decimal(r.json()["balance"]) < 0:
                    raise AssertionError(f"negative balance in wallet {wid}")
