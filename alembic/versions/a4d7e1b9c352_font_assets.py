"""font assets

A WOFF2 used by a level's theme: tenant-owned, with no dimensions and no duration.

Revision ID: a4d7e1b9c352
Revises: f3a9c6e2b745
Create Date: 2026-12-10

"""

from collections.abc import Sequence

from alembic import op

revision: str = "a4d7e1b9c352"
down_revision: str | Sequence[str] | None = "f3a9c6e2b745"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COMMON = (
    "(kind = 'audio' AND width IS NULL AND height IS NULL"
    " AND duration_seconds > 0 AND credit IS NOT NULL)"
    " OR (kind = 'cover' AND width IS NOT NULL AND height IS NOT NULL"
    " AND duration_seconds IS NULL)"
)
KIND_FIELDS = (
    _COMMON
    + " OR (kind IN ('document', 'font') AND width IS NULL AND height IS NULL"
    " AND duration_seconds IS NULL AND tenant_id IS NOT NULL)"
    " OR (kind NOT IN ('audio', 'cover', 'document', 'font') AND width IS NOT NULL"
    " AND height IS NOT NULL AND duration_seconds IS NULL"
    " AND tenant_id IS NOT NULL)"
)
OLD_KIND_FIELDS = (
    _COMMON
    + " OR (kind = 'document' AND width IS NULL AND height IS NULL"
    " AND duration_seconds IS NULL AND tenant_id IS NOT NULL)"
    " OR (kind NOT IN ('audio', 'cover', 'document') AND width IS NOT NULL"
    " AND height IS NOT NULL AND duration_seconds IS NULL"
    " AND tenant_id IS NOT NULL)"
)


def upgrade() -> None:
    op.drop_constraint("ck_assets_kind_fields", "assets", type_="check")
    op.create_check_constraint("ck_assets_kind_fields", "assets", KIND_FIELDS)


def downgrade() -> None:
    # Fails while font assets exist, which is right: they could not be described.
    op.drop_constraint("ck_assets_kind_fields", "assets", type_="check")
    op.create_check_constraint("ck_assets_kind_fields", "assets", OLD_KIND_FIELDS)
