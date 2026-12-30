# ruff: noqa: F811
"""`mirror backfill`: attempts closed before the export was on get their record
queued, on top of the very claims Moodle already applied, so no grade changes."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.contexts.access.infrastructure.scope import SYSTEM
from app.contexts.lessons.domain.catalog import load_catalog
from app.models.tenant import LEGACY_TENANT_ID
from app.scripts.mirror import MirrorCommandError, backfill
from tests.sessions import new_session
from tests.test_assessment_api import (  # noqa: F401
    clock,
    draft_content_is_served,
    env,
    start,
)
from tests.test_mirror_flow import (
    A2,
    PluginPort,
    configure,
    definitions,
    finish,
    run,
)
from tests.test_passback import outbox

CATALOG = load_catalog(Path(__file__).resolve().parent.parent / "content/trainer")
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


async def fill(engine: AsyncEngine, *, apply: bool) -> dict[str, int]:
    async with new_session(engine, SYSTEM) as s:
        return await backfill(
            s,
            CATALOG,
            str(LEGACY_TENANT_ID),
            course_id=None,
            apply=apply,
            issuer="rumbos-backend",
            now=NOW,
            out=lambda _: None,
        )


async def test_an_earlier_attempt_is_queued_once_over_the_same_claims(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    await configure(engine, export=False)
    await env["setup"]({"assessments": A2})
    s = await env["student"]()
    await finish(s)
    port = PluginPort()
    await run(engine, port)
    (before,) = await outbox(engine)
    assert before.status == "sent" and "schema" not in before.statement
    await configure(engine)

    assert (await fill(engine, apply=False))["queued"] == 1
    (untouched,) = await outbox(engine)
    assert untouched.statement == before.statement and untouched.status == "sent"
    assert await definitions(engine) == []

    assert (await fill(engine, apply=True))["queued"] == 1
    (row,) = await outbox(engine)
    assert row.status == "pending" and row.statement["kind"] == "attempt"
    # Moodle tells a replay by the result claims: every one of them is unchanged.
    assert {k: row.statement[k] for k in before.statement} == before.statement
    assert len(row.statement["answers"]) == 45
    assert len(await definitions(engine)) == 1

    port.log.clear()
    await run(engine, port, NOW)
    assert [kind for kind, _ in port.log] == ["definition", "attempt"]
    (delivered,) = await outbox(engine)
    assert delivered.status == "sent"

    assert await fill(engine, apply=True) == {
        "queued": 0,
        "already": 1,
        "skipped": 0,
    }


async def test_nothing_is_queued_while_the_export_is_off(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    await configure(engine, export=False)
    with pytest.raises(MirrorCommandError, match="export is off"):
        await fill(engine, apply=True)
