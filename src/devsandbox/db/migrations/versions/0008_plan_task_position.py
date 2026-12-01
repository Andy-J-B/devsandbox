"""0008_plan_task_position

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30

Adds an explicit presentation/approval order to plan tasks.  Execution still
follows dependency edges; position only controls how plans are listed and
reviewed.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_tasks_plan_position", "tasks", ["plan_id", "position"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_tasks_plan_position", table_name="tasks")
    op.drop_column("tasks", "position")
