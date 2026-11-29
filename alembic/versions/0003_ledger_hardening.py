"""Stored balances, mint wallets, DB-enforced double entry, and DB-level transfer idempotency.

- ``wallets.balance`` is maintained by a trigger on every ledger insert; a CHECK keeps
  user wallets non-negative. The ledger stays the source of truth (see reconciliation).
- ``wallets.is_system`` marks one "mint" wallet per currency. Funding is posted as a
  transfer from the mint, so every transaction is balanced.
- A deferred constraint trigger rejects any transaction whose entries don't net to zero.
- ``wallet_transfers (requested_by, idempotency_key)`` is unique, so a retried request
  that slips past Redis still cannot create a second transfer.

Revision ID: 0003_ledger_hardening
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_ledger_hardening"
down_revision = "0002_authentication"
branch_labels = None
depends_on = None

SIGNED = "CASE WHEN l.entry_type = 'credit' THEN l.amount ELSE -l.amount END"


def upgrade() -> None:
    op.add_column("wallets", sa.Column("is_system", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("wallets", sa.Column("balance", sa.Numeric(20, 8), server_default="0", nullable=False))
    op.create_index("uq_wallets_system_currency", "wallets", ["currency"], unique=True, postgresql_where=sa.text("is_system"))

    # Older dev "credit" calls wrote a single credit row with no counter-entry. Balance them
    # against a mint wallet so the double-entry trigger below holds for existing data too.
    op.execute(f"""
        INSERT INTO wallets (id, currency, is_system)
        SELECT gen_random_uuid(), t.currency, true
        FROM (
            SELECT MIN(w.currency) AS currency
            FROM ledger_entries l JOIN wallets w ON w.id = l.wallet_id
            GROUP BY l.transaction_id HAVING SUM({SIGNED}) <> 0
        ) t
        GROUP BY t.currency
        ON CONFLICT (currency) WHERE is_system DO NOTHING
    """)
    op.execute(f"""
        INSERT INTO ledger_entries (transaction_id, wallet_id, entry_type, amount)
        SELECT t.transaction_id, m.id,
               (CASE WHEN t.net > 0 THEN 'debit' ELSE 'credit' END)::entry_type, abs(t.net)
        FROM (
            SELECT l.transaction_id, MIN(w.currency) AS currency, SUM({SIGNED}) AS net
            FROM ledger_entries l JOIN wallets w ON w.id = l.wallet_id
            GROUP BY l.transaction_id HAVING SUM({SIGNED}) <> 0
        ) t
        JOIN wallets m ON m.is_system AND m.currency = t.currency
    """)
    op.execute(f"""
        UPDATE wallets w SET balance = s.total
        FROM (SELECT l.wallet_id, SUM({SIGNED}) AS total FROM ledger_entries l GROUP BY l.wallet_id) s
        WHERE w.id = s.wallet_id
    """)
    op.create_check_constraint("ck_wallets_balance_non_negative", "wallets", "is_system OR balance >= 0")

    op.execute("""
        CREATE OR REPLACE FUNCTION apply_ledger_entry_to_balance() RETURNS trigger AS $$
        BEGIN
          UPDATE wallets
             SET balance = balance + CASE WHEN NEW.entry_type = 'credit' THEN NEW.amount ELSE -NEW.amount END
           WHERE id = NEW.wallet_id;
          RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
    """)
    op.execute("""
        CREATE TRIGGER ledger_entries_apply_balance
        AFTER INSERT ON ledger_entries FOR EACH ROW EXECUTE FUNCTION apply_ledger_entry_to_balance();
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION assert_transaction_balanced() RETURNS trigger AS $$
        DECLARE net numeric;
        BEGIN
          SELECT COALESCE(SUM(CASE WHEN entry_type = 'credit' THEN amount ELSE -amount END), 0)
            INTO net FROM ledger_entries WHERE transaction_id = NEW.transaction_id;
          IF net <> 0 THEN
            RAISE EXCEPTION 'ledger transaction % is unbalanced by %', NEW.transaction_id, net;
          END IF;
          RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
    """)
    # Deferred: checked at COMMIT, after both legs of the transaction have been inserted.
    op.execute("""
        CREATE CONSTRAINT TRIGGER ledger_entries_double_entry
        AFTER INSERT ON ledger_entries DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION assert_transaction_balanced();
    """)

    op.add_column("wallet_transfers", sa.Column("requested_by", sa.UUID(), nullable=True))
    op.add_column("wallet_transfers", sa.Column("idempotency_key", sa.String(length=255), nullable=True))
    op.create_foreign_key("fk_wallet_transfers_requested_by_users", "wallet_transfers", "users", ["requested_by"], ["id"])
    op.create_unique_constraint("uq_transfers_requested_by_idempotency_key", "wallet_transfers", ["requested_by", "idempotency_key"])


def downgrade() -> None:
    # Lossy: mint wallets and their balancing entries remain (the ledger is append-only) but lose
    # ``is_system``, so upgrading again after a downgrade needs those wallets re-flagged by hand.
    op.drop_constraint("uq_transfers_requested_by_idempotency_key", "wallet_transfers", type_="unique")
    op.drop_constraint("fk_wallet_transfers_requested_by_users", "wallet_transfers", type_="foreignkey")
    op.drop_column("wallet_transfers", "idempotency_key")
    op.drop_column("wallet_transfers", "requested_by")
    op.execute("DROP TRIGGER IF EXISTS ledger_entries_double_entry ON ledger_entries")
    op.execute("DROP FUNCTION IF EXISTS assert_transaction_balanced()")
    op.execute("DROP TRIGGER IF EXISTS ledger_entries_apply_balance ON ledger_entries")
    op.execute("DROP FUNCTION IF EXISTS apply_ledger_entry_to_balance()")
    op.drop_constraint("ck_wallets_balance_non_negative", "wallets", type_="check")
    op.drop_index("uq_wallets_system_currency", table_name="wallets")
    op.drop_column("wallets", "balance")
    op.drop_column("wallets", "is_system")
