"""Compact generator: raw data in Python, staging/analytics by running the pipeline's own SQL."""
from __future__ import annotations

import csv
import json
import random
import tempfile
from collections import namedtuple
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import yaml

City = namedtuple("City", "id name currency region fare psp demand")
CITIES = [
    City(1, "Lisbon", "EUR", "EU", 12.0, "ridepay", 100),
    City(2, "Krakow", "PLN", "EU", 38.0, "paynova", 95),
    City(3, "Santiago", "CLP", "LATAM", 6500.0, "ridepay", 120),
    City(4, "Nairobi", "KES", "AFRICA", 550.0, "mpesa_gw", 95),
    City(5, "Osaka", "JPY", "APAC", 1600.0, "ridepay", 85),
    City(6, "Lyon", "EUR", "EU", 13.0, "paynova", 85),
]
FX = {"EUR": 1.09, "PLN": 0.27, "CLP": 0.00105, "KES": 0.0077, "JPY": 0.0067}
WEEKDAY = [0.90, 0.90, 0.95, 1.00, 1.22, 1.35, 0.92]
HISTORY_DAYS = 60
PRINCIPAL = "etl-batch@rideco.iam.gserviceaccount.com"

SQL = {
    "build_trips_enriched": """INSERT INTO staging.trips_enriched
SELECT t.trip_id, t.city_id, CAST(t.requested_at AS DATE) AS trip_date, t.rider_id, t.driver_id,
  t.status, t.fare_local, c.currency, ROUND(t.fare_local * f.usd_per_unit, 4) AS fare_usd
FROM raw.trips t
JOIN {riders} r ON r.rider_id = t.rider_id
JOIN raw.cities c ON c.city_id = t.city_id
LEFT JOIN raw.fx_rates f ON f.currency = c.currency AND f.rate_date = CAST(t.requested_at AS DATE)
WHERE CAST(t.requested_at AS DATE) {dates}
ORDER BY t.trip_id""",
    "build_payments_clean": """INSERT INTO staging.payments_clean
SELECT p.payment_id, p.trip_id, p.city_id, CAST(p.captured_at AS DATE) AS pay_date,
  TRY_CAST(p.amount_local AS DOUBLE) AS amount_local,
  ROUND(TRY_CAST(p.amount_local AS DOUBLE) * f.usd_per_unit, 4) AS amount_usd
FROM raw.payments p
JOIN raw.cities c ON c.city_id = p.city_id
LEFT JOIN raw.fx_rates f ON f.currency = c.currency AND f.rate_date = CAST(p.captured_at AS DATE)
WHERE CAST(p.captured_at AS DATE) {dates}
ORDER BY p.payment_id""",
    "build_city_daily": """INSERT INTO analytics.city_daily
WITH t AS (
  SELECT trip_date AS metric_date, city_id, COUNT(*) AS requests,
    COUNT(*) FILTER (WHERE status = 'completed') AS completed_trips,
    SUM(fare_usd) FILTER (WHERE status = 'completed') AS gross_usd
  FROM staging.trips_enriched WHERE trip_date {dates} GROUP BY ALL),
p AS (
  SELECT pay_date AS metric_date, city_id, SUM(amount_usd) AS collected_usd
  FROM staging.payments_clean WHERE pay_date {dates} GROUP BY ALL)
SELECT metric_date, city_id, COALESCE(requests, 0), COALESCE(completed_trips, 0),
  ROUND(completed_trips / NULLIF(requests, 0), 4),
  ROUND(COALESCE(gross_usd, 0), 2), ROUND(COALESCE(collected_usd, 0), 2)
FROM t FULL OUTER JOIN p USING (metric_date, city_id)
ORDER BY metric_date, city_id""",
    "build_driver_payouts": """INSERT INTO analytics.driver_payouts
SELECT e.trip_date AS metric_date, e.driver_id, e.city_id,
  {tier} AS tier,
  COUNT(*) AS trips,
  ROUND(SUM(e.fare_usd * CASE WHEN t.tier = 'gold' THEN 0.80 ELSE 0.75 END), 2) AS payout_usd
FROM staging.trips_enriched e
{join} raw.driver_tiers t ON t.driver_id = e.driver_id AND t.assigned_date <= e.trip_date
WHERE e.status = 'completed' AND e.trip_date {dates}
GROUP BY ALL ORDER BY 1, 2""",
}

