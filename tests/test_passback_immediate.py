# ruff: noqa: F811
"""A submitted exam sends its result to Moodle at once; the outbox and the cron
stay as the backstop."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic import SecretStr

from app.contexts.assessment.api.routes import get_port_opener
from app.contexts.results.domain.port import (
    FakeMoodleResultPort,
    MoodleResultPort,
    SendResult,
)
from app.core.config import Settings, get_settings
from app.main import app
from tests.test_assessment_api import (  # noqa: F401
    clock,
    draft_content_is_served,
    env,
    exams,
)
from tests.test_passback import PRIVATE, audit, finish, outbox


@pytest.fixture
def moodle() -> Iterator[FakeMoodleResultPort]:
    port = FakeMoodleResultPort()

    @asynccontextmanager
    async def opener(
        settings: Settings, endpoints: Mapping[uuid.UUID, str]
    ) -> AsyncIterator[MoodleResultPort]:
        yield port

    app.dependency_overrides[get_port_opener] = lambda: opener
    yield port
    app.dependency_overrides.pop(get_port_opener, None)


def sender(**changes: Any) -> None:
    """On top of the settings the exam tests already override."""
    base = app.dependency_overrides[get_settings]()
    settings = base.model_copy(
        update={
            "passback_sender": "fake",
            "passback_signing_key_pem": SecretStr(PRIVATE),
            "passback_only_courses": None,
            "passback_inline_timeout_seconds": 5.0,
            **changes,
        }
    )
    app.dependency_overrides[get_settings] = lambda: settings


@pytest.mark.parametrize("purpose", ["check_in", "final"])
async def test_a_submitted_pass_is_told_to_moodle_before_the_answer(
    env: dict[str, Any], moodle: FakeMoodleResultPort, purpose: str
) -> None:
    sender()
    await env["setup"]({"assessments": exams()})
    s = await env["student"]()
    body = await finish(s, "right", purpose)
    assert body["passed"] is True and body["sync"] == {"state": "synced"}
    assert len(moodle.received) == 1
    (row,) = await outbox(env["engine"])
    assert (row.status, row.attempts) == ("sent", 1)
    assert await audit(env["engine"]) == ["enqueued", "sent"]
    # Submitting again changes nothing.
    again = await s.post(f"/trainer/attempts/{body['attempt_id']}/submit")
    assert again.json()["sync"] == {"state": "synced"}
    assert len(moodle.received) == 1


async def test_moodle_down_does_not_fail_the_submission(
    env: dict[str, Any], moodle: FakeMoodleResultPort
) -> None:
    sender()
    moodle.mode = "down"
    await env["setup"]({"assessments": exams()})
    s = await env["student"]()
    body = await finish(s, "right")
    assert body["passed"] is True and body["sync"] == {"state": "pending"}
    (row,) = await outbox(env["engine"])
    assert (row.status, row.attempts) == ("pending", 1)
    assert row.last_error


async def test_a_slow_moodle_is_given_up_on_and_left_to_the_cron(
    env: dict[str, Any], moodle: FakeMoodleResultPort, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(*_: Any) -> SendResult:
        await asyncio.sleep(60)
        raise AssertionError("not cut off")

    monkeypatch.setattr(moodle, "send", never)
    sender(passback_inline_timeout_seconds=0.1)
    await env["setup"]({"assessments": exams()})
    s = await env["student"]()
    body = await finish(s, "right")
    assert body["sync"] == {"state": "pending"}
    (row,) = await outbox(env["engine"])
    assert (row.status, row.attempts, row.last_error) == (
        "pending",
        1,
        "timeout on submit",
    )


async def test_an_error_in_the_sender_leaves_the_result_pending(
    env: dict[str, Any], moodle: FakeMoodleResultPort, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> SendResult:
        raise RuntimeError("boom")

    monkeypatch.setattr(moodle, "send", broken)
    sender()
    await env["setup"]({"assessments": exams()})
    s = await env["student"]()
    body = await finish(s, "right")
    assert body["sync"] == {"state": "pending"}
    (row,) = await outbox(env["engine"])
    assert (row.status, row.attempts) == ("pending", 0)


@pytest.mark.parametrize(
    "changes",
    [
        {"passback_only_courses": (999,)},
        {"passback_sender": "none"},
        {"passback_inline_timeout_seconds": 0.0},
        # The real sender, and no tenant has an endpoint.
        {"passback_sender": "http"},
    ],
    ids=["other-course", "sender-none", "turned-off", "no-endpoint"],
)
async def test_nothing_leaves_when_the_cron_would_not_send_it(
    env: dict[str, Any], moodle: FakeMoodleResultPort, changes: dict[str, Any]
) -> None:
    sender(**changes)
    await env["setup"]({"assessments": exams()})
    s = await env["student"]()
    body = await finish(s, "right")
    assert body["sync"] == {"state": "pending"}
    assert moodle.received == []
    (row,) = await outbox(env["engine"])
    assert (row.status, row.attempts) == ("pending", 0)


async def test_a_preview_attempt_is_never_sent(
    env: dict[str, Any], moodle: FakeMoodleResultPort
) -> None:
    sender()
    await env["setup"]({"assessments": exams()})
    body = await finish(await env["editor"](), "right")
    assert body["sync"] == {"state": "not_required"}
    assert moodle.received == []
