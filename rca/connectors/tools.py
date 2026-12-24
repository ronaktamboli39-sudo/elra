"""Tool logic shared by local and GCP. A backend supplies raw, normalised records."""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from rca.safety import guard_sql

from .base import BaseConnector, parse_time

S, I = {"type": "string"}, {"type": "integer"}
MAX_PROFILE_COLUMNS = 60
ROW_LIMIT = 200
_SEVERITY = {"DEBUG": 0, "DEFAULT": 0, "INFO": 1, "NOTICE": 2, "WARNING": 3, "WARN": 3, "ERROR": 4,
             "CRITICAL": 5, "FATAL": 5, "ALERT": 6, "EMERGENCY": 7}


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def is_failure(status: int) -> bool:
    return status == 0 or status >= 500 or status in (401, 403, 408, 429)


class WarehouseConnector(BaseConnector):
    name = "warehouse"

    def __init__(self, backend, now):
        super().__init__()
        self.b, self.now = backend, now
        self.add("list_tables", "List tables with time column and row count.", {})
        self.add("get_schema", "Columns and types of a table (asset 'table:dataset.name').", {"asset": S}, ("asset",))
        self.add("table_profile", "Daily row counts, nulls, distinct, duplicates, min/max/sum per column.",
                 {"asset": S, "days": I}, ("asset",))
        self.add("compare_periods", "Compare column statistics between two inclusive date ranges (YYYY-MM-DD).",
                 {"asset": S, "current_start": S, "current_end": S, "baseline_start": S, "baseline_end": S},
                 ("asset", "current_start", "current_end", "baseline_start", "baseline_end"))
        self.add("run_query", f"One read-only SELECT over listed tables (max {ROW_LIMIT} rows).",
                 {"sql": S, "limit": I}, ("sql",))

    def _meta(self, asset: str) -> dict:
        key = asset.removeprefix("table:").lower()
        for t in self.b.tables():
            if f"{t['dataset']}.{t['name']}".lower() == key:
                return t
        raise ValueError(f"unknown table {asset!r}")

    def _time_column(self, t: dict) -> dict | None:
        """Pick the event-time column from the data, not from its name."""
        cols = [c for c in t["columns"] if c["kind"] == "time"]
        if len(cols) < 2:
            return cols[0] if cols else None
        parts = ["COUNT(*) AS n"]
        for i, c in enumerate(cols):
            day = self.b.day_expr(c)
            parts += [f"COUNT({day}) AS nn{i}",
                      f"MAX(CASE WHEN {day} <= DATE '{self.now.date()}' THEN {day} END) AS mx{i}"]
        try:
            row = self.b.query(f"SELECT {', '.join(parts)} FROM {self.b.table_sql(t)}")[0]
        except Exception:  # e.g. a table that requires a partition filter, or too large to scan
            return cols[0]

        def rank(i):
            mostly_filled = row[f"nn{i}"] >= 0.8 * row["n"]
            return (mostly_filled, str(row[f"mx{i}"] or ""), -i)

        return cols[max(range(len(cols)), key=rank)]

    def _aggregates(self, cols: list[dict]) -> str:
        parts = ["COUNT(*) AS row_count"]
        for i, c in enumerate(cols):
            q = self.b.quote(c["name"])
            parts.append(f"COUNT({q}) AS nn{i}")
            if c["kind"] != "complex":
                parts.append(f"COUNT(DISTINCT {q}) AS d{i}")
            if c["kind"] == "numeric":
                parts += [f"MIN({q}) AS lo{i}", f"MAX({q}) AS hi{i}", f"SUM({q}) AS s{i}"]
            if c["kind"] == "time":
                parts += [f"MIN({q}) AS lo{i}", f"MAX({q}) AS hi{i}"]
        return ", ".join(parts)

    @staticmethod
    def _column_stats(row: dict, cols: list[dict]) -> dict:
        out = {}
        for i, c in enumerate(cols):
            nn = row[f"nn{i}"]
            distinct = row.get(f"d{i}")
            stats = {"nulls": row["row_count"] - nn, "distinct": distinct,
                     "duplicates": None if distinct is None else nn - distinct}
            for key, src in (("min", "lo"), ("max", "hi"), ("sum", "s")):
                if f"{src}{i}" in row:
                    stats[key] = row[f"{src}{i}"]
            out[c["name"]] = stats
        return out

    def _list_tables(self):
        out = []
        for t in self.b.tables():
            tc = self._time_column(t)
            out.append({"asset": f"table:{t['dataset']}.{t['name']}", "dataset": t["dataset"], "name": t["name"],
                        "row_count": t.get("row_count"), "time_column": tc["name"] if tc else None})
        return f"{len(out)} tables", {"tables": out}

    def _get_schema(self, asset):
        t = self._meta(asset)
        tc = self._time_column(t)
        cols = [{k: c[k] for k in ("name", "type", "nullable")} for c in t["columns"]]
        return f"{asset} has {len(cols)} columns", {"asset": asset, "columns": cols,
                                                    "time_column": tc["name"] if tc else None}

    def _table_profile(self, asset, days=42):
        t = self._meta(asset)
        cols = t["columns"][:MAX_PROFILE_COLUMNS]
        tc = self._time_column(t)
        table = self.b.table_sql(t)
        data = {"asset": asset, "time_column": tc["name"] if tc else None, "grain": "day",
                "truncated_columns": len(t["columns"]) > MAX_PROFILE_COLUMNS, "buckets": []}
        if tc:
            day = self.b.day_expr(tc)
            start = self.now.date() - timedelta(days=_clamp(days, 1, 400))
            where = f"{day} BETWEEN DATE '{start}' AND DATE '{self.now.date()}'"
            rows = self.b.query(f"SELECT {day} AS period, {self._aggregates(cols)} FROM {table} "
                                f"WHERE {where} GROUP BY 1 ORDER BY 1")
        else:
            day, where = "'all'", "TRUE"
            rows = self.b.query(f"SELECT 'all' AS period, {self._aggregates(cols)} FROM {table}")
        dups = {str(r["period"]): r["duplicate_rows"] for r in self.b.query(self.b.duplicate_sql(t, day, where))}
        for row in rows:
            period = str(row["period"])[:10]
            data["buckets"].append({"period": period, "row_count": row["row_count"],
                                    "duplicate_rows": int(dups.get(str(row["period"]), 0) or 0),
                                    "columns": self._column_stats(row, cols)})
        return f"{asset}: {len(data['buckets'])} periods", data

    def _compare_periods(self, asset, current_start, current_end, baseline_start, baseline_end):
        t = self._meta(asset)
        cols = t["columns"][:MAX_PROFILE_COLUMNS]
        tc = self._time_column(t)
        if not tc:
            raise ValueError("table has no time column")
        day = self.b.day_expr(tc)
        result = {"asset": asset}
        for label, a, z in (("current", current_start, current_end), ("baseline", baseline_start, baseline_end)):
            a, z = date.fromisoformat(a), date.fromisoformat(z)
            row = self.b.query(f"SELECT {self._aggregates(cols)} FROM {self.b.table_sql(t)} "
                               f"WHERE {day} BETWEEN DATE '{a}' AND DATE '{z}'")[0]
            result[label] = {"days": (z - a).days + 1, "row_count": row["row_count"],
                             "columns": self._column_stats(row, cols)}
        return (f"rows current={result['current']['row_count']} baseline={result['baseline']['row_count']}", result)

    def _run_query(self, sql, limit=ROW_LIMIT):
        limit = _clamp(limit, 1, ROW_LIMIT)
        allowed = {f"{t['dataset']}.{t['name']}" for t in self.b.tables()}
        safe = guard_sql(sql, self.b.dialect, allowed, getattr(self.b, "project", ""))
        rows = self.b.query(safe, max_rows=limit + 1)
        return f"{min(len(rows), limit)} rows", {"rows": rows[:limit], "truncated": len(rows) > limit, "sql": safe}