# pipeline -> (inputs, output, start hour, date column of output)
PIPELINES = {
    "ingest_trips": ([], "raw.trips", 1, "CAST(requested_at AS DATE)"),
    "ingest_riders": ([], "raw.riders", 1, "signup_date"),
    "ingest_drivers": ([], "raw.drivers", 1, "onboarded_date"),
    "ingest_payments": ([], "raw.payments", 1, "CAST(captured_at AS DATE)"),
    "ingest_fx_rates": ([], "raw.fx_rates", 1, "rate_date"),
    "sync_driver_tiers": ([], "raw.driver_tiers", 1, "assigned_date"),
    "build_trips_enriched": (["raw.trips", "raw.riders", "raw.cities", "raw.fx_rates"], "staging.trips_enriched", 2, "trip_date"),
    "build_payments_clean": (["raw.payments", "raw.cities", "raw.fx_rates"], "staging.payments_clean", 2, "pay_date"),
    "build_city_daily": (["staging.trips_enriched", "staging.payments_clean"], "analytics.city_daily", 3, "metric_date"),
    "build_driver_payouts": (["staging.trips_enriched", "raw.driver_tiers"], "analytics.driver_payouts", 3, "metric_date"),
}


def ts(day: date, hour: int = 0, minute: int = 0, second: int = 0) -> str:
    return f"{day.isoformat()}T{hour:02d}:{minute:02d}:{second:02d}Z"


@dataclass
class Plan:
    rng: random.Random
    last: date  # last complete data day
    fx_scale: tuple | None = None  # (currency, from_date, factor)
    riders_filtered_from: date | None = None
    tier_inner_from: date | None = None
    comma_from: date | None = None
    recruits: tuple | None = None  # (from_date, city_ids)
    no_driver: tuple | None = None  # (from_date, city_id)
    matcher_logs_until: date | None = None
    root_run: tuple | None = None  # (pipeline, data_date)
    flaky: list = field(default_factory=list)  # (pipeline, data_date): fails once, then succeeds
    changes: list = field(default_factory=list)
    files: dict = field(default_factory=dict)
    truth: dict = field(default_factory=dict)
    signal: dict = field(default_factory=dict)

    def hexid(self, prefix: str, n: int = 8) -> str:
        return f"{prefix}-{self.rng.getrandbits(n * 4):0{n}x}"

    def change(self, day, hour, kind, author, summary, assets, files, diff) -> str:
        cid = self.hexid("chg")
        self.changes.append(dict(change_id=cid, timestamp=ts(day, hour, self.rng.randrange(60)), type=kind,
                                 author=author, summary=summary, assets=assets, files=files, diff=diff))
        return cid


def _load(con, table: str, columns: str, rows: list, tmp: Path) -> None:
    path = tmp / f"{table}.csv"
    with path.open("w", newline="") as fh:
        csv.writer(fh).writerows(rows)
    con.execute(f"CREATE TABLE {table} ({columns})")
    con.execute(f"COPY {table} FROM '{path.as_posix()}' (HEADER false, AUTO_DETECT false, DELIMITER ',', QUOTE '\"', ESCAPE '\"')")


