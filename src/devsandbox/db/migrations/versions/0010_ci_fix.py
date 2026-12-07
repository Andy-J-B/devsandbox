"""0010_ci_fix

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-03

Adds the CI failure intake table and the optional per-project PR base branch
used by autonomous CI repair (plan 13).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("base_branch", sa.String(length=255), nullable=True))

    op.create_table(
        "ci_failures",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="github"),
        sa.Column("repository", sa.String(length=255), nullable=False),
        sa.Column("repo_url", sa.String(length=1024), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("run_attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("workflow_name", sa.String(length=255), nullable=False),
        sa.Column("workflow_path", sa.String(length=1024), nullable=True),
        sa.Column("event", sa.String(length=32), nullable=False),
        sa.Column("conclusion", sa.String(length=32), nullable=False),
        sa.Column("head_branch", sa.String(length=255), nullable=False),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column("base_branch", sa.String(length=255), nullable=False),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="received"),
        sa.Column("reason", sa.String(length=1024), nullable=True),
        sa.Column("fingerprint", sa.String(length=128), nullable=True),
        sa.Column("project_id", sa.String(length=64), nullable=True),
        sa.Column("pr_url", sa.String(length=1024), nullable=True),
        sa.Column("diagnostics_json", sa.JSON(), nullable=True),
        sa.Column("log_path", sa.String(length=1024), nullable=True),
        sa.Column("delivery_id", sa.String(length=128), nullable=True),
        sa.Column("verification_sha", sa.String(length=64), nullable=True),
        sa.Column("verification_status", sa.String(length=32), nullable=True),
        sa.Column("verification_run_id", sa.BigInteger(), nullable=True),
        sa.Column("verification_conclusion", sa.String(length=32), nullable=True),
        sa.Column("verification_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pr_ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("repair_depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("claimed_by", sa.String(length=255), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider",
            "repository",
            "run_id",
            "run_attempt",
            name="uq_ci_failures_run_attempt",
        ),
        sa.UniqueConstraint(
            "provider",
            "delivery_id",
            name="uq_ci_failures_delivery_id",
        ),
    )
    op.create_index(
        "ix_ci_failures_repository_sha",
        "ci_failures",
        ["repository", "head_sha"],
    )
    op.create_index(
        "ix_ci_failures_status_created",
        "ci_failures",
        ["status", "created_at"],
    )
    op.create_index("ix_ci_failures_fingerprint", "ci_failures", ["fingerprint"])


def downgrade() -> None:
    op.drop_index("ix_ci_failures_fingerprint", table_name="ci_failures")
    op.drop_index("ix_ci_failures_status_created", table_name="ci_failures")
    op.drop_index("ix_ci_failures_repository_sha", table_name="ci_failures")
    op.drop_table("ci_failures")
    op.drop_column("projects", "base_branch")
