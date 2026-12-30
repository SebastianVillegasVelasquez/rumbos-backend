# ruff: noqa: F811
"""The continuous sender, the alert and the requeue."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.contexts.access.infrastructure.scope import SYSTEM
from app.contexts.results.infrastructure.outbox import requeue
from app.core.config import Settings, get_settings
from app.models import PassbackOutbox
from app.models.tenant import LEGACY_TENANT_ID
from app.scripts import passback as cli
from tests.sessions import new_session
from tests.test_assessment_api import (  # noqa: F401
    clock,
    draft_content_is_served,
    env,
)
from tests.test_passback import PRIVATE
from tests.test_passback_filter import queue


def settings(**changes: Any) -> Settings:
    return get_settings().model_copy(
        update={
            "passback_sender": "fake",
            "passback_signing_key_pem": SecretStr(PRIVATE),
            "passback_only_courses": None,
            "passback_course_allowlist": False,
            **changes,
        }
    )


async def rows(engine: Any) -> list[PassbackOutbox]:
    async with new_session(engine, SYSTEM) as s:
        return list((await s.scalars(select(PassbackOutbox))).all())


async def checked(engine: Any, **changes: Any) -> int:
    later = datetime.now(UTC) + timedelta(minutes=10)
    async with new_session(engine, SYSTEM) as s:
        return await cli.check(s, settings(**changes), 5, later, lambda _: None)


async def test_the_loop_sends_survives_a_failed_pass_and_stops(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = env["engine"]
    await queue(engine, 12, due=timedelta(days=-3650))
    stop = asyncio.Event()
    passes = 0
    real = cli.send_pass

    async def flaky(*args: Any) -> bool:
        nonlocal passes
        passes += 1
        if passes == 1:
            raise ConnectionError("database restarting")
        done = await real(*args)
        stop.set()
        return done

    monkeypatch.setattr(cli, "send_pass", flaky)
    lines: list[str] = []
    async with asyncio.timeout(10):
        await cli.run_loop(engine, settings(), 0.01, stop, lines.append)

    assert passes == 2
    assert lines[-1].startswith("Sent 1")
    assert [row.status for row in await rows(engine)] == ["sent"]


async def test_check_reports_late_results_but_not_the_held_ones(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    assert await checked(engine) == 0
    await queue(engine, 12)
    assert await checked(engine) == 1
    assert await checked(engine, passback_only_courses=(13,)) == 0
    assert await checked(engine, passback_course_allowlist=True) == 0


async def test_check_reports_a_refused_result(env: dict[str, Any]) -> None:
    await queue(env["engine"], 12, status="failed_permanent")
    assert await checked(env["engine"], passback_only_courses=(13,)) == 1


async def test_requeue_makes_one_course_due_now(env: dict[str, Any]) -> None:
    engine = env["engine"]
    waiting = await queue(engine, 12, due=timedelta(days=3650))
    refused = await queue(engine, 12, status="failed_permanent")
    other = await queue(engine, 13, due=timedelta(days=3650))
    now = datetime.now(UTC)

    async def again(**kwargs: Any) -> int:
        async with new_session(engine, SYSTEM) as s:
            return await requeue(s, now, LEGACY_TENANT_ID, 12, **kwargs)

    assert await again(failed=True) == 2
    assert {row.next_try_at == now for row in await rows(engine)} == {False}
    assert await again(apply=True) == 1
    assert await again(failed=True, apply=True) == 2
    found = {row.attempt_id: row for row in await rows(engine)}
    for attempt in (waiting, refused):
        assert (found[attempt].status, found[attempt].next_try_at) == ("pending", now)
    assert found[other].next_try_at > now
