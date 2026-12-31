"""What a teacher grants one student for the exams: more time, and an exam
without the listening section. Nobody else's exam changes."""

import logging
from datetime import datetime
from fractions import Fraction
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from app.contexts.access.domain.principal import Accommodations, Principal
from app.contexts.assessment.domain.engine import score_form, without_listening
from app.contexts.lessons.domain.language import ENGLISH
from app.enums import Role
from app.models import AccessToken, AssessmentAttempt, PassbackOutbox
from app.models.tenant import LEGACY_TENANT_ID
from tests import test_assessment_api as exam
from tests import test_auth_api as auth
from tests.auth_helpers import assertion
from tests.sessions import new_session
from tests.test_assessment_engine import RT
from tests.test_assessment_engine import answers as engine_answers

clock = exam.clock
draft_content_is_served = exam.draft_content_is_served
env = exam.env
settings_for_test = auth.settings_for_test
http = auth.http
tenant = auth.tenant

LISTENING = {
    i.item_id for s in RT.form.sections if s.key == "listening" for i in s.items()
}


async def grant(engine: AsyncEngine, sub: str, **values: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            update(AccessToken).where(AccessToken.sub == sub).values(**values)
        )


async def granted(env: dict[str, Any], **values: Any) -> httpx.AsyncClient:
    await env["setup"]({"assessments": exam.exams()})
    student: httpx.AsyncClient = await env["student"]()
    if values:
        await grant(env["engine"], "student-1", **values)
    return student


def minutes(attempt: dict[str, Any]) -> float:
    start, end = (
        datetime.fromisoformat(attempt[k]) for k in ("started_at", "deadline_at")
    )
    return (end - start).total_seconds() / 60


# --- the launch -------------------------------------------------------------------


async def stored(engine: AsyncEngine) -> list[tuple[int, bool]]:
    async with new_session(engine) as s:
        rows = (await s.scalars(select(AccessToken))).all()
        return [(r.exam_extra_time, r.exam_no_listening) for r in rows]


@pytest.mark.usefixtures("tenant")
@pytest.mark.parametrize(
    ("claims", "kept"),
    [
        ({}, (0, False)),
        ({"exam_extra_time": 50}, (50, False)),
        ({"exam_extra_time": 100, "exam_no_listening": True}, (100, True)),
        # Of the wrong type or range: nothing granted, and the course still opens.
        ({"exam_extra_time": 101, "exam_no_listening": 1}, (0, False)),
        ({"exam_extra_time": -5, "exam_no_listening": "true"}, (0, False)),
        ({"exam_extra_time": True, "exam_no_listening": None}, (0, False)),
        ({"exam_extra_time": 12.5}, (0, False)),
    ],
)
async def test_the_signed_claims_are_kept_on_the_token(
    http: httpx.AsyncClient,
    engine: AsyncEngine,
    claims: dict[str, Any],
    kept: tuple[int, bool],
) -> None:
    r = await http.post(
        "/auth/launch", json={"assertion": assertion(role="student", **claims)}
    )
    assert r.status_code == 200, r.text
    assert await stored(engine) == [kept]


def test_they_stay_out_of_the_repr_of_who_is_asking() -> None:
    who = Principal(
        LEGACY_TENANT_ID, 7, Role.STUDENT, "s" * 32, None, Accommodations(50, True)
    )
    assert "50" not in repr(who) and "listening" not in repr(who)
    assert "50" not in repr(who.accommodations)


# --- more time --------------------------------------------------------------------


