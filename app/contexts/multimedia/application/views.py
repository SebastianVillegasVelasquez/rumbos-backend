"""An asset as the API shows it."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from pydantic import Field

from app.contexts.multimedia.domain.records import AssetRecord, AssetUsage
from app.core.paths import ASSETS_PATH
from app.enums import AssetKind
from app.shared.api_model import ApiModel


class AssetRead(ApiModel):
    """An asset as the API shows it. URLs are relative to the API root."""

    id: uuid.UUID
    kind: AssetKind
    mime: str
    width: int | None  # images only
    height: int | None
    duration_seconds: float | None  # audio only
    page_count: int | None  # documents only
    bytes: int
    url: str
    thumb_url: str | None  # backgrounds and images only
    title: str
    credit: str | None
    license: str | None
    original_filename: str | None
    created_at: datetime
    # An audio track's cover (audio only): its asset and where to fetch it.
    cover_asset_id: uuid.UUID | None
    cover_url: str | None

    @classmethod
    def from_record(cls, record: AssetRecord) -> "AssetRead":
        return cls(
            id=record.id,
            kind=record.kind,
            mime=record.mime,
            width=record.width,
            height=record.height,
            duration_seconds=record.duration_seconds,
            page_count=record.page_count,
            bytes=record.size_bytes,
            url=f"{ASSETS_PATH}/{record.id}",
            thumb_url=(
                f"{ASSETS_PATH}/{record.id}/thumb"
                if record.kind.has_thumbnail
                else None
            ),
            title=record.title,
            credit=record.credit,
            license=record.license,
            # A document's file name is never shown: it can carry names and
            # case numbers, and nothing needs it.
            original_filename=(
                None if record.kind is AssetKind.DOCUMENT else record.original_filename
            ),
            created_at=record.created_at,
            cover_asset_id=record.cover_asset_id,
            cover_url=(
                f"{ASSETS_PATH}/{record.cover_asset_id}"
                if record.cover_asset_id
                else None
            ),
        )


class AssetUploadRead(AssetRead):
    """The answer to `POST /assets`: the asset, and what the editor should know
    about how the upload went (`cover_dropped`: the picture found inside the
    audio could not be used, so the track has no cover)."""

    warnings: list[str] = Field(default_factory=list)

    @classmethod
    def from_upload(
        cls, record: AssetRecord, warnings: Sequence[str] = ()
    ) -> "AssetUploadRead":
        return cls(
            **AssetRead.from_record(record).model_dump(), warnings=list(warnings)
        )


class AssetListItem(AssetRead):
    usage: AssetUsage
    # False when a file of the asset (original or thumbnail) is missing from the
    # storage. Read live; see `multimedia.application.availability`.
    available: bool

    @classmethod
    def from_record_and_usage(
        cls, record: AssetRecord, usage: AssetUsage, *, available: bool
    ) -> "AssetListItem":
        return cls(
            **AssetRead.from_record(record).model_dump(),
            usage=usage,
            available=available,
        )


class AssetList(ApiModel):
    items: list[AssetListItem]
    total: int  # matches of the filters, ignoring limit/offset
    limit: int
    offset: int
