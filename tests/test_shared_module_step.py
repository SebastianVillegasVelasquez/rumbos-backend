"""The `shared_module` step: a SCORM done once per student across courses. The
backend only keeps which activity of this course it is."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.contexts.maps.domain.map_flows import flow_problems
from app.contexts.maps.domain.welcome.document import ClosingFlow, Welcome
from app.main import app
from tests.editor_client import EditorClient
from tests.fakes import InMemoryMoodleClient
from tests.test_publications_api import full_map, make_map, publish
from tests.test_welcome_api import put_settings


@pytest.fixture
async def client(engine: Any) -> AsyncIterator[httpx.AsyncClient]:
    app.state.db_engine = engine
    app.state.moodle_client = InMemoryMoodleClient()
    transport = httpx.ASGITransport(app=app)
    async with EditorClient(transport=transport, base_url="http://t/api/v1") as c:
        yield c


def module(**over: Any) -> dict[str, Any]:
    return {
        "type": "shared_module",
        "key": "modulo0a1",
        "title": "Pilares transversales",
        "cmid": 77,
        **over,
    }


def test_it_is_stored_with_exactly_its_declared_fields() -> None:
    parsed = Welcome.model_validate({"steps": [module()]})
    assert flow_problems(parsed) == []
    assert parsed.model_dump(by_alias=True, mode="json")["steps"] == [
        {**module(), "mandatory": True, "revision": 1}
    ]


@pytest.mark.parametrize("cmid", [0, -1, "77", 7.7, True, None])
def test_the_cmid_is_a_positive_integer(cmid: Any) -> None:
    with pytest.raises(ValueError):
        Welcome.model_validate({"steps": [module(cmid=cmid)]})


def test_the_closing_flow_refuses_it() -> None:
    with pytest.raises(ValueError):
        parsed = ClosingFlow.model_validate({"steps": [module()]})
        problems = flow_problems(parsed, name="closing")
        assert [p["code"] for p in problems] == ["step_type_not_allowed"]
        raise ValueError("refused by the flow rules")


async def test_it_is_saved_read_back_and_published(client: httpx.AsyncClient) -> None:
    created = await make_map(client)
    r = await put_settings(client, created["id"], {"welcome": {"steps": [module()]}})
    assert r.status_code == 200, r.text
    step = (await full_map(client, created["id"]))["settings"]["welcome"]["steps"][0]
    assert (step["type"], step["cmid"]) == ("shared_module", 77)
    await publish(client, created["id"])


async def test_a_bad_cmid_names_the_field_without_the_step_type(
    client: httpx.AsyncClient,
) -> None:
    created = await make_map(client)
    r = await put_settings(
        client, created["id"], {"welcome": {"steps": [module(cmid=0)]}}
    )
    assert r.status_code == 422
    problems = [(p["path"], p["code"]) for p in r.json()["detail"]["problems"]]
    assert problems == [("welcome.steps[0].cmid", "out_of_range")]