def _raw(con, p: Plan, days: list[date], tmp: Path) -> None:
    rng = p.rng
    riders, drivers, tiers, trips, payments, fx = [], [], [], [], [], []
    pool = {c.id: [] for c in CITIES}
    rider_pool = {c.id: [] for c in CITIES}
    recruits = {c.id: [] for c in CITIES}
    pending = []  # drivers waiting for the Monday tier sync

    def add_rider(c, d):
        rid = len(riders) + 1
        riders.append((rid, c.id, c.region, d))
        rider_pool[c.id].append(rid)

    def add_driver(c, d):
        did = len(drivers) + 1
        drivers.append((did, c.id, d))
        return did

    for c in CITIES:
        for _ in range(250):
            add_rider(c, days[0])
        for _ in range(70):
            did = add_driver(c, days[0])
            pool[c.id].append(did)
            tiers.append((did, "gold" if rng.random() < 0.25 else "standard", days[0]))

    for d in days:
        for currency, rate in FX.items():
            value = rate * rng.gauss(1, 0.003)
            if p.fx_scale and currency == p.fx_scale[0] and d >= p.fx_scale[1]:
                value *= p.fx_scale[2]
            fx.append((d, currency, round(value, 8), ts(d + timedelta(1), 1, 5), None))
        for c in CITIES:
            for _ in range(rng.randint(1, 4)):
                add_rider(c, d)
            if rng.random() < 0.35:
                did = add_driver(c, d)
                pool[c.id].append(did)
                pending.append(did)
            if p.recruits and d == p.recruits[0] and c.id in p.recruits[1]:
                recruits[c.id] = [add_driver(c, d) for _ in range(60)]
        if d.weekday() == 0:
            tiers += [(did, "standard", d) for did in pending]
            pending = []
        for c in CITIES:
            for _ in range(round(2 * c.demand * WEEKDAY[d.weekday()] * rng.gauss(1, 0.035))):
                trip_id = len(trips) + 1
                when = datetime(d.year, d.month, d.day, rng.randrange(24), rng.randrange(60), rng.randrange(60))
                lost = 0.02
                if p.no_driver and c.id == p.no_driver[1] and d >= p.no_driver[0]:
                    lost = 0.27
                x = rng.random()
                status = ("no_driver" if x < lost else "cancelled_rider" if x < lost + 0.05
                          else "cancelled_driver" if x < lost + 0.08 else "completed")
                driver = rng.choice(recruits[c.id] if recruits[c.id] and rng.random() < 0.45 else pool[c.id])
                if status == "no_driver":
                    driver = None
                km = round(rng.uniform(1, 15), 2)
                fare = round(c.fare * (0.5 + km / 16) * rng.gauss(1, 0.08), 2)
                trips.append((trip_id, c.id, rng.choice(rider_pool[c.id]), driver, when, status, fare, km))
                if status == "completed" and rng.random() < 0.995:
                    paid = min(when + timedelta(minutes=20), when.replace(hour=23, minute=59, second=59))
                    amount = f"{fare:.2f}"
                    if p.comma_from and d >= p.comma_from and c.psp == "paynova":
                        amount = amount.replace(".", ",")
                    payments.append((len(payments) + 1, trip_id, c.id, amount, c.psp, paid))

    for schema in ("raw", "staging", "analytics"):
        con.execute(f"CREATE SCHEMA {schema}")
    _load(con, "raw.cities", "city_id INT, city_name VARCHAR, currency VARCHAR, region VARCHAR",
          [(c.id, c.name, c.currency, c.region) for c in CITIES], tmp)
    _load(con, "raw.riders", "rider_id INT, city_id INT, region VARCHAR, signup_date DATE", riders, tmp)
    _load(con, "raw.drivers", "driver_id INT, city_id INT, onboarded_date DATE", drivers, tmp)
    _load(con, "raw.driver_tiers", "driver_id INT, tier VARCHAR, assigned_date DATE", tiers, tmp)
    _load(con, "raw.trips", "trip_id INT, city_id INT, rider_id INT, driver_id INT, requested_at TIMESTAMP, "
          "status VARCHAR, fare_local DOUBLE, distance_km DOUBLE", trips, tmp)
    amount_type = "VARCHAR" if p.comma_from else "DOUBLE"
    _load(con, "raw.payments", f"payment_id INT, trip_id INT, city_id INT, amount_local {amount_type}, "
          "psp VARCHAR, captured_at TIMESTAMP", payments, tmp)
    _load(con, "raw.fx_rates", "rate_date DATE, currency VARCHAR, usd_per_unit DOUBLE, loaded_at TIMESTAMP, "
          "load_run_id VARCHAR", fx, tmp)


def _render(name: str, dates: str, new: bool = False) -> str:
    return SQL[name].format(
        dates=dates, riders="(SELECT * FROM raw.riders WHERE region <> 'EU')" if new and name == "build_trips_enriched" else "raw.riders",
        tier="t.tier" if new else "COALESCE(t.tier, 'standard')", join="JOIN" if new else "LEFT JOIN")


def _transform(con, p: Plan, days: list[date]) -> None:
    con.execute("CREATE TABLE staging.trips_enriched (trip_id INT, city_id INT, trip_date DATE, rider_id INT, "
                "driver_id INT, status VARCHAR, fare_local DOUBLE, currency VARCHAR, fare_usd DOUBLE)")
    con.execute("CREATE TABLE staging.payments_clean (payment_id INT, trip_id INT, city_id INT, pay_date DATE, "
                "amount_local DOUBLE, amount_usd DOUBLE)")
    con.execute("CREATE TABLE analytics.city_daily (metric_date DATE, city_id INT, requests BIGINT, "
                "completed_trips BIGINT, completion_rate DOUBLE, gross_usd DOUBLE, collected_usd DOUBLE)")
    con.execute("CREATE TABLE analytics.driver_payouts (metric_date DATE, driver_id INT, city_id INT, "
                "tier VARCHAR, trips BIGINT, payout_usd DOUBLE)")
    switch = {"build_trips_enriched": p.riders_filtered_from, "build_driver_payouts": p.tier_inner_from}
    for name in SQL:
        cut = switch.get(name)
        spans = [(days[0], days[-1], False)] if cut is None else [
            (days[0], cut - timedelta(1), False), (cut, days[-1], True)]
        for first, last, new in spans:
            con.execute(_render(name, f"BETWEEN DATE '{first}' AND DATE '{last}'", new))


