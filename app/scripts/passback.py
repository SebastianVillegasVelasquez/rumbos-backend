"""Reports exam results to Moodle. For the operator (cron).

    python -m app.scripts.passback sync-run         # every minute or so
    python -m app.scripts.passback sync-reconcile   # daily
    python -m app.scripts.passback status

`sync-run` signs and sends every statement that is due; a Moodle outage only
delays them (retried with backoff, never dropped). `sync-reconcile` asks Moodle
which statements it has and queues again the ones it lacks. `status` counts the
outbox by state.

`sync-run` and `status` also say how many tenants have an endpoint, and account
for every pending result by the reason that leaves it out (counts only).

`PASSBACK_ONLY_COURSES` (a staging safeguard) limits `sync-run` and
`sync-reconcile` to the results of those Moodle courses; `sync-run` and
`status` say which filter is active.

With `PASSBACK_COURSE_ALLOWLIST` on, results leave only for the courses enabled
here. Changes apply to the next send, with no restart:

    python -m app.scripts.passback courses list
    python -m app.scripts.passback courses enable --tenant <id|issuer> \\
        --course <id> --from now|all [--apply]
    python -m app.scripts.passback courses disable --tenant <id|issuer> --course <id>

`--from now` leaves what is already pending where it is; `--from all` releases
it. `enable` only says what it would do unless `--apply` is given.

    python -m app.scripts.passback run [--interval 15]
    python -m app.scripts.passback check [--max-pending-minutes 5]
    python -m app.scripts.passback requeue --tenant <id|issuer> --course <id> \\
        [--failed] [--apply]

`run` is `sync-run` in a loop, for a supervised process; it stops cleanly on
SIGTERM and a failed pass does not end it. `check` exits 1 when a result that may
be sent has waited too long, or one was refused for good: hook it to the alerting
of the host. `requeue` makes a course's pending results due now (with `--failed`
also the refused ones), once the cause is fixed.

The sender is `PASSBACK_SENDER`: `none` (default) leaves everything pending
until the real HTTP sender exists (it waits for the plugin audit's decision on
the receiving endpoint); `fake` is for development.
"""

import argparse
import asyncio
import logging
import signal
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.contexts.access.infrastructure.scope import SYSTEM, bind_scope
from app.contexts.results.domain.port import FakeMoodleResultPort, MoodleResultPort
from app.contexts.results.infrastructure.http_port import HttpMirrorPort
from app.contexts.results.infrastructure.outbox import (
    breakdown,
    held_definitions,
    mirror_endpoints,
    requeue,
    stuck,
    sync_reconcile,
    sync_run,
)
from app.core.config import Settings, get_settings
from app.core.database import create_engine
from app.models import MirrorDefinition, PassbackCourse, PassbackOutbox, Tenant
from app.scripts.mirror import MirrorCommandError, find_tenant

log = logging.getLogger("rumbos.passback")


def port_for(settings: Settings) -> MoodleResultPort | None:
    if settings.passback_sender == "fake":
        return FakeMoodleResultPort()
    return None


def filter_line(courses: Sequence[int] | None) -> str:
    return "filter: off" if courses is None else f"filter: courses {list(courses)}"


def destinations_line(endpoints: dict[uuid.UUID, str], needed: bool) -> str:
    """`needed`: the sender posts to endpoints, so with none nothing can go."""
    line = f"destinations: {len(endpoints)} tenant(s) with an endpoint"
    if needed and not endpoints:
        line += " (no destination: no result can be sent)"
    return line


async def status(
    session: AsyncSession,
    out: Callable[[str], None] = print,
    courses: Sequence[int] | None = None,
    sender: str = "http",
    allowlist: bool = False,
) -> Counter[str]:
    out(filter_line(courses))
    if allowlist:
        await list_courses(session, out)
    counts: Counter[str] = Counter(
        (await session.scalars(select(PassbackOutbox.status))).all()
    )
    for key in sorted(counts):
        out(f"{key}: {counts[key]}")
    definitions: Counter[str] = Counter(
        (await session.scalars(select(MirrorDefinition.status))).all()
    )
    for key in sorted(definitions):
        out(f"definitions {key}: {definitions[key]}")
    if courses is not None:
        excluded = await session.scalar(
            select(func.count())
            .select_from(PassbackOutbox)
            .where(
                PassbackOutbox.status == "pending",
                PassbackOutbox.moodle_course_id.not_in(courses),
            )
        )
        out(f"pending excluded by filter: {excluded}")
    # What the real sender would do, also while the sender is still `none`; the
    # fake one needs no endpoint.
    needed = sender != "fake"
    endpoints = await mirror_endpoints(session)
    out(destinations_line(endpoints, needed))
    tenants = set(endpoints) if needed else None
    out(
        await breakdown(
            session, datetime.now(UTC), tenants, courses, allowlist=allowlist
        )
    )
    held = await held_definitions(session)
    if held:
        out(f"definitions held, mirror export off: {held}")
    return counts


