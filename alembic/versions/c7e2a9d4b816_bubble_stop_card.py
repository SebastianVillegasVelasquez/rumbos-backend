"""bubbles: stop card

A nullable column; existing rows are untouched. The downgrade drops the cards.

Revision ID: c7e2a9d4b816
Revises: b3c8e5a1d726
Create Date: 2026-12-30 21:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c7e2a9d4b816"
down_revision: Union[str, Sequence[str], None] = "b3c8e5a1d726"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "bubbles",
        sa.Column("stop", postgresql.JSONB(none_as_null=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("bubbles", "stop")
