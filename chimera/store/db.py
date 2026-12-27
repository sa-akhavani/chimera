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
    created_at    TEXT NOT NULL,
    mutation_count    INTEGER,
    minimized_request BLOB
);
CREATE INDEX IF NOT EXISTS idx_inputs_status ON inputs(status);
CREATE INDEX IF NOT EXISTS idx_inputs_shape  ON inputs(shape_digest);
CREATE INDEX IF NOT EXISTS idx_inputs_parent ON inputs(parent_id);

CREATE TABLE IF NOT EXISTS verdicts (
    input_id      TEXT NOT NULL,
    edge          TEXT NOT NULL DEFAULT 'direct',
    witness       TEXT NOT NULL,
    verdict       TEXT NOT NULL,
    first_name    TEXT,
    first_value   TEXT,
    field_count   INTEGER NOT NULL DEFAULT 0,
    status_code   INTEGER,
    parse_error   TEXT,
    elapsed_ms    REAL,
    PRIMARY KEY (input_id, edge, witness)
);
CREATE INDEX IF NOT EXISTS idx_verdicts_witness  ON verdicts(witness, verdict);
CREATE INDEX IF NOT EXISTS idx_verdicts_edge     ON verdicts(edge, verdict);

-- One row per (edge, witness) pair per input: which class that pair
-- participated in, and what the edge did to it. This is the table the
-- by-edge report reads, and the reason a finding can be attributed to a
-- deployment rather than to a parser in the abstract.
CREATE TABLE IF NOT EXISTS pair_classes (
    input_id          TEXT NOT NULL,
    edge              TEXT NOT NULL,
    witness           TEXT NOT NULL,
    parser            TEXT,
    verdict           TEXT NOT NULL,
    cluster_key       TEXT,
    within_edge_class TEXT NOT NULL,
    side              TEXT,
    effect_kind       TEXT,
    PRIMARY KEY (input_id, edge, witness)
);
CREATE INDEX IF NOT EXISTS idx_pair_class  ON pair_classes(within_edge_class);
CREATE INDEX IF NOT EXISTS idx_pair_effect ON pair_classes(effect_kind);

-- The per-edge differential for one input: twenty parsers behind edge A and
-- the same twenty behind edge B are two experiments with two results.
CREATE TABLE IF NOT EXISTS edge_results (
    input_id      TEXT NOT NULL,
    edge          TEXT NOT NULL,
    finding_class TEXT NOT NULL,
    signature     TEXT NOT NULL,
    clusters      INTEGER NOT NULL DEFAULT 0,
    accepted      INTEGER NOT NULL DEFAULT 0,
    rejected      INTEGER NOT NULL DEFAULT 0,
    notes         TEXT,
    PRIMARY KEY (input_id, edge)
);
CREATE INDEX IF NOT EXISTS idx_edge_results ON edge_results(edge, finding_class);

