"""The custom picture of a closing stamp: an image asset of the tenant, a PNG
(its transparency kept), checked when the flow is saved, kept alive while any
draft or publication names it, and sent to the player as the editor wrote it."""

import io
from collections.abc import Callable
from typing import Any

import httpx
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncEngine

from app.enums import Role
from tests import images
from tests.asset_helpers import png_asset, quarantine
from tests.editor_client import EditorClient
from tests.tenant_helpers import insert_tenant, insert_token
from tests.test_publications_api import full_map, make_map, publish
from tests.test_welcome_api import put_settings

MakeClient = Callable[[str | None], EditorClient]


def stamp(**fields: Any) -> dict[str, Any]:
    return {"type": "stamp", "key": "sello001", "title": "Pasaporte", **fields}


def closing(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"closing": {"steps": list(steps)}}


async def put_stamp(
    client: httpx.AsyncClient, map_id: str, **fields: Any
) -> httpx.Response:
    return await put_settings(client, map_id, closing(stamp(**fields)))


def problems(r: httpx.Response) -> list[tuple[str, str]]:
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "welcome_invalid"
    return [(p["path"], p["code"]) for p in detail["problems"]]


async def test_a_png_stamp_is_saved_and_its_transparency_survives(
    client: httpx.AsyncClient,
) -> None:
    clear = images.png((16, 16), "RGBA", (200, 30, 30, 0))
    uploaded = await client.post(
        "/assets",
        data={"kind": "image"},
        files={"file": ("sello.png", clear, "image/png")},
    )
    assert uploaded.status_code == 201, uploaded.text
    asset = uploaded.json()
    created = await make_map(client)

    r = await put_stamp(client, created["id"], passedAssetId=asset["id"])

    assert r.status_code == 200, r.text
    step = r.json()["settings"]["closing"]["steps"][0]
    assert step["passedAssetId"] == asset["id"] and "visitedAssetId" not in step
    served = await client.get(asset["url"].removeprefix("/api/v1"))
    assert served.headers["content-type"] == "image/png"
    pixel = Image.open(io.BytesIO(served.content)).convert("RGBA").getpixel((0, 0))
    assert isinstance(pixel, tuple) and pixel[3] == 0


async def test_each_outcome_names_its_own_picture(client: httpx.AsyncClient) -> None:
    won = await png_asset(client, 1, "image")
    seen = await png_asset(client, 2, "image")
    created = await make_map(client)

    r = await put_stamp(
        client, created["id"], passedAssetId=won["id"], visitedAssetId=seen["id"]
    )

    assert r.status_code == 200, r.text
    step = (await full_map(client, created["id"]))["settings"]["closing"]["steps"][0]
    assert (step["passedAssetId"], step["visitedAssetId"]) == (won["id"], seen["id"])


async def test_an_unknown_picture_is_refused_with_its_path(
    client: httpx.AsyncClient,
) -> None:
    created = await make_map(client)
    r = await put_stamp(
        client, created["id"], visitedAssetId="00000000-0000-4000-8000-000000000001"
    )
    assert problems(r) == [("closing.steps[0].visitedAssetId", "asset_not_found")]


async def test_only_an_image_asset_can_be_a_stamp(client: httpx.AsyncClient) -> None:
    bubble = await png_asset(client, 1, "bubble")
    created = await make_map(client)
    r = await put_stamp(client, created["id"], passedAssetId=bubble["id"])
    assert problems(r) == [("closing.steps[0].passedAssetId", "asset_wrong_kind")]


async def test_a_stamp_must_be_a_png(client: httpx.AsyncClient) -> None:
    flat = await client.post(
        "/assets",
        data={"kind": "image"},
        files={"file": ("sello.jpg", images.jpeg(), "image/jpeg")},
    )
    assert flat.status_code == 201, flat.text
    created = await make_map(client)
    r = await put_stamp(client, created["id"], passedAssetId=flat.json()["id"])
    assert problems(r) == [("closing.steps[0].passedAssetId", "stamp_not_png")]


async def test_a_quarantined_picture_cannot_be_chosen(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    image = await png_asset(client, 1, "image")
    await quarantine(engine, image["id"])
    created = await make_map(client)
    r = await put_stamp(client, created["id"], passedAssetId=image["id"])
    assert problems(r) == [("closing.steps[0].passedAssetId", "asset_not_found")]


async def test_another_tenants_picture_does_not_exist_for_a_tenant(
    client: httpx.AsyncClient, engine: AsyncEngine, make_client: MakeClient
) -> None:
    alpha = await insert_tenant(engine, "alpha")
    other = make_client(await insert_token(engine, alpha, 1, Role.EDITOR))
    theirs = await png_asset(other, 1, "image")
    mine = await make_map(client)
    r = await put_stamp(client, mine["id"], passedAssetId=theirs["id"])
    assert problems(r) == [("closing.steps[0].passedAssetId", "asset_not_found")]


async def test_a_stamp_picture_is_in_use_by_the_draft_and_the_publication(
    client: httpx.AsyncClient,
) -> None:
    image = await png_asset(client, 1, "image")
    created = await make_map(client)
    await put_stamp(client, created["id"], passedAssetId=image["id"])

    in_draft = await client.delete(f"/assets/{image['id']}")
    await publish(client, created["id"])
    await put_settings(client, created["id"], {"closing": None})
    in_publication = await client.delete(f"/assets/{image['id']}")

    assert in_draft.status_code == 409
    assert in_draft.json()["detail"]["usage"]["maps"] == 1
    assert in_publication.status_code == 409
    assert in_publication.json()["detail"]["usage"]["publications"] == 1


async def test_a_published_map_serves_the_stamp_picture_ids(
    client: httpx.AsyncClient,
) -> None:
    image = await png_asset(client, 1, "image")
    created = await make_map(client)
    await put_stamp(client, created["id"], visitedAssetId=image["id"])
    await publish(client, created["id"])

    shown = (await client.get(f"/published/course-maps/{created['id']}")).json()

    step = shown["settings"]["closing"]["steps"][0]
    assert step["visitedAssetId"] == image["id"] and "passedAssetId" not in step
