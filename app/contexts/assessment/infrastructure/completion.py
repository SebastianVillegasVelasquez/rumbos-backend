"""Where a student's completed activities come from.

Moodle is the source of truth, read with the service account
(`core_completion_get_activities_completion_status`), never from the browser and
never written. Two readers share one port:

* the final-exam gate (`completed_cmids`) always reads fresh;
* the closing eligibility (`completion_snapshot`) may be served from a short
  in-process cache, because the app asks again each time the student comes back
  from an activity.

`MoodleCompletionProvider` is the real implementation. Without one (the app
state is unset, as in a test), the refusing provider answers, and `enforce`
keeps the final exam closed while eligibility is `unknown`.

Why the snapshot's TTL is 15 seconds: the app asks for a fresh read right after
an activity closes, and a SCORM can commit its completion a moment after the
iframe goes away. A TTL of 15 s keeps a burst of polls (one student, many tabs,
a retry loop) to one Moodle call, and is short enough that a later ordinary
poll shows the truth without anyone asking for a refresh. A forced refresh may
read again at most every 5 s per student; sooner than that the cached snapshot
is served, never an error. Both are settings
(`CLOSING_COMPLETION_TTL_SECONDS`, `CLOSING_REFRESH_MIN_INTERVAL_SECONDS`).
"""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Protocol

from fastapi import Request

from app.contexts.assessment.domain.closing_eligibility import CompletionSnapshot
from app.contexts.moodle.domain.errors import MoodleError
from app.contexts.moodle.domain.records import MoodleCompletionStatuses

log = logging.getLogger("rumbos.closing")

# Moodle's completion states: 0 incomplete, 1 complete, 2 complete (pass),
# 3 complete (fail). A failed one is not counted: the activity was not passed.
_COMPLETE_STATES = frozenset({1, 2})
# Bounds the cache against a spray of distinct students.
_MAX_ENTRIES = 20_000


class CompletionUnavailableError(Exception):
    """Completion could not be read (no provider, or Moodle failed). The gate
    treats this as "not completed", never as "completed"; eligibility treats it
    as `unknown`."""


class CompletionProvider(Protocol):
    async def completed_cmids(
        self, *, course_id: int, moodle_user_id: int
    ) -> frozenset[int]:
        """The course-module ids this Moodle user has completed (passed or not
        failed), read fresh. An activity Moodle does not report is not
        completed. Raises `CompletionUnavailableError`."""
        ...

    async def completion_snapshot(
        self, *, course_id: int, moodle_user_id: int, fresh: bool = False
    ) -> CompletionSnapshot:
        """What Moodle reports for this user: the completed ids and every id it
        reported. May be up to the TTL old; `fresh` asks for a new read, which
        is rate limited per student (the cached one is served when it is too
        soon). Raises `CompletionUnavailableError`."""
        ...


class UnavailableCompletionProvider:
    async def completed_cmids(
        self, *, course_id: int, moodle_user_id: int
    ) -> frozenset[int]:
        raise CompletionUnavailableError("no completion provider is configured")

    async def completion_snapshot(
        self, *, course_id: int, moodle_user_id: int, fresh: bool = False
    ) -> CompletionSnapshot:
        raise CompletionUnavailableError("no completion provider is configured")


class CompletionReader(Protocol):
    """The one Moodle call the provider makes (`HttpMoodleClient` has it)."""

    async def get_activities_completion_status(
        self, course_id: int, moodle_user_id: int
    ) -> MoodleCompletionStatuses: ...


def snapshot_of(answer: MoodleCompletionStatuses) -> CompletionSnapshot:
    return CompletionSnapshot(
        completed=frozenset(
            s.cmid for s in answer.statuses if s.state in _COMPLETE_STATES
        ),
        reported=frozenset(s.cmid for s in answer.statuses),
    )


class MoodleCompletionProvider:
    """Reads completion with the service account. Per process, like the Moodle
    contents cache: with several workers each keeps its own snapshots."""

    def __init__(
        self,
        reader: CompletionReader,
        *,
        ttl_seconds: float,
        refresh_min_interval_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._reader = reader
        self._ttl = ttl_seconds
        self._min_interval = refresh_min_interval_seconds
        self._clock = clock
        self._entries: dict[tuple[int, int], tuple[float, CompletionSnapshot]] = {}
        self._inflight: dict[tuple[int, int], asyncio.Task[CompletionSnapshot]] = {}

    async def completed_cmids(
        self, *, course_id: int, moodle_user_id: int
    ) -> frozenset[int]:
        return (await self._read(course_id, moodle_user_id)).completed

    async def completion_snapshot(
        self, *, course_id: int, moodle_user_id: int, fresh: bool = False
    ) -> CompletionSnapshot:
        key = (course_id, moodle_user_id)
        entry = self._entries.get(key)
        if entry is not None:
            age = self._clock() - entry[0]
            # A forced refresh bypasses the TTL but not the floor between reads:
            # asked sooner than that, the cached snapshot is served.
            if age < (self._min_interval if fresh else self._ttl):
                return entry[1]
        return await self._read(course_id, moodle_user_id)

    async def _read(self, course_id: int, moodle_user_id: int) -> CompletionSnapshot:
        key = (course_id, moodle_user_id)
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(self._load(course_id, moodle_user_id))
            self._inflight[key] = task
            task.add_done_callback(lambda t: self._finish(key, t))
        # Shielded: a caller that goes away must not cancel the shared read.
        return await asyncio.shield(task)

    def _finish(
        self, key: tuple[int, int], task: asyncio.Task[CompletionSnapshot]
    ) -> None:
        if self._inflight.get(key) is task:
            del self._inflight[key]
        if not task.cancelled():
            task.exception()  # mark retrieved: the waiters re-raise it themselves

    async def _load(self, course_id: int, moodle_user_id: int) -> CompletionSnapshot:
        started = self._clock()
        try:
            answer = await self._reader.get_activities_completion_status(
                course_id, moodle_user_id
            )
        except MoodleError as exc:
            # The code only: no user id, no Moodle message. An error is never cached.
            log.warning(
                "closing_completion_read_failed error=%s elapsed=%.2fs",
                type(exc).__name__,
                self._clock() - started,
            )
            raise CompletionUnavailableError(type(exc).__name__) from None
        snapshot = snapshot_of(answer)
        self._store((course_id, moodle_user_id), snapshot)
        return snapshot

    def _store(self, key: tuple[int, int], snapshot: CompletionSnapshot) -> None:
        now = self._clock()
        self._entries[key] = (now, snapshot)
        if len(self._entries) > _MAX_ENTRIES:
            self._entries = {
                k: v for k, v in self._entries.items() if now - v[0] < self._ttl
            }
            while len(self._entries) > _MAX_ENTRIES:
                del self._entries[next(iter(self._entries))]


def get_completion_provider(request: Request) -> CompletionProvider:
    """The app-wide provider; unset, the refusing one."""
    provider: CompletionProvider | None = getattr(
        request.app.state, "completion_provider", None
    )
    return provider or UnavailableCompletionProvider()
