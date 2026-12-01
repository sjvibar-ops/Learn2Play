"""Restore missing mentor availability tables when absent.

Revision ID: 8c5d2e71a903
Revises: 7a41e9c2d5b8
"""

import sqlalchemy as sa
from alembic import op


revision = "8c5d2e71a903"
down_revision = "7a41e9c2d5b8"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    if "mentor_availability" not in tables:
        op.create_table(
            "mentor_availability",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("mentor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("weekday", sa.Integer(), nullable=False),
            sa.Column("start_time", sa.String(length=5), nullable=False),
            sa.Column("end_time", sa.String(length=5), nullable=False),
            sa.UniqueConstraint(
                "mentor_id", "weekday", "start_time", "end_time",
            ),
        )
        op.create_index(
            "ix_mentor_availability_mentor_id",
            "mentor_availability",
            ["mentor_id"],
        )

    if "mentor_unavailable_dates" not in tables:
        op.create_table(
            "mentor_unavailable_dates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("mentor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("unavailable_date", sa.Date(), nullable=False),
            sa.UniqueConstraint(
                "mentor_id", "unavailable_date",
            ),
        )
        op.create_index(
            "ix_mentor_unavailable_dates_mentor_id",
            "mentor_unavailable_dates",
            ["mentor_id"],
        )


def downgrade():
    raise RuntimeError(
        "Retain mentor availability and unavailable-date records through a reviewed forward migration."
    )
