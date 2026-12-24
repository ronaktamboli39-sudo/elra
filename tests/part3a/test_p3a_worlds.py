"""Every dev world generates, is deterministic, consistent and solvable from visible files only."""
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta

import duckdb
import pytest

import sim
from rca.contracts import Category, Signal, load_config

SEED = int(os.environ.get("P3A_SEED", "0"))
IDS = sim.list_scenarios("dev")


class Visible:
    """What the agent can see (ground truth is loaded separately, for assertions)."""

    def __init__(self, root):
        self.root = root
        cfg = load_config(root / "config.yaml")
        self.now = cfg["now"]
        self.today = date.fromisoformat(self.now[:10])
        self.con = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
        for name in ("changes", "logs", "pipeline_runs", "api_status"):
            text = (root / f"{name}.jsonl").read_text()
            setattr(self, name, [json.loads(line) for line in text.splitlines()])
        self.truth = json.loads((root / "ground_truth.json").read_text())

    def d(self, offset):
        return self.today + timedelta(days=offset)

    def q(self, sql, *args):
        return self.con.execute(sql, list(args)).fetchall()

    def one(self, sql, *args):
        return self.q(sql, *args)[0][0]

    def code(self, rel):
        return (self.root / "code" / rel).read_text()

    def change(self, path):
        return [c for c in self.changes if path in c["files"]]

    def replay(self, sql, ds, run_ts):
        """Run the SELECT of a pipeline SQL file without writing anything."""
        body = re.sub(r"INSERT INTO \S+\n", "", sql, count=1)
        return self.q(body.replace("{{ ds }}", str(ds)).replace("{{ run_ts }}", str(run_ts)).rstrip().rstrip(";"))

    def revenue(self, ds):
        return self.one("SELECT COALESCE(SUM(revenue_usd),0) FROM analytics.daily_revenue WHERE order_date=?", ds)

    def failed(self, since):
        return [r for r in self.pipeline_runs if r["status"] == "failed" and r["started_at"][:10] >= str(since)]


@pytest.fixture(scope="session")
def worlds(tmp_path_factory):
    out = {}
    for sid in IDS:
        root = tmp_path_factory.mktemp(sid)
        assert sim.generate_world(sid, root, SEED) == root / "config.yaml"
        out[sid] = Visible(root)
    yield out
    for w in out.values():
        w.con.close()


def test_scenario_list_and_coverage(worlds):
    assert len(IDS) == 12 and all(i.startswith("d_") for i in IDS)
    truths = [w.truth for w in worlds.values()]
    assert {t["category"] for t in truths if t["status"] == "diagnosed"} == {c.value for c in Category} - {"unknown"}
    assert [t["status"] for t in truths].count("no_incident") == 1
    assert [t["status"] for t in truths].count("inconclusive") == 1


def digest(root):
    files = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(root.rglob("*")) if p.is_file() and p.suffix != ".duckdb"}
    con = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    for schema, table in con.execute("SELECT table_schema, table_name FROM information_schema.tables ORDER BY ALL").fetchall():
        rows = con.execute(f"SELECT * FROM {schema}.{table} ORDER BY ALL").fetchall()
        files[f"{schema}.{table}"] = hashlib.sha256(repr(rows).encode()).hexdigest()
    con.close()
    return files


@pytest.mark.parametrize("sid", IDS)
def test_deterministic(worlds, tmp_path, sid):
    sim.generate_world(sid, tmp_path, SEED)
    first = digest(tmp_path)
    assert first == digest(worlds[sid].root)
    sim.generate_world(sid, tmp_path, SEED)  # regenerating into a used folder is fine
    assert digest(tmp_path) == first


def test_seed_changes_data(worlds, tmp_path):
    sim.generate_world("d_01", tmp_path, SEED + 1)
    assert digest(tmp_path)["raw.orders"] != digest(worlds["d_01"].root)["raw.orders"]


