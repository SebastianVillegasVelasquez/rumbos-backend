"""`GET /trainer/closing/eligibility` through the real stack, with Moodle faked.

The state is derived on every call from Moodle completion and the student's
attempts, so these tests change the fake Moodle between calls and expect the
answer to follow. `CLOSING_GATE_MODE` is `observe` (the staging value) unless a
test says otherwise: the route must not depend on it.
"""

import logging
from datetime import datetime
from typing import Any

import httpx
import pytest

from app.contexts.assessment.application import eligibility_service
from app.contexts.assessment.application.eligibility_service import activity_facts
from app.contexts.assessment.domain.closing_eligibility import required_activities
from app.contexts.assessment.domain.closing_gate import required_scorm_cmids
from app.contexts.assessment.infrastructure.completion import CompletionUnavailableError
from app.contexts.moodle.domain.errors import MoodleUnavailableError
from app.contexts.moodle.domain.records import MoodleModule, MoodleSection
from app.contexts.moodle.infrastructure.cache import CachedMoodleClient
from app.main import app
from tests import test_closing_api as api
from tests.fakes import FakeCompletionProvider, InMemoryMoodleClient
from tests.test_assessment_api import COURSE
from tests.test_closing_outcome import sit

# The exam's own fixtures (a published map, students, editors, a fake clock).
env = api.env
clock = api.clock
draft_content_is_served = api.draft_content_is_served
provider = api.provider
mode = api.mode

world, learner, uid, mod = api.world, api.learner, api.uid, api.mod
try_final = api.try_final
SCORM_A, SCORM_B, QUIZ, HIDDEN_SCORM = (
    api.SCORM_A,
    api.SCORM_B,
    api.QUIZ,
    api.HIDDEN_SCORM,
)
ONE_ATTEMPT = {"final": {"formId": "a1-form-a", "maxAttempts": 1, "timeLimitMin": 60}}


@pytest.fixture(autouse=True)
def fresh_metrics() -> None:
    eligibility_service.METRICS.reset()


async def eligibility(c: httpx.AsyncClient, *, fresh: bool = False) -> dict[str, Any]:
    r = await c.get("/trainer/closing/eligibility", params={"fresh": fresh})
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def state_of(body: dict[str, Any]) -> tuple[str, int | None]:
    return body["state"], body["remaining_count"]


# --- the states, in the order a student meets them ------------------------------------


