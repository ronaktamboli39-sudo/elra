"""Format checks, plus one proof per scenario that the evidence determines the answer."""
import json
from datetime import date, timedelta

import duckdb
import pytest

import sim
from rca.contracts import Category, Signal, load_config

IDS = sim.list_scenarios("holdout")
SEEDS = [0, 1, 2]


class World:
    def __init__(self, sid, seed, root):
        self.config = sim.generate_world(sid, root, seed)
        self.dir = self.config.parent
        self.truth = json.loads((self.dir / "ground_truth.json").read_text())
        self.changes = self.jsonl("changes")
        self.runs = self.jsonl("pipeline_runs")
        self.logs = self.jsonl("logs")
        self.now = load_config(self.config)["now"]
        self.last = date.fromisoformat(self.now[:10]) - timedelta(1)

    def jsonl(self, name):
        return [json.loads(x) for x in (self.dir / f"{name}.jsonl").read_text().splitlines()]

    def q(self, sql, *args):
        with duckdb.connect(str(self.dir / "warehouse.duckdb"), read_only=True) as con:
            return con.execute(sql, list(args)).fetchall()

    def one(self, sql, *args):
        return self.q(sql, *args)[0][0]

    def change(self, cid):
        return next(c for c in self.changes if c["change_id"] == cid)


@pytest.fixture(scope="module")
def worlds(tmp_path_factory):
    cache = {}

    def get(sid, seed=0):
        if (sid, seed) not in cache:
            cache[sid, seed] = World(sid, seed, tmp_path_factory.mktemp("w"))
        return cache[sid, seed]

    return get


def test_ids():
    assert len(IDS) == 6 and all(i.startswith("h_") for i in IDS)


@pytest.mark.parametrize("sid", IDS)
def test_format(worlds, sid):
    w = worlds(sid)
    cfg = load_config(w.config)
    assert cfg["mode"] == "local" and cfg["llm"] == {"provider": "gemini", "model": ""}
    assert cfg["local"]["world_dir"] == str(w.dir.resolve())
    assert {s for (s,) in w.q("select distinct schema_name from information_schema.schemata")} >= {
        "raw", "staging", "analytics"}
    assert w.one("select count(distinct metric_date) from analytics.city_daily") >= 45
    keys = {
        "logs": {"timestamp", "severity", "service", "message", "fields"},
        "pipeline_runs": {"run_id", "pipeline", "status", "started_at", "ended_at", "rows_read",
                          "rows_written", "error", "inputs", "outputs"},
        "changes": {"change_id", "timestamp", "type", "author", "summary", "assets", "files", "diff"},
        "api_status": {"timestamp", "service", "endpoint", "status_code", "latency_ms"},
    }
    for name, expected in keys.items():
        rows = w.jsonl(name)
        assert rows and all(set(r) == expected for r in rows), name
        assert all(r.get("timestamp", r.get("started_at")) <= w.now for r in rows), name
    assert set(w.truth) == {"scenario_id", "status", "category", "where", "root_change_id",
                            "explanation", "signal"}
    Signal.model_validate(w.truth["signal"])
    Category(w.truth["category"])
    assert list((w.dir / "code").rglob("*.sql"))


@pytest.mark.parametrize("sid", IDS)
def test_no_answer_leak(worlds, sid):
    w = worlds(sid)
    visible = [p for p in w.dir.rglob("*") if p.is_file() and p.suffix != ".duckdb"
               and p.name != "ground_truth.json"]
    text = "".join(p.read_text() for p in visible).lower()
    assert sid not in text and "ground_truth" not in text
    assert not any(c.value in text for c in Category if c != Category.UNKNOWN)
    messages = " ".join([c["summary"] for c in w.changes] + [x["message"] for x in w.logs]).lower()
    for word in ("row-level", "inner join", "comma", "per 100", "untiered", "anomaly", "root cause"):
        assert word not in messages


@pytest.mark.parametrize("sid", IDS)
def test_deterministic_per_seed(worlds, tmp_path, sid):
    a, b = worlds(sid), World(sid, 0, tmp_path)
    for path in a.dir.rglob("*"):
        if path.is_file() and path.suffix != ".duckdb":
            assert path.read_bytes() == (b.dir / path.relative_to(a.dir)).read_bytes(), path.name
    for table in ("raw.trips", "raw.payments", "raw.fx_rates", "analytics.city_daily",
                  "analytics.driver_payouts"):
        assert a.q(f"select * from {table} order by all") == b.q(f"select * from {table} order by all")
    assert a.truth != worlds(sid, 1).truth


@pytest.mark.parametrize("seed", SEEDS)
def test_proof_kestrel(worlds, seed):
    w = worlds("h_kestrel", seed)
    root = w.change(w.truth["root_change_id"])
    start = date.fromisoformat(root["timestamp"][:10])
    assert root["type"] == "iam" and w.truth["where"] in root["assets"]
    missing = w.q("""select distinct r.region, t.requested_at::date >= ? from raw.trips t
        join raw.riders r using (rider_id) anti join staging.trips_enriched e using (trip_id)""", start)
    assert missing == [("EU", True)]
    assert w.one("""select count(*) from raw.trips t join raw.riders r using (rider_id)
        anti join staging.trips_enriched e using (trip_id)""") == w.one(
        """select count(*) from raw.trips t join raw.riders r using (rider_id)
        where r.region = 'EU' and t.requested_at::date >= ?""", start)
    seen = [x["fields"]["input_rows"]["table:raw.riders"] for x in w.logs
            if x["fields"].get("pipeline") == "build_trips_enriched" and "input_rows" in x["fields"]]
    eu = w.one("select count(*) from raw.riders where region = 'EU'")
    assert seen[-1] == w.one("select count(*) from raw.riders") - eu


