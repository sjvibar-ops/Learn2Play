
"""Add social account identities and local-password capability.

Revision ID: 6d91c4a8e2f0
Revises: 83ca40c9f279
"""

from alembic import op
import sqlalchemy as sa


revision = "6d91c4a8e2f0"
down_revision = "83ca40c9f279"
branch_labels = None
depends_on = None


def upgrade():
    # Existing accounts retain local password authentication.
    op.add_column(
        "users",
        sa.Column(
            "has_local_password",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )

    op.create_table(
        "social_accounts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("provider_user_id", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "provider",
            "provider_user_id",
            name="uq_social_account_provider_identity",
        ),
        sa.UniqueConstraint(
            "user_id",
            "provider",
            name="uq_social_account_user_provider",
        ),
        sa.CheckConstraint(
            "provider IN ('google', 'discord', 'apple')",
            name="ck_social_account_provider",
        ),
        sa.CheckConstraint(
            "length(trim(provider_user_id)) > 0",
            name="ck_social_account_provider_user_id",
        ),
    )

    op.create_index(
        "ix_social_accounts_user_id",
        "social_accounts",
        ["user_id"],
        unique=False,
    )

    # Keep direct client access disabled on PostgreSQL deployments.
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "ALTER TABLE public.social_accounts ENABLE ROW LEVEL SECURITY"
        )
        op.execute(
            "REVOKE ALL ON TABLE public.social_accounts FROM PUBLIC"
        )

        for role in ("anon", "authenticated"):
            op.execute(
                f"""
                DO $$ BEGIN
                    IF EXISTS (
                        SELECT 1
                        FROM pg_roles
                        WHERE rolname = '{role}'
                    ) THEN
                        REVOKE ALL ON TABLE public.social_accounts
                        FROM {role};
                    END IF;
                END $$
                """
            )


def downgrade():
    raise RuntimeError(
        "Preserve social identity history through a reviewed forward migration."
    )
