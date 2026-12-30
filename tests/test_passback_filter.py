# ruff: noqa: F811
"""`PASSBACK_ONLY_COURSES`: only the allowed courses' results leave the outbox,
every other row stays exactly as it was, and a bad value stops the start."""

import os
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.contexts.access.infrastructure.scope import SYSTEM
from app.contexts.results.domain.port import FakeMoodleResultPort, Outcome, SendResult
from app.contexts.results.infrastructure.outbox import sync_reconcile, sync_run
from app.core.config import Settings, get_settings
from app.models import AssessmentAttempt, CompletionAudit, PassbackOutbox
from app.models.tenant import LEGACY_TENANT_ID
from app.scripts import passback as cli
from tests.sessions import new_session
from tests.test_assessment_api import (  # noqa: F401
    FakeClock,
    clock,
    draft_content_is_served,
    env,
)
from tests.test_mirror_flow import A2, PluginPort, configure, definitions, finish
from tests.test_passback import NOW, PRIVATE

ROOT = Path(__file__).resolve().parent.parent
INVALID = [
    "",
    "   ",
    "abc",
    "0",
    "-1",
    "1.5",
    "12,",
    "12,,13",
    "12 13",
    "12,0",
    "12,abc",
    "+12",
    "1_000",
    "2147483648",
]


async def queue(
    engine: AsyncEngine,
    course: int,
    *,
    status: str = "pending",
    due: timedelta = timedelta(0),
) -> uuid.UUID:
    """An outbox row with its attempt and its `enqueued` audit row."""
    attempt_id = uuid.uuid4()
    at = NOW + due
    async with new_session(engine, SYSTEM) as s:
        s.add(
            AssessmentAttempt(
                id=attempt_id,
                tenant_id=LEGACY_TENANT_ID,
                moodle_course_id=course,
                sub=f"s-{attempt_id.hex}",
                purpose="check_in",
                ordinal=1,
                form_id="a2-form-a",
                content_version="1",
                status="submitted",
                seed="0",
                policy={},
                started_at=at,
                deadline_at=at,
                finished_at=at,
            )
        )
        await s.flush()
        s.add(
            PassbackOutbox(
                tenant_id=LEGACY_TENANT_ID,
                moodle_course_id=course,
                attempt_id=attempt_id,
                statement={"jti": str(attempt_id), "course_id": course},
                status=status,
                attempts=0,
                next_try_at=at,
            )
        )
        s.add(
            CompletionAudit(
                tenant_id=LEGACY_TENANT_ID,
                moodle_course_id=course,
                attempt_id=attempt_id,
                event="enqueued",
                detail={},
                at=at,
            )
        )
        await s.commit()
    return attempt_id


async def snapshot(engine: AsyncEngine, *courses: int) -> list[tuple[Any, ...]]:
    """Every column of the outbox and audit rows of those courses."""
    found: list[tuple[Any, ...]] = []
    async with new_session(engine, SYSTEM) as s:
        for model in (PassbackOutbox, CompletionAudit):
            table = model.metadata.tables[model.__tablename__]
            rows = await s.execute(
                select(*table.columns)
                .where(table.c.moodle_course_id.in_(courses))
                .order_by(table.c.id)
            )
            found += [(table.name, *row) for row in rows]
    assert found, "nothing to compare"
    return found


class Recorder:
    """A sender that notes the courses it was asked about."""

    supports_reconcile = True

    def __init__(self) -> None:
        self.courses: list[int] = []
        self.asked: list[int] = []

    async def send(
        self, tenant_id: uuid.UUID, course_id: int, statement_jws: str
    ) -> SendResult:
        jwt.get_unverified_header(statement_jws)
        self.courses.append(course_id)
        return SendResult(Outcome.ACCEPTED)

    async def known(self, tenant_id: uuid.UUID, course_id: int) -> set[str]:
        self.asked.append(course_id)
        return set()