class OpsConnector(BaseConnector):
    name = "ops"

    def __init__(self, backend, now):
        super().__init__()
        self.b, self.now = backend, now
        self.add("get_lineage", "Data-flow edges; with asset also its upstream and downstream.", {"asset": S})
        self.add("pipeline_runs", "Pipeline/job runs, newest first.",
                 {"pipeline": S, "status": S, "since_hours": I, "limit": I})
        self.add("search_logs", "Search logs. severity is a minimum. Counts are per 24h window before now.",
                 {"contains": S, "severity": S, "service": S, "since_hours": I, "limit": I})
        self.add("api_status", "API call results and failures per 24h window.", {"service": S, "since_hours": I})

    def _window(self, when) -> int:
        return int((self.now - parse_time(when)).total_seconds() // 86400)

    def _since(self, hours):
        return self.now - timedelta(hours=_clamp(hours, 1, 24 * 400))

    def _get_lineage(self, asset=None):
        edges = set()
        for run in self.b.runs(self._since(24 * 30)):
            node = f"pipeline:{run['pipeline']}"
            edges.update((i, node) for i in run.get("inputs") or [])
            edges.update((node, o) for o in run.get("outputs") or [])
        data = {"edges": [{"from": a, "to": b} for a, b in sorted(edges)]}
        if asset:
            for key, src, dst in (("upstream", 1, 0), ("downstream", 0, 1)):
                seen, todo = set(), [asset]
                while todo:
                    cur = todo.pop()
                    for edge in edges:
                        if edge[src] == cur and edge[dst] not in seen:
                            seen.add(edge[dst])
                            todo.append(edge[dst])
                data[key] = sorted(seen - {asset})
        return f"{len(edges)} lineage edges", data

    def _pipeline_runs(self, pipeline=None, status=None, since_hours=72, limit=100):
        since = self._since(since_hours)
        runs = [r for r in self.b.runs(since)
                if since <= parse_time(r["started_at"]) <= self.now
                and (not pipeline or r["pipeline"] == pipeline.removeprefix("pipeline:"))
                and (not status or r["status"] == status)]
        runs.sort(key=lambda r: parse_time(r["started_at"]), reverse=True)
        failed = sum(r["status"] == "failed" for r in runs)
        limit = _clamp(limit, 1, 5000)
        return f"{len(runs)} runs, {failed} failed", {"runs": runs[:limit], "truncated": len(runs) > limit}

    def _search_logs(self, contains=None, severity=None, service=None, since_hours=24, limit=50):
        since = self._since(since_hours)
        records, truncated = self.b.logs(since, severity, contains)
        level = _SEVERITY.get((severity or "DEBUG").upper(), 0)
        hits = []
        for r in records:
            text = f"{r.get('message', '')} {r.get('fields', '')}".lower()
            if (since <= parse_time(r["timestamp"]) <= self.now
                    and _SEVERITY.get(str(r.get("severity", "")).upper(), 0) >= level
                    and (not contains or contains.lower() in text)
                    and (not service or r.get("service") == service.removeprefix("service:"))):
                hits.append(r)
        hits.sort(key=lambda r: parse_time(r["timestamp"]), reverse=True)
        counts = Counter((r.get("service", "unknown"), self._window(r["timestamp"])) for r in hits)
        covered = since
        if truncated and records:
            covered = min(parse_time(r["timestamp"]) for r in records)
        return f"{len(hits)} log entries" + (" (truncated)" if truncated else ""), {
            "entries": hits[: _clamp(limit, 1, 200)],
            "counts": [{"service": s, "window": w, "count": n} for (s, w), n in sorted(counts.items())],
            "full_windows": int((self.now - covered).total_seconds() // 86400), "truncated": truncated}

    def _api_status(self, service=None, since_hours=24):
        since = self._since(since_hours)
        records = [r for r in self.b.api_status()
                   if since <= parse_time(r["timestamp"]) <= self.now
                   and (not service or r["service"] == service.removeprefix("service:"))]
        totals: dict = {}
        for r in records:
            key = (r["service"], r["endpoint"], self._window(r["timestamp"]))
            item = totals.setdefault(key, {"total": 0, "failures": 0, "probe": False})
            item["total"] += 1
            item["failures"] += is_failure(int(r["status_code"]))
            item["probe"] = item["probe"] or bool(r.get("probe"))
        summary = [{"service": s, "endpoint": e, "window": w, **v} for (s, e, w), v in sorted(totals.items())]
        bad = [r for r in records if is_failure(int(r["status_code"]))]
        bad.sort(key=lambda r: parse_time(r["timestamp"]), reverse=True)
        return f"{len(records)} calls, {len(bad)} failures", {"summary": summary, "recent_failures": bad[:50]}


class ChangesConnector(BaseConnector):
    name = "changes"

    def __init__(self, backend, now):
        super().__init__()
        self.b, self.now = backend, now
        self.add("list_changes", "Recent commits, config, schema, deploy and IAM changes, newest first.",
                 {"since_hours": I, "asset": S, "type": S})
        self.add("get_diff", "Diff of one change.", {"change_id": S}, ("change_id",))
        self.add("search_code", "Case-insensitive text search over pipeline code.", {"text": S, "limit": I}, ("text",))
        self.add("read_code", "Read lines of a code or config file.",
                 {"path": S, "start_line": I, "end_line": I}, ("path",))

    def _changes(self, since):
        return [c for c in self.b.changes(since) if since <= parse_time(c["timestamp"]) <= self.now]

    def _list_changes(self, since_hours=168, asset=None, type=None):
        rows = [{k: v for k, v in c.items() if k != "diff"}
                for c in self._changes(self.now - timedelta(hours=_clamp(since_hours, 1, 24 * 400)))
                if (not asset or asset in (c.get("assets") or [])) and (not type or c.get("type") == type)]
        rows.sort(key=lambda c: parse_time(c["timestamp"]), reverse=True)
        return f"{len(rows)} changes", {"changes": rows[:200], "truncated": len(rows) > 200}

    def _get_diff(self, change_id):
        change = self.b.change(change_id, self.now - timedelta(days=400))
        if not change or parse_time(change["timestamp"]) > self.now:
            raise ValueError("unknown change_id")
        diff = str(change.get("diff") or "")
        return f"diff of {change_id}", {**change, "diff": diff[:20000], "truncated": len(diff) > 20000}

    def _search_code(self, text, limit=50):
        hits, needle = [], text.lower()
        limit = _clamp(limit, 1, 200)
        for path in self.b.code_files():
            try:
                body = self.b.read_file(path)
            except Exception:
                continue
            for n, line in enumerate(body.splitlines(), 1):
                if needle in line.lower():
                    hits.append({"path": path, "line": n, "text": line.strip()[:300]})
            if len(hits) >= limit:
                break
        return f"{len(hits[:limit])} matches", {"matches": hits[:limit]}

    def _read_code(self, path, start_line=1, end_line=400):
        lines = self.b.read_file(path).splitlines()
        start = max(1, start_line)
        end = min(len(lines), max(start, end_line), start + 799)
        return f"{path} lines {start}-{end} of {len(lines)}", {
            "path": path, "start_line": start, "total_lines": len(lines), "content": "\n".join(lines[start - 1:end])}
