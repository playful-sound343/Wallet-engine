"""Create wallet, immutable ledger, transfer, and outbox tables.

Revision ID: 0001_initial
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    entry_type = sa.Enum("debit", "credit", name="entry_type")
    outbox_status = sa.Enum("pending", "processing", "dispatched", "failed", name="outbox_status")
    # ``op.create_table`` creates PostgreSQL enum types used by its columns.
    # Creating them here as well makes a fresh migration attempt issue the
    # same CREATE TYPE twice (and the API then exits before it can start).
    op.create_table(
        "wallets",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("currency = upper(currency)", name="ck_wallets_currency_upper"),
    )
    op.create_table(
        "wallet_transfers",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_wallet_id", sa.UUID(), nullable=False),
        sa.Column("destination_wallet_id", sa.UUID(), nullable=False),
        sa.Column("amount", sa.Numeric(20, 8), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["source_wallet_id"], ["wallets.id"]),
        sa.ForeignKeyConstraint(["destination_wallet_id"], ["wallets.id"]),
        sa.CheckConstraint("amount > 0", name="ck_transfers_amount_positive"),
        sa.CheckConstraint("source_wallet_id <> destination_wallet_id", name="ck_transfers_distinct_wallets"),
    )
    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("transaction_id", sa.UUID(), nullable=False),
        sa.Column("wallet_id", sa.UUID(), nullable=False),
        sa.Column("entry_type", entry_type, nullable=False),
        sa.Column("amount", sa.Numeric(20, 8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["wallet_id"], ["wallets.id"]),
        sa.CheckConstraint("amount > 0", name="ck_ledger_amount_positive"),
    )
    op.create_index("ix_ledger_entries_wallet_created", "ledger_entries", ["wallet_id", "created_at"])
    op.create_index("ix_ledger_entries_transaction", "ledger_entries", ["transaction_id"])
    op.create_table(
        "outbox",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("aggregate_id", sa.UUID(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", outbox_status, server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_type", "aggregate_id", name="uq_outbox_event_aggregate"),
    )
    op.create_index("ix_outbox_pending", "outbox", ["status", "available_at"])
    op.execute("""
        CREATE OR REPLACE FUNCTION enqueue_transfer_outbox() RETURNS trigger AS $$
        BEGIN
          INSERT INTO outbox (id, event_type, aggregate_id, payload)
          VALUES (gen_random_uuid(), 'transfer.completed', NEW.id,
            jsonb_build_object('transfer_id', NEW.id, 'source_wallet_id', NEW.source_wallet_id,
              'destination_wallet_id', NEW.destination_wallet_id, 'amount', NEW.amount, 'currency', NEW.currency));
          RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
    """)
    op.execute("""
        CREATE TRIGGER wallet_transfer_outbox_trigger
        AFTER INSERT ON wallet_transfers FOR EACH ROW EXECUTE FUNCTION enqueue_transfer_outbox();
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION reject_ledger_mutation() RETURNS trigger AS $$
        BEGIN
          RAISE EXCEPTION 'ledger_entries is append-only';
        END;
        $$ LANGUAGE plpgsql;
    """)
    op.execute("""
        CREATE TRIGGER ledger_entries_append_only
        BEFORE UPDATE OR DELETE ON ledger_entries
        FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS ledger_entries_append_only ON ledger_entries")
    op.execute("DROP FUNCTION IF EXISTS reject_ledger_mutation()")
    op.execute("DROP TRIGGER IF EXISTS wallet_transfer_outbox_trigger ON wallet_transfers")
    op.execute("DROP FUNCTION IF EXISTS enqueue_transfer_outbox()")
    op.drop_index("ix_outbox_pending", table_name="outbox")
    op.drop_table("outbox")
    op.drop_index("ix_ledger_entries_transaction", table_name="ledger_entries")
    op.drop_index("ix_ledger_entries_wallet_created", table_name="ledger_entries")
    op.drop_table("ledger_entries")
    op.drop_table("wallet_transfers")
    op.drop_table("wallets")
    sa.Enum(name="outbox_status").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="entry_type").drop(op.get_bind(), checkfirst=True)