def _runs(con, p: Plan, days: list[date]) -> tuple[list, list]:
    def per_day(table, col):
        return dict(con.execute(f"SELECT {col}, COUNT(*) FROM {table} GROUP BY 1").fetchall())

    counts = {table: per_day(table, col) for _, table, _, col in PIPELINES.values()}
    total = lambda t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    cities, eu = total("raw.cities"), dict(con.execute(
        "SELECT signup_date, COUNT(*) FROM raw.riders WHERE region = 'EU' GROUP BY 1").fetchall())
    riders_seen = riders_eu = tiers_seen = 0
    runs, logs = [], []
    for d in days:
        riders_seen += counts["raw.riders"].get(d, 0)
        riders_eu += eu.get(d, 0)
        tiers_seen += counts["raw.driver_tiers"].get(d, 0)
        for name, (inputs, output, hour, _) in PIPELINES.items():
            if name == "sync_driver_tiers" and d.weekday() != 0:
                continue
            read = {}
            for t in inputs:
                if t == "raw.riders":
                    hidden = p.riders_filtered_from is not None and d >= p.riders_filtered_from
                    read[t] = riders_seen - (riders_eu if hidden else 0)
                elif t == "raw.driver_tiers":
                    read[t] = tiers_seen
                elif t == "raw.cities":
                    read[t] = cities
                else:
                    read[t] = counts[t].get(d, 0)
            written = counts[output].get(d, 0)
            rows_read = sum(read.values()) if inputs else written
            run_day, minute = d + timedelta(1), p.rng.randrange(0, 20)
            record = dict(pipeline=name, inputs=[f"table:{t}" for t in inputs], outputs=[f"table:{output}"])
            if (name, d) in p.flaky or p.rng.random() < 0.006:
                rid = p.hexid("run", 10)
                error = "connection reset by peer"
                runs.append(dict(run_id=rid, status="failed", started_at=ts(run_day, hour - 1, 50),
                                 ended_at=ts(run_day, hour - 1, 52), rows_read=0, rows_written=0, error=error, **record))
                logs.append(dict(timestamp=ts(run_day, hour - 1, 52), severity="ERROR", service="batch-runner",
                                 message=f"job failed: {error}; retry scheduled", fields={"run_id": rid, "pipeline": name}))
            rid = p.hexid("run", 10)
            runs.append(dict(run_id=rid, status="success", started_at=ts(run_day, hour, minute),
                             ended_at=ts(run_day, hour, minute + 4), rows_read=rows_read, rows_written=written,
                             error=None, **record))
            logs.append(dict(timestamp=ts(run_day, hour, minute + 4), severity="INFO", service="batch-runner",
                             message="job finished", fields={
                                 "run_id": rid, "pipeline": name, "data_date": str(d), "principal": PRINCIPAL,
                                 "input_rows": {f"table:{t}": n for t, n in read.items()}, "output_rows": written}))
            if name == "ingest_fx_rates":
                con.execute("UPDATE raw.fx_rates SET load_run_id = ? WHERE rate_date = ?", [rid, d])
            if p.root_run == (name, d):
                p.truth["root_change_id"] = rid
    return runs, logs


def _telemetry(p: Plan, days: list[date], logs: list) -> list:
    api = []
    endpoints = [("fx-provider", "/v2/rates"), ("paynova", "/captures"), ("ridepay", "/captures"),
                 ("mpesa_gw", "/callbacks"), ("dispatch-matcher", "/health"), ("rider-api", "/health")]
    for d in days:
        day = d + timedelta(1)
        for service, endpoint in endpoints:
            code = 503 if p.rng.random() < 0.015 else 200
            api.append(dict(timestamp=ts(day, 0, 45), service=service, endpoint=endpoint, status_code=code,
                            latency_ms=round(p.rng.gauss(2000 if code == 503 else 180, 20))))
            if code == 503:
                logs.append(dict(timestamp=ts(day, 0, 45), severity="WARNING", service=service,
                                 message="request returned 503, retrying", fields={"endpoint": endpoint}))
                api.append(dict(timestamp=ts(day, 0, 46), service=service, endpoint=endpoint, status_code=200,
                                latency_ms=190))
        for hour in (0, 6, 12, 18):
            if not p.matcher_logs_until or d <= p.matcher_logs_until:
                logs.append(dict(timestamp=ts(d, hour, 3), severity="INFO", service="dispatch-matcher",
                                 message="heartbeat", fields={"queue_depth": p.rng.randint(0, 9)}))
            logs.append(dict(timestamp=ts(d, hour, 7), severity="INFO", service="rider-api",
                             message="request summary", fields={"error_rate": round(p.rng.uniform(0, 0.01), 4)}))
    return api


