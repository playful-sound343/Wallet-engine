"""Cross-check the trigger-maintained balances against the append-only ledger (the source of truth)."""
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_SIGNED = "CASE WHEN l.entry_type = 'credit' THEN l.amount ELSE -l.amount END"

BALANCE_DRIFT = text(f"""
    SELECT w.id, w.balance, COALESCE(SUM({_SIGNED}), 0) AS ledger_balance
    FROM wallets w LEFT JOIN ledger_entries l ON l.wallet_id = w.id
    GROUP BY w.id, w.balance
    HAVING w.balance <> COALESCE(SUM({_SIGNED}), 0)
    LIMIT :limit
""")

UNBALANCED_TRANSACTIONS = text(f"""
    SELECT l.transaction_id, SUM({_SIGNED}) AS net
    FROM ledger_entries l
    GROUP BY l.transaction_id
    HAVING SUM({_SIGNED}) <> 0
    LIMIT :limit
""")


@dataclass
class ReconciliationReport:
    balance_drift: list[dict] = field(default_factory=list)
    unbalanced_transactions: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.balance_drift and not self.unbalanced_transactions


async def reconcile(session: AsyncSession, limit: int = 100) -> ReconciliationReport:
    """Full scan; run it from the periodic worker task or on demand, not on the request path."""
    drift = (await session.execute(BALANCE_DRIFT, {"limit": limit})).mappings().all()
    unbalanced = (await session.execute(UNBALANCED_TRANSACTIONS, {"limit": limit})).mappings().all()
    return ReconciliationReport(
        balance_drift=[{"wallet_id": str(r["id"]), "stored": str(r["balance"]), "ledger": str(r["ledger_balance"])} for r in drift],
        unbalanced_transactions=[{"transaction_id": str(r["transaction_id"]), "net": str(r["net"])} for r in unbalanced],
    )