@pytest.mark.parametrize("sid", IDS)
def test_format_and_consistency(worlds, sid):
    w, t = worlds[sid], worlds[sid].truth
    assert set(t) == {"scenario_id", "status", "category", "where", "root_change_id", "explanation", "signal"}
    signal = Signal.model_validate(t["signal"])
    assert t["scenario_id"] == sid and signal.observed != signal.expected

    keys = {
        "logs": {"timestamp", "severity", "service", "message", "fields"},
        "pipeline_runs": {"run_id", "pipeline", "status", "started_at", "ended_at", "rows_read", "rows_written",
                          "error", "inputs", "outputs"},
        "changes": {"change_id", "timestamp", "type", "author", "summary", "assets", "files", "diff"},
        "api_status": {"timestamp", "service", "endpoint", "status_code", "latency_ms"},
    }
    for name, expected in keys.items():
        rows = getattr(w, name)
        assert rows and all(set(r) == expected for r in rows)
        times = [r.get("timestamp") or r["started_at"] for r in rows]
        assert times == sorted(times) and times[-1] <= w.now
        for stamp in times:
            datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    assert {c["type"] for c in w.changes} <= {"commit", "config", "schema", "deploy", "iam"}

    ids = {c["change_id"] for c in w.changes} | {r["run_id"] for r in w.pipeline_runs}
    assert t["root_change_id"] is None or t["root_change_id"] in ids
    assert w.one("SELECT COUNT(DISTINCT CAST(order_ts AS DATE)) FROM raw.orders") >= 45
    assert {r[0] for r in w.q("SELECT DISTINCT schema_name FROM duckdb_tables()")} == {"raw", "staging", "analytics"}

    # run metadata agrees with the warehouse
    checks = {"ingest_orders": ("raw.orders", "CAST(order_ts AS DATE)"),
              "ingest_payments": ("raw.payments", "CAST(paid_at AS DATE)"),
              "transform_staging_orders": ("staging.orders", "order_date"),
              "build_daily_revenue": ("analytics.daily_revenue", "order_date")}
    for pipeline, (table, column) in checks.items():
        counts = dict(w.q(f"SELECT {column}, COUNT(*) FROM {table} GROUP BY 1"))
        for run in w.pipeline_runs:
            if run["pipeline"] == pipeline and run["status"] == "success":
                ds = date.fromisoformat(run["started_at"][:10]) - timedelta(days=1)
                assert run["rows_written"] == counts.get(ds, 0), (pipeline, ds)

    # diffs match the code on disk
    for change in w.changes:
        current = None
        for line in change["diff"].splitlines():
            if line.startswith("+++ b/"):
                current = w.code(line[6:]).splitlines()
            elif line.startswith("+"):
                later = [c for c in w.changes if c["timestamp"] > change["timestamp"] and set(c["files"]) & set(change["files"])]
                assert line[1:] in current or later, line


@pytest.mark.parametrize("sid", IDS)
def test_no_answer_leaks(worlds, sid):
    w = worlds[sid]
    prose = [c["summary"] for c in w.changes] + [l["message"] for l in w.logs]
    assert not re.search(r"root cause|\bbug\b|fault|incident|broke|inject|duplicat|outage|stale", " ".join(prose), re.I)
    visible = "".join(p.read_text() for p in w.root.rglob("*")
                      if p.is_file() and p.suffix != ".duckdb" and p.name != "ground_truth.json")
    for word in [c.value for c in Category if c.value != "unknown"] + ["ground_truth", "scenario", w.truth["scenario_id"]]:
        assert word not in visible, word


# ------------------------------------------------------------------ solvability
def s01(w):
    dup = w.q("SELECT CAST(paid_at AS DATE) d FROM raw.payments GROUP BY payment_id, d HAVING COUNT(*)>1 ORDER BY d")
    assert dup[0][0] == w.d(-3) and len(dup) > 50
    deduped = w.one("""SELECT SUM(p.a)/SUM(o.amount_usd) FROM staging.orders o LEFT JOIN
        (SELECT order_id, MAX(amount_usd) a FROM staging.payments GROUP BY 1) p USING(order_id) WHERE o.order_date=?""", w.d(-1))
    assert deduped < 1.001 < w.truth["signal"]["observed"] - 0.1


def s02(w):
    [change] = w.change("db/orders_schema.sql")
    assert change["change_id"] == w.truth["root_change_id"]
    rows = w.q("SELECT DISTINCT platform, currency_code IS NOT NULL FROM raw.orders WHERE currency IS NULL")
    assert rows == [("mobile", True)]
    assert str(w.one("SELECT MIN(order_ts) FROM raw.orders WHERE currency IS NULL")) >= change["timestamp"][:10]
    fixed = w.code("sql/staging_orders.sql").replace("o.currency AND", "COALESCE(o.currency, o.currency_code) AND")
    total = sum(r[-1] for r in w.replay(fixed, w.d(-1), f"{w.today} 02:01:00"))
    assert total > 1.3 * w.revenue(w.d(-1))


