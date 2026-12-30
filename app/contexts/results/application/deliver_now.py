"""Sends a submitted exam's result to Moodle at once, so the student does not
wait for the next `sync-run`.

It is only a head start on the outbox: the row is already committed, the same
conditions apply (`PASSBACK_SENDER`, `PASSBACK_ONLY_COURSES`, the course
allowlist, the tenant's endpoint, the mirror export), and whatever is not delivered here stays pending
for the cron. Nothing here may fail the submission.

The request waits at most `PASSBACK_INLINE_TIMEOUT_SECONDS` for Moodle (0 turns
this off). A send cut off that way is retried like any transient failure; Moodle
accepts each statement once, so a resend changes nothing.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.contexts.access.infrastructure.scope import SYSTEM, bind_scope
from app.contexts.results.domain.port import (
    FakeMoodleResultPort,
    MoodleResultPort,
    Outcome,
    SendResult,
)
from app.contexts.results.infrastructure.http_port import HttpMirrorPort
from app.contexts.results.infrastructure.outbox import mirror_endpoints, send_one
from app.core.config import Settings

log = logging.getLogger(__name__)

PortOpener = Callable[
    [Settings, Mapping[uuid.UUID, str]], AbstractAsyncContextManager[MoodleResultPort]
]


@asynccontextmanager
async def open_port(
    settings: Settings, endpoints: Mapping[uuid.UUID, str]
) -> AsyncIterator[MoodleResultPort]:
    """The configured sender (`http` or `fake`)."""
    if settings.passback_sender == "fake":
        yield FakeMoodleResultPort()
        return
    async with httpx.AsyncClient(
        timeout=settings.passback_inline_timeout_seconds
    ) as client:
        yield HttpMirrorPort(client, endpoints)


class _Bounded:
    """A sender that gives up after `seconds`, whatever the network does. Only
    the send is cut off: the database work around it always finishes."""

    supports_reconcile = False

    def __init__(self, port: MoodleResultPort, seconds: float) -> None:
        self._port = port
        self._seconds = seconds

    async def send(
        self, tenant_id: uuid.UUID, course_id: int, statement_jws: str
    ) -> SendResult:
        try:
            async with asyncio.timeout(self._seconds):
                return await self._port.send(tenant_id, course_id, statement_jws)
        except TimeoutError:
            return SendResult(Outcome.TRANSIENT, "timeout on submit")

    async def known(self, tenant_id: uuid.UUID, course_id: int) -> set[str]:
        return set()


async def deliver_now(
    engine: AsyncEngine,
    settings: Settings,
    attempt_id: uuid.UUID,
    now: datetime,
    opener: PortOpener = open_port,
) -> None:
    """Tries once to send the attempt's pending result. Never raises."""
    key = settings.passback_signing_key_pem
    seconds = settings.passback_inline_timeout_seconds
    if settings.passback_sender == "none" or key is None or seconds <= 0:
        return
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            bind_scope(session, SYSTEM)
            endpoints = await mirror_endpoints(session)
            async with opener(settings, endpoints) as port:
                await send_one(
                    session,
                    _Bounded(port, seconds),
                    key.get_secret_value(),
                    settings.passback_key_id,
                    now,
                    attempt_id,
                    # The fake sender needs no endpoint.
                    tenants=set(endpoints)
                    if settings.passback_sender == "http"
                    else None,
                    courses=settings.passback_only_courses,
                    allowlist=settings.passback_course_allowlist,
                )
    except Exception:
        log.exception("immediate_passback_failed attempt=%s", attempt_id)
