# ruff: noqa: F811
"""`tenants.mirror_export`: an endpoint alone sends plain results, the exam
mirror needs the switch, and a run says why it left each pending result out."""

import uuid
from datetime import timedelta
from typing import Any

import httpx
import jwt
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.contexts.access.infrastructure.scope import SYSTEM
from app.contexts.results.domain.port import SendResult
from app.contexts.results.infrastructure.outbox import (
    breakdown,
    sync_reconcile,
    sync_run,
)
from app.models import MirrorDefinition, PassbackOutbox, Tenant
from app.models.tenant import LEGACY_TENANT_ID
from app.scripts import mirror as mirror_cli
from app.scripts import passback as cli
from app.scripts.mirror import MirrorCommandError, configure
from tests.sessions import new_session
from tests.test_assessment_api import (  # noqa: F401
    FakeClock,
    clock,
    draft_content_is_served,
    env,
    start,
)
from tests.test_mirror_cli import rows as definition_rows
from tests.test_mirror_cli import sync, tenant
from tests.test_mirror_flow import A2, PluginPort, answer, definitions, finish
from tests.test_mirror_flow import configure as set_mirror
from tests.test_passback import NOW, PRIVATE, outbox
from tests.test_passback_filter import Recorder, queue, snapshot, use

URL = "https://moodle.test/course/format/rumbos/passback.php"
NOTHING_LEFT_OUT = (
    "excluded by course 0, tenant without endpoint 0, held, mirror export off 0, "
    "not due yet 0, over limit 0, locked or other 0"
)


async def change(engine: AsyncEngine, **changes: Any) -> list[str]:
    said: list[str] = []
    arguments: dict[str, Any] = {"endpoint": None, "off": False, "written_text": None}
    arguments.update(changes)
    async with new_session(engine, SYSTEM) as s:
        await configure(s, str(LEGACY_TENANT_ID), out=said.append, **arguments)
    return said


async def switches(engine: AsyncEngine) -> tuple[str | None, bool, bool]:
    found = await tenant(engine)
    return found.mirror_endpoint, found.mirror_export, found.mirror_written_text


async def run(engine: AsyncEngine, port: Any, **options: Any) -> list[str]:
    said: list[str] = []
    async with new_session(engine, SYSTEM) as s:
        await sync_run(s, port, PRIVATE, "k1", NOW, said.append, **options)
    return said


async def every_row(engine: AsyncEngine) -> list[tuple[Any, ...]]:
    """Every column of every outbox and definition row."""
    found: list[tuple[Any, ...]] = []
    async with new_session(engine, SYSTEM) as s:
        for model in (PassbackOutbox, MirrorDefinition):
            table = model.metadata.tables[model.__tablename__]
            result = await s.execute(select(*table.columns).order_by(table.c.id))
            found += [(table.name, *row) for row in result]
    return found


def posting(
    monkeypatch: pytest.MonkeyPatch, posted: list[tuple[str, dict[str, Any]]]
) -> None:
    """The real HTTP sender over a transport that records and accepts."""
    real = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        claims = jwt.decode(
            request.content.decode(), options={"verify_signature": False}
        )
        posted.append((str(request.url), claims))
        return httpx.Response(200, json={"status": "accepted"})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **options: real(transport=httpx.MockTransport(handler), **options),
    )


# --- an endpoint alone -------------------------------------------------------------------