async def run(
    engine: AsyncEngine, port: Any, courses: tuple[int, ...] | None
) -> dict[str, int]:
    async with new_session(engine, SYSTEM) as s:
        return await sync_run(
            s, port, PRIVATE, "k1", NOW, lambda _: None, courses=courses
        )


# --- the setting -------------------------------------------------------------------------


@pytest.mark.parametrize("value", INVALID)
def test_an_invalid_value_stops_the_settings_from_loading(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PASSBACK_ONLY_COURSES", value)
    with pytest.raises(ValidationError, match="PASSBACK_ONLY_COURSES"):
        Settings()


@pytest.mark.parametrize(
    ("value", "expected"),
    [("12", (12,)), ("12,13", (12, 13)), (" 13, 12 ,13 ", (12, 13))],
)
def test_a_valid_value_is_a_sorted_list_of_courses(
    value: str, expected: tuple[int, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PASSBACK_ONLY_COURSES", value)
    assert Settings().passback_only_courses == expected


def test_unset_means_no_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PASSBACK_ONLY_COURSES", raising=False)
    assert Settings().passback_only_courses is None


@pytest.mark.parametrize(
    "command",
    [["-c", "import app.main"], ["-m", "app.scripts.passback", "status"]],
)
def test_the_process_does_not_start_with_an_invalid_value(command: list[str]) -> None:
    done = subprocess.run(
        [sys.executable, *command],
        cwd=ROOT,
        env={**os.environ, "PASSBACK_ONLY_COURSES": "0"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode != 0
    assert "PASSBACK_ONLY_COURSES must be positive" in done.stderr


# --- the worker --------------------------------------------------------------------------


async def test_only_allowed_courses_leave_and_the_rest_do_not_change(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    for course in (10, 12, 13, 37, 40):
        await queue(engine, course)
    before = await snapshot(engine, 10, 37, 40)
    port = Recorder()
    assert await run(engine, port, (12, 13)) == {"sent": 2, "retry": 0, "failed": 0}
    assert sorted(port.courses) == [12, 13]
    assert await snapshot(engine, 10, 37, 40) == before


@pytest.mark.parametrize("mode", ["down", "reject"])
async def test_excluded_rows_do_not_change_when_sending_fails(
    mode: str, env: dict[str, Any]
) -> None:
    engine = env["engine"]
    await queue(engine, 10)
    await queue(engine, 12)
    before = await snapshot(engine, 10)
    await run(engine, FakeMoodleResultPort(mode=mode), (12,))
    assert await snapshot(engine, 10) == before


async def test_the_filter_applies_before_the_limit(env: dict[str, Any]) -> None:
    engine = env["engine"]
    for n in range(101):
        await queue(engine, 10, due=timedelta(hours=-2, seconds=n))
    await queue(engine, 12)
    before = await snapshot(engine, 10)
    port = Recorder()
    assert (await run(engine, port, (12,)))["sent"] == 1
    assert port.courses == [12]
    assert await snapshot(engine, 10) == before


async def test_without_a_filter_every_course_is_sent(env: dict[str, Any]) -> None:
    for course in (10, 12):
        await queue(env["engine"], course)
    port = Recorder()
    assert (await run(env["engine"], port, None))["sent"] == 2
    assert sorted(port.courses) == [10, 12]


async def test_definitions_are_still_sent_with_the_filter_on(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    await configure(engine)
    await env["setup"]({"assessments": A2})
    await finish(await env["student"]())  # course 7, which the filter excludes
    (waiting,) = await definitions(engine)
    assert waiting.status == "pending"
    before = await snapshot(engine, 7)
    port = PluginPort()
    assert await run(engine, port, (12,)) == {"sent": 1, "retry": 0, "failed": 0}
    assert [kind for kind, _ in port.log] == ["definition"]
    (sent,) = await definitions(engine)
    assert sent.status == "sent"
    assert await snapshot(engine, 7) == before


async def test_reconcile_leaves_excluded_rows_alone(env: dict[str, Any]) -> None:
    engine = env["engine"]
    await queue(engine, 10, status="sent")
    await queue(engine, 37, status="failed_permanent")
    await queue(engine, 12, status="sent")
    before = await snapshot(engine, 10, 37)
    port = Recorder()
    async with new_session(engine, SYSTEM) as s:
        assert await sync_reconcile(s, port, NOW, lambda _: None, courses=(12,)) == 1
    assert port.asked == [12]
    assert await snapshot(engine, 10, 37) == before


# --- the command line --------------------------------------------------------------------


def use(monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine, **changes: Any) -> None:
    """Points the command at the test database, with these settings."""
    settings = get_settings().model_copy(
        update={"passback_signing_key_pem": SecretStr(PRIVATE), **changes}
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "create_engine", lambda _: engine)


async def test_status_shows_the_filter_and_what_it_excludes_with_no_sender(
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = env["engine"]
    for course in (10, 12, 37):
        await queue(engine, course)
    await queue(engine, 40, status="sent")  # not pending: not counted
    before = await snapshot(engine, 10, 12, 37, 40)
    use(monkeypatch, engine, passback_sender="none", passback_only_courses=(12, 13))
    assert await cli._main(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "filter: courses [12, 13]",
        "pending: 3",
        "sent: 1",
        "pending excluded by filter: 2",
        (
            "destinations: 0 tenant(s) with an endpoint "
            "(no destination: no result can be sent)"
        ),
        (
            "pending 3: excluded by course 2, tenant without endpoint 1, "
            "held, mirror export off 0, not due yet 0, over limit 0, "
            "locked or other 0, ready 0"
        ),
    ]
    assert await snapshot(engine, 10, 12, 37, 40) == before


async def test_status_without_a_filter_says_it_is_off(
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await queue(env["engine"], 10)
    use(monkeypatch, env["engine"], passback_sender="none", passback_only_courses=None)
    await cli._main(["status"])
    assert capsys.readouterr().out.splitlines() == [
        "filter: off",
        "pending: 1",
        (
            "destinations: 0 tenant(s) with an endpoint "
            "(no destination: no result can be sent)"
        ),
        (
            "pending 1: excluded by course 0, tenant without endpoint 1, "
            "held, mirror export off 0, not due yet 0, over limit 0, "
            "locked or other 0, ready 0"
        ),
    ]


@pytest.mark.parametrize(
    ("courses", "line"), [((12,), "filter: courses [12]"), (None, "filter: off")]
)
async def test_sync_run_says_the_filter_first_even_with_no_sender(
    courses: tuple[int, ...] | None,
    line: str,
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use(
        monkeypatch,
        env["engine"],
        passback_sender="none",
        passback_only_courses=courses,
    )
    await cli._main(["sync-run"])
    assert capsys.readouterr().out.splitlines()[0] == line


@pytest.mark.parametrize("sender", ["http", "fake"])
async def test_the_command_sends_only_the_allowed_courses(
    sender: str,
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = env["engine"]
    await configure(engine)  # the tenant has an endpoint, as `http` needs
    await queue(engine, 10)
    await queue(engine, 12)
    before = await snapshot(engine, 10)
    port = Recorder()
    monkeypatch.setattr(cli, "HttpMirrorPort", lambda *_: port)
    monkeypatch.setattr(cli, "FakeMoodleResultPort", lambda: port)
    use(monkeypatch, engine, passback_sender=sender, passback_only_courses=(12,))
    await cli._main(["sync-run"])
    assert port.courses == [12]
    assert capsys.readouterr().out.splitlines()[0] == "filter: courses [12]"
    assert await snapshot(engine, 10) == before


async def test_the_reconcile_command_respects_the_filter(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = env["engine"]
    await queue(engine, 10, status="sent")
    await queue(engine, 12, status="sent")
    before = await snapshot(engine, 10)
    port = Recorder()
    monkeypatch.setattr(cli, "FakeMoodleResultPort", lambda: port)
    use(monkeypatch, engine, passback_sender="fake", passback_only_courses=(12,))
    await cli._main(["sync-reconcile"])
    assert port.asked == [12]
    assert await snapshot(engine, 10) == before
