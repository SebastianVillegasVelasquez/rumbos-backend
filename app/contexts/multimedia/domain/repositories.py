"""The repositories this context depends on (see `app.repositories.protocols` for
the contract they all share)."""

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Protocol

from app.contexts.multimedia.domain.records import (
    AssetAuditEntry,
    AssetCreate,
    AssetRecord,
    AssetReferences,
    AssetUpdate,
    AssetUsage,
)
from app.enums import AssetKind, AssetScope


class AppMetaRepository(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def set_if_absent(self, key: str, value: str) -> str:
        """Stores `value` unless the key already has one; returns what the key
        holds afterwards (safe against simultaneous starters)."""
        ...

    async def set(self, key: str, value: str) -> None:
        """Stores `value`, replacing any previous one."""
        ...


class AssetRepository(Protocol):
    async def get_by_id(self, asset_id: uuid.UUID) -> AssetRecord | None: ...

    async def get_many(
        self, asset_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, AssetRecord]:
        """The assets that exist among `asset_ids`, by id."""
        ...

    async def find_by_hash(
        self, kind: AssetKind, sha256: str, *, library: bool = False
    ) -> AssetRecord | None:
        """The asset of this kind with these bytes: the caller's own, else the
        library's. With `library`, only the library's."""
        ...

    async def total_bytes(self) -> int:
        """Sum of the stored size of every asset (what the quota counts)."""
        ...

    async def create(self, data: AssetCreate) -> AssetRecord:
        """Raises `AssetAlreadyExistsError` if the kind and hash already exist."""
        ...

    async def list_created_before(self, cutoff: datetime) -> list[AssetRecord]:
        """Every asset created before `cutoff`, oldest first."""
        ...

    async def count(self) -> int:
        """How many assets exist (the system scope counts every tenant's)."""
        ...

    async def list_all(self) -> list[AssetRecord]:
        """Every asset, quarantined ones included, oldest first. For the
        operator's tools: the system scope shows every tenant's."""
        ...

    async def references(
        self, asset_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, AssetReferences]:
        """The draft maps, skins and publications that use each asset (the same
        rule as `usage`, which only counts). Every requested id is in the result."""
        ...

    async def list_recent(self, limit: int) -> list[AssetRecord]:
        """The `limit` newest assets, newest first."""
        ...

    async def update_metadata(
        self, asset_id: uuid.UUID, data: AssetUpdate
    ) -> AssetRecord | None:
        """Applies only the fields set in `data`. None if there is no such asset."""
        ...

    async def usage(
        self, asset_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, AssetUsage]:
        """What references each asset, counted in a handful of queries (never one
        per asset). Every requested id is in the result, zeros included."""
        ...

    async def delete_if_unused(self, asset_id: uuid.UUID) -> bool:
        """Removes the row in ONE statement that also checks nothing references
        it. False if there is no such asset; raises `AssetInUseError` if it is
        referenced. Does not touch the stored files."""
        ...

    async def set_cover(
        self, asset_id: uuid.UUID, cover_id: uuid.UUID | None
    ) -> tuple[AssetRecord, uuid.UUID | None] | None:
        """Points the audio track at `cover_id` (None: no cover) and returns the
        track and the cover it had before, in ONE transaction. None if there is
        no such audio track. Does not touch the stored files, and does not delete
        the previous cover: that is the caller's to release."""
        ...

    async def cover_in_service(self, cover_id: uuid.UUID) -> bool:
        """Whether some audio track that is not quarantined has this cover: a
        cover is served only while one does."""
        ...

    async def set_quarantine(
        self, asset_id: uuid.UUID, reason: str | None, now: datetime
    ) -> tuple[AssetRecord, bool] | None:
        """Quarantines the asset with `reason`, or releases it with None, and
        records the action, in ONE transaction. Returns the asset and whether
        anything changed (quarantining a quarantined asset, or releasing a free
        one, changes nothing and records nothing); None if there is no such
        asset. For the operator's tools: it needs the system scope."""
        ...

    async def record_event(
        self, asset_id: uuid.UUID, action: str, reason: str | None
    ) -> None:
        """Appends a line to the asset's audit trail."""
        ...

    async def audit_events(self, asset_id: uuid.UUID) -> list[AssetAuditEntry]:
        """The asset's audit trail, oldest first."""
        ...

    async def list_audio(self) -> list[AssetRecord]:
        """Every audio track, quarantined ones included, oldest first. For the
        operator's tools: the system scope shows every tenant's."""
        ...

    async def list(
        self,
        kind: AssetKind | None,
        q: str | None,
        limit: int,
        offset: int,
        scope: AssetScope = AssetScope.TENANT,
    ) -> tuple[list[AssetRecord], int]:
        """Assets newest first and the total before paging. `q` is a
        case-insensitive substring match on title and credit. `scope` picks the
        caller's own assets or the shared library; quarantined assets are never
        listed."""
        ...
