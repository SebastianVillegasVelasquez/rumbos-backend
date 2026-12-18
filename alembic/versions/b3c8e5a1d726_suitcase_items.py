"""suitcase items

The keepsakes a student puts in the closing suitcase, per tenant, course and
user. A new table; nothing existing changes. The downgrade drops it.

Revision ID: b3c8e5a1d726
Revises: a1d4f7c0b358
Create Date: 2026-12-18 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b3c8e5a1d726"
down_revision: Union[str, Sequence[str], None] = "a1d4f7c0b358"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "suitcase_items",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("moodle_course_id", sa.Integer(), nullable=False),
        sa.Column("sub", sa.String(length=128), nullable=False),
        sa.Column("step_key", sa.String(length=80), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "moodle_course_id",
            "sub",
            "step_key",
            name="uq_suitcase_items_user_step",
        ),
    )
    op.create_index(
        op.f("ix_suitcase_items_tenant_id"), "suitcase_items", ["tenant_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_suitcase_items_tenant_id"), table_name="suitcase_items")
    op.drop_table("suitcase_items")
