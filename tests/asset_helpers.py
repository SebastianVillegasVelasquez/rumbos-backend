"""Plain helpers for tests that upload images through the API."""

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from uuid_utils.compat import uuid7

from app.contexts.access.infrastructure.scope import SYSTEM, bind_scope
from app.contexts.multimedia.domain.records import AssetCreate, AssetRecord
from app.contexts.multimedia.infrastructure.asset_repository import (
    SqlAlchemyAssetRepository,
)
from app.enums import AssetKind
from app.models import Asset
from tests import images


async def upload(
    client: httpx.AsyncClient,
    data: bytes,
    kind: str = "bubble",
    *,
    content_type: str = "image/png",
    filename: str = "pic.png",
) -> httpx.Response:
    return await client.post(
        "/assets",
        data={"kind": kind},
        files={"file": (filename, data, content_type)},
    )


async def upload_audio(
    client: httpx.AsyncClient,
    data: bytes,
    *,
    filename: str = "song.mp3",
    content_type: str = "audio/mpeg",
    **form: str | None,
) -> httpx.Response:
    """Uploads audio with a complete, valid form; a field given as `None` is
    left out, any other value replaces the default."""
    fields: dict[str, str | None] = {
        "kind": "audio",
        "title": "Brisa",
        "credit": "Ana Perez, CC BY 4.0",
        "rightsDeclared": "true",
        **form,
    }
    return await client.post(
        "/assets",
        data={k: v for k, v in fields.items() if v is not None},
        files={"file": (filename, data, content_type)},
    )


async def upload_document(
    client: httpx.AsyncClient,
    data: bytes,
    *,
    filename: str = "guia.pdf",
    content_type: str = "application/pdf",
    **form: str | None,
) -> httpx.Response:
    """Uploads a PDF with a complete, valid form; a field given as `None` is
    left out, any other value replaces the default."""
    fields: dict[str, str | None] = {
        "kind": "document",
        "title": "Guia del curso",
        "rightsDeclared": "true",
        **form,
    }
    return await client.post(
        "/assets",
        data={k: v for k, v in fields.items() if v is not None},
        files={"file": (filename, data, content_type)},
    )


async def png_asset(
    client: httpx.AsyncClient,
    n: int,
    kind: str = "bubble",
    *,
    size: tuple[int, int] | None = None,
    **form: str,
) -> dict[str, Any]:
    """Uploads a distinct small PNG and returns the asset.

    `n` makes the content distinct (and, without `size`, the width too); give
    the same `size` to several calls to get distinct images of equal dimensions.
    """
    data = images.png(size or (8 + n, 8), color=(n * 7 % 256, 30, 200))
    r = await client.post(
        "/assets",
        data={"kind": kind, **form},
        files={"file": (f"f{n}.png", data, "image/png")},
    )
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


async def library_track(
    engine: AsyncEngine,
    *,
    title: str = "Pista",
    credit: str = "Autor",
    sha256: str | None = None,
    quarantined: bool = False,
) -> AssetRecord:
    """A library track row (no bytes in storage), made the way the operator's
    tools make it: in the system scope, with no tenant."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        bind_scope(session, SYSTEM)
        record = await SqlAlchemyAssetRepository(session).create(
            AssetCreate(
                id=uuid7(),
                kind=AssetKind.AUDIO,
                mime="audio/mpeg",
                size_bytes=1000,
                sha256=sha256 or uuid.uuid4().hex * 2,
                title=title,
                credit=credit,
                duration_seconds=12.5,
            )
        )
        if quarantined:
            await session.execute(
                update(Asset)
                .where(Asset.id == record.id)
                .values(quarantined_at=record.created_at, quarantine_reason="test")
            )
            await session.commit()
    return record


async def quarantine(engine: AsyncEngine, asset_id: str, reason: str = "test") -> None:
    """Takes an asset down the way the operator's tool does."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        bind_scope(session, SYSTEM)
        found = await SqlAlchemyAssetRepository(session).set_quarantine(
            uuid.UUID(asset_id), reason, datetime.now(UTC)
        )
        assert found is not None


async def release(engine: AsyncEngine, asset_id: str) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        bind_scope(session, SYSTEM)
        found = await SqlAlchemyAssetRepository(session).set_quarantine(
            uuid.UUID(asset_id), None, datetime.now(UTC)
        )
        assert found is not None
