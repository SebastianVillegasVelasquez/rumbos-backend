"""The suitcase table: migration up and down, and parity with the model."""

from tests.test_migrations import alembic, fetch, migration_db  # noqa: F401


def _has_table(db: str) -> bool:
    rows = fetch(
        db,
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_name = 'suitcase_items'",
    )
    return bool(rows)


def test_the_suitcase_migration_matches_the_model_and_is_reversible(
    migration_db: str,  # noqa: F811
) -> None:
    up = alembic(migration_db, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert _has_table(migration_db)
    parity = alembic(migration_db, "check")
    assert parity.returncode == 0, parity.stdout + parity.stderr

    down = alembic(migration_db, "downgrade", "a1d4f7c0b358")
    assert down.returncode == 0, down.stderr
    assert not _has_table(migration_db)

    again = alembic(migration_db, "upgrade", "head")
    assert again.returncode == 0, again.stderr
    assert _has_table(migration_db)
