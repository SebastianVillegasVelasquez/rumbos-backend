"""Operator commands for results and the exam mirror
(see `docs/EXAM-MIRROR-EXPORT.md`).

    python -m app.scripts.mirror configure --tenant <id|issuer> \\
        --endpoint https://moodle.uni.edu/course/format/rumbos/passback.php
    python -m app.scripts.mirror configure --tenant <id|issuer> --export on|off
    python -m app.scripts.mirror configure --tenant <id|issuer> --written-text on|off
    python -m app.scripts.mirror configure --tenant <id|issuer> --off
    python -m app.scripts.mirror sync --tenant <id|issuer> [--form <form id>] [--apply]
    python -m app.scripts.mirror backfill --tenant <id|issuer> [--course <id>] [--apply]

`configure` has three settings, all unset for a new tenant:

* `--endpoint`: where the tenant's plugin receives its statements. Alone it
  sends plain results only; it does not change the export.
* `--export`: the exam mirror (exam definitions and per-question attempt
  records). `on` needs an endpoint. `off` also sets the written text back to
  off, and holds whatever mirror data is still pending.
* `--written-text`: whether the text a student wrote may be part of an attempt
  record. `on` needs the export on.

`--off` removes the endpoint and turns the export and the written text off:
nothing more is sent for the tenant, and pending rows stay as they are.

`sync` queues again the definition of every published form (or just `--form`)
for the tenant. It only reports what it would do unless `--apply` is given, and
doing it twice leaves the same state: a definition already waiting stays as it
is, one already sent is sent again (the plugin keeps each once), a missing one
is created. Nothing here sends anything: the passback worker does, in order.

`backfill` queues the record of the attempts that were closed without one (before
the export was on), so the plugin mirrors them too. It keeps the result claims
that were already queued and only adds the record to them: Moodle sees a replay
and grades nothing again. An attempt whose stored marks cannot be rebuilt from
the deployed form is left out and named. A dry run unless `--apply` is given.
"""

import argparse
import asyncio
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.contexts.access.infrastructure.scope import SYSTEM, bind_scope
from app.contexts.assessment.domain.attempt_statement import SCHEMA, attempt_claims
from app.contexts.assessment.domain.engine import (
    runtime_for,
    score_form,
    without_listening,
)
from app.contexts.lessons.domain.catalog import Catalog, load_catalog
from app.contexts.lessons.domain.language import ENGLISH
from app.contexts.results.domain.definition_statement import definition_claims
from app.contexts.results.domain.exam_definition import definition_of
from app.core.config import get_settings
from app.core.database import create_engine
from app.models import (
    AssessmentAnswer,
    AssessmentAttempt,
    MirrorDefinition,
    PassbackOutbox,
    Tenant,
)
from app.shared.ids import uuid7

Out = Callable[[str], None]
OK, FAILED = 0, 1
MAX_ENDPOINT = 500
_LOCAL = {"localhost", "127.0.0.1", "::1"}


class MirrorCommandError(Exception):
    """A refusal the operator should read; the command exits 1."""


def check_endpoint(url: str) -> str:
    """https only (plain http just for a machine's own loopback), no user or
    password in it, no fragment, bounded."""
    parts = urlsplit(url.strip())
    local = parts.hostname in _LOCAL
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise MirrorCommandError("The endpoint must be an https URL")
    if not parts.hostname or parts.username or parts.password or parts.fragment:
        raise MirrorCommandError("The endpoint must be a plain URL with a host")
    if len(url) > MAX_ENDPOINT:
        raise MirrorCommandError(f"The endpoint is over {MAX_ENDPOINT} characters")
    return url.strip()


async def find_tenant(session: AsyncSession, ref: str) -> Tenant:
    """A tenant by id or by issuer (its Moodle `wwwroot`)."""
    try:
        wanted = Tenant.id == uuid.UUID(ref)
    except ValueError:
        wanted = Tenant.issuer == ref.rstrip("/")
    tenant = await session.scalar(select(Tenant).where(wanted))
    if tenant is None:
        raise MirrorCommandError("No such tenant")
    return tenant


