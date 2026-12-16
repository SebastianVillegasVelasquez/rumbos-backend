"""bubbles: lesson text

A nullable column; existing rows are untouched. The downgrade drops the texts.

Revision ID: a1d4f7c0b358
Revises: a4d7e1b9c352
Create Date: 2026-12-16 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1d4f7c0b358"
down_revision: Union[str, Sequence[str], None] = "a4d7e1b9c352"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bubbles", sa.Column("lesson_text", sa.String(600), nullable=True))


def downgrade() -> None:
    op.drop_column("bubbles", "lesson_text")
