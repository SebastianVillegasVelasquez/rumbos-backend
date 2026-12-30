"""Waits until Postgres accepts connections. The image's entrypoint runs it.

Like `pg_isready`, it only asks whether the server is up: a wrong password or a
missing database is an answer, and the next step reports it better.
"""

import asyncio
import os
import sys

import asyncpg


async def accepts_connections() -> bool:
    try:
        connection = await asyncpg.connect(
            host=os.environ.get("POSTGRES_HOST"),
            port=os.environ.get("POSTGRES_PORT"),
            user=os.environ.get("POSTGRES_USER"),
            password=os.environ.get("POSTGRES_PASSWORD"),
            database=os.environ.get("POSTGRES_DB"),
            timeout=3,
        )
    except asyncpg.CannotConnectNowError:  # starting up or shutting down
        return False
    except asyncpg.PostgresError:
        return True
    except (OSError, TimeoutError):
        return False
    await connection.close()
    return True


async def wait() -> None:
    while not await accepts_connections():
        print("Postgres is unavailable - sleeping", file=sys.stderr, flush=True)
        await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(wait())