async def test_a_student_with_more_time_gets_it_and_the_others_do_not(
    env: dict[str, Any], clock: exam.FakeClock
) -> None:
    s = await granted(env, exam_extra_time=25)
    other = await env["student"]("student-2")
    assert (await s.get("/trainer/assessments")).json()["policy"][
        "time_limit_min"
    ] == 75
    assert (await other.get("/trainer/assessments")).json()["policy"][
        "time_limit_min"
    ] == 60
    mine, theirs = await exam.start(s), await exam.start(other)
    assert (minutes(mine), minutes(theirs)) == (75, 60)
    assert len(mine["sections"]) == len(theirs["sections"]) == 5
    clock.advance(minutes=70)
    assert (await exam.put(s, mine["attempt_id"], "right")).status_code == 200
    assert (await exam.put(other, theirs["attempt_id"], "right")).status_code == 409


async def test_an_attempt_keeps_the_time_it_started_with(env: dict[str, Any]) -> None:
    s = await granted(env)
    first = await exam.start(s)
    await grant(env["engine"], "student-1", exam_extra_time=100)
    again = await exam.start(s)
    assert again["attempt_id"] == first["attempt_id"]
    assert again["deadline_at"] == first["deadline_at"]


async def test_the_policy_of_an_ordinary_attempt_is_the_same_as_ever(
    env: dict[str, Any],
) -> None:
    s = await granted(env)
    await exam.start(s)
    async with new_session(env["engine"]) as session:
        attempt = (await session.scalars(select(AssessmentAttempt))).one()
        assert set(attempt.policy) == {
            "pass_percent",
            "pass_operator",
            "time_limit_min",
            "max_attempts",
            "exemption",
        }


# --- without listening --------------------------------------------------------------


async def test_without_listening_the_section_is_not_there(env: dict[str, Any]) -> None:
    s = await granted(env, exam_no_listening=True)
    listed = (await s.get("/trainer/assessments")).json()["items"][0]
    assert listed["section_count"] == 4
    a = await exam.start(s)
    assert [x["key"] for x in a["sections"]] == [
        "reading",
        "use_of_english",
        "writing",
        "speaking",
    ]
    attempt = a["attempt_id"]
    r = await s.get(f"/trainer/attempts/{attempt}/sections/listening")
    assert r.status_code == 404
    # Its answers are refused too.
    assert (await exam.put(s, attempt, "right")).status_code == 404


async def test_without_listening_a_perfect_exam_is_100(
    env: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    s = await granted(env, exam_no_listening=True)
    attempt = (await exam.start(s))["attempt_id"]
    payload = [
        {"item_id": k, "response": v}
        for k, v in engine_answers("right").items()
        if k not in LISTENING
    ]
    r = await s.put(f"/trainer/attempts/{attempt}/answers", json={"answers": payload})
    assert r.status_code == 200, r.text
    with caplog.at_level(logging.DEBUG):
        r = await s.post(f"/trainer/attempts/{attempt}/submit")
    result = r.json()
    assert (result["percent"], result["passed"]) == ("100.00", True)
    assert {x["key"]: x["weight"] for x in result["by_section"]} == {
        "reading": 33,
        "use_of_english": 27,
        "writing": 20,
        "speaking": 20,
    }
    assert "no_listening" not in caplog.text
    async with new_session(env["engine"]) as session:
        row = (await session.scalars(select(PassbackOutbox))).one()
        assert row.statement["percent"] == "100.00"
        # Moodle is told the result, not why the exam was different.
        assert "listening" not in str(row.statement)


def test_the_rest_keeps_its_proportions() -> None:
    whole = score_form(RT, engine_answers("right"), ENGLISH)
    assert whole.total.percent == 100
    assert [s.weight for s in whole.total.sections] == [25, 25, 20, 15, 15]
    reading = {
        i.item_id for s in RT.form.sections if s.key == "reading" for i in s.items()
    }
    only = {k: v for k, v in engine_answers("right").items() if k in reading}
    assert score_form(RT, only, ENGLISH).total.percent == 25
    # 25 of the 75 that are left.
    excused = score_form(without_listening(RT), only, ENGLISH)
    assert excused.total.percent == Fraction(100, 3)
    # The form everyone else sits is untouched.
    assert len(RT.form.sections) == 5
