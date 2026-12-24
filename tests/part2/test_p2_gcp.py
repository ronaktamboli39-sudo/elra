"""Fake clients only. Nothing here talks to real GCP."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from rca.connectors import connectors_for
from rca.connectors.gcp import GcpBackend

CFG = {"mode": "gcp", "now": "2026-01-15T12:00:00Z",
       "gcp": {"project_id": "proj", "datasets": ["raw"], "max_bytes_billed": 1000,
               "api_endpoints": ["https://api.example.com/health?key=s3cret"]}}
WHEN = datetime(2026, 1, 15, 10, tzinfo=timezone.utc)


class FakeBQ:
    def __init__(self, statement="SELECT", size=10):
        self.statement, self.size, self.calls = statement, size, []

    def query(self, sql, job_config=None):
        self.calls.append((sql, job_config))
        rows = []
        if "COLUMNS" in sql:
            rows = [{"table_name": "orders", "column_name": "id", "data_type": "INT64", "is_nullable": "NO"}]
        elif "user_table" in sql or "`orders`" in sql:
            rows = [{"id": 1, "note": "a@b.com"}]
        return NS(statement_type=self.statement, total_bytes_processed=self.size,
                  result=lambda **kw: rows)


class FakeLogs:
    def list_entries(self, **kwargs):
        self.kwargs = kwargs
        return [NS(timestamp=WHEN, severity="ERROR", payload="boom",
                   resource=NS(type="cloud_run_revision", labels={"service_name": "api"}))]


def make(bq=None, http=lambda url, headers=None: (503, b"")):
    backend = GcpBackend(CFG, bq_client=bq or FakeBQ(), log_client=FakeLogs(), http=http,
                         job_config=lambda **kw: kw)
    return backend, {t.name: c for c in connectors_for(backend, CFG) for t in c.tools()}


def call(tools, name, **args):
    return tools[name].call(name, args)


def test_schema_logs_and_probe():
    _, tools = make()
    schema = call(tools, "get_schema", asset="table:raw.orders")
    assert schema.ok, schema.error
    assert schema.data["columns"][0]["name"] == "id"
    logs = call(tools, "search_logs", severity="ERROR")
    assert logs.data["entries"][0]["service"] == "api"
    api = call(tools, "api_status")
    assert api.data["recent_failures"][0]["status_code"] == 503
    assert "s3cret" not in str(api.data)


def test_query_limits():
    bq = FakeBQ()
    backend, _ = make(bq)
    backend.query("SELECT 1 FROM `orders`")
    dry, real = bq.calls[0][1], bq.calls[1][1]
    assert dry["dry_run"] and real["maximum_bytes_billed"] == 1000 and real["job_timeout_ms"] > 0
    for bad in (FakeBQ(statement="DELETE"), FakeBQ(size=10_000)):
        try:
            make(bad)[0].query("x")
        except ValueError:
            assert len(bad.calls) == 1  # only the dry run was sent
        else:
            raise AssertionError("expected refusal")


def test_call_never_raises():
    _, tools = make()
    assert not call(tools, "get_schema", asset="table:no.pe").ok
    assert not call(tools, "get_schema").ok
    assert not tools["read_code"].call("nope", {}).ok
