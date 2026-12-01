"""The `mirror_export` migration against rows that already exist: who ends up
exporting, that no queued row changes, and when the way back is refused."""

import uuid
from typing import Any

from tests.test_migrations import alembic, fetch, migration_db, run_sql  # noqa: F401

BEFORE = "c7a3f9e1d542"
AFTER = "d8b2f4a6c913"
URL = "https://moodle.test/course/format/rumbos/passback.php"
MIRRORED, PLAIN = uuid.uuid4(), uuid.uuid4()
SNAPSHOTS = (
    "passback_outbox",
    "mirror_definitions",
    "completion_audit",
    "assessment_attempts",
)


def tenant(
    tenant_id: uuid.UUID, name: str, endpoint: str | None
) -> tuple[str, dict[str, Any]]:
    return (
        (
            "INSERT INTO tenants (id, name, issuer, host_origin, status,"
            " asset_quota_bytes, mirror_endpoint, created_at, updated_at)"
            " VALUES (:id, :name, :issuer, :issuer, 'active', 1, :endpoint,"
            " now(), now())"
        ),
        {
            "id": tenant_id,
            "name": name,
            "issuer": f"https://{name}.test",
            "endpoint": endpoint,
        },
    )


def queued(tenant_id: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
    attempt = uuid.uuid4()
    ids = {"tenant": tenant_id, "attempt": attempt}
    return [
        (
            (
                "INSERT INTO assessment_attempts (id, tenant_id, moodle_course_id, sub,"
                " purpose, ordinal, form_id, content_version, status, seed, policy,"
                " started_at, deadline_at, finished_at, preview, created_at, updated_at)"
                " VALUES (:attempt, :tenant, 55, 'subject', 'final', 1, 'a2-form-a',"
                " 'v1', 'submitted', '0', '{}', now(), now(), now(), false, now(),"
                " now())"
            ),
            ids,
        ),
        (
            (
                "INSERT INTO passback_outbox (id, tenant_id, moodle_course_id,"
                " attempt_id, statement, status, attempts, next_try_at, created_at,"
                ' updated_at) VALUES (:id, :tenant, 55, :attempt, \'{"jti": "x"}\','
                " 'pending', 0, now(), now(), now())"
            ),
            {**ids, "id": uuid.uuid4()},
        ),
    ]


def snapshot(db: str) -> list[list[tuple[Any, ...]]]:
    return [
        fetch(db, f"SELECT to_jsonb(t)::text FROM {table} t ORDER BY 1")
        for table in SNAPSHOTS
    ]


def exports(db: str) -> dict[uuid.UUID, bool]:
    rows = fetch(db, "SELECT id, mirror_export FROM tenants")
    return {row[0]: row[1] for row in rows if row[0] in (MIRRORED, PLAIN)}


def column(db: str) -> list[tuple[Any, ...]]:
    return fetch(
        db,
        "SELECT is_nullable, column_default FROM information_schema.columns"
        " WHERE table_name = 'tenants' AND column_name = 'mirror_export'",
    )


def seed(db: str) -> None:
    up = alembic(db, "upgrade", BEFORE)
    assert up.returncode == 0, up.stderr
    run_sql(
        db,
        [
            tenant(MIRRORED, "mirrored", URL),
            tenant(PLAIN, "plain", None),
            *queued(MIRRORED),
            *queued(PLAIN),
        ],
    )


def test_up_and_down_keep_every_queued_row_and_who_was_mirroring(
    migration_db: str,  # noqa: F811
) -> None:
    seed(migration_db)
    before = snapshot(migration_db)

    up = alembic(migration_db, "upgrade", AFTER)
    assert up.returncode == 0, up.stderr
    assert exports(migration_db) == {MIRRORED: True, PLAIN: False}
    assert column(migration_db) == [("NO", "false")]
    assert snapshot(migration_db) == before

    down = alembic(migration_db, "downgrade", BEFORE)
    assert down.returncode == 0, down.stderr
    assert column(migration_db) == []
    assert snapshot(migration_db) == before
    kept = fetch(
        migration_db,
        "SELECT mirror_endpoint FROM tenants WHERE name = 'mirrored'",
    )
    assert kept == [(URL,)]

    again = alembic(migration_db, "upgrade", "head")
    assert again.returncode == 0, again.stderr
    parity = alembic(migration_db, "check")  # the models match the migrations
    assert parity.returncode == 0, parity.stdout + parity.stderr
    assert exports(migration_db) == {MIRRORED: True, PLAIN: False}
    assert snapshot(migration_db) == before


def test_downgrade_refuses_to_turn_a_results_only_tenant_into_a_mirrored_one(
    migration_db: str,  # noqa: F811
) -> None:
    seed(migration_db)
    assert alembic(migration_db, "upgrade", AFTER).returncode == 0
    run_sql(
        migration_db,
        [("UPDATE tenants SET mirror_export = false WHERE id = :id", {"id": MIRRORED})],
    )

    refused = alembic(migration_db, "downgrade", BEFORE)

    assert refused.returncode != 0
    assert "would turn their mirror on" in refused.stderr
    assert exports(migration_db) == {MIRRORED: False, PLAIN: False}

    run_sql(
        migration_db,
        [
            (
                "UPDATE tenants SET mirror_endpoint = NULL WHERE id = :id",
                {"id": MIRRORED},
            )
        ],
    )
    down = alembic(migration_db, "downgrade", BEFORE)
    assert down.returncode == 0, down.stderr
