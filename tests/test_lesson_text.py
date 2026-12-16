"""A stop's lesson text: saved by the editor, published only when written."""

import httpx

from tests.test_course_map_api import _add_bubble, _create_map
from tests.test_publications_api import publish


async def test_lesson_text_is_cleaned_published_and_clearable(
    client: httpx.AsyncClient,
) -> None:
    created = await _create_map(client)
    bubble = await _add_bubble(client, created["id"])
    assert bubble["lessonText"] is None
    url = f"/course-maps/{created['id']}/bubbles/{bubble['id']}"

    async def patch(text: str | None, version: int) -> httpx.Response:
        return await client.patch(
            url, json={"lessonText": text}, headers={"If-Match": f'"{version}"'}
        )

    saved = await patch("  Say hello\nwith a smile  ", bubble["version"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["lessonText"] == "Say hello\nwith a smile"
    assert (await patch("x" * 601, saved.json()["version"])).status_code == 422

    await publish(client, created["id"])
    published = await client.get(f"/published/course-maps/{created['id']}")
    assert published.json()["bubbles"][0]["lessonText"] == "Say hello\nwith a smile"

    cleared = await patch("   ", saved.json()["version"])
    assert cleared.json()["lessonText"] is None
