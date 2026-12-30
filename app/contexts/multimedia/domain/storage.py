"""What the context needs from wherever asset bytes live.

`AssetStorage` is the seam for a later S3/CDN adapter: services only ever call
`put`, `get` and `delete` with an opaque key, never touch paths.
"""

import uuid
from collections.abc import Collection
from typing import Protocol


def content_key(asset_id: uuid.UUID) -> str:
    return str(asset_id)


def thumb_key(asset_id: uuid.UUID) -> str:
    return f"{asset_id}.thumb"


def keys_of(asset_id: uuid.UUID, *, has_thumbnail: bool) -> list[str]:
    """Every key an asset keeps files under."""
    keys = [content_key(asset_id)]
    if has_thumbnail:
        keys.append(thumb_key(asset_id))
    return keys


class AssetFileMissingError(Exception):
    """The database knows the asset but the storage has no bytes for it."""


class AssetStorage(Protocol):
    async def put(self, key: str, data: bytes) -> None:
        """Stores `data` under `key`, replacing anything there. All or nothing."""
        ...

    async def get(self, key: str) -> bytes:
        """Raises `AssetFileMissingError` if there is nothing under `key`."""
        ...

    async def delete(self, key: str) -> None:
        """Removes `key` if present. Only used to undo a failed upload."""
        ...

    async def present(self, keys: Collection[str]) -> set[str]:
        """The subset of `keys` that has bytes in the storage. A cheap existence
        check (no content is read); it never raises for a missing key."""
        ...