async def list_courses(
    session: AsyncSession, out: Callable[[str], None] = print
) -> None:
    rows = (
        await session.execute(
            select(PassbackCourse, Tenant.name)
            .join(Tenant, Tenant.id == PassbackCourse.tenant_id)
            .order_by(Tenant.name, PassbackCourse.moodle_course_id)
        )
    ).all()
    out(f"enabled courses: {len(rows)}")
    for course, tenant in rows:
        since = course.send_from.isoformat() if course.send_from else "all"
        out(f"  {tenant}: course {course.moodle_course_id}, results from {since}")


async def _course_row(
    session: AsyncSession, tenant_id: uuid.UUID, course_id: int
) -> PassbackCourse | None:
    return await session.scalar(
        select(PassbackCourse).where(
            PassbackCourse.tenant_id == tenant_id,
            PassbackCourse.moodle_course_id == course_id,
        )
    )


async def enable_course(
    session: AsyncSession,
    ref: str,
    course_id: int,
    *,
    send_all: bool,
    apply: bool,
    now: datetime,
    out: Callable[[str], None] = print,
) -> None:
    tenant = await find_tenant(session, ref)
    # Read now: a commit expires the row.
    name = tenant.name
    pending = await session.scalar(
        select(func.count())
        .select_from(PassbackOutbox)
        .where(
            PassbackOutbox.tenant_id == tenant.id,
            PassbackOutbox.moodle_course_id == course_id,
            PassbackOutbox.status == "pending",
        )
    )
    send_from = None if send_all else now
    row = await _course_row(session, tenant.id, course_id)
    out(
        f"{name}: course {course_id} has {pending} pending result(s); "
        f"they {'WILL be sent' if send_all else 'stay held'}"
    )
    if not apply:
        out("Dry run: nothing changed. Add --apply to do it.")
        return
    if row is None:
        session.add(
            PassbackCourse(
                tenant_id=tenant.id, moodle_course_id=course_id, send_from=send_from
            )
        )
    else:
        row.send_from = send_from
    await session.commit()
    out(f"{name}: course {course_id} enabled")


async def disable_course(
    session: AsyncSession,
    ref: str,
    course_id: int,
    out: Callable[[str], None] = print,
) -> None:
    tenant = await find_tenant(session, ref)
    # Read now: a commit expires the row.
    name = tenant.name
    row = await _course_row(session, tenant.id, course_id)
    if row is None:
        out(f"{name}: course {course_id} was not enabled")
        return
    await session.delete(row)
    await session.commit()
    out(f"{name}: course {course_id} disabled; its results stay pending")


async def send_pass(
    engine: AsyncEngine, settings: Settings, out: Callable[[str], None] = print
) -> bool:
    """One `sync-run`. False when the sender or the key is not configured."""
    key = settings.passback_signing_key_pem
    async with AsyncSession(engine, expire_on_commit=False) as session:
        bind_scope(session, SYSTEM)
        tenants: set[uuid.UUID] | None = None
        client: httpx.AsyncClient | None = None
        port: MoodleResultPort | None
        if settings.passback_sender == "http":
            endpoints = await mirror_endpoints(session)
            client = httpx.AsyncClient(timeout=settings.passback_http_timeout_seconds)
            port, tenants = HttpMirrorPort(client, endpoints), set(endpoints)
        else:
            port = port_for(settings)
        if port is None or key is None:
            return False
        try:
            await sync_run(
                session,
                port,
                key.get_secret_value(),
                settings.passback_key_id,
                datetime.now(UTC),
                out,
                tenants=tenants,
                courses=settings.passback_only_courses,
                allowlist=settings.passback_course_allowlist,
            )
        finally:
            if client is not None:
                await client.aclose()
    return True


async def run_loop(
    engine: AsyncEngine,
    settings: Settings,
    interval: float,
    stop: asyncio.Event,
    out: Callable[[str], None] = print,
) -> None:
    """Passes every `interval` seconds until `stop`. A pass that fails (database
    restarting) is logged and tried again. Only passes that did something are
    reported, so an idle loop writes nothing."""
    while not stop.is_set():
        lines: list[str] = []
        try:
            if not await send_pass(engine, settings, lines.append):
                log.warning("passback sender or signing key not configured")
            elif lines and not lines[-1].startswith("Sent 0, to retry 0, failed 0"):
                for line in lines:
                    out(line)
        except Exception:
            log.exception("passback_pass_failed")
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except TimeoutError:
            pass


