"""The closing suitcase through the real stack: what a student keeps survives
sessions, belongs to one student of one course, and never records a result."""

from typing import Any

from tests import test_assessment_api as base
from tests.tenant_helpers import insert_tenant
from tests.test_assessment_api import COURSE, exams
from tests.test_publications_api import make_map, publish

env = base.env
clock = base.clock
draft_content_is_served = base.draft_content_is_served

URL = "/trainer/closing/suitcase"
CLOSING = {
    "enabled": True,
    "steps": [
        {"type": "html", "key": "cierre01", "title": "Cierre", "html": "<p>Fin</p>"},
        {"type": "html", "key": "guia01", "title": "Guia", "html": "<p>Guia</p>"},
        {
            "type": "moodle_activity",
            "key": "scorm01",
            "title": "Actividad",
            "cmid": 101,
        },
        {
            "type": "assessment",
            "key": "examenfin",
            "title": "Examen",
            "purpose": "final",
        },
        {"type": "stamp", "key": "sello01", "title": "Sello"},
    ],
}


async def world(env: dict[str, Any], closing: dict[str, Any] | None = CLOSING) -> None:
    settings: dict[str, Any] = {"assessments": exams()}
    if closing is not None:
        settings["closing"] = closing
    await env["setup"](settings)


def keys(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["step_key"] for item in response.json()["items"]]


async def test_an_empty_suitcase_is_an_empty_list(env: dict[str, Any]) -> None:
    await world(env)
    me = await env["student"]()
    assert keys(await me.get(URL)) == []


async def test_what_a_student_keeps_is_still_there_in_a_new_session(
    env: dict[str, Any],
) -> None:
    await world(env)
    first = await env["student"]("ana")
    assert keys(await first.put(f"{URL}/cierre01")) == ["cierre01"]
    assert keys(await first.put(f"{URL}/guia01")) == ["cierre01", "guia01"]
    # A new token (another device or session) of the same student.
    again = await env["student"]("ana")
    got = (await again.get(URL)).json()["items"]
    assert [item["step_key"] for item in got] == ["cierre01", "guia01"]
    assert all(item["kept_at"] for item in got)


async def test_keeping_twice_is_the_same_as_once(env: dict[str, Any]) -> None:
    await world(env)
    me = await env["student"]()
    await me.put(f"{URL}/scorm01")
    assert keys(await me.put(f"{URL}/scorm01")) == ["scorm01"]


async def test_only_the_keepsakes_of_the_closing_flow_can_be_kept(
    env: dict[str, Any],
) -> None:
    await world(env)
    me = await env["student"]()
    # The exam is a result, never the client's word; the other does not exist.
    for step in ("examenfin", "nope"):
        assert (await me.put(f"{URL}/{step}")).status_code == 404
    assert keys(await me.get(URL)) == []


async def test_a_quiz_and_the_stamp_can_be_kept(env: dict[str, Any]) -> None:
    quiz = {"type": "quiz", "key": "reto0001", "title": "Reto", "cmid": 102}
    steps: Any = CLOSING["steps"]
    await world(env, {**CLOSING, "steps": [*steps, quiz]})
    me = await env["student"]()
    await me.put(f"{URL}/sello01")
    assert keys(await me.put(f"{URL}/reto0001")) == ["sello01", "reto0001"]


async def test_a_course_without_a_closing_flow_has_nothing_to_keep(
    env: dict[str, Any],
) -> None:
    await world(env, closing=None)
    me = await env["student"]()
    assert (await me.put(f"{URL}/cierre01")).status_code == 404


async def test_a_suitcase_belongs_to_its_student(env: dict[str, Any]) -> None:
    await world(env)
    ana, luis = await env["student"]("ana"), await env["student"]("luis")
    await ana.put(f"{URL}/cierre01")
    assert keys(await luis.get(URL)) == []
    await luis.put(f"{URL}/guia01")
    assert keys(await ana.get(URL)) == ["cierre01"]


async def test_another_course_or_tenant_sees_nothing(env: dict[str, Any]) -> None:
    await world(env)
    ana = await env["student"]("ana")
    await ana.put(f"{URL}/cierre01")
    other_course = await env["student"]("ana", course=COURSE + 1)
    assert keys(await other_course.get(URL)) == []
    assert (await other_course.put(f"{URL}/cierre01")).status_code == 404
    tenant = await insert_tenant(env["engine"], "otro")
    stranger = await env["student"]("ana", tenant=tenant)
    assert keys(await stranger.get(URL)) == []


async def test_emptying_removes_only_my_own_items(env: dict[str, Any]) -> None:
    await world(env)
    ana, luis = await env["student"]("ana"), await env["student"]("luis")
    await ana.put(f"{URL}/cierre01")
    await luis.put(f"{URL}/cierre01")
    assert (await ana.delete(URL)).json() == {"removed": 1}
    assert keys(await ana.get(URL)) == []
    assert keys(await luis.get(URL)) == ["cierre01"]


async def test_the_badge_of_a_stop_is_remembered_as_seen(env: dict[str, Any]) -> None:
    legacy = env["client"]()
    created = await make_map(legacy, course=COURSE)
    added = await legacy.post(
        f"/course-maps/{created['id']}/bubbles",
        json={"activityId": 101, "x": 0.5, "y": 0.5},
    )
    assert added.status_code == 201, added.text
    me = await env["student"]()
    # Not published yet.
    assert (await me.put(f"{URL}/stop:101")).status_code == 404
    await publish(legacy, created["id"])
    assert keys(await me.put(f"{URL}/stop:101")) == ["stop:101"]
    assert keys(await me.get(URL)) == ["stop:101"]
    for other in ("stop:999", "stop:", "101"):
        assert (await me.put(f"{URL}/{other}")).status_code == 404
