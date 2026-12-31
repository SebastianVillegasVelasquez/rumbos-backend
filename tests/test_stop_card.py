"""A stop's card: saved by the editor, cleaned, published and clearable."""

from typing import Any

import httpx

from tests.test_course_map_api import _add_bubble, _create_map
from tests.test_migrations import alembic, migration_db  # noqa: F401
from tests.test_publications_api import publish


async def test_a_stop_card_is_cleaned_published_and_clearable(
    client: httpx.AsyncClient,
) -> None:
    created = await _create_map(client)
    bubble = await _add_bubble(client, created["id"])
    assert bubble["stop"] is None
    url = f"/course-maps/{created['id']}/bubbles/{bubble['id']}"
    version = bubble["version"]

    async def patch(stop: Any) -> httpx.Response:
        return await client.patch(
            url, json={"stop": stop}, headers={"If-Match": f'"{version}"'}
        )

    card = {"mission": " Present\na passport ", "minutes": 15, "badge": "Traveller"}
    saved = await patch(card)
    assert saved.status_code == 200, saved.text
    wanted = {
        "mission": "Present a passport",
        "minutes": 15,
        "tip": None,
        "badge": "Traveller",
    }
    assert saved.json()["stop"] == wanted
    version = saved.json()["version"]

    await publish(client, created["id"])
    public = f"/published/course-maps/{created['id']}"
    assert (await client.get(public)).json()["bubbles"][0]["stop"] == wanted

    for wrong in ({"minutes": 0}, {"badge": "x" * 61}, {"mission": "x" * 241}):
        assert (await patch(wrong)).status_code == 422

    # Nothing written is no card, and what is published stays until the next time.
    assert (await patch({"mission": "  "})).json()["stop"] is None
    assert (await client.get(public)).json()["bubbles"][0]["stop"] == wanted


def test_the_migration_matches_the_model_and_is_reversible(
    migration_db: str,  # noqa: F811
) -> None:
    up = alembic(migration_db, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    parity = alembic(migration_db, "check")
    assert parity.returncode == 0, parity.stdout + parity.stderr
    down = alembic(migration_db, "downgrade", "b3c8e5a1d726")
    assert down.returncode == 0, down.stderr
