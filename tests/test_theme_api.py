"""Uploading fonts and giving a level its theme."""

import uuid
from collections.abc import Callable
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.enums import Role
from tests import fonts
from tests.conftest import Box
from tests.editor_client import EditorClient
from tests.tenant_helpers import insert_tenant, insert_token

FONT = fonts.woff2()
MakeClient = Callable[[str | None], EditorClient]


async def upload_font(
    client: httpx.AsyncClient, data: bytes = FONT, **form: str
) -> httpx.Response:
    return await client.post(
        "/assets",
        data={"kind": "font", "rightsDeclared": "true", **form},
        files={"file": ("../../mi fuente.woff2", data, "text/html")},
    )


async def create_map(client: httpx.AsyncClient, **extra: Any) -> httpx.Response:
    return await client.post(
        "/course-maps",
        json={
            "title": "Nivel 1",
            "moodleCourseId": 10,
            "imageUrl": "https://example.com/m.png",
            **extra,
        },
    )


def code(response: httpx.Response) -> str:
    return str(response.json()["detail"]["code"])


async def test_a_font_is_stored_and_served_safely(
    engine: AsyncEngine, make_client: MakeClient, box: Box, storage: object
) -> None:
    tenant = await insert_tenant(engine, "alpha")
    client = make_client(await insert_token(engine, tenant, 7, Role.EDITOR))

    r = await upload_font(client)

    assert r.status_code == 201, r.text
    assert r.json()["title"] == "Prueba Sans"
    served = await client.get(f"/assets/{r.json()['id']}")
    assert served.content == FONT
    assert served.headers["content-type"] == "font/woff2"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.headers["access-control-allow-origin"] == "*"
    assert "immutable" in served.headers["cache-control"]
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT uploaded_by_sub, rights_declared_at FROM assets")
            )
        ).one()
    assert row.uploaded_by_sub == "b" * 32
    assert row.rights_declared_at is not None


async def test_a_bad_font_is_refused_and_not_kept(client: httpx.AsyncClient) -> None:
    not_font = await upload_font(client, b"<html></html>" * 10)
    assert (not_font.status_code, code(not_font)) == (422, "font_invalid")
    undeclared = await upload_font(client, rightsDeclared="false")
    assert code(undeclared) == "font_rights_declaration_required"
    huge = await upload_font(client, FONT + b"\x00" * (300 * 1024))
    assert huge.status_code == 413
    assert (await client.get("/assets?kind=font")).json()["total"] == 0


async def test_a_level_is_created_with_a_theme(client: httpx.AsyncClient) -> None:
    r = await create_map(client, theme={"preset": "fontur", "brandName": "La región"})

    assert r.status_code == 201, r.text
    read = (await client.get(f"/course-maps/{r.json()['id']}")).json()
    assert read["settings"]["theme"]["brandName"] == "La región"


async def test_a_level_without_a_theme_has_none(client: httpx.AsyncClient) -> None:
    r = await create_map(client)

    assert r.json()["settings"]["theme"] is None


async def test_a_theme_must_name_fonts_that_exist(client: httpx.AsyncClient) -> None:
    theme = {"fonts": {"body": {"kind": "upload", "regularAssetId": str(uuid.uuid4())}}}

    r = await create_map(client, theme=theme)

    assert (r.status_code, code(r)) == (422, "theme_font_unavailable")


async def test_a_font_in_use_cannot_be_deleted(client: httpx.AsyncClient) -> None:
    asset_id = (await upload_font(client)).json()["id"]
    theme = {"fonts": {"body": {"kind": "upload", "regularAssetId": asset_id}}}
    assert (await create_map(client, theme=theme)).status_code == 201

    r = await client.delete(f"/assets/{asset_id}")

    assert r.status_code == 409


async def test_the_level_list_carries_each_theme(client: httpx.AsyncClient) -> None:
    await create_map(client, theme={"preset": "fontur"})

    items = (await client.get("/course-maps?moodleCourseId=10")).json()["items"]

    assert items[0]["theme"]["preset"] == "fontur"
