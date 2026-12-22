# Public sandbox on free plans

API on Railway Free, PostgreSQL on Neon Free, Redis on Upstash Free. Do not add a payment card or upgrade a plan.

No Celery worker or RabbitMQ runs here: a polling worker would use up the free credit. Transfer events stay in the
outbox table until the nightly reset, so webhook delivery is something to try locally with Docker Compose.

## 1. Accounts (once)

1. Neon: create a project and copy the **direct** (not pooled) connection string.
2. Upstash: create a Redis database and copy the `rediss://` URL.
3. Railway: New project, Deploy from GitHub repo, pick this repository.

## 2. Railway variables

| Variable | Value |
| --- | --- |
| `ENVIRONMENT` | `production` |
| `SANDBOX_MODE` | `true` |
| `RATE_LIMIT_PER_MINUTE` | `120` |
| `DATABASE_URL` | `postgresql+asyncpg://USER:PASSWORD@HOST/DB?ssl=require` |
| `ALEMBIC_DATABASE_URL` | `postgresql+psycopg2://USER:PASSWORD@HOST/DB?sslmode=require` |
| `REDIS_URL` | the Upstash `rediss://` URL |
| `JWT_SECRET` | output of `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `BOOTSTRAP_PASSWORD` | another random value |
| `WEBHOOK_SIGNING_SECRET` | another random value |

Then generate a public domain under Settings, Networking. Do not add a monitor that pings `/ready`: it would keep
Neon awake and spend the monthly compute hours.

## 3. Nightly reset

Add the repository secret `SANDBOX_DATABASE_URL` (`postgresql://USER:PASSWORD@HOST/DB?sslmode=require`) on GitHub.
The `reset-sandbox` workflow empties the database every night. It does nothing while the secret is unset.

## 4. Check it

Open `/docs`, register a user, create two wallets, fund one (up to 1,000) and transfer twice with the same
`Idempotency-Key`. The second reply carries `Idempotent-Replayed: true` and money moves once.
`GET /admin/reconcile` should report `ok`.
