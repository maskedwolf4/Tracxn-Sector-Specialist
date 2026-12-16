"""SQLite run ledger: the source of truth for row status, stage outputs, events and caches."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, created_at REAL, input_hash TEXT, config_hash TEXT, status TEXT,
  budget_json TEXT, taxonomy_version INTEGER, mode TEXT, meta_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS companies (
  run_id TEXT, company_id TEXT, row_index INTEGER, raw_name TEXT, norm_name TEXT, hints_json TEXT,
  status TEXT, stage TEXT, reason_codes TEXT, attempts INTEGER DEFAULT 0, updated_at REAL,
  duplicate_of TEXT, PRIMARY KEY (run_id, company_id)
);
CREATE TABLE IF NOT EXISTS stage_outputs (
  run_id TEXT, company_id TEXT, stage TEXT, input_hash TEXT, output_json TEXT, taxonomy_version INTEGER,
  degraded INTEGER, cost_usd REAL, tokens INTEGER, created_at REAL,
  PRIMARY KEY (run_id, company_id, stage)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, level TEXT, company_id TEXT,
  stage TEXT, code TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, code);
CREATE TABLE IF NOT EXISTS cache (
  key TEXT PRIMARY KEY, kind TEXT, value TEXT, created_at REAL, ttl_s REAL
);
CREATE TABLE IF NOT EXISTS spend (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, company_id TEXT, kind TEXT, cost_usd REAL,
  tokens INTEGER, ts REAL
);
CREATE INDEX IF NOT EXISTS spend_run ON spend(run_id);
CREATE TABLE IF NOT EXISTS run_calls (
  run_id TEXT, kind TEXT, n INTEGER, PRIMARY KEY (run_id, kind)
);
"""


