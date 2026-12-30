"""Sends the outbox to Moodle and reconciles it. Run from cron (`sync-run`
every minute or so, `sync-reconcile` daily) through `app.scripts.passback`.
A submitted exam also sends its own result at once (`deliver_now`);
the cron then only picks up what that did not deliver.

A transient answer retries later with exponential backoff (1 min doubling to
6 h, forever: an outage must not lose a result); a permanent refusal parks the
row as `failed_permanent` for an operator. Every step is appended to
`completion_audit`. Rows are taken with `FOR UPDATE SKIP LOCKED`, so two
workers never send the same statement.

Two kinds of row are sent, definitions first. An exam definition
(`mirror_definitions`) must reach the plugin before an attempt that names it:
an attempt whose definition is not `sent` yet simply waits (it is not counted
as a try), and one the plugin answers `unknown_definition` to puts its
definition back in the queue and is retried: it is never dropped.

Mirror data leaves only while the tenant's `mirror_export` is on. With it off,
its pending definitions and schema 2 attempts (queued while it was on) are held
as they are; its plain results are sent as usual.

Which courses' results may go: `courses` (`PASSBACK_ONLY_COURSES`) and, with
`allowlist` (`PASSBACK_COURSE_ALLOWLIST`), the rows of `passback_courses`.
"""

import uuid
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, exists, func, not_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.contexts.results.domain.port import MoodleResultPort, Outcome
from app.contexts.results.domain.result_statement import sign
from app.models import (
    CompletionAudit,
    MirrorDefinition,
    PassbackCourse,
    PassbackOutbox,
    Tenant,
)

MAX_BACKOFF = timedelta(hours=6)


def backoff(attempts: int) -> timedelta:
    return min(timedelta(minutes=2 ** max(attempts - 1, 0)), MAX_BACKOFF)


def _audit(
    row: PassbackOutbox | MirrorDefinition,
    event: str,
    at: datetime,
    **detail: Any,
) -> CompletionAudit:
    return CompletionAudit(
        tenant_id=row.tenant_id,
        moodle_course_id=getattr(row, "moodle_course_id", 0),
        # A definition has no attempt: its own row id stands in the trail.
        attempt_id=getattr(row, "attempt_id", None) or row.id,
        event=event,
        detail=detail,
        at=at,
    )


async def mirror_endpoints(session: AsyncSession) -> dict[uuid.UUID, str]:
    """The tenants that have a mirror endpoint, and where it is."""
    rows = await session.execute(
        select(Tenant.id, Tenant.mirror_endpoint).where(
            Tenant.mirror_endpoint.is_not(None)
        )
    )
    return {tenant_id: url for tenant_id, url in rows if url}


def _exporting(tenant_id: InstrumentedAttribute[uuid.UUID]) -> ColumnElement[bool]:
    return tenant_id.in_(select(Tenant.id).where(Tenant.mirror_export))


def _may_leave() -> ColumnElement[bool]:
    """A plain result always may; a mirror record only with the export on."""
    return or_(
        PassbackOutbox.statement["schema"].as_string().is_distinct_from("2"),
        _exporting(PassbackOutbox.tenant_id),
    )


def _course_enabled() -> ColumnElement[bool]:
    return exists().where(
        PassbackCourse.tenant_id == PassbackOutbox.tenant_id,
        PassbackCourse.moodle_course_id == PassbackOutbox.moodle_course_id,
        or_(
            PassbackCourse.send_from.is_(None),
            PassbackOutbox.created_at >= PassbackCourse.send_from,
        ),
    )


def _conditions(
    now: datetime,
    tenants: Collection[uuid.UUID] | None,
    courses: Collection[int] | None,
    allowlist: bool,
) -> list[tuple[str, ColumnElement[bool]]]:
    """What a pending result must meet to be taken, each under the name of the
    reason it is left out. The run and its breakdown both read this list."""
    return [
        (
            "excluded by course",
            true() if courses is None else PassbackOutbox.moodle_course_id.in_(courses),
        ),
        # Listed only when it applies: the breakdown reads the same without it.
        *([("course not enabled", _course_enabled())] if allowlist else []),
        (
            "tenant without endpoint",
            true() if tenants is None else PassbackOutbox.tenant_id.in_(tenants),
        ),
        ("held, mirror export off", _may_leave()),
        ("not due yet", PassbackOutbox.next_try_at <= now),
    ]