CREATE TABLE IF NOT EXISTS findings (
    signature     TEXT PRIMARY KEY,
    finding_class TEXT NOT NULL,
    first_input   TEXT NOT NULL,
    occurrences   INTEGER NOT NULL DEFAULT 0,
    clusters_json TEXT,
    parser_split  TEXT,
    notes         TEXT,
    found_at      TEXT NOT NULL,
    triage        TEXT NOT NULL DEFAULT 'new',
    stability       TEXT,
    fleet_signature TEXT,
    edges_json      TEXT,
    edge_effects    TEXT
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


# Columns added after the first release, as (table, column, type).
#
# Every entry here must ALSO appear in SCHEMA. The two serve different
# databases: SCHEMA builds a fresh one, this list upgrades an old one. Adding a
# column to only this list worked for as long as the migration ran *after* the
# schema script -- fresh databases were silently relying on the ALTER path. The
# migration now runs first, so a column missing from SCHEMA is missing for
# good, which is how four of them were found.
#
# SQLite's
# CREATE TABLE IF NOT EXISTS does nothing to a table that already exists, so a
# database from an earlier run keeps its old shape and the first INSERT naming a
# new column fails -- mid-campaign, after the fleet has been brought up.
_ADDED_COLUMNS = [
    ("verdicts", "edge", "TEXT NOT NULL DEFAULT 'direct'"),
    ("findings", "fleet_signature", "TEXT"),
    ("findings", "edges_json", "TEXT"),
    ("findings", "edge_effects", "TEXT"),
    ("findings", "parser_split", "TEXT"),
    ("findings", "stability", "TEXT"),
    ("inputs", "mutation_count", "INTEGER"),
    ("inputs", "minimized_request", "BLOB"),
]


_RENAMED_COLUMNS = [
    # The fleet was called `targets` until the vocabulary was unified on the
    # courtroom metaphor the oracle already used (judge, verdict, witness).
    # Run databases recorded before that still carry the old column name, and
    # they are the evidence for findings already reported -- so they are
    # migrated, not abandoned.
    ("verdicts", "target", "witness"),
    # `witnesses` on a finding used to mean "inputs that produced this
    # signature", which collides with the fleet's new name. The count is about
    # occurrences; the fleet are the witnesses.
    ("findings", "witnesses", "occurrences"),
]


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Column names of ``table``; empty when the table does not exist."""
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring an existing database up to the current shape.

    **Runs before the schema script, not after.** ``SCHEMA`` builds indexes on
    columns this function adds (``verdicts(edge)``) and on columns it renames
    (``verdicts(witness)``), and SQLite cannot index a column that is not there
    yet. Doing the migration afterwards fails on exactly the databases it
    exists to rescue -- which it did, twice, before the order was fixed.

    Every step is guarded on the table existing, so on a fresh database this is
    a no-op and ``SCHEMA`` creates everything.
    """
    for table, old_name, new_name in _RENAMED_COLUMNS:
        columns = _columns(conn, table)
        if columns and old_name in columns and new_name not in columns:
            conn.execute(f"ALTER TABLE {table} RENAME COLUMN {old_name} TO {new_name}")

    for table, column, coltype in _ADDED_COLUMNS:
        columns = _columns(conn, table)
        if columns and column not in columns:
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
        _migrate(conn)
        conn.executescript(SCHEMA)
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
        report every witness as having lost it.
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
        mutation_count: int | None = None,
    ) -> None:
        """Record one input.

        ``mutation_count`` is the operator count only when a caller *overrode*
        it -- which is what escalation does when a campaign stops finding
        anything. NULL is the normal case and is not missing data: with
        ``count=None`` the mutator draws the count as the first value from the
        RNG keyed on ``(parent_id, child_id)``, so replaying that key
        reproduces it exactly. An overridden count is not recoverable from the
        key, so it has to be stored.

        Either way the count is distinct from ``len(mutation_log)``: an
        operator can decline -- a tree mutation whose drawn symbol is not in
        the pack returns None -- leaving the log shorter than the count.
        """
        self.conn.execute(
            "INSERT OR REPLACE INTO inputs"
            " (input_id, parent_id, seed, generation, shape_digest, byte_digest,"
            "  mutation_log, status, raw_request, created_at, mutation_count)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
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
                mutation_count,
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
        """Record one verdict per ``(edge, witness)`` pair.

        ``verdicts`` is keyed by pair id, but the row keys on the verdict's own
        ``edge`` and ``witness`` fields rather than on that string, so the
        table stays queryable by either axis.
        """
        rows = []
        for v in verdicts.values():
            name, value = (v.first_field or (None, None))
            rows.append(
                (
                    input_id,
                    getattr(v, "edge", "direct") or "direct",
                    v.witness,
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
            " (input_id, edge, witness, verdict, first_name, first_value,"
            "  field_count, status_code, parse_error, elapsed_ms)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            rows,
        )

    def add_fleet_result(self, input_id: str, fleet_diff) -> None:
        """Persist the per-edge results and the per-pair class attribution.

        Written for every delivered input, not only for findings: 'edge B saw
        nothing where edge A split' is only readable if the quiet edge was
        recorded too.
        """
        self.conn.executemany(
            "INSERT OR REPLACE INTO pair_classes"
            " (input_id, edge, witness, parser, verdict, cluster_key,"
            "  within_edge_class, side, effect_kind)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    input_id,
                    pair.edge,
                    pair.witness,
                    pair.parser,
                    pair.verdict,
                    pair.key,
                    pair.within_edge_class,
                    pair.side,
                    pair.effect_kind,
                )
                for pair in fleet_diff.pair_classes.values()
            ],
        )
        self.conn.executemany(
            "INSERT OR REPLACE INTO edge_results"
            " (input_id, edge, finding_class, signature, clusters, accepted,"
            "  rejected, notes) VALUES (?,?,?,?,?,?,?,?)",
            [
                (
                    input_id,
                    edge,
                    diff.finding_class.value,
                    diff.signature,
                    len(diff.clusters),
                    len(diff.accepting_parsers()) if hasattr(diff, "accepting_parsers") else 0,
                    len(diff.rejecting_parsers()) if hasattr(diff, "rejecting_parsers") else 0,
                    " | ".join(diff.notes),
                )
                for edge, diff in fleet_diff.per_edge.items()
            ],
        )

    # ---- by-edge readers --------------------------------------------------

    def pair_matrix(self, input_id: str) -> list[sqlite3.Row]:
        """Every ``(edge, witness)`` pair for one input, with its class."""
        return self.conn.execute(
            "SELECT * FROM pair_classes WHERE input_id = ? ORDER BY edge, witness",
            (input_id,),
        ).fetchall()

    def edge_class_profile(self) -> list[sqlite3.Row]:
        """Across the whole run: how often each edge produced each class."""
        return self.conn.execute(
            "SELECT edge, finding_class, COUNT(*) AS n FROM edge_results"
            " GROUP BY edge, finding_class ORDER BY edge, n DESC"
        ).fetchall()

    def pair_class_profile(self) -> list[sqlite3.Row]:
        """Across the whole run: class counts per ``(edge, witness)`` pair."""
        return self.conn.execute(
            "SELECT edge, witness, parser, within_edge_class, effect_kind,"
            "       COUNT(*) AS n"
            " FROM pair_classes GROUP BY edge, witness, within_edge_class,"
            "      effect_kind ORDER BY edge, witness, n DESC"
        ).fetchall()

    def edge_effect_profile(self) -> list[sqlite3.Row]:
        """Pairs where the edge changed the parser's answer, by kind."""
        return self.conn.execute(
            "SELECT edge, witness, parser, effect_kind, COUNT(*) AS n"
            " FROM pair_classes WHERE effect_kind != '' AND effect_kind IS NOT NULL"
            " GROUP BY edge, witness, effect_kind ORDER BY n DESC"
        ).fetchall()

    # ---- findings ---------------------------------------------------------

    def upsert_finding(
        self,
        signature: str,
        finding_class: str,
        first_input: str,
        occurrences: int,
        clusters: dict | None = None,
        notes: list[str] | None = None,
        parser_split: str | None = None,
        stability: str | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO findings"
            " (signature, finding_class, first_input, occurrences, clusters_json,"
            "  parser_split, notes, found_at, stability)"
            " VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(signature) DO UPDATE SET"
            "   occurrences = excluded.occurrences,"
            "   stability = COALESCE(excluded.stability, findings.stability)",
            (
                signature,
                finding_class,
                first_input,
                occurrences,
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
                "SELECT * FROM findings WHERE finding_class = ? ORDER BY occurrences DESC",
                (finding_class,),
            )
        else:
            cur = self.conn.execute("SELECT * FROM findings ORDER BY occurrences DESC")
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

    def witness_profile(self) -> list[sqlite3.Row]:
        """Per-witness verdict histogram -- the brain's view of the fleet."""
        return self.conn.execute(
            "SELECT witness, verdict, COUNT(*) AS n FROM verdicts"
            " GROUP BY witness, verdict ORDER BY witness, n DESC"
        ).fetchall()

    def split_examples(self, limit: int = 20) -> list[sqlite3.Row]:
        """Findings with their raw request, for the brain to generalise from."""
        return self.conn.execute(
            "SELECT f.signature, f.finding_class, f.notes, f.occurrences,"
            "       i.input_id, i.mutation_log, i.raw_request"
            " FROM findings f JOIN inputs i ON i.input_id = f.first_input"
            " WHERE i.raw_request IS NOT NULL"
            " ORDER BY f.occurrences DESC LIMIT ?",
            (limit,),
        ).fetchall()

    def coverage_gaps(self) -> list[sqlite3.Row]:
        """Witnesses that reject nearly everything -- the grammar is not reaching
        their parser at all, which is a grammar problem, not a result."""
        return self.conn.execute(
            "SELECT witness,"
            "  SUM(CASE WHEN verdict LIKE 'accept%' THEN 1 ELSE 0 END) AS accepted,"
            "  COUNT(*) AS total"
            " FROM verdicts GROUP BY witness"
            " HAVING total > 0 ORDER BY (1.0 * accepted / total) ASC"
        ).fetchall()