async def check(
    session: AsyncSession,
    settings: Settings,
    max_minutes: float,
    now: datetime,
    out: Callable[[str], None] = print,
) -> int:
    tenants = (
        set(await mirror_endpoints(session))
        if settings.passback_sender != "fake"
        else None
    )
    late, failed = await stuck(
        session,
        now - timedelta(minutes=max_minutes),
        tenants,
        settings.passback_only_courses,
        settings.passback_course_allowlist,
    )
    bad = bool(late or failed)
    out(
        f"{'ALERT' if bad else 'OK'}: pending over {max_minutes:g} min {late}, "
        f"failed_permanent {failed}"
    )
    return int(bad)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.scripts.passback")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("sync-run", "sync-reconcile", "status"):
        sub.add_parser(name)
    sub.add_parser("run").add_argument("--interval", type=float, default=15.0)
    sub.add_parser("check").add_argument(
        "--max-pending-minutes", type=float, default=5.0
    )
    again = sub.add_parser("requeue")
    again.add_argument("--tenant", required=True)
    again.add_argument("--course", type=int, required=True)
    again.add_argument("--failed", action="store_true")
    again.add_argument("--apply", action="store_true")
    courses = sub.add_parser("courses").add_subparsers(dest="action", required=True)
    courses.add_parser("list")
    for name in ("enable", "disable"):
        command = courses.add_parser(name)
        command.add_argument("--tenant", required=True)
        command.add_argument("--course", type=int, required=True)
        if name == "enable":
            command.add_argument(
                "--from", dest="since", choices=["now", "all"], required=True
            )
            command.add_argument("--apply", action="store_true")
    return p


async def _courses(session: AsyncSession, args: argparse.Namespace) -> int:
    try:
        if args.action == "list":
            await list_courses(session)
        elif args.action == "disable":
            await disable_course(session, args.tenant, args.course)
        else:
            await enable_course(
                session,
                args.tenant,
                args.course,
                send_all=args.since == "all",
                apply=args.apply,
                now=datetime.now(UTC),
            )
    except MirrorCommandError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


async def _main(argv: Sequence[str] | None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    courses = settings.passback_only_courses
    allowlist = settings.passback_course_allowlist
    engine = create_engine(settings.build_database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            bind_scope(session, SYSTEM)
            if args.command == "courses":
                return await _courses(session, args)
            if args.command == "check":
                return await check(
                    session, settings, args.max_pending_minutes, datetime.now(UTC)
                )
            if args.command == "requeue":
                try:
                    tenant = await find_tenant(session, args.tenant)
                except MirrorCommandError as exc:
                    print(f"Error: {exc}", file=sys.stderr)
                    return 1
                count = await requeue(
                    session,
                    datetime.now(UTC),
                    tenant.id,
                    args.course,
                    failed=args.failed,
                    apply=args.apply,
                )
                verb = "Requeued" if args.apply else "Dry run: would requeue"
                print(f"{verb} {count} result(s)")
                return 0
            if args.command == "run":
                stop = asyncio.Event()
                loop = asyncio.get_running_loop()
                # Not available on Windows; the supervisor there just kills it.
                if sys.platform != "win32":
                    for number in (signal.SIGTERM, signal.SIGINT):
                        loop.add_signal_handler(number, stop.set)
                await run_loop(engine, settings, args.interval, stop)
                return 0
            if args.command == "status":
                await status(
                    session,
                    courses=courses,
                    sender=settings.passback_sender,
                    allowlist=allowlist,
                )
                return 0
            if args.command == "sync-run":
                print(filter_line(courses))
                print(
                    destinations_line(
                        await mirror_endpoints(session),
                        settings.passback_sender != "fake",
                    )
                )
            key = settings.passback_signing_key_pem
            tenants: set[uuid.UUID] | None = None
            client: httpx.AsyncClient | None = None
            port: MoodleResultPort | None
            if settings.passback_sender == "http":
                endpoints = await mirror_endpoints(session)
                client = httpx.AsyncClient(
                    timeout=settings.passback_http_timeout_seconds
                )
                port, tenants = HttpMirrorPort(client, endpoints), set(endpoints)
            else:
                port = port_for(settings)
            if port is None or key is None:
                print(
                    "Nothing sent: set PASSBACK_SENDER and PASSBACK_SIGNING_KEY_PEM "
                    "(the results stay pending)"
                )
                return 0
            now = datetime.now(UTC)
            try:
                if args.command == "sync-run":
                    await sync_run(
                        session,
                        port,
                        key.get_secret_value(),
                        settings.passback_key_id,
                        now,
                        tenants=tenants,
                        courses=courses,
                        allowlist=allowlist,
                    )
                else:
                    await sync_reconcile(
                        session, port, now, courses=courses, allowlist=allowlist
                    )
            finally:
                if client is not None:
                    await client.aclose()
    finally:
        await engine.dispose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_main(argv))


if __name__ == "__main__":
    sys.exit(main())