async def configure(
    session: AsyncSession,
    ref: str,
    *,
    endpoint: str | None,
    off: bool,
    written_text: bool | None,
    export: bool | None = None,
    out: Out = print,
) -> None:
    if off and endpoint is not None:
        raise MirrorCommandError("Give either --endpoint or --off, not both")
    if off and (export or written_text):
        raise MirrorCommandError("--off cannot turn the export or the student text on")
    if not off and endpoint is None and written_text is None and export is None:
        raise MirrorCommandError(
            "Nothing to change: give --endpoint, --export, --off or --written-text"
        )
    tenant = await find_tenant(session, ref)
    new_endpoint = tenant.mirror_endpoint
    if off:
        new_endpoint = None
    elif endpoint is not None:
        new_endpoint = check_endpoint(endpoint)
    new_export = tenant.mirror_export if export is None else export
    if off:
        new_export = False
    if new_export and not new_endpoint:
        raise MirrorCommandError("The mirror export needs an endpoint: give --endpoint")
    if written_text and not new_export:
        raise MirrorCommandError(
            "Student text needs the mirror export on: add --export on"
        )
    tenant.mirror_endpoint = new_endpoint
    tenant.mirror_export = new_export
    if written_text is not None:
        tenant.mirror_written_text = written_text
    if not new_export:
        # So that turning the export on again never brings the text with it.
        tenant.mirror_written_text = False
    summary = (
        f"{tenant.name}: results endpoint {'set' if new_endpoint else 'not set'}, "
        f"mirror export {'on' if new_export else 'off'}, "
        f"student text {'may' if tenant.mirror_written_text else 'may not'} be sent"
    )
    await session.commit()
    out(summary)


async def resync(
    session: AsyncSession,
    catalog: Catalog,
    ref: str,
    *,
    form_id: str | None,
    apply: bool,
    issuer: str,
    now: datetime,
    out: Out = print,
) -> dict[str, int]:
    """Queues again the definitions of the published forms. Returns how many
    were created, queued again, already waiting."""
    tenant = await find_tenant(session, ref)
    if not tenant.mirror_export:
        raise MirrorCommandError(
            "The tenant's mirror export is off, so no definition may be queued. "
            "After legal review, turn it on with `mirror configure --export on`"
        )
    if not tenant.mirror_endpoint:
        raise MirrorCommandError("The tenant has no endpoint: configure it first")
    counts = {"created": 0, "requeued": 0, "waiting": 0}
    wanted = [
        (pack, form)
        for pack in catalog.packs.values()
        for form in (pack.served_form(f, False) for f in pack.forms)
        if form is not None and form_id in (None, form.form_id)
    ]
    if form_id is not None and not wanted:
        raise MirrorCommandError("No published form with that id")
    verb = "" if apply else "would be "
    for pack, form in sorted(wanted, key=lambda w: w[1].form_id):
        definition, digest = definition_of(pack.content_version, form)
        row = await session.scalar(
            select(MirrorDefinition).where(
                MirrorDefinition.tenant_id == tenant.id,
                MirrorDefinition.form_id == form.form_id,
                MirrorDefinition.definition_hash == digest,
            )
        )
        if row is None:
            state = "created"
            if apply:
                session.add(
                    MirrorDefinition(
                        id=uuid7(),
                        tenant_id=tenant.id,
                        form_id=form.form_id,
                        definition_hash=digest,
                        content_version=pack.content_version,
                        statement=definition_claims(
                            tenant_id=tenant.id,
                            form_id=form.form_id,
                            content_version=pack.content_version,
                            definition_hash=digest,
                            definition=definition,
                            issuer=issuer,
                            issued_at=int(now.timestamp()),
                        ),
                        status="pending",
                        attempts=0,
                        next_try_at=now,
                    )
                )
        elif row.status == "pending":
            state = "waiting"
        else:
            state = "requeued"
            if apply:
                row.status, row.attempts, row.next_try_at = "pending", 0, now
                row.last_error = None
        counts[state] += 1
        out(f"{form.form_id} {digest[:12]}: {verb}{state}")
    if apply:
        await session.commit()
    else:
        out("Dry run: nothing changed. Add --apply to do it.")
    return counts


