"""Local world backend (DuckDB + files). ground_truth.json is never opened."""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from rca.safety import is_forbidden_name, safe_path

_NUMERIC = re.compile(r"^(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|U(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)|FLOAT|DOUBLE|REAL|DECIMAL.*)$")
_MAX_FILE = 2_000_000
QUERY_TIMEOUT_S = 30


def column_kind(type_name: str) -> str:
    t = type_name.upper()
    if t.endswith("]") or t.startswith(("STRUCT", "MAP", "UNION")):
        return "complex"
    if t == "DATE" or t.startswith("TIMESTAMP"):
        return "time"
    return "numeric" if _NUMERIC.match(t) else "other"


class LocalBackend:
    dialect = "duckdb"

    def __init__(self, config: dict):
        self.root = Path((config.get("local") or {}).get("world_dir", ".")).resolve()
        self._con = None
        self._tables = None
        self._lock = threading.RLock()

    # --- warehouse -------------------------------------------------------
    def _connect(self):
        if self._con is None:
            import duckdb
            path = safe_path(self.root, "warehouse.duckdb")
            con = duckdb.connect(str(path), read_only=True, config={
                "enable_external_access": False, "autoload_known_extensions": False,
                "autoinstall_known_extensions": False, "allow_community_extensions": False})
            # DuckDB shares one instance per file within a process, so it may be locked already.
            if not con.execute("SELECT current_setting('lock_configuration')").fetchone()[0]:
                try:
                    con.execute("SET TimeZone='UTC'")
                except Exception:
                    pass  # ICU not available; TIMESTAMPTZ days are converted explicitly
                con.execute("SET lock_configuration=true")
            self._con = con
        return self._con

    def query(self, sql: str, max_rows: int | None = None) -> list[dict]:
        with self._lock:
            con = self._connect()
            timer = threading.Timer(QUERY_TIMEOUT_S, con.interrupt)
            timer.start()
            try:
                cur = con.execute(sql)
                names = [d[0] for d in cur.description]
                rows = cur.fetchmany(max_rows) if max_rows else cur.fetchall()
            finally:
                timer.cancel()
        return [dict(zip(names, r)) for r in rows]

    @staticmethod
    def quote(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def table_sql(self, t: dict) -> str:
        return f"{self.quote(t['dataset'])}.{self.quote(t['name'])}"

    def day_expr(self, column: dict) -> str:
        q, kind = self.quote(column["name"]), column["type"].upper()
        if kind == "DATE":
            return q
        if "TIME ZONE" in kind or kind == "TIMESTAMPTZ":
            return f"CAST({q} AT TIME ZONE 'UTC' AS DATE)"
        if kind.startswith("VARCHAR"):
            return f"CAST(TRY_CAST({q} AS TIMESTAMP) AS DATE)"
        return f"CAST({q} AS DATE)"

    def duplicate_sql(self, t: dict, day: str, where: str) -> str:
        return (f"SELECT rca_period AS period, SUM(rca_c - 1) AS duplicate_rows FROM (SELECT {day} AS rca_period, *, COUNT(*) AS rca_c "
                f"FROM {self.table_sql(t)} WHERE {where} GROUP BY ALL) AS g GROUP BY rca_period")

    def tables(self) -> list[dict]:
        if self._tables is None:
            rows = self.query(
                "SELECT table_schema, table_name, column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema NOT IN ('information_schema', 'pg_catalog') "
                "ORDER BY table_schema, table_name, ordinal_position")
            tables: dict = {}
            for r in rows:
                t = tables.setdefault((r["table_schema"], r["table_name"]),
                                      {"dataset": r["table_schema"], "name": r["table_name"], "columns": []})
                t["columns"].append({"name": r["column_name"], "type": r["data_type"],
                                     "nullable": r["is_nullable"] == "YES", "kind": column_kind(r["data_type"])})
            for t in tables.values():
                t["row_count"] = self.query(f"SELECT COUNT(*) AS n FROM {self.table_sql(t)}")[0]["n"]
                for c in t["columns"]:  # timestamps stored as ISO text
                    if c["type"].upper().startswith("VARCHAR"):
                        q = self.quote(c["name"])
                        r = self.query(
                            f"SELECT COUNT(v) AS n, COUNT(TRY_CAST(v AS TIMESTAMP)) AS ok, "
                            f"COUNT(CASE WHEN length(v) >= 10 THEN 1 END) AS long FROM "
                            f"(SELECT {q} AS v FROM {self.table_sql(t)} WHERE {q} IS NOT NULL LIMIT 200) AS s")[0]
                        if r["n"] and r["ok"] >= 0.95 * r["n"] and r["long"] == r["n"]:
                            c["kind"] = "time"
            self._tables = list(tables.values())
        return self._tables

    # --- files -----------------------------------------------------------
    def _jsonl(self, name: str) -> list[dict]:
        try:
            path = safe_path(self.root, name)
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return []
        out = []
        for line in text.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                out.append(item)
        return out

    def runs(self, since):
        latest = {}  # a later line for the same run_id supersedes "running"
        for r in self._jsonl("pipeline_runs.jsonl"):
            latest[r.get("run_id")] = r
        return list(latest.values())

    def logs(self, since, severity=None, contains=None):
        return self._jsonl("logs.jsonl"), False

    def changes(self, since):
        return self._jsonl("changes.jsonl")

    def change(self, change_id, since):
        return next((c for c in self.changes(since) if c.get("change_id") == change_id), None)

    def api_status(self):
        return self._jsonl("api_status.jsonl")

    def code_files(self) -> list[str]:
        base = self.root / "code"
        if not base.is_dir() or not base.resolve().is_relative_to(self.root):
            return []
        out = []
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base).as_posix()
            if p.is_file() and not is_forbidden_name(rel):
                out.append(rel)
        return out[:2000]

    def read_file(self, path: str) -> str:
        base = self.root / "code"
        if not base.resolve().is_relative_to(self.root):
            raise ValueError("code folder points outside the world")
        target = safe_path(base, path.removeprefix("code/"), (self.root / "ground_truth.json",))
        if target.stat().st_size > _MAX_FILE:
            raise ValueError("file too large")
        return target.read_text(encoding="utf-8", errors="replace")
