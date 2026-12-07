"""passback: courses whose results may be sent, per tenant

Used only while `PASSBACK_COURSE_ALLOWLIST` is on. The upgrade creates an empty
table and touches no existing row, so nothing changes until the setting is on.
The downgrade drops the list; turn the setting off first.

Revision ID: f3a9c6e2b745
Revises: d8b2f4a6c913
Create Date: 2026-12-07 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f3a9c6e2b745'
down_revision: Union[str, Sequence[str], None] = 'd8b2f4a6c913'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'passback_courses',
        sa.Column('tenant_id', sa.Uuid(), nullable=False),
        sa.Column('moodle_course_id', sa.Integer(), nullable=False),
        sa.Column('send_from', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_passback_courses_tenant_course',
        'passback_courses',
        ['tenant_id', 'moodle_course_id'],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table('passback_courses')
