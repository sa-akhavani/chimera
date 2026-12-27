"""Opening an old run database must not lose the evidence in it.

`CREATE TABLE IF NOT EXISTS` silently leaves an existing table alone, so every
schema change needs an explicit migration. These tests build a database in the
*old* shape by hand -- not by calling the current code, which would defeat the
point -- and then open it with the current Store.
"""

from __future__ import annotations

import sqlite3

from chimera.store.db import Store

# The v1.0.0 schema, copied from git (commit 1e41d84) rather than written from
# memory. A hand-written approximation is worse than no fixture: the first
# version of this file invented a `mutations` column that never existed, so the
# test exercised a migration path no real database has ever taken.
OLD_SCHEMA = """
CREATE TABLE inputs (
    input_id      TEXT PRIMARY KEY,
    parent_id     TEXT,
    seed          INTEGER NOT NULL,
    generation    INTEGER NOT NULL,
    shape_digest  TEXT NOT NULL,
    byte_digest   TEXT NOT NULL,
    mutation_log  TEXT NOT NULL,
    status        TEXT NOT NULL,
    raw_request   BLOB,
    created_at    TEXT NOT NULL
);
CREATE TABLE verdicts (
    input_id      TEXT NOT NULL,
    target        TEXT NOT NULL,
    verdict       TEXT NOT NULL,
    first_name    TEXT,
    first_value   TEXT,
    field_count   INTEGER NOT NULL DEFAULT 0,
    status_code   INTEGER,
    parse_error   TEXT,
    elapsed_ms    REAL,
    PRIMARY KEY (input_id, target)
);
CREATE TABLE findings (
    signature     TEXT PRIMARY KEY,
    finding_class TEXT NOT NULL,
    first_input   TEXT NOT NULL,
    witnesses     INTEGER NOT NULL DEFAULT 0,
    clusters_json TEXT,
    notes         TEXT,
    found_at      TEXT NOT NULL,
    triage        TEXT NOT NULL DEFAULT 'new'
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _old_db(path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.execute(
        "INSERT INTO inputs"
        " (input_id, seed, generation, shape_digest, byte_digest, mutation_log,"
        "  status, created_at)"
        " VALUES ('i0000001', 1, 0, 'sh', 'by', '[]', 'finding',"
        "         '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO verdicts (input_id, target, verdict, first_name, first_value) "
        "VALUES ('i0000001', 'py-flask', 'accept_canary', 'chimera_f1', 'chimera_v1')"
    )
    conn.execute(
        "INSERT INTO findings"
        " (signature, finding_class, first_input, witnesses, found_at)"
        " VALUES ('cont-dead', 'content_disagreement', 'i0000001', 1,"
        "         '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()


def test_old_target_column_is_renamed_not_dropped(tmp_path):
    path = tmp_path / "old.sqlite"
    _old_db(path)

    store = Store.open(path)
    columns = {r["name"] for r in store.conn.execute("PRAGMA table_info(verdicts)")}
    assert "witness" in columns
    assert "target" not in columns

    row = store.conn.execute("SELECT * FROM verdicts").fetchone()
    assert row["witness"] == "py-flask"
    assert row["first_name"] == "chimera_f1"
    store.conn.close()


def test_added_columns_still_applied_to_an_old_database(tmp_path):
    path = tmp_path / "old.sqlite"
    _old_db(path)

    store = Store.open(path)
    findings = {r["name"] for r in store.conn.execute("PRAGMA table_info(findings)")}
    inputs = {r["name"] for r in store.conn.execute("PRAGMA table_info(inputs)")}
    assert {"parser_split", "stability"} <= findings
    assert {"mutation_count", "minimized_request"} <= inputs
    store.conn.close()


def test_migration_is_idempotent(tmp_path):
    path = tmp_path / "old.sqlite"
    _old_db(path)
    for _ in range(3):
        store = Store.open(path)
        store.conn.close()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT COUNT(*) c FROM verdicts").fetchone()["c"] == 1
    assert conn.execute("SELECT COUNT(*) c FROM findings").fetchone()["c"] == 1
    conn.close()


def test_a_fresh_database_needs_no_migration(tmp_path):
    store = Store.open(tmp_path / "new.sqlite")
    columns = {r["name"] for r in store.conn.execute("PRAGMA table_info(verdicts)")}
    assert "witness" in columns
    store.conn.close()


def test_escalated_mutation_count_round_trips(tmp_path):
    """NULL is the normal case; an overridden count must survive.

    With `count=None` the mutator draws the count from the RNG keyed on
    (parent_id, child_id), so replaying the key reproduces it. Escalation
    overrides the count, and *that* number cannot be recovered from the key.
    """
    store = Store.open(tmp_path / "run.sqlite")
    store.add_input("i1", None, 1, 0, "sh", "by", [], "benign")
    store.add_input("i2", "i1", 1, 1, "sh", "by", ["string:<x>:insert@0=20"],
                    "benign", mutation_count=7)
    rows = {
        r["input_id"]: r["mutation_count"]
        for r in store.conn.execute("SELECT input_id, mutation_count FROM inputs")
    }
    assert rows == {"i1": None, "i2": 7}
    store.conn.close()


def test_every_added_column_is_also_in_the_schema():
    """The two column lists serve different databases and must stay in step.

    `SCHEMA` builds a fresh database; `_ADDED_COLUMNS` upgrades an old one.
    While the migration ran *after* the schema script, a column present only in
    `_ADDED_COLUMNS` still reached fresh databases via ALTER, so the drift was
    invisible. The migration now runs first -- it has to, because SCHEMA
    indexes columns it adds -- and a column missing from SCHEMA is then missing
    permanently. Four were.
    """
    import re

    from chimera.store import db as db_module

    schema = db_module.SCHEMA
    renamed = {(t, old) for t, old, _ in db_module._RENAMED_COLUMNS}
    missing = []
    for table, column, _type in db_module._ADDED_COLUMNS:
        if (table, column) in renamed:
            continue  # the pre-rename name is not supposed to be in SCHEMA
        block = re.search(
            rf"CREATE TABLE IF NOT EXISTS {table} \((.*?)\);", schema, re.S
        )
        assert block, f"no CREATE TABLE for {table} in SCHEMA"
        if not re.search(rf"\b{column}\b", block.group(1)):
            missing.append(f"{table}.{column}")
    assert not missing, f"in _ADDED_COLUMNS but not in SCHEMA: {missing}"


def test_fresh_database_has_every_column_an_old_one_gets(tmp_path):
    """A fresh database and a migrated one must end up the same shape."""
    old_path = tmp_path / "old.sqlite"
    _old_db(old_path)
    migrated = Store.open(old_path)
    fresh = Store.open(tmp_path / "fresh.sqlite")

    for table in ("inputs", "verdicts", "findings"):
        a = {r["name"] for r in migrated.conn.execute(f"PRAGMA table_info({table})")}
        b = {r["name"] for r in fresh.conn.execute(f"PRAGMA table_info({table})")}
        assert a == b, f"{table}: migrated-only {a - b}, fresh-only {b - a}"
    migrated.conn.close()
    fresh.conn.close()