def s03(w):
    [change] = w.change("sql/staging_orders.sql")
    assert change["change_id"] == w.truth["root_change_id"] and "status = 'completed'" in change["diff"]
    old = w.code("sql/staging_orders.sql").replace("o.status = 'completed'", "o.status <> 'cancelled'")
    total = sum(r[-1] for r in w.replay(old, w.d(-1), f"{w.today} 02:01:00"))
    assert total > 1.2 * w.revenue(w.d(-1))
    assert w.q("SELECT DISTINCT status FROM staging.orders WHERE order_date=?", w.d(-1)) == [("completed",)]


def s04(w):
    change = [c for c in w.change("config/ingest_orders.yaml") if "max_rows" in c["diff"]][0]
    assert change["change_id"] == w.truth["root_change_id"]
    runs = [r for r in w.pipeline_runs if r["pipeline"] == "ingest_orders"]
    capped = [r for r in runs if r["rows_read"] > r["rows_written"]]
    assert capped and all(r["rows_written"] == 455 and r["started_at"] > change["timestamp"] for r in capped)
    assert {str(w.d(0)), str(w.d(-1))} <= {r["started_at"][:10] for r in capped}
    first = date.fromisoformat(capped[0]["started_at"][:10])
    assert (first - date.fromisoformat(change["timestamp"][:10])).days >= 3  # delayed effect


def s05(w):
    [run] = w.failed(w.d(-7))
    assert run["run_id"] == w.truth["root_change_id"] and run["pipeline"] == "transform_staging_orders"
    ds = w.d(-1)
    assert w.one("SELECT COUNT(*) FROM raw.orders WHERE CAST(order_ts AS DATE)=?", ds) > 200
    assert w.one("SELECT COUNT(*) FROM staging.orders WHERE order_date=?", ds) == 0 == w.revenue(ds)


def s06(w):
    ds = w.d(-1)
    [run] = [r for r in w.pipeline_runs if r["pipeline"] == "transform_staging_orders" and r["started_at"][:10] == str(w.today)]
    start = run["started_at"].replace("T", " ").rstrip("Z")
    late = w.one("SELECT COUNT(*) FROM raw.orders WHERE CAST(order_ts AS DATE)=? AND ingested_at > CAST(? AS TIMESTAMP)", ds, start)
    assert late > 3 * run["rows_read"]
    bad = [a for a in w.api_status if a["status_code"] == 503]
    assert len(bad) > 8 and {a["service"] for a in bad} == {"object-storage"}
    assert all(a["timestamp"][:10] == str(w.today) for a in bad)
    total = sum(r[-1] for r in w.replay(w.code("sql/staging_orders.sql"), ds, f"{w.today} 06:00:00"))
    assert total > 3 * w.revenue(ds)


def s07(w):
    failed = w.failed(w.d(-7))
    assert len(failed) == 3 and all(r["pipeline"] == "ingest_payments" and "PERMISSION_DENIED" in r["error"] for r in failed)
    [change] = [c for c in w.change("infra/iam_bindings.yaml") if "-      - roles/secretmanager" in c["diff"]]
    assert change["change_id"] == w.truth["root_change_id"]
    restart = [l["timestamp"] for l in w.logs if l["message"] == "worker restarted" and l["timestamp"] > change["timestamp"]]
    assert restart and restart[0] < failed[0]["started_at"]
    assert w.one("SELECT COUNT(*) FROM raw.payments WHERE CAST(paid_at AS DATE)=?", w.d(-1)) == 0


def s08(w):
    rates = dict(w.q("SELECT rate_date, rate_to_usd FROM raw.fx_rates WHERE currency='JPY'"))
    assert rates[w.d(-3)] < 0.01 and rates[w.d(-2)] > 100 and rates[w.d(-1)] > 100
    versions = {l["timestamp"][:10]: l["fields"]["api_version"] for l in w.logs if l["message"] == "rates received"}
    assert versions[str(w.d(-2))] == "4" and versions[str(w.d(-1))] == "5"  # logged on data date + 1
    assert w.truth["signal"]["observed"] > 100 * w.truth["signal"]["expected"]


