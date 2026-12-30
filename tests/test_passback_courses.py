# ruff: noqa: F811
"""`PASSBACK_COURSE_ALLOWLIST`: results leave only for the enabled courses, and
enabling one does not release old results unless asked to."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from app.contexts.access.infrastructure.scope import SYSTEM
from app.contexts.results.infrastructure.outbox import sync_run
from app.models.tenant import LEGACY_TENANT_ID
from app.scripts import passback as cli
from tests.sessions import new_session
from tests.test_assessment_api import (  # noqa: F401
    clock,
    draft_content_is_served,
    env,
)
from tests.test_passback import NOW, PRIVATE
from tests.test_passback_filter import Recorder, queue, snapshot

TENANT = str(LEGACY_TENANT_ID)


async def run(engine: AsyncEngine, **kwargs: Any) -> list[int]:
    port = Recorder()
    async with new_session(engine, SYSTEM) as s:
        await sync_run(s, port, PRIVATE, "k1", NOW, lambda _: None, **kwargs)
    return sorted(port.courses)


async def enable(
    engine: AsyncEngine, course: int, *, send_all: bool, apply: bool = True
) -> list[str]:
    lines: list[str] = []
    async with new_session(engine, SYSTEM) as s:
        await cli.enable_course(
            s,
            TENANT,
            course,
            send_all=send_all,
            apply=apply,
            now=datetime.now(UTC),
            out=lines.append,
        )
    return lines


async def test_only_an_enabled_course_sends(env: dict[str, Any]) -> None:
    engine = env["engine"]
    await queue(engine, 12)
    await queue(engine, 13)
    before = await snapshot(engine, 13)

    assert await run(engine, allowlist=True) == []
    await enable(engine, 12, send_all=True)
    assert await run(engine, allowlist=True) == [12]
    assert await snapshot(engine, 13) == before


async def test_from_now_holds_what_was_already_pending(env: dict[str, Any]) -> None:
    engine = env["engine"]
    await queue(engine, 12)
    lines = await enable(engine, 12, send_all=False)
    assert "1 pending result(s); they stay held" in lines[0]
    await queue(engine, 12)

    assert await run(engine, allowlist=True) == [12]
    await enable(engine, 12, send_all=True)
    assert await run(engine, allowlist=True) == [12]


async def test_a_dry_run_and_a_disable_stop_the_sending(env: dict[str, Any]) -> None:
    engine = env["engine"]
    await queue(engine, 12)
    await enable(engine, 12, send_all=True, apply=False)
    assert await run(engine, allowlist=True) == []

    await enable(engine, 12, send_all=True)
    async with new_session(engine, SYSTEM) as s:
        await cli.disable_course(s, TENANT, 12, lambda _: None)
    assert await run(engine, allowlist=True) == []


async def test_the_static_filter_still_applies_and_off_ignores_the_list(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    await queue(engine, 12)
    await queue(engine, 13)
    await enable(engine, 12, send_all=True)

    assert await run(engine, allowlist=True, courses=(13,)) == []
    assert await run(engine) == [12, 13]
