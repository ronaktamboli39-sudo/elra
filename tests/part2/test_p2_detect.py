from datetime import date, timedelta

from rca.contracts import ToolResult, ToolSpec
from rca.detect import detect

NOW = "2026-01-15T12:00:00Z"
TODAY = date(2026, 1, 15)


def bucket(day, rows, nulls=0, dups=0, total=None, low=1.0):
    return {"period": str(day), "row_count": rows, "duplicate_rows": dups, "columns": {
        "c": {"nulls": nulls, "distinct": rows - nulls, "duplicates": 0, "min": low, "max": 20.0,
              "sum": total if total is not None else 10.0 * (rows - nulls)}}}


def healthy():
    out = []
    for i in range(35, 0, -1):
        day = TODAY - timedelta(i)
        base = 40 if day.weekday() >= 5 else 100  # weekly seasonality
        out.append(bucket(day, base + (i * 7) % 5 - 2))
    return out


class Fake:
    name = "fake"

    def __init__(self, tables, runs=(), edges=(), broken=False):
        self.data, self.broken = tables, broken
        self.runs, self.edges = list(runs), list(edges)

    def tools(self):
        return [ToolSpec(name=n, description="", parameters={}) for n in
                ("list_tables", "table_profile", "pipeline_runs", "get_lineage")]

    def call(self, tool, args):
        if self.broken:
            return ToolResult(ok=False, summary="", error="down")
        data = {
            "list_tables": lambda: {"tables": [{"asset": a} for a in self.data]},
            "table_profile": lambda: {"time_column": "t", "buckets": self.data[args["asset"]]},
            "pipeline_runs": lambda: {"runs": self.runs},
            "get_lineage": lambda: {"edges": self.edges},
        }[tool]()
        return ToolResult(ok=True, summary="", data=data)


def run(buckets):
    return detect([Fake({"table:x.y": buckets})], {"now": NOW})


def test_healthy_is_silent():
    assert run(healthy()) == []


def test_volume_drop():
    b = healthy()
    b[-1] = bucket(TODAY - timedelta(1), 10)
    [signal] = run(b)
    assert signal.metric == "row_count" and signal.observed == 10


def test_freshness():
    [signal] = run(healthy()[:-2])
    assert signal.metric == "freshness"


def test_nulls_duplicates_distribution():
    for change, metric in [(dict(nulls=60), "null_rate:c"), (dict(dups=30), "duplicate_rows"),
                           (dict(total=100000.0), "mean:c"), (dict(low=-5.0), "min:c")]:
        b = healthy()
        b[-1] = bucket(TODAY - timedelta(1), b[-1]["row_count"], **change)
        signals = run(b)
        assert [s.metric for s in signals] == [metric], (metric, signals)


def test_failed_run_groups_with_downstream_table():
    b = healthy()
    b[-1] = bucket(TODAY - timedelta(1), 10)
    runs = [{"run_id": "r1", "pipeline": "p", "status": "failed", "started_at": "2026-01-15T01:00:00Z",
             "ended_at": "2026-01-15T01:01:00Z", "error": "boom"}]
    fake = Fake({"table:x.y": b}, runs, [{"from": "pipeline:p", "to": "table:x.y"}])
    [signal] = detect([fake], {"now": NOW})
    assert signal.asset == "pipeline:p" and "table:x.y" in signal.description


def test_successful_retry_is_silent():
    base = {"pipeline": "p", "ended_at": None, "error": None}
    runs = [{**base, "run_id": "1", "status": "failed", "started_at": "2026-01-15T01:00:00Z"},
            {**base, "run_id": "2", "status": "success", "started_at": "2026-01-15T02:00:00Z"}]
    assert detect([Fake({}, runs)], {"now": NOW}) == []


def test_all_sources_down_is_not_healthy():
    try:
        detect([Fake({}, broken=True)], {"now": NOW})
    except RuntimeError:
        return
    raise AssertionError("expected RuntimeError")


def test_summary_table_totals():
    from datetime import date, timedelta

    from rca.detect.engine import DEFAULTS, _metrics

    today = date(2026, 3, 11)

    def bucket(day, revenue, key):
        return {"period": str(day), "row_count": 4,
                "columns": {"revenue_usd": {"sum": revenue}, "driver_id": {"sum": key}}}

    def run(last):
        buckets = [bucket(today - timedelta(i), 1000.0, 500.0) for i in range(2, 31)] + [last]
        profile = {"buckets": buckets, "time_column": "day"}
        return [a.metric for a in _metrics("table:a.b", profile, lambda *a, **k: None, today, DEFAULTS)]

    assert run(bucket(today - timedelta(1), 1000.0, 500.0)) == []
    assert run(bucket(today - timedelta(1), 600.0, 5000.0)) == ["revenue_usd"]
