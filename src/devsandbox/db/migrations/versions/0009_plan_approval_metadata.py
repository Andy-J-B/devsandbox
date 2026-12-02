"""0009_plan_approval_metadata

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30

Stores the human approval note, conditions, and warning acknowledgement on a
plan so the review decision is auditable alongside the graph.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("plans", sa.Column("approval_note", sa.Text(), nullable=True))
    op.add_column("plans", sa.Column("approval_conditions_json", sa.JSON(), nullable=True))
    op.add_column(
        "plans",
        sa.Column(
            "warnings_acknowledged",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("plans", "warnings_acknowledged")
    op.drop_column("plans", "approval_conditions_json")
    op.drop_column("plans", "approval_note")