def _background_changes(p: Plan, days: list[date]) -> None:
    items = [
        ("deploy", "ci-bot", "release rider-api patch", ["service:rider-api"], [], "version bump"),
        ("config", "asoto", "alerting: change on-call channel", [], ["config/alerting.yaml"], "-channel: '#data'\n+channel: '#data-oncall'"),
        ("commit", "kwrona", "runner: longer retry backoff", ["pipeline:ingest_trips"], ["pipelines/runner.py"], "-BACKOFF_S = 30\n+BACKOFF_S = 60"),
        ("iam", "mbaran", "grant dashboard viewer to support team", ["table:analytics.city_daily"], [], "+group:support@ roles/bigquery.dataViewer"),
        ("deploy", "ci-bot", "release pricing service patch", ["service:pricing"], [], "version bump"),
        ("commit", "asoto", "docs: describe on-call rota", [], ["docs/oncall.md"], "+Rota changes on Mondays."),
    ]
    for offset, item in zip(range(5, len(days) - 18, 6), p.rng.sample(items, len(items))):
        kind, author, summary, assets, files, diff = item
        p.change(days[offset], p.rng.randint(9, 18), kind, author, summary, assets, files, diff)


def _code(p: Plan, root: Path) -> None:
    files = {
        "pipelines/runner.py": "BACKOFF_S = 60\nSCHEDULE = 'daily; tier sync on Mondays data'\n"
                               "# Runs sql/<pipeline>.sql with @run_date as the batch principal.\n",
        "config/alerting.yaml": "channel: '#data-oncall'\n",
        "config/surge.yaml": "caps:\n  default: 1.8\n",
        "config/ingest_payments.yaml": "columns:\n  amount_local: %s\n" % ("STRING" if p.comma_from else "FLOAT64"),
        "config/fx.yaml": "provider: fx-provider\nendpoint: /v2/rates\ntarget: usd_per_unit\n",
        **{f"sql/{n}.sql": _render(n, "= @run_date", new=n == "build_driver_payouts" and p.tier_inner_from is not None) + ";\n"
           for n in SQL},
        **p.files,
    }
    for name, text in files.items():
        path = root / "code" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _signal(con, p: Plan, now: str) -> dict:
    spec = p.signal
    values = dict(con.execute(spec["sql"]).fetchall())
    observed = values[p.last]
    if "lag" in spec:  # naive comparison, as a simplistic alert would do
        expected = values[p.last - timedelta(spec["lag"])]
    else:
        expected = sum(values[p.last - timedelta(7 * k)] for k in range(1, 5)) / 4
    return dict(id=p.hexid("sig"), detected_at=now, asset=spec["asset"], metric=spec["metric"],
                observed=round(float(observed), 4), expected=round(float(expected), 4),
                description=spec["text"].format(day=p.last))


def _jsonl(path: Path, rows: list, key: str) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in sorted(rows, key=lambda r: r[key])), encoding="utf-8")


def build(scenario_id: str, out: Path, seed: int, now: str, fault) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    last = date.fromisoformat(now[:10]) - timedelta(1)
    days = [last - timedelta(i) for i in range(HISTORY_DAYS - 1, -1, -1)]
    p = Plan(rng=random.Random(f"{scenario_id}:{seed}"), last=last)
    fault(p)
    _background_changes(p, days)
    db = out / "warehouse.duckdb"
    db.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp, duckdb.connect(str(db)) as con:
        con.execute("SET threads = 1")
        _raw(con, p, days, Path(tmp))
        _transform(con, p, days)
        runs, logs = _runs(con, p, days)
        signal = _signal(con, p, now)
    api = _telemetry(p, days, logs)
    _code(p, out)
    _jsonl(out / "logs.jsonl", logs, "timestamp")
    _jsonl(out / "pipeline_runs.jsonl", runs, "started_at")
    _jsonl(out / "changes.jsonl", p.changes, "timestamp")
    _jsonl(out / "api_status.jsonl", api, "timestamp")
    truth = {"scenario_id": scenario_id, "status": None, "category": None, "where": None,
             "root_change_id": None, "explanation": None, **p.truth, "signal": signal}
    (out / "ground_truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")
    config = {"mode": "local", "now": now, "local": {"world_dir": "."}, "llm": {"provider": "gemini", "model": ""}}
    path = out / "config.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path