class Ledger:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)

    def _x(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # runs
    def create_run(self, run_id: str, input_hash: str, config_hash: str, mode: str, budget: dict) -> None:
        self._x(
            "INSERT OR IGNORE INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, time.time(), input_hash, config_hash, "running", json.dumps(budget), 0, mode, "{}"),
        )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        rows = self._x("SELECT * FROM runs WHERE run_id=?", (run_id,))
        return dict(rows[0]) if rows else None

    def set_run(self, run_id: str, **fields: Any) -> None:
        if "meta" in fields:
            meta = json.loads((self.get_run(run_id) or {}).get("meta_json") or "{}")
            meta.update(fields.pop("meta"))
            fields["meta_json"] = json.dumps(meta, default=str)
        for k, v in fields.items():
            self._x(f"UPDATE runs SET {k}=? WHERE run_id=?", (v, run_id))

    def list_runs(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._x("SELECT * FROM runs ORDER BY created_at DESC")]

    # companies
    def add_company(self, run_id: str, row: Any) -> None:
        self._x(
            "INSERT OR IGNORE INTO companies VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                row.company_id,
                row.row_index,
                row.raw_name,
                row.norm_name,
                json.dumps(row.hints),
                row.status,
                "ingest",
                json.dumps(row.reason_codes),
                0,
                time.time(),
                row.duplicate_of,
            ),
        )

    def set_company(
        self,
        run_id: str,
        company_id: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        reason_codes: list[str] | None = None,
        attempts_inc: int = 0,
    ) -> None:
        sets, args = ["updated_at=?", "attempts=attempts+?"], [time.time(), attempts_inc]
        if status is not None:
            sets.append("status=?")
            args.append(status)
        if stage is not None:
            sets.append("stage=?")
            args.append(stage)
        if reason_codes is not None:
            sets.append("reason_codes=?")
            args.append(json.dumps(sorted(set(reason_codes))))
        self._x(f"UPDATE companies SET {', '.join(sets)} WHERE run_id=? AND company_id=?", (*args, run_id, company_id))

    def company_status(self, run_id: str, company_id: str) -> str | None:
        rows = self._x("SELECT status FROM companies WHERE run_id=? AND company_id=?", (run_id, company_id))
        return rows[0]["status"] if rows else None

    @staticmethod
    def _company_row(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        d["reason_codes"] = json.loads(d["reason_codes"] or "[]")
        d["hints"] = json.loads(d.pop("hints_json") or "{}")
        return d

    def company(self, run_id: str, company_id: str) -> dict[str, Any] | None:
        rows = self._x("SELECT * FROM companies WHERE run_id=? AND company_id=?", (run_id, company_id))
        return self._company_row(rows[0]) if rows else None

    def companies(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._x("SELECT * FROM companies WHERE run_id=? ORDER BY row_index", (run_id,))
        return [self._company_row(r) for r in rows]

    def status_counts(self, run_id: str) -> dict[str, int]:
        rows = self._x(
            "SELECT COALESCE(status,'pending') s, COUNT(*) n FROM companies WHERE run_id=? GROUP BY s", (run_id,)
        )
        return {r["s"]: r["n"] for r in rows}

    # stage outputs (idempotency key: run_id, company_id, stage, input_hash)
    def put_output(
        self,
        run_id: str,
        company_id: str,
        stage: str,
        input_hash: str,
        output: Any,
        taxonomy_version: int = 0,
        degraded: bool = False,
        cost_usd: float = 0.0,
        tokens: int = 0,
    ) -> None:
        self._x(
            "INSERT OR REPLACE INTO stage_outputs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                company_id,
                stage,
                input_hash,
                json.dumps(output, default=str),
                taxonomy_version,
                int(degraded),
                cost_usd,
                tokens,
                time.time(),
            ),
        )

    def get_output(self, run_id: str, company_id: str, stage: str, input_hash: str | None = None) -> Any | None:
        rows = self._x(
            "SELECT * FROM stage_outputs WHERE run_id=? AND company_id=? AND stage=?", (run_id, company_id, stage)
        )
        if not rows or (input_hash is not None and rows[0]["input_hash"] != input_hash):
            return None
        return json.loads(rows[0]["output_json"])

    def outputs(self, run_id: str, stage: str) -> dict[str, dict[str, Any]]:
        rows = self._x("SELECT * FROM stage_outputs WHERE run_id=? AND stage=?", (run_id, stage))
        return {r["company_id"]: {**dict(r), "output": json.loads(r["output_json"])} for r in rows}

    # events
    def event(
        self,
        run_id: str,
        code: str,
        detail: str = "",
        *,
        level: str = "info",
        company_id: str | None = None,
        stage: str | None = None,
    ) -> None:
        self._x(
            "INSERT INTO events (run_id, ts, level, company_id, stage, code, detail) VALUES (?,?,?,?,?,?,?)",
            (run_id, time.time(), level, company_id, stage, code, detail[:2000]),
        )

    def events(self, run_id: str, code: str | None = None) -> list[dict[str, Any]]:
        if code:
            rows = self._x("SELECT * FROM events WHERE run_id=? AND code=? ORDER BY id", (run_id, code))
        else:
            rows = self._x("SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,))
        return [dict(r) for r in rows]

    # spend
    def add_spend(self, run_id: str, company_id: str | None, kind: str, cost_usd: float, tokens: int = 0) -> None:
        self._x(
            "INSERT INTO spend (run_id, company_id, kind, cost_usd, tokens, ts) VALUES (?,?,?,?,?,?)",
            (run_id, company_id, kind, cost_usd, tokens, time.time()),
        )

    def total_spend(self, run_id: str) -> dict[str, float]:
        r = self._x(
            "SELECT COALESCE(SUM(cost_usd),0) c, COALESCE(SUM(tokens),0) t, COUNT(*) n FROM spend WHERE run_id=?",
            (run_id,),
        )[0]
        return {"cost_usd": r["c"], "tokens": r["t"], "calls": r["n"]}

    def add_run_call(self, run_id: str, kind: str) -> None:
        """One reserved call; durable per call so a killed run's resume continues the run-level caps."""
        self._x(
            "INSERT INTO run_calls VALUES (?, ?, 1) ON CONFLICT(run_id, kind) DO UPDATE SET n = n + 1", (run_id, kind)
        )

    def run_calls(self, run_id: str) -> dict[str, int]:
        return {r["kind"]: r["n"] for r in self._x("SELECT kind, n FROM run_calls WHERE run_id=?", (run_id,))}

    def spend_by_company(self, run_id: str) -> dict[str, float]:
        rows = self._x("SELECT company_id, SUM(cost_usd) c FROM spend WHERE run_id=? GROUP BY company_id", (run_id,))
        return {r["company_id"]: r["c"] for r in rows}

    # cache
    def cache_get(self, key: str, max_age_s: float | None = None) -> Any | None:
        rows = self._x("SELECT * FROM cache WHERE key=?", (key,))
        if not rows:
            return None
        r = rows[0]
        age = time.time() - r["created_at"]
        limit = r["ttl_s"] if max_age_s is None else max_age_s
        if limit is not None and age > limit:
            return None
        return json.loads(r["value"])

    def cache_put(self, key: str, kind: str, value: Any, ttl_s: float) -> None:
        self._x(
            "INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?)",
            (key, kind, json.dumps(value, default=str), time.time(), ttl_s),
        )
