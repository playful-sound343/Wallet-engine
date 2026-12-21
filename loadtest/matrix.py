"""Run the load grid against the local compose stack and write docs/benchmarks.md.

    RATE_LIMIT_PER_MINUTE=10000000 docker compose up -d --build --wait
    python loadtest/matrix.py
"""
import csv
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "artifacts" / "matrix"
WALLETS = [2, 100, 1000]
USERS = [50, 200, 500, 1000]
SECONDS = int(os.getenv("MATRIX_SECONDS", "45"))
ENV = {**os.environ, "RATE_LIMIT_PER_MINUTE": "10000000", "MSYS_NO_PATHCONV": "1"}


def compose(*args: str) -> str:
    result = subprocess.run(["docker", "compose", *args], cwd=ROOT, env=ENV, capture_output=True, text=True)
    return result.stdout


def run(wallets: int, users: int) -> dict:
    name = f"w{wallets}-u{users}"
    compose("run", "--rm", "--no-deps", "-v", f"{OUT.as_posix()}:/out", "-e", f"LOADTEST_WALLETS={wallets}",
            "-e", "LOADTEST_PASSWORD=wallet-demo-password", "-e", f"LOADTEST_MEASURE_SECONDS={SECONDS}", "--user", "root", "web-api",
            "locust", "-f", "/app/loadtest/locustfile.py", "--host", "http://web-api:8000",
            "-u", str(users), "-r", str(users), "--headless", "--reset-stats",
            "--only-summary", "--csv", f"/out/{name}")
    with open(OUT / f"{name}_stats.csv", newline="") as handle:
        row = next(r for r in csv.DictReader(handle) if r["Name"] == "POST /transfers")
    with open(OUT / f"{name}_failures.csv", newline="") as handle:
        failures = [r for r in csv.DictReader(handle) if r["Name"] == "POST /transfers"]
    total, failed = int(row["Request Count"]), int(row["Failure Count"])
    busy = sum(int(r["Occurrences"]) for r in failures if "503" in r["Error"])
    return {"wallets": wallets, "users": users, "requests": total,
            "ok_per_s": float(row["Requests/s"]) * (total - failed) / total if total else 0,
            "p50": row["50%"], "p95": row["95%"], "p99": row["99%"],
            "rate_503": busy / total if total else 0, "other_failures": failed - busy}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    lines = ["# Load benchmarks", "",
             f"Each cell is one {SECONDS} s Locust run on a laptop: one Uvicorn process, PostgreSQL, Redis and the load",
             "generator all on the same machine. `2` wallets is the worst case (every transfer takes the same two row",
             "locks). With 100 and 1,000 wallets, traffic is Pareto-skewed (alpha 1.16), so a few wallets stay hot.",
             "Each run is timed from the moment all users have spawned, after the wallets are created.",
             "Latencies include failed requests. Regenerate with `python loadtest/matrix.py`.", "",
             "| Wallets | Users | Requests | Successful/s | p50 ms | p95 ms | p99 ms | 503 rate | Other failures |",
             "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for wallets in WALLETS:
        for users in USERS:
            r = run(wallets, users)
            line = (f"| {r['wallets']} | {r['users']} | {r['requests']} | {r['ok_per_s']:.1f} | {r['p50']} | {r['p95']} "
                    f"| {r['p99']} | {r['rate_503']:.1%} | {r['other_failures']} |")
            print(line, flush=True)
            lines.append(line)
    check = compose("exec", "-T", "web-api", "python", "-c",
                    "import asyncio\nfrom app.db import SessionLocal\nfrom app.services.reconciliation import reconcile\n"
                    "async def m():\n async with SessionLocal() as s:\n  r=await reconcile(s); print(r.ok, len(r.balance_drift), len(r.unbalanced_transactions))\n"
                    "asyncio.run(m())").strip()
    print("reconcile:", check)
    lines += ["", f"Ledger reconciliation after all runs (ok, wallets with drift, unbalanced transactions): `{check}`"]
    (ROOT / "docs" / "benchmarks.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
