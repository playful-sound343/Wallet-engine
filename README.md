# Transactional Double-Entry Wallet Engine

[![CI](https://github.com/playful-sound343/Wallet-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/playful-sound343/Wallet-engine/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A wallet and transfer API that keeps money records correct under concurrency, retries, and partial failures. Built with FastAPI, PostgreSQL, Redis, Celery, and RabbitMQ, and runs locally with one `docker compose` command.

**Live sandbox:** [interactive API docs](https://wallet-engine-production.up.railway.app/docs). Demo money only: register, create wallets, add up to 1,000 per credit and make transfers. It runs on a free trial, so it may go offline.

## Architecture

![Wallet engine architecture](docs/architecture.svg)

1. The **client** calls the API with a JWT and an `Idempotency-Key`.
2. **Redis** claims the key (or replays a finished response) and enforces rate limits.
3. The **API** runs the transfer in one **PostgreSQL** transaction: lock both wallets, write a debit and a credit, record the transfer.
4. A trigger on that insert writes an **outbox** row in the same transaction.
5. The **Celery worker** polls the outbox and delivers each event as an HMAC-signed webhook. **Celery beat** schedules this and the ledger reconciliation through **RabbitMQ**.
6. **Prometheus** scrapes `/metrics`; **Jaeger** receives OpenTelemetry traces.

## How it stays correct

| Guarantee | How |
| --- | --- |
| Every transfer balances | One debit + one credit per transaction. A deferred constraint trigger rejects any transaction that doesn't net to zero at commit. |
| History can't be edited | `ledger_entries` is append-only; `UPDATE` and `DELETE` are rejected by a trigger. |
| No overdrafts | `wallets.balance` is updated by a trigger on every ledger insert, and `CHECK (balance >= 0)` guards user wallets. |
| No race conditions or deadlocks | Both wallets are locked with `SELECT … FOR UPDATE` in ascending UUID order. |
| No duplicate transfers on retry | Redis replays the stored response for a repeated `Idempotency-Key`. If Redis loses it, a unique `(user, key)` constraint in PostgreSQL replays the original transfer instead. |
| No lost or phantom events | The outbox row is written in the transfer's own transaction (transactional outbox); delivery is at-least-once with retries. |
| Balances match the ledger | A scheduled job compares every stored balance with `SUM(credits) − SUM(debits)`. |
| Money isn't created from nothing | Funding is a transfer from a per-currency **mint** wallet, the only wallet allowed to go negative. |

## Tech stack

| Component | Role | Port |
| --- | --- | --- |
| FastAPI | Web API, JWT auth, transfers | 8000 |
| PostgreSQL 16 | Wallets, ledger, transfers, outbox | 5432 |
| Redis 7 | Idempotency keys, rate limits | 6379 |
| RabbitMQ | Celery broker | 5672 |
| Celery worker / beat | Webhook delivery, reconciliation / scheduling | none |
| Prometheus | Request metrics | 9090 |
| Jaeger | Distributed traces | 16686 |

## Quick start

```bash
cp .env.example .env
docker compose up --build
```

| Service | URL |
| --- | --- |
| API docs (Swagger) | http://localhost:8000/docs |
| Prometheus | http://localhost:9090 |
| Jaeger | http://localhost:16686 |

Demo login: `wallet-demo` / `wallet-demo-password` (change it before sharing the environment).

### Make a transfer

<details open>
<summary>macOS / Linux (curl)</summary>

```bash
API=http://localhost:8000
json() { python3 -c "import sys, json; print(json.load(sys.stdin)['$1'])"; }

# 1. Log in
TOKEN=$(curl -s -X POST $API/auth/token -d 'username=wallet-demo&password=wallet-demo-password' | json access_token)
AUTH="Authorization: Bearer $TOKEN"

# 2. Create two wallets and fund the first with 100
A=$(curl -s -X POST $API/wallets -H "$AUTH" -H 'Content-Type: application/json' -d '{"currency":"USD"}' | json id)
B=$(curl -s -X POST $API/wallets -H "$AUTH" -H 'Content-Type: application/json' -d '{"currency":"USD"}' | json id)
curl -s -X POST "$API/admin/wallets/$A/credit?amount=100" -H "$AUTH"

# 3. Transfer 10
curl -s -X POST $API/transfers -H "$AUTH" -H 'Idempotency-Key: demo-1' -H 'Content-Type: application/json' \
  -d "{\"source_wallet_id\":\"$A\",\"destination_wallet_id\":\"$B\",\"amount\":\"10.00\",\"currency\":\"USD\"}"
```

</details>

<details>
<summary>Windows (PowerShell)</summary>

```powershell
$api = "http://localhost:8000"
$token = (Invoke-RestMethod -Method Post "$api/auth/token" -ContentType 'application/x-www-form-urlencoded' `
  -Body 'username=wallet-demo&password=wallet-demo-password').access_token
$auth = @{ Authorization = "Bearer $token" }

$a = Invoke-RestMethod -Method Post "$api/wallets" -Headers $auth -ContentType 'application/json' -Body '{"currency":"USD"}'
$b = Invoke-RestMethod -Method Post "$api/wallets" -Headers $auth -ContentType 'application/json' -Body '{"currency":"USD"}'
Invoke-RestMethod -Method Post "$api/admin/wallets/$($a.id)/credit?amount=100" -Headers $auth

Invoke-RestMethod -Method Post "$api/transfers" -Headers ($auth + @{ "Idempotency-Key" = "demo-1" }) -ContentType 'application/json' `
  -Body (ConvertTo-Json @{ source_wallet_id = $a.id; destination_wallet_id = $b.id; amount = "10.00"; currency = "USD" })
```

</details>

Send the same request again with the same `Idempotency-Key`: you get the original response (with `Idempotent-Replayed: true`) and no second transfer.

To pay another person, register them with `POST /auth/register` and use one of their wallet IDs as `destination_wallet_id`.

## API

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/auth/register` | Create a user (`ALLOW_REGISTRATION`) |
| `POST` | `/auth/token` | Log in, returns a JWT |
| `POST` | `/wallets` | Create a wallet in a currency |
| `GET` | `/wallets/{id}/balance` | Balance of a wallet you own |
| `POST` | `/transfers` | Transfer from your wallet to any user's wallet. Requires `Idempotency-Key` |
| `POST` | `/admin/wallets/{id}/credit` | Fund a wallet from the mint *(development only)* |
| `GET` | `/admin/reconcile` | Compare stored balances with the ledger *(development only)* |
| `GET` | `/health` · `/ready` | Liveness · readiness (503 if PostgreSQL or Redis is down) |
| `GET` | `/metrics` | Prometheus metrics |

## Testing

```bash
pip install -r requirements.txt
pytest -q                            # unit tests, no services needed
RUN_INTEGRATION_TESTS=1 pytest -q    # + integration tests against the running stack
```

The integration tests cover cross-user transfers, opposite-direction transfers running at once, idempotent replay (including after Redis loses the key), and reconciliation.

## Results

All 500 Locust users send transfers from **one shared wallet**: the worst case, because every transfer has to take the same row lock. The runs below were on a laptop (16 cores) with a single uvicorn process and the whole stack in Docker. The integrity columns were checked in PostgreSQL after each run.

| Run | Transfers | Failed | Throughput | p50 / p95 latency | Negative balances | Unbalanced transactions | Balance drift |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 500 users, 30 s (same as CI) | 862 | **0** | 29.7 /s | 8.6 s / 23 s | **0** | **0** | **0** |
| 500 users, 60 s | 1,955 | 100 (5.1%), all `503 Retry-After` | 33.5 /s | 8.3 s / 30 s | **0** | **0** | **0** |

What the numbers mean:
- No run produced a negative balance, an unbalanced ledger transaction, or a stored balance that disagrees with the ledger.
- The high latency comes from queueing: 500 users share one lock, so each request waits for the others. Transfers between different wallets don't contend this way.
- When the database connection pool stays saturated, a request gets `503` with `Retry-After` *before* any write. Its Idempotency-Key is released, so retrying is safe.
- Throughput ranged from 30 to 47 transfers/s across runs on the same laptop, depending on other load.

[`docs/benchmarks.md`](docs/benchmarks.md) repeats the test across 2, 100 and 1,000 wallets at 50 to 1,000 users. Spreading the traffic removed most of the 503s (22.4% at 1,000 users on 2 wallets, 0% on 100 or 1,000), but throughput stayed near 40 to 50 transfers/s. So the row lock is not the only limit on this setup. The likely next one is the single Uvicorn process sharing a laptop with the database and the load generator, though that has not been profiled.

Reproduce:

```bash
docker compose -f docker-compose.yml -f docker-compose.ci.yml up -d --build --wait
docker compose -f docker-compose.yml -f docker-compose.ci.yml exec web-api \
  locust -f /app/loadtest/locustfile.py --host http://web-api:8000 -u 500 -r 500 --run-time 30s --headless --csv /tmp/lt
docker compose -f docker-compose.yml -f docker-compose.ci.yml exec web-api python /app/loadtest/summarize.py /tmp/lt_stats.csv
curl -H "Authorization: Bearer $TOKEN" localhost:8000/admin/reconcile   # balances vs ledger
```

CI runs the 30-second test on every push and uploads the CSV and JSON results as a workflow artifact. On Windows, `.\loadtest\run.ps1` saves timestamped results.

## Configuration

Copy `.env.example` to `.env`. The defaults are for local development only.

| Variable | Purpose | Default |
| --- | --- | --- |
| `DATABASE_URL` | PostgreSQL connection (async) | local `wallet` DB |
| `REDIS_URL` | Idempotency and rate limiting | `redis://localhost:6379/0` |
| `CELERY_BROKER_URL` | RabbitMQ broker | local `amqp://` URL |
| `JWT_SECRET` | JWT signing secret | placeholder (**replace it**) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | JWT lifetime | `60` |
| `ALLOW_REGISTRATION` | Enable `POST /auth/register` | `true` |
| `RATE_LIMIT_PER_MINUTE` | Per user, or per IP when anonymous | `120` |
| `IDEMPOTENCY_TTL_SECONDS` | How long responses are kept for replay | `86400` |
| `OUTBOX_POLL_SECONDS` | Outbox polling interval | `5` |
| `RECONCILE_INTERVAL_SECONDS` | Ledger reconciliation interval | `300` |
| `WEBHOOK_URL` | Where events are delivered | local dev receiver |
| `WEBHOOK_SIGNING_SECRET` | HMAC key for webhooks | placeholder (**replace it**) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Trace exporter target | empty (off) |

## Project layout

```text
app/
  api.py              HTTP endpoints
  services/           transfer logic and ledger reconciliation
  idempotency.py      Redis idempotency middleware
  rate_limit.py       Redis rate-limit middleware
  worker.py           Celery tasks: outbox delivery, reconciliation
  models.py           SQLAlchemy models
alembic/versions/     schema migrations and database triggers
tests/                unit and integration tests
loadtest/             Locust scenario and result summary
```

## Production notes

This is a reference implementation. Before deploying it:

- Use managed PostgreSQL, Redis, and RabbitMQ with TLS, backups, and alerting, and keep secrets in a secret manager.
- `ENVIRONMENT=production` disables the development endpoints and refuses to start with placeholder secrets.
- Run exactly one `celery-beat`; scale `celery-worker` as needed.
- Behind a load balancer, start uvicorn with `--forwarded-allow-ips=<proxy IPs>` so anonymous rate limiting sees the real client IP.
- Set `ALLOW_REGISTRATION=false` if accounts should only be created by an operator.

## License

[MIT](LICENSE)
