import asyncio

import asyncpg
import pytest

from app.scripts import wait_for_database


@pytest.mark.parametrize(
    ("answer", "ready"),
    [
        (asyncpg.CannotConnectNowError("starting up"), False),
        (ConnectionRefusedError(), False),
        (TimeoutError(), False),
        (asyncpg.InvalidPasswordError("wrong password"), True),
        (asyncpg.InvalidCatalogNameError("no such database"), True),
    ],
)
async def test_only_a_server_that_answers_is_ready(
    monkeypatch: pytest.MonkeyPatch, answer: Exception, ready: bool
) -> None:
    async def connect(**_: object) -> None:
        raise answer

    monkeypatch.setattr(asyncpg, "connect", connect)
    assert await wait_for_database.accepts_connections() is ready


async def test_waits_until_it_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([False, False, True])
    waits: list[float] = []

    async def accepts() -> bool:
        return next(answers)

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(wait_for_database, "accepts_connections", accepts)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    await wait_for_database.wait()
    assert waits == [1, 1]