async def test_an_endpoint_alone_sends_a_plain_result_and_queues_no_definition(
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = env["engine"]
    await change(engine, endpoint=URL)
    await env["setup"]({"assessments": A2})
    s = await env["student"]()
    attempt = (await start(s))["attempt_id"]
    assert await definitions(engine) == []  # none at the start either
    await answer(s, attempt)
    assert (await s.post(f"/trainer/attempts/{attempt}/submit")).status_code == 200
    (row,) = await outbox(engine)
    for mirrored in ("schema", "kind", "answers", "written", "definition_hash"):
        assert mirrored not in row.statement
    assert await definitions(engine) == []

    posted: list[tuple[str, dict[str, Any]]] = []
    posting(monkeypatch, posted)
    use(monkeypatch, engine, passback_sender="http", passback_only_courses=None)
    assert await cli._main(["sync-run"]) == 0

    ((url, claims),) = posted
    assert url == URL and claims == row.statement
    assert (await outbox(engine))[0].status == "sent"
    assert await definitions(engine) == []


async def test_a_mirrored_start_closed_with_the_export_off_is_a_plain_result(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    await set_mirror(engine)
    await env["setup"]({"assessments": A2})
    s = await env["student"]()
    attempt = (await start(s))["attempt_id"]
    await change(engine, export=False)
    assert (await s.post(f"/trainer/attempts/{attempt}/submit")).status_code == 200
    (row,) = await outbox(engine)
    assert "schema" not in row.statement


# --- what was queued while the export was on ----------------------------------------------


async def test_turning_the_export_off_holds_the_mirror_data_and_nothing_else(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    await set_mirror(engine)
    await env["setup"]({"assessments": A2})
    await finish(await env["student"]())  # a schema 2 attempt and its definition
    await change(engine, export=False)
    plain = await queue(engine, 12)
    held = await snapshot(engine, 7)
    queued = await definitions(engine)

    port = Recorder()
    said = await run(engine, port)

    assert port.courses == [12]
    assert said == [
        (
            "pending 2: excluded by course 0, tenant without endpoint 0, "
            "held, mirror export off 1, not due yet 0, over limit 0, "
            "locked or other 0, ready 1"
        ),
        "Sent 1, to retry 0, failed 0",
    ]
    assert await snapshot(engine, 7) == held
    (definition,) = await definitions(engine)
    assert (definition.status, definition.attempts, definition.updated_at) == (
        "pending",
        0,
        queued[0].updated_at,
    )
    assert {r.attempt_id: r.status for r in await outbox(engine)}[plain] == "sent"

    # Back on, what was held goes, the definition first.
    await change(engine, export=True)
    mirror = PluginPort()
    await run(engine, mirror)
    assert [kind for kind, _ in mirror.log] == ["definition", "attempt"]


async def test_reconcile_does_not_requeue_a_held_mirror_record(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    await set_mirror(engine)
    await env["setup"]({"assessments": A2})
    await finish(await env["student"]())
    await run(engine, PluginPort())
    await change(engine, export=False)
    before = await snapshot(engine, 7)
    async with new_session(engine, SYSTEM) as s:
        assert await sync_reconcile(s, Recorder(), NOW, lambda _: None) == 0
    assert await snapshot(engine, 7) == before


# --- why a result was left out -------------------------------------------------------------


async def test_without_an_endpoint_nothing_leaves_and_the_run_says_why(
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = env["engine"]
    for course in (10, 37, 55, 55):
        await queue(engine, course)
    before = await every_row(engine)
    posted: list[tuple[str, dict[str, Any]]] = []
    posting(monkeypatch, posted)
    use(monkeypatch, engine, passback_sender="http", passback_only_courses=(55,))

    await cli._main(["sync-run"])

    assert capsys.readouterr().out.splitlines() == [
        "filter: courses [55]",
        (
            "destinations: 0 tenant(s) with an endpoint "
            "(no destination: no result can be sent)"
        ),
        (
            "pending 4: excluded by course 2, tenant without endpoint 2, "
            "held, mirror export off 0, not due yet 0, over limit 0, "
            "locked or other 0, ready 0"
        ),
        "Sent 0, to retry 0, failed 0",
    ]
    assert posted == []
    assert await every_row(engine) == before


@pytest.mark.parametrize("sender", ["none", "http"])
async def test_status_shows_the_same_without_sending_or_changing_anything(
    sender: str,
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = env["engine"]
    await change(engine, endpoint=URL)
    await queue(engine, 10)
    await queue(engine, 55)
    await queue(engine, 55, due=timedelta(days=3650))
    before = await every_row(engine)
    use(monkeypatch, engine, passback_sender=sender, passback_only_courses=(55,))

    await cli._main(["status"])

    assert capsys.readouterr().out.splitlines() == [
        "filter: courses [55]",
        "pending: 3",
        "pending excluded by filter: 1",
        "destinations: 1 tenant(s) with an endpoint",
        (
            "pending 3: excluded by course 1, tenant without endpoint 0, "
            "held, mirror export off 0, not due yet 1, over limit 0, "
            "locked or other 0, ready 1"
        ),
    ]
    assert await every_row(engine) == before


async def test_status_counts_the_definitions_held_by_the_switch(
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = env["engine"]
    await set_mirror(engine)
    await env["setup"]({"assessments": A2})
    await start(await env["student"]())
    await change(engine, export=False)
    use(monkeypatch, engine, passback_sender="http", passback_only_courses=None)
    await cli._main(["status"])
    assert "definitions held, mirror export off: 1" in capsys.readouterr().out


async def test_the_fake_sender_needs_no_destination(
    env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await queue(env["engine"], 10)
    use(
        monkeypatch,
        env["engine"],
        passback_sender="fake",
        passback_only_courses=None,
    )
    await cli._main(["sync-run"])
    assert capsys.readouterr().out.splitlines()[1:] == [
        "destinations: 0 tenant(s) with an endpoint",
        f"pending 1: {NOTHING_LEFT_OUT}, ready 1",
        "Sent 1, to retry 0, failed 0",
    ]


async def test_the_rows_past_the_limit_and_the_locked_ones_are_counted_apart(
    env: dict[str, Any],
) -> None:
    engine = env["engine"]
    ids = [await queue(engine, 12, due=timedelta(seconds=-n)) for n in range(3)]
    async with new_session(engine, SYSTEM) as s:
        assert await breakdown(s, NOW, limit=2) == (
            "pending 3: excluded by course 0, tenant without endpoint 0, "
            "held, mirror export off 0, not due yet 0, over limit 1, "
            "locked or other 0, ready 2"
        )
    async with new_session(engine, SYSTEM) as other_worker:
        await other_worker.execute(
            select(PassbackOutbox.id)
            .where(PassbackOutbox.attempt_id == ids[0])
            .with_for_update()
        )
        said = await run(engine, Recorder())
        await other_worker.rollback()
    assert said[0] == (
        "pending 3: excluded by course 0, tenant without endpoint 0, "
        "held, mirror export off 0, not due yet 0, over limit 0, "
        "locked or other 1, ready 2"
    )


# --- the operator command ------------------------------------------------------------------


async def test_a_new_tenant_has_the_export_off(engine: AsyncEngine) -> None:
    assert await switches(engine) == (None, False, False)


async def test_the_endpoint_does_not_turn_the_export_on(engine: AsyncEngine) -> None:
    assert await change(engine, endpoint=URL) == [
        "legacy: results endpoint set, mirror export off, student text may not be sent"
    ]
    assert await switches(engine) == (URL, False, False)


async def test_a_new_endpoint_keeps_an_export_that_is_on(
    engine: AsyncEngine,
) -> None:
    await change(engine, endpoint=URL, export=True, written_text=True)
    await change(engine, endpoint=URL + "?v=2")
    assert await switches(engine) == (URL + "?v=2", True, True)


async def test_turning_the_export_off_also_forgets_the_student_text(
    engine: AsyncEngine,
) -> None:
    await change(engine, endpoint=URL, export=True, written_text=True)
    await change(engine, export=False)
    assert await switches(engine) == (URL, False, False)
    await change(engine, export=True)
    assert await switches(engine) == (URL, True, False)


async def test_off_clears_the_endpoint_and_both_switches(
    engine: AsyncEngine,
) -> None:
    await change(engine, endpoint=URL, export=True, written_text=True)
    await change(engine, off=True)
    assert await switches(engine) == (None, False, False)
    await change(engine, endpoint=URL)
    assert await switches(engine) == (URL, False, False)


@pytest.mark.parametrize(
    ("endpoint_first", "changes", "says"),
    [
        (False, {"export": True}, "needs an endpoint"),
        (True, {"written_text": True}, "needs the mirror export on"),
        (True, {"export": False, "written_text": True}, "needs the mirror export on"),
        (False, {"endpoint": URL, "written_text": True}, "needs the mirror export on"),
        (True, {"off": True, "export": True}, "--off cannot turn"),
        (True, {"off": True, "written_text": True}, "--off cannot turn"),
    ],
)
async def test_a_refused_change_leaves_the_tenant_as_it_was(
    endpoint_first: bool,
    changes: dict[str, Any],
    says: str,
    engine: AsyncEngine,
) -> None:
    if endpoint_first:
        await change(engine, endpoint=URL)
    before = await switches(engine)
    with pytest.raises(MirrorCommandError, match=says):
        await change(engine, **changes)
    assert await switches(engine) == before


async def test_the_command_line_takes_the_export_switch(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mirror_cli, "create_engine", lambda _: engine)
    base = ["configure", "--tenant", str(LEGACY_TENANT_ID)]
    assert await mirror_cli._main([*base, "--endpoint", URL]) == 0
    assert await switches(engine) == (URL, False, False)
    assert await mirror_cli._main([*base, "--export", "on"]) == 0
    assert await switches(engine) == (URL, True, False)
    assert await mirror_cli._main([*base, "--export", "off"]) == 0
    assert await switches(engine) == (URL, False, False)


@pytest.mark.parametrize("apply", [False, True])
async def test_sync_is_refused_while_the_export_is_off(
    apply: bool, engine: AsyncEngine
) -> None:
    await change(engine, endpoint=URL)
    with pytest.raises(MirrorCommandError, match="mirror export is off"):
        await sync(engine, apply=apply)
    assert await definition_rows(engine) == []


async def test_the_switch_of_one_tenant_does_not_open_the_others(
    engine: AsyncEngine,
) -> None:
    """The worker holds mirror data by its own tenant's switch."""
    other = uuid.uuid4()
    await change(engine, endpoint=URL, export=True)
    async with new_session(engine, SYSTEM) as s:
        s.add(
            Tenant(
                id=other,
                name="other",
                issuer="https://other.test",
                host_origin="https://other.test",
                mirror_endpoint=URL,
                asset_quota_bytes=1,
            )
        )
        await s.flush()
        for owner in (LEGACY_TENANT_ID, other):
            s.add(
                MirrorDefinition(
                    tenant_id=owner,
                    form_id="a2-form-a",
                    definition_hash="a" * 64,
                    content_version="v1",
                    statement={"kind": "definition", "jti": str(owner)},
                    status="pending",
                    attempts=0,
                    next_try_at=NOW,
                )
            )
        await s.commit()
    sent: list[uuid.UUID] = []

    class Tenants(Recorder):
        async def send(
            self, tenant_id: uuid.UUID, course_id: int, statement_jws: str
        ) -> SendResult:
            sent.append(tenant_id)
            return await super().send(tenant_id, course_id, statement_jws)

    await run(engine, Tenants())
    assert sent == [LEGACY_TENANT_ID]