@pytest.mark.parametrize("seed", SEEDS)
def test_proof_heron(worlds, seed):
    w = worlds("h_heron", seed)
    jumps = w.q("""with m as (select currency, median(usd_per_unit) m from raw.fx_rates group by 1)
        select currency, min(rate_date), count(distinct load_run_id), min(load_run_id), max(usd_per_unit / m)
        from raw.fx_rates join m using (currency) where usd_per_unit > 10 * m group by 1""")
    assert len(jumps) == 1 and jumps[0][4] == pytest.approx(100, rel=0.02)
    currency, onset = jumps[0][0], jumps[0][1]
    first_run = w.one("select load_run_id from raw.fx_rates where currency = ? and rate_date = ?", currency, onset)
    assert first_run == w.truth["root_change_id"]
    assert any(r["run_id"] == first_run and r["pipeline"] == "ingest_fx_rates" for r in w.runs)
    repaired = w.one("""select sum(p.payout_usd / case when c.currency = ? then 100 else 1 end)
        from analytics.driver_payouts p join raw.cities c using (city_id) where metric_date = ?""",
        currency, w.last)
    assert repaired == pytest.approx(w.truth["signal"]["expected"], rel=0.15)


@pytest.mark.parametrize("seed", SEEDS)
def test_proof_plover(worlds, seed):
    w = worlds("h_plover", seed)
    root = w.change(w.truth["root_change_id"])
    start = date.fromisoformat(root["timestamp"][:10])
    assert root["type"] == "commit" and "JOIN raw.driver_tiers" in root["diff"]
    assert (w.last - start).days >= 11
    paid = dict(w.q("select metric_date, sum(trips) from analytics.driver_payouts group by 1"))
    done = w.q("""select trip_date, count(*), count(*) filter (where t.driver_id is null)
        from staging.trips_enriched e left join raw.driver_tiers t
          on t.driver_id = e.driver_id and t.assigned_date <= e.trip_date
        where status = 'completed' group by 1""")
    for day, total, untiered in done:
        assert total - paid[day] == (untiered if day >= start else 0)
    assert any(untiered for day, _, untiered in done if day < start)  # they used to be paid
    assert w.truth["signal"]["observed"] < 0.92


@pytest.mark.parametrize("seed", SEEDS)
def test_proof_osprey(worlds, seed):
    w = worlds("h_osprey", seed)
    root = w.change(w.truth["root_change_id"])
    start = date.fromisoformat(root["timestamp"][:10])
    assert root["type"] == "schema" and w.truth["where"] in root["assets"]
    bad = w.q("""select distinct p.psp, p.captured_at::date >= ?, p.amount_local like '%,%'
        from raw.payments p join staging.payments_clean s using (payment_id) where s.amount_usd is null""", start)
    assert bad == [("paynova", True, True)]
    repaired = w.one("""select sum(replace(p.amount_local, ',', '.')::double * f.usd_per_unit)
        from raw.payments p join raw.cities c using (city_id)
        join raw.fx_rates f on f.currency = c.currency and f.rate_date = p.captured_at::date
        where p.captured_at::date = ?""", w.last)
    assert repaired == pytest.approx(w.truth["signal"]["expected"], rel=0.15)


@pytest.mark.parametrize("seed", SEEDS)
def test_proof_curlew_is_healthy(worlds, seed):
    w = worlds("h_curlew", seed)
    assert w.last.weekday() == 5 and w.truth["root_change_id"] is None
    values = dict(w.q("select metric_date, sum(completed_trips) from analytics.city_daily group by 1"))
    same_day = [values[w.last - timedelta(7 * k)] for k in range(1, 5)]
    assert values[w.last] == pytest.approx(sum(same_day) / 4, rel=0.1)
    assert w.one("select min(completion_rate) from analytics.city_daily") > 0.78
    assert w.one("select count(*) from raw.trips") == w.one("select count(*) from staging.trips_enriched")
    ok = {(r["pipeline"], r["started_at"][:10]) for r in w.runs if r["status"] == "success"}
    assert all((r["pipeline"], r["started_at"][:10]) in ok for r in w.runs if r["status"] == "failed")


@pytest.mark.parametrize("seed", SEEDS)
def test_proof_siskin_is_undeterminable(worlds, seed):
    w = worlds("h_siskin", seed)
    low = w.q("select distinct city_id from analytics.city_daily where metric_date >= ? and completion_rate < 0.76",
              w.last - timedelta(1))
    assert len(low) == 1
    city = w.one("select city_name from raw.cities where city_id = ?", low[0][0])
    assert not any(city.lower() in (c["summary"] + c["diff"]).lower() for c in w.changes
                   if "referral" not in c["summary"])
    matcher = max(x["timestamp"] for x in w.logs if x["service"] == "dispatch-matcher")
    assert matcher[:10] < str(w.last - timedelta(1))
    assert not w.q("select 1 from information_schema.tables where table_name like '%availab%'")