async def breakdown(
    session: AsyncSession,
    now: datetime,
    tenants: Collection[uuid.UUID] | None = None,
    courses: Collection[int] | None = None,
    limit: int = 100,
    taken: int | None = None,
    allowlist: bool = False,
) -> str:
    """One line that accounts for every pending result: each is counted under the
    first reason that leaves it out. Counts only; it changes nothing. `taken` is
    how many rows a run did take. Without it the line says what a run would take
    (`ready`), which cannot foresee rows another worker holds."""
    passed: list[ColumnElement[bool]] = [PassbackOutbox.status == "pending"]

    async def count(*where: ColumnElement[bool]) -> int:
        query = select(func.count()).select_from(PassbackOutbox).where(*where)
        return await session.scalar(query) or 0

    pending = await count(*passed)
    parts = []
    for reason, condition in _conditions(now, tenants, courses, allowlist):
        parts.append(f"{reason} {await count(*passed, not_(condition))}")
        passed.append(condition)
    eligible = await count(*passed)
    over = max(eligible - limit, 0)
    ready = eligible - over if taken is None else taken
    parts.append(f"over limit {over}")
    parts.append(f"locked or other {max(eligible - over - ready, 0)}")
    parts.append(f"ready {ready}")
    return f"pending {pending}: {', '.join(parts)}"


async def held_definitions(session: AsyncSession) -> int:
    """Pending definitions that wait because their tenant's export is off."""
    query = (
        select(func.count())
        .select_from(MirrorDefinition)
        .where(
            MirrorDefinition.status == "pending",
            not_(_exporting(MirrorDefinition.tenant_id)),
        )
    )
    return await session.scalar(query) or 0


