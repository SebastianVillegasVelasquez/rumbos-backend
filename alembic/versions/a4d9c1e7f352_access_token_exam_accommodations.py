"""access tokens carry the student's exam accommodations

The plugin signs what a teacher granted a student for the exams: more time (a
percent) and an exam without the listening section. Like the Moodle user id, they
are kept only on the short-lived access token; an attempt freezes them in its
policy when it starts. Additive: tokens issued before this have none.

Revision ID: a4d9c1e7f352
Revises: c7e2a9d4b816
Create Date: 2026-12-31 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a4d9c1e7f352'
down_revision: Union[str, Sequence[str], None] = 'c7e2a9d4b816'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'access_tokens',
        sa.Column('exam_extra_time', sa.Integer(), server_default='0', nullable=False),
    )
    op.add_column(
        'access_tokens',
        sa.Column(
            'exam_no_listening',
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column('access_tokens', 'exam_no_listening')
    op.drop_column('access_tokens', 'exam_extra_time')
