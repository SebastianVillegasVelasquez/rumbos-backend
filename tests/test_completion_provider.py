"""The real completion source: Moodle's answer, the snapshot cache and its limits."""

import asyncio

import pytest

from app.contexts.assessment.infrastructure.completion import (
    CompletionUnavailableError,
    MoodleCompletionProvider,
    UnavailableCompletionProvider,
)
from app.contexts.moodle.domain.errors import (
    MoodleAuthError,
    MoodleError,
    MoodleUnavailableError,
)
from app.contexts.moodle.domain.records import (
    MoodleActivityCompletion,
    MoodleCompletionStatuses,
)

COURSE, USER = 8, 55


def answer(**states: int) -> MoodleCompletionStatuses:
    """`answer(c1=1, c2=0)`: activity ids by name, with Moodle's state."""
    return MoodleCompletionStatuses(
        statuses=[
            MoodleActivityCompletion(cmid=int(name[1:]), state=state)
            for name, state in states.items()
        ]
    )


class FakeReader:
    """Moodle's completion read: scripted answers, a call log, optional delay."""

    def __init__(self, *answers: MoodleCompletionStatuses | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[int, int]] = []
        self.delay = 0.0

    async def get_activities_completion_status(
        self, course_id: int, moodle_user_id: int
    ) -> MoodleCompletionStatuses:
        self.calls.append((course_id, moodle_user_id))
        if self.delay:
            await asyncio.sleep(self.delay)
        item = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(item, Exception):
            raise item
        return item


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make(
    reader: FakeReader, clock: Clock, *, ttl: float = 15, interval: float = 5
) -> MoodleCompletionProvider:
    return MoodleCompletionProvider(
        reader, ttl_seconds=ttl, refresh_min_interval_seconds=interval, clock=clock
    )


async def snap(
    provider: MoodleCompletionProvider, *, fresh: bool = False
) -> tuple[set[int], set[int]]:
    s = await provider.completion_snapshot(
        course_id=COURSE, moodle_user_id=USER, fresh=fresh
    )
    return set(s.completed), set(s.reported)


# --- what Moodle's states mean ---------------------------------------------------------


async def test_complete_and_complete_pass_count_and_the_rest_do_not() -> None:
    # 0 incomplete, 1 complete, 2 complete (pass), 3 complete (fail)
    reader = FakeReader(answer(c1=0, c2=1, c3=2, c4=3))
    completed, reported = await snap(make(reader, Clock()))
    assert completed == {2, 3}
    assert reported == {1, 2, 3, 4}


async def test_the_gate_read_returns_the_completed_ids() -> None:
    reader = FakeReader(answer(c1=1, c2=0))
    provider = make(reader, Clock())
    got = await provider.completed_cmids(course_id=COURSE, moodle_user_id=USER)
    assert got == frozenset({1})


# --- the snapshot cache ----------------------------------------------------------------


async def test_a_second_read_inside_the_ttl_does_not_call_moodle() -> None:
    reader, clock = FakeReader(answer(c1=1)), Clock()
    provider = make(reader, clock)
    await snap(provider)
    clock.now += 14
    await snap(provider)
    assert len(reader.calls) == 1


async def test_after_the_ttl_the_snapshot_is_read_again() -> None:
    reader, clock = FakeReader(answer(c1=0), answer(c1=1)), Clock()
    provider = make(reader, clock)
    assert (await snap(provider))[0] == set()
    clock.now += 16
    assert (await snap(provider))[0] == {1}
    assert len(reader.calls) == 2


async def test_moodle_lag_shows_after_a_forced_refresh() -> None:
    # The SCORM closed, but Moodle has not recorded it yet: first read incomplete.
    reader, clock = FakeReader(answer(c1=0), answer(c1=1)), Clock()
    provider = make(reader, clock)
    assert (await snap(provider))[0] == set()
    clock.now += 6  # past the refresh floor, inside the TTL
    assert (await snap(provider))[0] == set()  # a plain read is still the cache
    assert (await snap(provider, fresh=True))[0] == {1}
    assert len(reader.calls) == 2


async def test_a_forced_refresh_asked_too_soon_gets_the_cached_snapshot() -> None:
    reader, clock = FakeReader(answer(c1=0), answer(c1=1)), Clock()
    provider = make(reader, clock)
    await snap(provider)
    clock.now += 2
    for _ in range(5):
        assert (await snap(provider, fresh=True))[0] == set()
    assert len(reader.calls) == 1


async def test_snapshots_are_kept_per_student_and_per_course() -> None:
    reader, clock = FakeReader(answer(c1=1)), Clock()
    provider = make(reader, clock)
    await provider.completion_snapshot(course_id=COURSE, moodle_user_id=1)
    await provider.completion_snapshot(course_id=COURSE, moodle_user_id=2)
    await provider.completion_snapshot(course_id=9, moodle_user_id=1)
    assert reader.calls == [(COURSE, 1), (COURSE, 2), (9, 1)]


async def test_the_gate_read_ignores_the_cache_and_refreshes_it() -> None:
    reader, clock = FakeReader(answer(c1=0), answer(c1=1)), Clock()
    provider = make(reader, clock)
    await snap(provider)
    got = await provider.completed_cmids(course_id=COURSE, moodle_user_id=USER)
    assert got == frozenset({1})
    assert (await snap(provider))[0] == {1}  # served from what the gate just read
    assert len(reader.calls) == 2


async def test_a_burst_of_reads_costs_one_moodle_call() -> None:
    reader, clock = FakeReader(answer(c1=1)), Clock()
    reader.delay = 0.05
    provider = make(reader, clock, ttl=0)
    results = await asyncio.gather(*(snap(provider) for _ in range(8)))
    assert all(r == ({1}, {1}) for r in results)
    assert len(reader.calls) == 1


# --- failures --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        MoodleUnavailableError("down"),
        MoodleAuthError("no", errorcode="accessexception"),
    ],
    ids=["unavailable", "denied"],
)
async def test_a_moodle_failure_is_unavailable_and_never_cached(
    failure: MoodleError,
) -> None:
    reader, clock = FakeReader(failure, answer(c1=1)), Clock()
    provider = make(reader, clock)
    with pytest.raises(CompletionUnavailableError):
        await snap(provider)
    # The very next ask reads again: the error was not remembered.
    assert (await snap(provider))[0] == {1}
    assert len(reader.calls) == 2


async def test_a_failure_does_not_serve_a_stale_snapshot() -> None:
    reader, clock = FakeReader(answer(c1=1), MoodleUnavailableError("down")), Clock()
    provider = make(reader, clock)
    await snap(provider)
    clock.now += 20
    with pytest.raises(CompletionUnavailableError):
        await snap(provider)


async def test_the_error_carries_no_moodle_text_or_user_id() -> None:
    reader = FakeReader(MoodleError(f"secret detail for user {USER}"))
    with pytest.raises(CompletionUnavailableError) as raised:
        await snap(make(reader, Clock()))
    assert str(raised.value) == "MoodleError"


async def test_without_a_provider_the_answer_is_unavailable() -> None:
    refusing = UnavailableCompletionProvider()
    with pytest.raises(CompletionUnavailableError):
        await refusing.completion_snapshot(course_id=COURSE, moodle_user_id=USER)
    with pytest.raises(CompletionUnavailableError):
        await refusing.completed_cmids(course_id=COURSE, moodle_user_id=USER)