async def _send_definitions(
    session: AsyncSession,
    port: MoodleResultPort,
    key_pem: str,
    key_id: str,
    now: datetime,
    tenants: Collection[uuid.UUID] | None,
    limit: int,
    counts: dict[str, int],
) -> None:
    query = (
        select(MirrorDefinition)
        .where(
            MirrorDefinition.status == "pending",
            MirrorDefinition.next_try_at <= now,
            _exporting(MirrorDefinition.tenant_id),
        )
        .order_by(MirrorDefinition.next_try_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    if tenants is not None:
        query = query.where(MirrorDefinition.tenant_id.in_(tenants))
    for row in (await session.scalars(query)).all():
        result = await port.send(row.tenant_id, 0, sign(row.statement, key_pem, key_id))
        row.attempts += 1
        if result.outcome in (Outcome.ACCEPTED, Outcome.DUPLICATE):
            row.status, row.sent_at, row.last_error = "sent", now, None
            session.add(_audit(row, "definition_sent", now, form=row.form_id))
            counts["sent"] += 1
        elif result.outcome is Outcome.PERMANENT:
            row.status, row.last_error = "failed_permanent", result.detail[:500]
            session.add(
                _audit(row, "definition_failed", now, error=result.detail[:200])
            )
            counts["failed"] += 1
        else:  # transient, or an odd answer to a definition: try again later
            row.next_try_at = now + backoff(row.attempts)
            row.last_error = result.detail[:500]
            session.add(_audit(row, "definition_retry", now, error=result.detail[:200]))
            counts["retry"] += 1


async def _definition_for(
    session: AsyncSession, row: PassbackOutbox
) -> MirrorDefinition | None:
    """The definition row a schema 2 attempt names, or None if it names none."""
    claims = row.statement
    if claims.get("schema") != 2:
        return None
    return await session.scalar(
        select(MirrorDefinition).where(
            MirrorDefinition.tenant_id == row.tenant_id,
            MirrorDefinition.form_id == claims["form_id"],
            MirrorDefinition.definition_hash == claims["definition_hash"],
        )
    )


async def _send_row(
    session: AsyncSession,
    port: MoodleResultPort,
    row: PassbackOutbox,
    key_pem: str,
    key_id: str,
    now: datetime,
    counts: dict[str, int],
) -> bool:
    """Sends one locked row and records the answer. False, with nothing
    changed, when its definition has to go first."""
    definition = await _definition_for(session, row)
    if row.statement.get("schema") == 2 and (
        definition is None or definition.status != "sent"
    ):
        return False
    token = sign(row.statement, key_pem, key_id)
    result = await port.send(row.tenant_id, row.moodle_course_id, token)
    row.attempts += 1
    if result.outcome in (Outcome.ACCEPTED, Outcome.DUPLICATE):
        row.status, row.sent_at, row.last_error = "sent", now, None
        session.add(_audit(row, "sent", now, outcome=result.outcome.value))
        counts["sent"] += 1
    elif result.outcome is Outcome.UNKNOWN_DEFINITION:
        if definition is not None:
            # Send the definition again before the attempt is retried.
            definition.status, definition.next_try_at = "pending", now
            session.add(_audit(definition, "definition_requeued", now))
        row.next_try_at = now + backoff(row.attempts)
        row.last_error = result.detail[:500]
        session.add(_audit(row, "unknown_definition", now))
        counts["retry"] += 1
    elif result.outcome is Outcome.TRANSIENT:
        row.next_try_at = now + backoff(row.attempts)
        row.last_error = result.detail[:500]
        session.add(_audit(row, "retry", now, error=result.detail[:200]))
        counts["retry"] += 1
    else:
        row.status, row.last_error = "failed_permanent", result.detail[:500]
        session.add(_audit(row, "failed_permanent", now, error=result.detail[:200]))
        counts["failed"] += 1
    return True


async def send_one(
    session: AsyncSession,
    port: MoodleResultPort,
    key_pem: str,
    key_id: str,
    now: datetime,
    attempt_id: uuid.UUID,
    tenants: Collection[uuid.UUID] | None = None,
    courses: Collection[int] | None = None,
    allowlist: bool = False,
) -> None:
    """Sends the result of one attempt now, under the same conditions as a run
    (`tenants`, `courses`, `allowlist`, due, mirror export). A row another worker holds, or
    one that does not meet them, is left to the next run."""
    row = await session.scalar(
        select(PassbackOutbox)
        .where(
            PassbackOutbox.attempt_id == attempt_id,
            PassbackOutbox.status == "pending",
            *(c for _, c in _conditions(now, tenants, courses, allowlist)),
        )
        .with_for_update(skip_locked=True)
    )
    if row is not None:
        counts = {"sent": 0, "retry": 0, "failed": 0}
        await _send_row(session, port, row, key_pem, key_id, now, counts)
    await session.commit()


async def sync_run(
    session: AsyncSession,
    port: MoodleResultPort,
    key_pem: str,
    key_id: str,
    now: datetime,
    out: Callable[[str], None] = print,
    limit: int = 100,
    tenants: Collection[uuid.UUID] | None = None,
    courses: Collection[int] | None = None,
    allowlist: bool = False,
) -> dict[str, int]:
    """Sends what is due. `tenants` narrows the run to those tenants (the real
    sender passes the ones that have an endpoint); None is every tenant.
    `courses` narrows the results to those Moodle courses; None is every course.
    It does not narrow the definitions, which belong to no course. Before its
    summary it writes the `breakdown` of what was pending."""
    counts = {"sent": 0, "retry": 0, "failed": 0}
    await _send_definitions(session, port, key_pem, key_id, now, tenants, limit, counts)
    # Every condition is in the query, so rows that are left out are never
    # locked, touched or counted against the limit.
    query = (
        select(PassbackOutbox)
        .where(
            PassbackOutbox.status == "pending",
            *(c for _, c in _conditions(now, tenants, courses, allowlist)),
        )
        .order_by(PassbackOutbox.next_try_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    rows = (await session.scalars(query)).all()
    # Before any row changes, so the line describes what the run found.
    out(
        await breakdown(
            session, now, tenants, courses, limit, len(rows), allowlist=allowlist
        )
    )
    waiting = 0
    for row in rows:
        if not await _send_row(session, port, row, key_pem, key_id, now, counts):
            waiting += 1  # its definition goes first; not a try
    await session.commit()
    extra = f", waiting for a definition {waiting}" if waiting else ""
    out(
        f"Sent {counts['sent']}, to retry {counts['retry']}, "
        f"failed {counts['failed']}{extra}"
    )
    return counts


async def sync_reconcile(
    session: AsyncSession,
    port: MoodleResultPort,
    now: datetime,
    out: Callable[[str], None] = print,
    courses: Collection[int] | None = None,
    allowlist: bool = False,
) -> int:
    """Puts back in the queue every statement Moodle says it does not have
    (reported as sent, or refused, but not recorded there). A receiver that
    cannot list what it holds (`supports_reconcile` false) is left alone.
    `courses` and `allowlist` narrow it, as in `sync_run`."""
    if not port.supports_reconcile:
        out("This sender cannot list what the receiver holds: nothing requeued")
        return 0
    query = select(PassbackOutbox).where(
        PassbackOutbox.status.in_(("sent", "failed_permanent")),
        # A mirror record of a tenant whose export is off is left as it is: it
        # could not be sent again.
        _may_leave(),
    )
    if courses is not None:
        query = query.where(PassbackOutbox.moodle_course_id.in_(courses))
    if allowlist:
        query = query.where(_course_enabled())
    rows = (await session.scalars(query)).all()
    known: dict[tuple[Any, int], set[str]] = {}
    requeued = 0
    for row in rows:
        key = (row.tenant_id, row.moodle_course_id)
        if key not in known:
            known[key] = await port.known(*key)
        if str(row.attempt_id) in known[key]:
            continue
        was = row.status
        row.status, row.next_try_at = "pending", now
        session.add(_audit(row, "reconciled", now, was=was))
        requeued += 1
    await session.commit()
    out(f"Requeued {requeued} statement(s) Moodle does not have")
    return requeued


async def requeue(
    session: AsyncSession,
    now: datetime,
    tenant_id: uuid.UUID,
    course_id: int,
    *,
    failed: bool = False,
    apply: bool = False,
) -> int:
    """Makes a course's pending results due now, with the backoff started over;
    `failed` also takes back the ones refused for good. For after the cause was
    fixed. It sends nothing: the next run does, under its usual conditions.
    Returns how many rows it did (or, without `apply`, would) change."""
    states = ("pending", "failed_permanent") if failed else ("pending",)
    query = select(PassbackOutbox).where(
        PassbackOutbox.tenant_id == tenant_id,
        PassbackOutbox.moodle_course_id == course_id,
        PassbackOutbox.status.in_(states),
    )
    rows = (await session.scalars(query.with_for_update(skip_locked=True))).all()
    if apply:
        for row in rows:
            session.add(_audit(row, "requeued", now, was=row.status))
            row.status, row.attempts, row.next_try_at = "pending", 0, now
        await session.commit()
    return len(rows)


async def stuck(
    session: AsyncSession,
    older_than: datetime,
    tenants: Collection[uuid.UUID] | None = None,
    courses: Collection[int] | None = None,
    allowlist: bool = False,
) -> tuple[int, int]:
    """What an operator must hear about: results that may be sent and are still
    pending though queued before `older_than`, and results refused for good.
    One held on purpose (course, endpoint, export) is not stuck; one waiting for
    its next try is."""
    held_on_purpose = [
        condition
        for reason, condition in _conditions(older_than, tenants, courses, allowlist)
        if reason != "not due yet"
    ]

    async def count(*where: ColumnElement[bool]) -> int:
        query = select(func.count()).select_from(PassbackOutbox).where(*where)
        return await session.scalar(query) or 0

    late = await count(
        PassbackOutbox.status == "pending",
        PassbackOutbox.created_at < older_than,
        *held_on_purpose,
    )
    return late, await count(PassbackOutbox.status == "failed_permanent")