async def test_the_student_walks_from_pending_to_finished(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    assert state_of(await eligibility(s)) == ("content_incomplete", 2)

    provider.complete(COURSE, uid("alumno1"), SCORM_A)
    assert state_of(await eligibility(s)) == ("content_incomplete", 1)

    provider.complete(COURSE, uid("alumno1"), SCORM_B)
    assert state_of(await eligibility(s)) == ("eligible", 0)

    assert (await try_final(s)).status_code == 201
    assert state_of(await eligibility(s)) == ("in_progress", 0)


async def test_a_passed_final_is_finished(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    provider.complete(COURSE, uid("alumno1"), SCORM_A, SCORM_B)
    result = await sit(s, "final", "right")
    assert result["passed"]
    assert state_of(await eligibility(s)) == ("finished", 0)


async def test_every_attempt_used_without_passing_is_exhausted(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env, final=ONE_ATTEMPT)
    s = await learner(env, "alumno1")
    provider.complete(COURSE, uid("alumno1"), SCORM_A, SCORM_B)
    assert not (await sit(s, "final", "wrong"))["passed"]
    assert state_of(await eligibility(s)) == ("exhausted", 0)


async def test_a_passed_checkin_is_eligible_without_the_content_or_moodle(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    assert (await sit(s, "check_in", "right"))["passed"]
    assert state_of(await eligibility(s)) == ("eligible", 0)
    assert provider.calls == 0  # decided from the attempts alone


async def test_a_course_without_a_closing_flow_is_not_configured(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env, closing=None)
    s = await learner(env, "alumno1")
    assert state_of(await eligibility(s)) == ("not_configured", 0)
    assert provider.calls == 0


# --- students who finished before the closing existed ---------------------------------


@pytest.mark.parametrize("gate", ["off", "observe", "enforce"])
async def test_a_student_already_done_with_no_progress_row_is_eligible(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any, gate: str
) -> None:
    """The backfill, proven: everything complete in Moodle, nothing of theirs in
    the backend (no attempt, no row), in every gate mode."""
    mode(gate)
    provider.complete(COURSE, uid("alumno1"), SCORM_A, SCORM_B)
    await world(env)  # the closing is published only now
    s = await learner(env, "alumno1")
    assert state_of(await eligibility(s)) == ("eligible", 0)


async def test_completion_is_per_student(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    provider.complete(COURSE, uid("alumno1"), SCORM_A, SCORM_B)
    done, other = await learner(env, "alumno1"), await learner(env, "alumno2")
    assert state_of(await eligibility(done)) == ("eligible", 0)
    assert state_of(await eligibility(other)) == ("content_incomplete", 2)


async def test_asking_twice_gives_the_same_answer(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    provider.complete(COURSE, uid("alumno1"), SCORM_A)
    first, second = await eligibility(s), await eligibility(s)
    assert state_of(first) == state_of(second) == ("content_incomplete", 1)


# --- what is required ------------------------------------------------------------------


async def test_a_hidden_scorm_and_a_quiz_do_not_block(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env, bubbles=(SCORM_A, HIDDEN_SCORM, QUIZ))
    s = await learner(env, "alumno1")
    provider.complete(COURSE, uid("alumno1"), SCORM_A)
    assert state_of(await eligibility(s)) == ("eligible", 0)


async def test_an_activity_moodle_does_not_report_blocks(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    # B is not reported at all by Moodle (the account cannot see it).
    provider.complete(COURSE, uid("alumno1"), SCORM_A)
    assert state_of(await eligibility(s)) == ("content_incomplete", 1)


async def test_the_closing_flows_own_activity_is_not_content_to_finish(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    closing = {
        "steps": [
            {
                "type": "moodle_activity",
                "key": "guiacierre",
                "title": "Guia",
                "cmid": SCORM_B,
            },
            {
                "type": "assessment",
                "key": "examenfin",
                "title": "Examen",
                "purpose": "final",
            },
        ]
    }
    await world(env, closing=closing)
    s = await learner(env, "alumno1")
    provider.complete(COURSE, uid("alumno1"), SCORM_A)
    assert state_of(await eligibility(s)) == ("eligible", 0)


# --- Moodle lag and failure ------------------------------------------------------------


async def test_a_completion_that_appears_late_is_seen_on_the_next_ask(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    """The SCORM closed, Moodle has not recorded it yet, then it has."""
    mode("observe")
    await world(env, bubbles=(SCORM_A,))
    s = await learner(env, "alumno1")
    assert state_of(await eligibility(s, fresh=True)) == ("content_incomplete", 1)
    provider.complete(COURSE, uid("alumno1"), SCORM_A)  # Moodle catches up
    assert state_of(await eligibility(s, fresh=True)) == ("eligible", 0)
    assert provider.fresh_asks == 2


async def test_fresh_is_passed_down_only_when_asked(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    await eligibility(s)
    assert provider.fresh_asks == 0
    await eligibility(s, fresh=True)
    assert provider.fresh_asks == 1


async def test_unreadable_completion_is_unknown_then_recovers(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    provider.error = CompletionUnavailableError("MoodleUnavailableError")
    assert state_of(await eligibility(s)) == ("unknown", None)
    provider.error = None
    provider.complete(COURSE, uid("alumno1"), SCORM_A, SCORM_B)
    assert state_of(await eligibility(s)) == ("eligible", 0)


async def test_unreadable_course_contents_are_unknown(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    down = InMemoryMoodleClient()
    down.error = MoodleUnavailableError("down")
    app.state.moodle_client = CachedMoodleClient(
        down, ttl_seconds=0, stale_max_seconds=0
    )
    s = await learner(env, "alumno1")
    assert state_of(await eligibility(s)) == ("unknown", None)
    assert provider.calls == 0


async def test_a_launch_without_a_moodle_user_id_is_unknown_not_ineligible(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await env["student"]("alumno1")  # no uid in the launch
    assert state_of(await eligibility(s)) == ("unknown", None)
    assert provider.calls == 0


async def test_without_a_completion_provider_it_is_unknown(
    env: dict[str, Any], mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    assert state_of(await eligibility(s)) == ("unknown", None)


# --- what the student receives and what is logged -------------------------------------


async def test_the_student_gets_counts_only(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    r = await s.get("/trainer/closing/eligibility")
    body = r.json()
    assert set(body) == {"state", "remaining_count", "evaluated_at"}
    assert datetime.fromisoformat(body["evaluated_at"]).tzinfo is not None
    assert r.headers["cache-control"] == "no-store"
    for private in ("A101", "A102", "cmid", "101", "name", "blocking"):
        assert private not in r.text.replace(body["evaluated_at"], "")


async def test_the_blocking_activities_go_to_the_log_without_the_student(
    env: dict[str, Any],
    provider: FakeCompletionProvider,
    mode: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    provider.complete(COURSE, uid("alumno1"), SCORM_A)
    provider.not_done = frozenset({SCORM_B})
    with caplog.at_level(logging.INFO, logger="rumbos.closing"):
        await eligibility(s)
    lines = [
        r.getMessage()
        for r in caplog.records
        if "closing_eligibility " in r.getMessage()
    ]
    assert len(lines) == 1
    line = lines[0]
    assert "state=content_incomplete" in line and "remaining=1" in line
    assert f'"cmid": {SCORM_B}' in line and '"name": "A102"' in line
    assert '"reason": "not_completed"' in line
    # No student identity: neither the launch subject nor the Moodle user id.
    assert str(uid("alumno1")) not in line.replace(f"course={COURSE}", "")
    assert "alumno1" not in line


async def test_the_answers_are_counted(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    await eligibility(s)
    provider.error = CompletionUnavailableError("x")
    await eligibility(s)
    assert eligibility_service.METRICS.snapshot() == {
        "state.content_incomplete": 1,
        "state.unknown": 1,
        "unknown.completion_unreadable": 1,
    }


# --- editors and the old route ---------------------------------------------------------


async def test_an_editor_in_preview_sees_the_closing_without_the_content(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    editor = await env["editor"]()
    assert state_of(await eligibility(editor)) == ("eligible", 0)
    assert provider.calls == 0


async def test_the_closing_route_still_never_asks_moodle_in_observe(
    env: dict[str, Any], provider: FakeCompletionProvider, mode: Any
) -> None:
    mode("observe")
    await world(env)
    s = await learner(env, "alumno1")
    assert (await s.get("/trainer/closing")).status_code == 200
    assert provider.calls == 0


# --- one definition of "required" ------------------------------------------------------


@pytest.mark.parametrize("hidden_section", [False, True])
def test_eligibility_requires_exactly_what_the_exam_gate_requires(
    hidden_section: bool,
) -> None:
    modules = [
        mod(1, "scorm"),
        mod(2, "scorm", visible=False),
        mod(3, "scorm", uservisible=False),
        mod(4, "quiz"),
        MoodleModule(id=5, name="no track", modname="scorm", url="https://m/5"),
        MoodleModule(id=6, name="label", modname="label", completion=2),
        MoodleModule(
            id=7,
            name="no link",
            modname="scorm",
            url="https://m/7",
            completion=2,
            noviewlink=True,
        ),
        mod(8, "scorm", availability='{"op":"&","c":[{"type":"group"}]}'),
        mod(9, "scorm"),
    ]
    sections = [
        MoodleSection(id=1, section=1, visible=not hidden_section, modules=modules)
    ]
    on_map = (1, 2, 3, 4, 5, 6, 7, 8)  # 9 is in the course, not on the map
    gate = required_scorm_cmids(sections, on_map)
    ours = {
        a.cmid
        for a in required_activities(activity_facts(sections, on_map, frozenset()))
    }
    assert ours == set(gate)
