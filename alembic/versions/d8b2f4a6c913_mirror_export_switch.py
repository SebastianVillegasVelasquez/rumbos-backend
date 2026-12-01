"""mirror export: a per-tenant switch apart from the results endpoint

Until now `tenants.mirror_endpoint` did two things: it said where results go and
it turned the exam mirror on. `tenants.mirror_export` takes the second over, off
by default, so an endpoint alone sends plain results.

A tenant that already has an endpoint is mirroring today, so the upgrade turns
its export on and nothing changes for it. Only `tenants` is written: no outbox,
definition or audit row is touched.

The downgrade refuses while a tenant has an endpoint with the export off: the
previous code reads any endpoint as "mirror on", so going back would start the
mirror for that tenant. Clear those endpoints first (`mirror configure --off`).

Revision ID: d8b2f4a6c913
Revises: c7a3f9e1d542
Create Date: 2026-12-01 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd8b2f4a6c913'
down_revision: Union[str, Sequence[str], None] = 'c7a3f9e1d542'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'tenants',
        sa.Column(
            'mirror_export',
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.execute(
        'UPDATE tenants SET mirror_export = true WHERE mirror_endpoint IS NOT NULL'
    )


def downgrade() -> None:
    results_only = op.get_bind().execute(
        sa.text(
            'SELECT count(*) FROM tenants '
            'WHERE mirror_endpoint IS NOT NULL AND NOT mirror_export'
        )
    ).scalar_one()
    if results_only:
        raise RuntimeError(
            f'{results_only} tenant(s) have a results endpoint with the mirror export '
            'off. The previous version would turn their mirror on. Run '
            '`python -m app.scripts.mirror configure --tenant <id> --off` for each, '
            'then downgrade.'
        )
    op.drop_column('tenants', 'mirror_export')
