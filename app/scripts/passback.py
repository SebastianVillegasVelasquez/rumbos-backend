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

The sender is `PASSBACK_SENDER`: `none` (default) leaves everything pending
until the real HTTP sender exists (it waits for the plugin audit's decision on
the receiving endpoint); `fake` is for development.
"""

import argparse
import asyncio
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import create_engine
from app.models import MirrorDefinition, PassbackOutbox, Tenant
from app.passback.http import HttpMirrorPort
from app.passback.port import FakeMoodleResultPort, MoodleResultPort
from app.passback.worker import (
    breakdown,
    held_definitions,
    sync_reconcile,
    sync_run,
)
from app.tenancy.scope import SYSTEM, bind_scope


def port_for(settings: Settings) -> MoodleResultPort | None:
    if settings.passback_sender == "fake":
        return FakeMoodleResultPort()
    return None


async def mirror_endpoints(session: AsyncSession) -> dict[uuid.UUID, str]:
    """The tenants that have a mirror endpoint, and where it is."""
    rows = await session.execute(
        select(Tenant.id, Tenant.mirror_endpoint).where(
            Tenant.mirror_endpoint.is_not(None)
        )
    )
    return {tenant_id: url for tenant_id, url in rows if url}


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
) -> Counter[str]:
    out(filter_line(courses))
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
    out(await breakdown(session, datetime.now(UTC), tenants, courses))
    held = await held_definitions(session)
    if held:
        out(f"definitions held, mirror export off: {held}")
    return counts


async def _main(argv: Sequence[str] | None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.scripts.passback")
    p.add_argument("command", choices=["sync-run", "sync-reconcile", "status"])
    args = p.parse_args(argv)
    settings = get_settings()
    courses = settings.passback_only_courses
    engine = create_engine(settings.build_database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            bind_scope(session, SYSTEM)
            if args.command == "status":
                await status(session, courses=courses, sender=settings.passback_sender)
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
                    )
                else:
                    await sync_reconcile(session, port, now, courses=courses)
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
