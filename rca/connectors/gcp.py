"""GCP backend: BigQuery, Cloud Logging / audit logs, GitHub, GET-only probes.

NOT RUN AGAINST REAL GCP. Tested with fake clients only.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from rca.safety import PathRejected, is_forbidden_name, safe_path

from .base import parse_time

log = logging.getLogger("rca.connectors.gcp")
MAX_LOGS, MAX_JOBS, TIMEOUT_S, MAX_ROWS = 5000, 5000, 30, 10_000
_IDENT = re.compile(r"^[A-Za-z0-9_\-]+$")


def _ident(value: str) -> str:
    if not _IDENT.match(value or ""):
        raise ValueError(f"invalid identifier {value!r}")
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_get(url: str, headers: dict | None = None) -> tuple[int, bytes]:
    """The only HTTP verb used anywhere in this module is GET."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs are allowed")
    request = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as response:
            return response.status, response.read(2_000_000)
    except urllib.error.HTTPError as err:
        return err.code, b""


class GcpBackend:
    dialect = "bigquery"

    def __init__(self, config: dict, bq_client=None, log_client=None, http=http_get, job_config=None):
        cfg = config.get("gcp") or {}
        self.project = _ident(cfg.get("project_id", ""))
        self.location = _ident((cfg.get("location") or "us").lower())
        self.datasets = list(cfg.get("datasets") or [])
        self.log_filter = cfg.get("log_filter") or ""
        self.max_bytes = int(cfg.get("max_bytes_billed") or 1_000_000_000)
        self.repo = cfg.get("github_repo") or ""
        self.repo_dir = cfg.get("repo_dir") or ""
        self.endpoints = list(cfg.get("api_endpoints") or [])
        self.now = parse_time(config.get("now"))
        self._bq, self._logging, self._http, self._job_config = bq_client, log_client, http, job_config
        self._cache: dict = {}

    def _cached(self, key, make):
        if key not in self._cache:
            self._cache[key] = make()
        return self._cache[key]

    # --- BigQuery --------------------------------------------------------
    @property
    def bq(self):
        if self._bq is None:
            from google.cloud import bigquery
            self._bq = bigquery.Client(project=self.project, location=self.location)
        return self._bq

    def _config(self, **kwargs):
        if self._job_config is None:
            from google.cloud import bigquery
            self._job_config = bigquery.QueryJobConfig
        return self._job_config(**kwargs)

    def query(self, sql: str, max_rows: int | None = None) -> list[dict]:
        labels = {"rca_agent": "true"}
        dry = self.bq.query(sql, job_config=self._config(dry_run=True, use_query_cache=False, labels=labels))
        if dry.statement_type != "SELECT":
            raise ValueError(f"refusing non-SELECT statement: {dry.statement_type}")
        if (dry.total_bytes_processed or 0) > self.max_bytes:
            raise ValueError(f"query would scan {dry.total_bytes_processed} bytes (limit {self.max_bytes})")
        job = self.bq.query(sql, job_config=self._config(
            maximum_bytes_billed=self.max_bytes, job_timeout_ms=TIMEOUT_S * 1000, labels=labels))
        return [dict(r.items()) for r in job.result(timeout=TIMEOUT_S, max_results=max_rows or MAX_ROWS)]

    @staticmethod
    def quote(name: str) -> str:
        return "`" + name.replace("\\", "\\\\").replace("`", "\\`") + "`"

    def table_sql(self, t: dict) -> str:
        return f"`{self.project}`.`{_ident(t['dataset'])}`.{self.quote(t['name'])}"

    def day_expr(self, column: dict) -> str:
        q = self.quote(column["name"])
        return q if column["type"].upper() == "DATE" else f"DATE({q})"

    def duplicate_sql(self, t: dict, day: str, where: str) -> str:
        return (f"SELECT {day} AS period, COUNT(*) - COUNT(DISTINCT TO_JSON_STRING(t)) AS duplicate_rows "
                f"FROM {self.table_sql(t)} AS t WHERE {where} GROUP BY 1")

    @staticmethod
    def _kind(type_name: str) -> str:
        t = type_name.upper()
        if t.startswith(("STRUCT", "ARRAY", "GEOGRAPHY", "JSON", "RANGE")):
            return "complex"
        if t in ("DATE", "DATETIME", "TIMESTAMP"):
            return "time"
        return "numeric" if t.startswith(("INT", "FLOAT", "NUMERIC", "BIGNUMERIC", "DECIMAL")) else "other"

    def tables(self) -> list[dict]:
        def load():
            datasets = self.datasets or [d.dataset_id for d in self.bq.list_datasets(self.project)]
            found: dict = {}
            for ds in datasets:
                base = f"`{self.project}`.`{_ident(ds)}`.INFORMATION_SCHEMA"
                for r in self.query(
                        f"SELECT c.table_name, c.column_name, c.data_type, c.is_nullable FROM {base}.COLUMNS AS c "
                        f"JOIN {base}.TABLES AS t USING (table_name) WHERE t.table_type = 'BASE TABLE' "
                        "ORDER BY c.table_name, c.ordinal_position"):
                    t = found.setdefault((ds, r["table_name"]),
                                         {"dataset": ds, "name": r["table_name"], "columns": [], "row_count": None})
                    t["columns"].append({"name": r["column_name"], "type": r["data_type"],
                                         "nullable": r["is_nullable"] == "YES", "kind": self._kind(r["data_type"])})
            return list(found.values())
        return self._cached("tables", load)

    def _asset(self, ref) -> str | None:
        if not ref or str(ref.get("dataset_id", "_")).startswith("_"):
            return None  # anonymous result tables
        return f"table:{ref['dataset_id']}.{ref['table_id']}"

    def runs(self, since):
        def load():
            sql = (
                "SELECT job_id, job_type, creation_time, start_time, end_time, state, "
                "error_result.message AS error, destination_table, referenced_tables, "
                "dml_statistics.inserted_row_count AS inserted, labels "
                f"FROM `{self.project}`.`region-{self.location}`.INFORMATION_SCHEMA.JOBS_BY_PROJECT "
                f"WHERE creation_time BETWEEN TIMESTAMP '{since.isoformat()}' AND TIMESTAMP '{self.now.isoformat()}' "
                "AND IFNULL(statement_type, '') != 'SCRIPT' "
                "AND NOT EXISTS (SELECT 1 FROM UNNEST(labels) WHERE key = 'rca_agent') "
                f"ORDER BY creation_time DESC LIMIT {MAX_JOBS}")
            out = []
            for r in self.query(sql, max_rows=MAX_JOBS):
                labels = {x["key"]: x["value"] for x in (r.get("labels") or [])}
                dest = self._asset(r.get("destination_table"))
                name = labels.get("pipeline") or labels.get("dag_id") or (dest or "").removeprefix("table:")
                if not name:
                    if not r.get("error"):
                        continue  # ad-hoc read
                    name = f"job-{str(r.get('job_type', 'query')).lower()}"
                status = "running" if r["state"] != "DONE" else "failed" if r.get("error") else "success"
                out.append({
                    "run_id": r["job_id"], "pipeline": name, "status": status,
                    "started_at": (r.get("start_time") or r["creation_time"]).isoformat(),
                    "ended_at": r["end_time"].isoformat() if r.get("end_time") else None,
                    "rows_read": None, "rows_written": r.get("inserted"), "error": r.get("error"),
                    "inputs": [a for a in map(self._asset, r.get("referenced_tables") or []) if a and a != dest],
                    "outputs": [dest] if dest else []})
            return out
        return self._cached(("runs", since), load)

    # --- logging ---------------------------------------------------------
    def _entries(self, filter_: str) -> list:
        if self._logging is None:
            from google.cloud import logging as cloud_logging
            self._logging = cloud_logging.Client(project=self.project)
        return list(self._logging.list_entries(filter_=filter_, order_by="timestamp desc",
                                               max_results=MAX_LOGS, page_size=1000))

    def _time_filter(self, since) -> str:
        return f'timestamp>="{since.isoformat()}" AND timestamp<="{self.now.isoformat()}"'

    def logs(self, since, severity=None, contains=None):
        filter_ = self._time_filter(since)
        if severity and severity.isalpha():
            level = {"WARN": "WARNING", "FATAL": "CRITICAL"}.get(severity.upper(), severity.upper())
            filter_ += f" AND severity>={level}"
        if contains:
            filter_ += f" AND SEARCH({json.dumps(contains)})"
        if self.log_filter:
            filter_ += f" AND ({self.log_filter})"

        def load():
            entries = self._entries(filter_)
            out = []
            for e in entries:
                resource = getattr(e, "resource", None)
                labels = dict(getattr(resource, "labels", None) or {})
                service = next((labels[k] for k in ("service_name", "function_name", "job_name", "workflow_id")
                                if labels.get(k)), getattr(resource, "type", None) or "unknown")
                payload = getattr(e, "payload", None)
                fields = payload if isinstance(payload, dict) else {}
                message = fields.get("message") or (payload if isinstance(payload, str) else json.dumps(fields, default=str))
                out.append({"timestamp": e.timestamp.isoformat(), "severity": str(e.severity or "DEFAULT"),
                            "service": service, "message": str(message)[:2000], "fields": fields})
            return out, len(entries) >= MAX_LOGS
        return self._cached(("logs", filter_), load)

    def _audit_changes(self, since) -> list[dict]:
        filter_ = f'logName:"cloudaudit.googleapis.com%2Factivity" AND {self._time_filter(since)}'
        out = []
        for e in self._entries(filter_):
            p = e.payload if isinstance(getattr(e, "payload", None), dict) else {}
            method, resource = str(p.get("methodName", "")), str(p.get("resourceName", ""))
            low = method.lower()
            if not method or "jobservice" in low or "jobs.insert" in low:
                continue
            kind = ("iam" if "setiampolicy" in low else
                    "schema" if "/tables/" in resource and re.search(r"(update|patch|delete)", low) else
                    "deploy" if re.search(r"(create|update|replace)(function|service|revision)", low) else "config")
            table = re.search(r"datasets/([^/]+)/tables/([^/]+)", resource)
            service = re.search(r"(?:services|functions)/([^/]+)", resource)
            assets = ([f"table:{table[1]}.{table[2]}"] if table else
                      [f"service:{service[1]}"] if service else [])
            out.append({"change_id": f"audit:{e.insert_id}", "timestamp": e.timestamp.isoformat(), "type": kind,
                        "author": (p.get("authenticationInfo") or {}).get("principalEmail", ""),
                        "summary": f"{method} on {resource}", "assets": assets, "files": [],
                        "diff": json.dumps({k: p[k] for k in ("request", "serviceData", "metadata") if k in p},
                                           default=str)})
        return out

    # --- GitHub ----------------------------------------------------------
    def _github(self, path: str):
        if not re.match(r"^[\w.\-]+/[\w.\-]+$", self.repo):
            raise ValueError("gcp.github_repo must look like owner/name")
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "rca-agent"}
        if os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
        status, body = self._http(f"https://api.github.com/repos/{self.repo}{path}", headers)
        if status != 200:
            raise ValueError(f"GitHub returned HTTP {status}")
        return json.loads(body)

    def _commit(self, sha: str) -> dict:
        if not re.match(r"^[0-9a-fA-F]{7,40}$", sha):
            raise ValueError("invalid commit sha")
        c = self._cached(("commit", sha), lambda: self._github(f"/commits/{sha}"))
        files = [f for f in c.get("files", []) if not is_forbidden_name(f["filename"])]
        return {"change_id": c["sha"], "timestamp": c["commit"]["committer"]["date"], "type": "commit",
                "author": c["commit"]["author"].get("name", ""), "summary": c["commit"]["message"][:500],
                "assets": [], "files": [f["filename"] for f in files],
                "diff": "\n".join(f"--- {f['filename']}\n{f.get('patch', '')}" for f in files)}

    def changes(self, since):
        def load():
            out, errors = [], []
            sources = [lambda: self._audit_changes(since)]
            if self.repo:
                stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
                sources.append(lambda: [self._commit(c["sha"]) for c in
                                        self._github(f"/commits?since={stamp}&per_page=30")])
            for source in sources:
                try:
                    out += source()
                except Exception as err:
                    errors.append(err)
                    log.warning("change source failed: %s", type(err).__name__)
            if errors and len(errors) == len(sources):
                raise errors[0]
            return out
        return self._cached(("changes", since), load)

    def change(self, change_id, since):
        if re.match(r"^[0-9a-fA-F]{7,40}$", change_id):
            return self._commit(change_id)
        return next((c for c in self.changes(since) if c["change_id"] == change_id), None)

    # --- code ------------------------------------------------------------
    def code_files(self) -> list[str]:
        if self.repo_dir:
            base = Path(self.repo_dir).resolve()
            return [r for r in sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())
                    if not is_forbidden_name(r) and not r.startswith(".git/")][:2000]
        tree = self._cached("tree", lambda: self._github("/git/trees/HEAD?recursive=1"))
        wanted = (".sql", ".py", ".yaml", ".yml", ".json", ".toml", ".tf", ".cfg", ".ini")
        return [x["path"] for x in tree.get("tree", [])
                if x["type"] == "blob" and x["path"].endswith(wanted) and not is_forbidden_name(x["path"])][:200]

    def read_file(self, path: str) -> str:
        if self.repo_dir:
            return safe_path(self.repo_dir, path).read_text(encoding="utf-8", errors="replace")[:2_000_000]
        if is_forbidden_name(path) or ".." in path.split("/") or path.startswith("/"):
            raise PathRejected("path not allowed")
        item = self._cached(("file", path), lambda: self._github(f"/contents/{urllib.parse.quote(path)}"))
        return base64.b64decode(item["content"]).decode("utf-8", errors="replace")

    # --- API probes ------------------------------------------------------
    def api_status(self):
        def load():
            out = []
            for url in self.endpoints:
                parts = urllib.parse.urlsplit(url)
                started = time.monotonic()
                try:
                    status, _ = self._http(url, {"User-Agent": "rca-agent"})
                except Exception:
                    status = 0
                out.append({"timestamp": self.now.isoformat(), "service": parts.hostname or "unknown",
                            "endpoint": parts.path or "/", "status_code": status,
                            "latency_ms": round((time.monotonic() - started) * 1000), "probe": True})
            return out
        return self._cached("probes", load)