async def backfill(
    session: AsyncSession,
    catalog: Catalog,
    ref: str,
    *,
    course_id: int | None,
    apply: bool,
    issuer: str,
    now: datetime,
    out: Out = print,
) -> dict[str, int]:
    """Queues the record of closed attempts whose report went without one.
    Returns how many are queued, already carry it, or cannot be rebuilt."""
    tenant = await find_tenant(session, ref)
    if not tenant.mirror_export:
        raise MirrorCommandError(
            "The tenant's mirror export is off, so no attempt may be queued. "
            "After legal review, turn it on with `mirror configure --export on`"
        )
    if not tenant.mirror_endpoint:
        raise MirrorCommandError("The tenant has no endpoint: configure it first")
    query = (
        select(PassbackOutbox, AssessmentAttempt)
        .join(AssessmentAttempt, AssessmentAttempt.id == PassbackOutbox.attempt_id)
        .where(PassbackOutbox.tenant_id == tenant.id)
        .order_by(AssessmentAttempt.finished_at)
    )
    if course_id is not None:
        query = query.where(PassbackOutbox.moodle_course_id == course_id)
    counts = {"queued": 0, "already": 0, "skipped": 0}
    by_course: Counter[tuple[int, str]] = Counter()
    defined: set[tuple[str, str]] = set()
    for row, attempt in (await session.execute(query)).all():
        if row.statement.get("schema") == SCHEMA:
            counts["already"] += 1
            continue

        def skip(why: str, attempt_id: uuid.UUID = attempt.id) -> None:
            counts["skipped"] += 1
            out(f"attempt {attempt_id}: skipped, {why}")

        if row.status == "failed_permanent":
            skip("Moodle refused its result")
            continue
        found = catalog.form(attempt.form_id)
        form = found[0].served_form(attempt.form_id, False) if found else None
        if found is None or form is None or attempt.result is None:
            skip("its form is not published in the deployed content")
            continue
        pack = found[0]
        answers = await session.execute(
            select(AssessmentAnswer.item_id, AssessmentAnswer.response).where(
                AssessmentAnswer.attempt_id == attempt.id
            )
        )
        responses = {item: dict(response) for item, response in answers.all()}
        runtime = runtime_for(pack, form.form_id, ENGLISH)
        if attempt.policy.get("no_listening"):
            runtime = without_listening(runtime)
        scored = score_form(runtime, responses, ENGLISH)
        marks = {k: str(v) for k, v in scored.item_points.items()}
        if marks != attempt.result["items"]:
            skip("the deployed form no longer gives the marks it got")
            continue
        definition, digest = definition_of(pack.content_version, form)
        counts["queued"] += 1
        by_course[(row.moodle_course_id, form.form_id)] += 1
        if not apply:
            continue
        if (form.form_id, digest) not in defined:
            defined.add((form.form_id, digest))
            await session.execute(
                pg_insert(MirrorDefinition)
                .values(
                    id=uuid7(),
                    created_at=now,
                    updated_at=now,
                    tenant_id=tenant.id,
                    form_id=form.form_id,
                    definition_hash=digest,
                    content_version=pack.content_version,
                    statement=definition_claims(
                        tenant_id=tenant.id,
                        form_id=form.form_id,
                        content_version=pack.content_version,
                        definition_hash=digest,
                        definition=definition,
                        issuer=issuer,
                        issued_at=int(now.timestamp()),
                    ),
                    status="pending",
                    attempts=0,
                    next_try_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=["tenant_id", "form_id", "definition_hash"]
                )
            )
        row.statement = attempt_claims(
            row.statement,
            form=form,
            definition_hash=digest,
            status=attempt.status,
            responses=responses,
            scored=scored,
            include_written_text=tenant.mirror_written_text,
        )
        row.status, row.attempts, row.next_try_at = "pending", 0, now
        row.sent_at, row.last_error = None, None
    verb = "queued" if apply else "would be queued"
    for (course, form_id), total in sorted(by_course.items()):
        out(f"course {course}, {form_id}: {total} {verb}")
    out(
        f"{counts['queued']} {verb}, {counts['already']} already carry their record, "
        f"{counts['skipped']} skipped"
    )
    if apply:
        await session.commit()
    else:
        out("Dry run: nothing changed. Add --apply to do it.")
    return counts


async def _main(argv: Sequence[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.scripts.mirror")
    sub = parser.add_subparsers(dest="command", required=True)
    conf = sub.add_parser("configure")
    conf.add_argument("--tenant", required=True)
    conf.add_argument("--endpoint")
    conf.add_argument("--off", action="store_true")
    conf.add_argument("--export", choices=["on", "off"])
    conf.add_argument("--written-text", choices=["on", "off"])
    sync = sub.add_parser("sync")
    sync.add_argument("--tenant", required=True)
    sync.add_argument("--form")
    sync.add_argument("--apply", action="store_true")
    past = sub.add_parser("backfill")
    past.add_argument("--tenant", required=True)
    past.add_argument("--course", type=int)
    past.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    settings = get_settings()
    engine = create_engine(settings.build_database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            bind_scope(session, SYSTEM)
            try:
                if args.command == "configure":
                    text, export = args.written_text, args.export
                    await configure(
                        session,
                        args.tenant,
                        endpoint=args.endpoint,
                        off=args.off,
                        written_text=None if text is None else text == "on",
                        export=None if export is None else export == "on",
                    )
                elif args.command == "backfill":
                    await backfill(
                        session,
                        load_catalog(Path(settings.trainer_content_dir)),
                        args.tenant,
                        course_id=args.course,
                        apply=args.apply,
                        issuer=settings.passback_issuer,
                        now=datetime.now(UTC),
                    )
                else:
                    await resync(
                        session,
                        load_catalog(Path(settings.trainer_content_dir)),
                        args.tenant,
                        form_id=args.form,
                        apply=args.apply,
                        issuer=settings.passback_issuer,
                        now=datetime.now(UTC),
                    )
            except MirrorCommandError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return FAILED
    finally:
        await engine.dispose()
    return OK


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_main(argv))


if __name__ == "__main__":
    sys.exit(main())
