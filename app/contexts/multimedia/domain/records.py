import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from app.enums import AssetKind
from app.shared.api_model import ApiModel

TITLE_MAX_LENGTH = 120
DOCUMENT_TITLE_MAX_LENGTH = 200
CREDIT_MAX_LENGTH = 300
LICENSE_MAX_LENGTH = 120
FILENAME_MAX_LENGTH = 255

# The longest any kind allows; the service holds every kind but a document to
# `TITLE_MAX_LENGTH`.
AssetTitle = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=DOCUMENT_TITLE_MAX_LENGTH
    ),
]
AssetCredit = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=CREDIT_MAX_LENGTH)
]


class AssetRecord(ApiModel):
    """The `assets` row: what repositories return. Carries the hash (ETag)."""

    id: uuid.UUID
    kind: AssetKind
    mime: str
    width: int | None  # none for audio
    height: int | None
    size_bytes: int
    sha256: str
    title: str
    credit: str | None
    original_filename: str | None
    created_at: datetime
    # None: a library track, shared by every tenant.
    tenant_id: uuid.UUID | None = None
    duration_seconds: float | None = None  # audio only
    page_count: int | None = None  # documents only
    license: str | None = None
    uploaded_by_sub: str | None = None
    rights_declared_at: datetime | None = None
    quarantined_at: datetime | None = None
    quarantine_reason: str | None = None
    # The cover asset of an audio track.
    cover_asset_id: uuid.UUID | None = None

    @property
    def is_library(self) -> bool:
        return self.tenant_id is None

    @property
    def is_quarantined(self) -> bool:
        return self.quarantined_at is not None


class AssetAuditEntry(ApiModel):
    """One line of an asset's audit trail."""

    action: str  # created, quarantined or released
    reason: str | None
    created_at: datetime


class AssetCreate(ApiModel):
    """What a repository needs to store a new asset."""

    id: uuid.UUID
    kind: AssetKind
    mime: str
    width: int | None = None
    height: int | None = None
    size_bytes: int
    sha256: str
    title: str
    credit: str | None = None
    original_filename: str | None = None
    duration_seconds: float | None = None
    page_count: int | None = None
    license: str | None = None
    # The rights trail of an audio or document upload.
    uploaded_by_sub: str | None = None
    rights_declared_at: datetime | None = None
    # An audio track's cover (an existing asset of kind `cover`).
    cover_asset_id: uuid.UUID | None = None


class AssetUsage(ApiModel):
    """How many things reference an asset (an asset in use cannot be deleted)."""

    maps: int = 0  # draft maps whose background, music or content image it is
    skins: int = 0  # skins that mention it
    publications: int = 0  # publications (snapshots) that list it
    tracks: int = 0  # audio tracks that have it as their cover

    @property
    def total(self) -> int:
        return self.maps + self.skins + self.publications + self.tracks


class ReferencingMap(ApiModel):
    id: uuid.UUID
    title: str


class ReferencingSkin(ApiModel):
    id: uuid.UUID
    name: str


class ReferencingPublication(ApiModel):
    course_map_id: uuid.UUID
    number: int


class ReferencingTrack(ApiModel):
    id: uuid.UUID
    title: str


class AssetReferences(ApiModel):
    """What points at an asset, by name: for the operator's tools, which need
    more than `AssetUsage`'s counts to say what a missing file breaks."""

    maps: list[ReferencingMap] = Field(default_factory=list)
    skins: list[ReferencingSkin] = Field(default_factory=list)
    publications: list[ReferencingPublication] = Field(default_factory=list)
    tracks: list[ReferencingTrack] = Field(default_factory=list)


class AssetUpdate(ApiModel):
    """Partial update: only fields present are applied. `credit: null` clears it."""

    title: AssetTitle | None = None
    credit: AssetCredit | None = None

    @field_validator("credit")
    @classmethod
    def _empty_credit_is_none(cls, value: str | None) -> str | None:
        return value or None

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        sent = self.model_fields_set
        if not sent:
            raise ValueError("at least one field must be provided")
        if "title" in sent and self.title is None:
            raise ValueError("title cannot be null")
        return self
