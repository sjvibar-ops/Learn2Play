"""Restore the appointment meeting_room column when absent.

Revision ID: 7a41e9c2d5b8
Revises: 6d91c4a8e2f0
"""

import sqlalchemy as sa
from alembic import op


revision = "7a41e9c2d5b8"
down_revision = "6d91c4a8e2f0"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("appointments")}
    unique_constraints = inspector.get_unique_constraints("appointments")
    meeting_room_is_unique = any(
        constraint.get("column_names") == ["meeting_room"]
        for constraint in unique_constraints
    )

    if "meeting_room" not in columns or not meeting_room_is_unique:
        with op.batch_alter_table("appointments") as batch_op:
            if "meeting_room" not in columns:
                batch_op.add_column(sa.Column("meeting_room", sa.String(length=80), nullable=True))
            if not meeting_room_is_unique:
                batch_op.create_unique_constraint(
                    "uq_appointments_meeting_room", ["meeting_room"]
                )


def downgrade():
    raise RuntimeError(
        "Retain appointment meeting-room assignments through a reviewed forward migration."
    )