def s09(w):
    [change] = w.change("marketing/campaigns.yaml")
    assert change["change_id"] == w.truth["root_change_id"]
    sql = """SELECT channel, SUM(sessions)/4.0, SUM(orders)*1.0/SUM(sessions) FROM analytics.channel_funnel
             WHERE session_date BETWEEN ? AND ? GROUP BY 1"""
    now = {c: (s, cv) for c, s, cv in w.q(sql, w.d(-4), w.d(-1))}
    before = {c: (s, cv) for c, s, cv in w.q(sql, w.d(-11), w.d(-8))}
    assert now["paid_social"][0] < 0.2 * before["paid_social"][0]
    assert now["organic"][0] > 0.85 * before["organic"][0]
    assert abs(now["paid_social"][1] / before["paid_social"][1] - 1) < 0.25
    assert not w.failed(w.d(-7))


def s10(w):
    ds = w.d(-1)
    assert ds.weekday() == 0
    usual = sum(w.revenue(ds - timedelta(days=7 * i)) for i in (1, 2, 3, 4)) / 4
    assert abs(w.revenue(ds) / usual - 1) < 0.10
    assert w.truth["signal"]["observed"] < 0.82 * w.truth["signal"]["expected"]
    assert not w.failed(w.d(-7))


def s11(w):
    sql = """SELECT country, COUNT(*)/3.0 FROM raw.orders WHERE CAST(order_ts AS DATE) BETWEEN ? AND ? GROUP BY 1"""
    now, before = dict(w.q(sql, w.d(-3), w.d(-1))), dict(w.q(sql, w.d(-10), w.d(-8)))
    assert now["GB"] < 0.4 * before["GB"]
    assert all(abs(now[c] / before[c] - 1) < 0.2 for c in ("US", "DE", "JP"))
    sessions = "SELECT SUM(sessions) FROM raw.web_sessions WHERE session_date BETWEEN ? AND ?"
    assert abs(w.one(sessions, w.d(-3), w.d(-1)) / w.one(sessions, w.d(-10), w.d(-8)) - 1) < 0.1
    assert not w.failed(w.d(-7))
    assert not [l for l in w.logs if l["timestamp"][:10] >= str(w.d(-4)) and l["severity"] == "ERROR"]
    assert not [l for l in w.logs if "checkout" in l["service"]]


def s12(w):
    [change] = w.change("catalog/price_list.yaml")
    assert change["change_id"] == w.truth["root_change_id"]
    sql = """SELECT p.category, AVG(i.unit_price*f.rate_to_usd/p.list_price_usd) FROM raw.order_items i
             JOIN raw.orders o USING(order_id) JOIN raw.products p USING(product_id)
             JOIN raw.fx_rates f ON f.currency=i.currency AND f.rate_date=CAST(o.order_ts AS DATE)
             WHERE CAST(o.order_ts AS DATE)=? GROUP BY 1"""
    now, before = dict(w.q(sql, w.d(-1))), dict(w.q(sql, w.d(-8)))
    assert abs(before["electronics"] / now["electronics"] - 1 / 0.65) < 0.02
    assert all(abs(now[c] / before[c] - 1) < 0.01 for c in ("home", "apparel", "beauty"))
    count = "SELECT COUNT(*) FROM staging.orders WHERE order_date=?"
    assert abs(w.one(count, w.d(-1)) / w.one(count, w.d(-8)) - 1) < 0.12
    # the suspicious commits do not change results
    for rel in ("sql/staging_orders.sql", "sql/daily_revenue.sql"):
        [commit] = w.change(rel)
        new = w.code(rel)
        old = new.replace("ON f.rate_date = CAST(o.order_ts AS DATE) AND f.currency = o.currency",
                          "ON f.currency = o.currency AND f.rate_date = CAST(o.order_ts AS DATE)").replace(")::DOUBLE", ")")
        assert old != new and commit["timestamp"] > change["timestamp"]
        assert w.replay(old, w.d(-1), f"{w.today} 03:00:30") == w.replay(new, w.d(-1), f"{w.today} 03:00:30")


@pytest.mark.parametrize("sid", IDS)
def test_solvable_from_visible_evidence(worlds, sid):
    globals()["s" + sid[2:]](worlds[sid])


@pytest.mark.parametrize("sid", [i for i in IDS if i != "d_10"])
def test_signal_is_anomalous(worlds, sid):
    s = worlds[sid].truth["signal"]
    assert abs(s["observed"] / s["expected"] - 1) > 0.12
