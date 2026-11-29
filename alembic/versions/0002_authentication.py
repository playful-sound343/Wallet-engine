"""Add users and wallet ownership for JWT authentication."""
from alembic import op
import sqlalchemy as sa

revision = "0002_authentication"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("username", sa.String(length=100), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.add_column("wallets", sa.Column("owner_id", sa.UUID(), nullable=True))
    op.create_foreign_key("fk_wallets_owner_id_users", "wallets", "users", ["owner_id"], ["id"])
    op.create_index("ix_wallets_owner_id", "wallets", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_wallets_owner_id", table_name="wallets")
    op.drop_constraint("fk_wallets_owner_id_users", "wallets", type_="foreignkey")
    op.drop_column("wallets", "owner_id")
    op.drop_table("users")
