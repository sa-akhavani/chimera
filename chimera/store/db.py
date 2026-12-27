"""Campaign persistence.

SQLite, one file per campaign. A run must survive the process that made it:
the brain's refinement step reads the oracle's history, and a paper's claims
have to be re-derivable months later from the same database.

Raw request bytes are stored for findings only. Keeping all of them turns a
million-input campaign into tens of gigabytes, and a benign input is fully
reconstructible from (pack digest, seed, mutation log) anyway.
"""

from __future__ import annotations

import json
import pathlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaign (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    name          TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    pack_name     TEXT NOT NULL,
    pack_digest   TEXT NOT NULL,
    pack_yaml     TEXT,
    config_json   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inputs (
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
CREATE INDEX IF NOT EXISTS idx_inputs_status ON inputs(status);
CREATE INDEX IF NOT EXISTS idx_inputs_shape  ON inputs(shape_digest);
CREATE INDEX IF NOT EXISTS idx_inputs_parent ON inputs(parent_id);

CREATE TABLE IF NOT EXISTS verdicts (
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
CREATE INDEX IF NOT EXISTS idx_verdicts_target  ON verdicts(target, verdict);

CREATE TABLE IF NOT EXISTS findings (
    signature     TEXT PRIMARY KEY,
    finding_class TEXT NOT NULL,
    first_input   TEXT NOT NULL,
    witnesses     INTEGER NOT NULL DEFAULT 0,
    clusters_json TEXT,
    parser_split  TEXT,
    notes         TEXT,
    found_at      TEXT NOT NULL,
    triage        TEXT NOT NULL DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS idx_findings_class ON findings(finding_class);

CREATE TABLE IF NOT EXISTS brain_rounds (
    round_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,
    prompt_digest TEXT,
    pack_name     TEXT,
    rules_added   INTEGER NOT NULL DEFAULT 0,
    hypotheses    TEXT,
    usage_json    TEXT,
    created_at    TEXT NOT NULL
);
"""


# Columns added after the first release, as (table, column, type). SQLite's
# CREATE TABLE IF NOT EXISTS does nothing to a table that already exists, so a
# database from an earlier run keeps its old shape and the first INSERT naming a
# new column fails -- mid-campaign, after the fleet has been brought up.
_ADDED_COLUMNS = [
    ("findings", "parser_split", "TEXT"),
    ("findings", "stability", "TEXT"),
    ("inputs", "mutation_count", "INTEGER"),
    ("inputs", "minimized_request", "BLOB"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, coltype in _ADDED_COLUMNS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Store:
    path: pathlib.Path
    conn: sqlite3.Connection

    @classmethod
    def open(cls, path: str | pathlib.Path) -> Store:
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(SCHEMA)
        _migrate(conn)
        return cls(path=path, conn=conn)

    def close(self) -> None:
        self.conn.close()

    # ---- campaign ---------------------------------------------------------

    def init_campaign(
        self,
        name: str,
        pack_name: str,
        pack_digest: str,
        config: dict,
        pack_yaml: str | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO campaign"
            " (id, name, started_at, pack_name, pack_digest, pack_yaml, config_json)"
            " VALUES (1, ?, ?, ?, ?, ?, ?)",
            (name, _now(), pack_name, pack_digest, pack_yaml, json.dumps(config, sort_keys=True)),
        )

    def campaign_config(self) -> dict:
        """The config this run was created with, as stored at campaign start.

        Everything that affects results is written in, so a later command can
        recover the campaign's own settings rather than assuming defaults. The
        canary in particular: `replay`, `methods` and `minimize` all have to
        score against the SAME field the campaign planted, or they silently
        report every target as having lost it.
        """
        row = self.conn.execute("SELECT config_json FROM campaign WHERE id = 1").fetchone()
        if row is None or not row["config_json"]:
            return {}
        return json.loads(row["config_json"])

    def canary(self) -> tuple[str, str]:
        """(name, value) the campaign planted. Falls back to the defaults."""
        config = self.campaign_config()
        return (
            str(config.get("canary_name") or "chimera_f1"),
            str(config.get("canary_value") or "chimera_v1"),
        )

    # ---- inputs -----------------------------------------------------------

    def add_input(
        self,
        input_id: str,
        parent_id: str | None,
        seed: int,
        generation: int,
        shape_digest: str,
        byte_digest: str,
        mutation_log: list[str],
        status: str,
        raw_request: bytes | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO inputs"
            " (input_id, parent_id, seed, generation, shape_digest, byte_digest,"
            "  mutation_log, status, raw_request, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                input_id,
                parent_id,
                seed,
                generation,
                shape_digest,
                byte_digest,
                json.dumps(mutation_log),
                status,
                raw_request,
                _now(),
            ),
        )

    def set_input_status(self, input_id: str, status: str) -> None:
        self.conn.execute(
            "UPDATE inputs SET status = ? WHERE input_id = ?", (status, input_id)
        )

    def attach_raw(self, input_id: str, raw: bytes) -> None:
        self.conn.execute(
            "UPDATE inputs SET raw_request = ? WHERE input_id = ?", (raw, input_id)
        )

    # ---- verdicts ---------------------------------------------------------

    def add_verdicts(self, input_id: str, verdicts: dict) -> None:
        rows = []
        for target, v in verdicts.items():
            name, value = (v.first_field or (None, None))
            rows.append(
                (
                    input_id,
                    target,
                    v.verdict.value,
                    name,
                    value,
                    v.field_count,
                    v.status_code,
                    v.parse_error,
                    v.elapsed_ms,
                )
            )
        self.conn.executemany(
            "INSERT OR REPLACE INTO verdicts"
            " (input_id, target, verdict, first_name, first_value, field_count,"
            "  status_code, parse_error, elapsed_ms)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            rows,
        )

    # ---- findings ---------------------------------------------------------

    def upsert_finding(
        self,
        signature: str,
        finding_class: str,
        first_input: str,
        witnesses: int,
        clusters: dict | None = None,
        notes: list[str] | None = None,
        parser_split: str | None = None,
        stability: str | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO findings"
            " (signature, finding_class, first_input, witnesses, clusters_json,"
            "  parser_split, notes, found_at, stability)"
            " VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(signature) DO UPDATE SET"
            "   witnesses = excluded.witnesses,"
            "   stability = COALESCE(excluded.stability, findings.stability)",
            (
                signature,
                finding_class,
                first_input,
                witnesses,
                json.dumps(clusters or {}, sort_keys=True),
                parser_split,
                "\n".join(notes or []),
                _now(),
                stability,
            ),
        )

    def findings(self, finding_class: str | None = None) -> list[sqlite3.Row]:
        if finding_class:
            cur = self.conn.execute(
                "SELECT * FROM findings WHERE finding_class = ? ORDER BY witnesses DESC",
                (finding_class,),
            )
        else:
            cur = self.conn.execute("SELECT * FROM findings ORDER BY witnesses DESC")
        return cur.fetchall()

    # ---- brain ------------------------------------------------------------

    def add_brain_round(
        self,
        kind: str,
        pack_name: str | None,
        rules_added: int,
        hypotheses: list[str] | None = None,
        usage: dict | None = None,
        prompt_digest: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO brain_rounds"
            " (kind, prompt_digest, pack_name, rules_added, hypotheses, usage_json, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                kind,
                prompt_digest,
                pack_name,
                rules_added,
                json.dumps(hypotheses or []),
                json.dumps(usage or {}, sort_keys=True),
                _now(),
            ),
        )
        return int(cur.lastrowid or 0)

    # ---- feedback for the brain -------------------------------------------

    def target_profile(self) -> list[sqlite3.Row]:
        """Per-target verdict histogram -- the brain's view of the fleet."""
        return self.conn.execute(
            "SELECT target, verdict, COUNT(*) AS n FROM verdicts"
            " GROUP BY target, verdict ORDER BY target, n DESC"
        ).fetchall()

    def split_examples(self, limit: int = 20) -> list[sqlite3.Row]:
        """Findings with their raw request, for the brain to generalise from."""
        return self.conn.execute(
            "SELECT f.signature, f.finding_class, f.notes, f.witnesses,"
            "       i.input_id, i.mutation_log, i.raw_request"
            " FROM findings f JOIN inputs i ON i.input_id = f.first_input"
            " WHERE i.raw_request IS NOT NULL"
            " ORDER BY f.witnesses DESC LIMIT ?",
            (limit,),
        ).fetchall()

    def coverage_gaps(self) -> list[sqlite3.Row]:
        """Targets that reject nearly everything -- the grammar is not reaching
        their parser at all, which is a grammar problem, not a result."""
        return self.conn.execute(
            "SELECT target,"
            "  SUM(CASE WHEN verdict LIKE 'accept%' THEN 1 ELSE 0 END) AS accepted,"
            "  COUNT(*) AS total"
            " FROM verdicts GROUP BY target"
            " HAVING total > 0 ORDER BY (1.0 * accepted / total) ASC"
        ).fetchall()
