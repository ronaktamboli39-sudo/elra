"""One compact generator: repo history + synthetic sources + real SQL transforms."""
from __future__ import annotations

import csv
import difflib
import hashlib
import json
import random
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path

import duckdb
import yaml

from rca.contracts import Signal

from .codebase import FILES, PIPELINES, SQL_FILE, TABLE_DDL

HISTORY_DAYS = 60
BASE_ORDERS = 390
WEEKDAY = [0.95, 0.92, 0.95, 1.00, 1.08, 1.45, 1.40]  # Mon..Sun
CHANNELS = {"organic": (0.35, 0.030), "paid_social": (0.30, 0.022), "email": (0.15, 0.045), "direct": (0.20, 0.038)}
COUNTRIES = [("US", "USD", 0.40), ("DE", "EUR", 0.20), ("GB", "GBP", 0.25), ("JP", "JPY", 0.15)]
FX = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "JPY": 0.0067}  # USD per unit
CATEGORIES = {"electronics": (100, 220, 0.25), "home": (25, 60, 0.30), "apparel": (20, 50, 0.30), "beauty": (15, 35, 0.15)}


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def sql_ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S")


def at(d: date, hhmm: str) -> datetime:
    h, m = hhmm.split(":")
    return datetime.combine(d, time(int(h), int(m)))


class World:
    """State that a scenario function may modify before the simulation runs."""

    def __init__(self, scenario_id: str, today: date, seed: int):
        digest = hashlib.sha256(f"{scenario_id}:{seed}".encode()).hexdigest()
        self.rng = random.Random(int(digest[:16], 16))
        self.scenario_id = scenario_id
        self.today = today
        self.now = at(today, "09:00")
        self.days = [today - timedelta(days=n) for n in range(HISTORY_DAYS, 0, -1)]
        self.edits: dict[str, list[tuple[datetime, str, str]]] = {}
        self.changes: list[dict] = []
        self.logs: list[dict] = []
        self.runs: list[dict] = []
        self.api: list[dict] = []
        # non-code faults
        self.fail_runs: dict[tuple[str, date], str] = {}
        self.slow_ingest_day: date | None = None
        self.duplicate_payments_from: date | None = None
        self.fx_provider_v5_from: date | None = None
        self.country_drop: tuple[str, date, float] | None = None
        self.source_counts: dict[date, tuple[int, int, int]] = {}
        self.restarts = [at(date(2026, 1, 20), "00:05"), at(date(2026, 2, 3), "00:05"), at(date(2026, 2, 17), "00:05")]

    def day(self, offset: int) -> date:
        return self.today + timedelta(days=offset)

    # ---------- repository ----------
    def file_at(self, path: str, ts: datetime) -> str:
        text = FILES[path]
        for when, old, new in sorted(self.edits.get(path, []), key=lambda e: e[0]):
            if when <= ts:
                if old not in text:
                    raise ValueError(f"edit does not apply to {path}: {old!r}")
                text = text.replace(old, new, 1)
        return text

    def yaml_at(self, path: str, ts: datetime):
        return yaml.safe_load(self.file_at(path, ts))

    def commit(self, when: datetime, type_: str, author: str, summary: str, assets: list[str],
               edits: list[tuple[str, str, str]]) -> str:
        change_id = f"chg_{self.rng.getrandbits(32):08x}"
        for path, old, new in edits:
            self.edits.setdefault(path, []).append((when, old, new))
        self.changes.append({"change_id": change_id, "timestamp": when, "type": type_, "author": author,
                             "summary": summary, "assets": assets, "_edits": edits})
        return change_id

    def change_records(self) -> list[dict]:
        out = []
        for c in sorted(self.changes, key=lambda c: c["timestamp"]):
            diff, files = [], []
            for path in dict.fromkeys(e[0] for e in c["_edits"]):
                before = self.file_at(path, c["timestamp"] - timedelta(seconds=1))
                after = self.file_at(path, c["timestamp"])
                files.append(path)
                diff += difflib.unified_diff(before.splitlines(), after.splitlines(),
                                             f"a/{path}", f"b/{path}", lineterm="", n=2)
            out.append({"change_id": c["change_id"], "timestamp": iso(c["timestamp"]), "type": c["type"],
                        "author": c["author"], "summary": c["summary"], "assets": c["assets"],
                        "files": files, "diff": "\n".join(diff)})
        return out

    def log(self, ts: datetime, severity: str, service: str, message: str, **fields):
        self.logs.append({"timestamp": ts, "severity": severity, "service": service,
                          "message": message, "fields": fields})


def background(w: World):
    """Harmless history present in every world, some of it close to the incident."""
    d = w.day
    items = [
        (d(-52), "commit", "lena", "docs: note owner of the batch", [], "README.md",
         "Owner: data-platform team.", "Owner: data-platform team.\nOn-call rotation: weekly."),
        (d(-41), "config", "omar", "dashboard refresh interval", [], "dashboards/exec_overview.json",
         '"refresh_minutes": 60', '"refresh_minutes": 30'),
        (d(-30), "commit", "priya", "bump requests", ["pipeline:ingest_orders"], "requirements.txt",
         "requests==2.32.3", "requests==2.32.4"),
        (d(-21), "iam", "secops-bot", "grant analysts job runner", [], "infra/iam_bindings.yaml",
         "      - roles/bigquery.dataViewer", "      - roles/bigquery.dataViewer\n      - roles/bigquery.jobUser"),
        (d(-13), "deploy", "ci", "release 1.14.1", [], "deploy/release.yaml", "version: 1.14.0", "version: 1.14.1"),
        (d(-6), "commit", "lena", "dashboard: add AOV panel", [], "dashboards/exec_overview.json",
         '"conversion"]', '"conversion", "aov"]'),
        (d(-3), "config", "priya", "increase source request timeout", ["pipeline:ingest_orders"],
         "config/ingest_orders.yaml", "request_timeout_s: 60", "request_timeout_s: 90"),
        (d(-1), "commit", "omar", "docs: link runbook", [], "README.md",
         "Daily batch:", "Runbook: see team wiki.\nDaily batch:"),
    ]
    for day, type_, author, summary, assets, path, old, new in items:
        when = at(day, "10:00") + timedelta(minutes=w.rng.randrange(0, 420))
        w.commit(when, type_, author, summary, assets, [(path, old, new)])


# ---------------------------------------------------------------- source data
def deck(rng, counts: dict):
    """Endless draw in fixed proportions (shuffled blocks), so daily mix stays realistic, not wild."""
    block = [value for value, n in counts.items() for _ in range(n)]
    while True:
        rng.shuffle(block)
        yield from list(block)


def generate_sources(w: World) -> dict[str, list[list]]:
    rng = w.rng
    products = []
    for cat, (lo, hi, _) in CATEGORIES.items():
        for i in range(40):
            products.append({"id": f"P-{cat[:3].upper()}-{i:03d}", "cat": cat, "price": round(rng.uniform(lo, hi), 2)})
    by_cat = {c: [p for p in products if p["cat"] == c] for c in CATEGORIES}
    categories = deck(rng, {c: round(v[2] * 20) for c, v in CATEGORIES.items()})
    countries = deck(rng, {(c, cur): round(share * 20) for c, cur, share in COUNTRIES})
    line_counts, quantities = deck(rng, {1: 6, 2: 3, 3: 1}), deck(rng, {1: 17, 2: 3})
    statuses = deck(rng, {"completed": 31, "shipped": 15, "cancelled": 4})
    t = {k: [] for k in ("orders", "order_items", "payments", "fx_rates", "web_sessions", "products")}
    seq = 0

    def noise(sd=0.025):
        return 1 + max(-2 * sd, min(2 * sd, rng.gauss(0, sd)))

    for ds in w.days:
        load_day = ds + timedelta(days=1)
        day_start = at(ds, "00:00")
        multipliers = w.yaml_at("catalog/price_list.yaml", day_start)
        campaigns = {c["channel"]: c for c in w.yaml_at("marketing/campaigns.yaml", day_start)["campaigns"]}
        total = BASE_ORDERS * WEEKDAY[ds.weekday()] * noise()

        for cur, rate in FX.items():
            value = rate * noise(0.002) if cur != "USD" else 1.0
            if w.fx_provider_v5_from and ds >= w.fx_provider_v5_from and cur != "USD":
                value = 1 / value
            if ("ingest_fx_rates", ds) not in w.fail_runs:
                t["fx_rates"].append([ds, cur, round(value, 6), sql_ts(at(load_day, "00:16"))])

        planned: list[str] = []
        for channel, (share, conv) in CHANNELS.items():
            factor = 1.0
            campaign = campaigns.get(channel)
            if campaign and ds > campaign["end_date"]:
                factor = 0.5 if (ds - campaign["end_date"]).days == 1 else 0.12
            planned += [channel] * round(total * share * factor * noise())
            sessions = round(total * share * factor / conv * noise())
            t["web_sessions"].append([ds, channel, sessions, sql_ts(at(load_day, "00:31"))])

        # order timestamps: a light night, a busy day and evening
        stamps = sorted(day_start + timedelta(seconds=int(rng.triangular(0, 86100, 55000))) for _ in planned)
        rng.shuffle(planned)
        cap = w.yaml_at("config/ingest_orders.yaml", at(load_day, "01:00"))["max_rows_per_run"]
        kept = 0
        for index, (order_ts, channel) in enumerate(zip(stamps, planned)):
            country, currency = next(countries)
            platform = "mobile" if rng.random() < 0.40 else "web"
            status = next(statuses)
            if w.country_drop and country == w.country_drop[0] and ds >= w.country_drop[1]:
                if rng.random() > w.country_drop[2]:
                    continue
            seq += 1
            order_id = f"O{seq:07d}"
            lines, total_local = [], 0.0
            for line in range(1, next(line_counts) + 1):
                p = rng.choice(by_cat[next(categories)])
                qty = next(quantities)
                unit = round(p["price"] * multipliers[f"{p['cat']}_multiplier"] / FX[currency], 2)
                total_local += qty * unit
                lines.append([order_id, line, p["id"], qty, unit, currency])
            total_local = round(total_local, 2)

            # payments are sent by the gateway independently of the order extract
            if status != "cancelled":
                paid_at = min(order_ts + timedelta(seconds=rng.randrange(30, 240)), at(ds, "23:59"))
                pay_status = "captured" if rng.random() < 0.985 else "failed"
                row = [f"PAY{seq:07d}", order_id, sql_ts(paid_at), rng.choice(["card", "wallet", "bank"]),
                       total_local, currency, pay_status, sql_ts(at(load_day, "01:16"))]
                if ("ingest_payments", ds) not in w.fail_runs:
                    t["payments"].append(row)
                    if w.duplicate_payments_from and ds >= w.duplicate_payments_from and rng.random() < 0.22:
                        t["payments"].append(row[:-1] + [sql_ts(at(load_day, "01:17"))])

            if index >= cap or ("ingest_orders", ds) in w.fail_runs:
                continue
            kept += 1
            loaded = at(load_day, "01:04")
            if ds == w.slow_ingest_day and rng.random() > 0.18:
                loaded = at(load_day, "05:37")
            currency_col, new_col = currency, ""
            if platform == "mobile" and '"currency_code"' in w.file_at("services/mobile_checkout/serializer.py", order_ts):
                currency_col, new_col = "", currency
            t["orders"].append([order_id, f"C{rng.randrange(1, 6000):05d}", sql_ts(order_ts), status, currency_col,
                                country, channel, platform, total_local, sql_ts(loaded), new_col])
            t["order_items"] += lines
        w.source_counts[ds] = (len(planned), kept, cap)

    final = w.yaml_at("catalog/price_list.yaml", w.now)
    edits = w.edits.get("catalog/price_list.yaml", [])
    updated = {c: edits[-1][0] for c in CATEGORIES if final[f"{c}_multiplier"] != 1.0} if edits else {}
    for p in products:
        t["products"].append([p["id"], p["cat"], round(p["price"] * final[f"{p['cat']}_multiplier"], 2),
                              sql_ts(updated.get(p["cat"], at(w.days[0], "00:20")))])
    return t


def load_raw(con, w: World, tables: dict):
    order_cols = {"order_id": "VARCHAR", "customer_id": "VARCHAR", "order_ts": "TIMESTAMP", "status": "VARCHAR",
                  "currency": "VARCHAR", "country": "VARCHAR", "channel": "VARCHAR", "platform": "VARCHAR",
                  "total_amount": "DOUBLE", "ingested_at": "TIMESTAMP", "currency_code": "VARCHAR"}
    specs = {
        "orders": order_cols,
        "order_items": {"order_id": "VARCHAR", "line_no": "INTEGER", "product_id": "VARCHAR", "quantity": "INTEGER",
                        "unit_price": "DOUBLE", "currency": "VARCHAR"},
        "payments": {"payment_id": "VARCHAR", "order_id": "VARCHAR", "paid_at": "TIMESTAMP", "method": "VARCHAR",
                     "amount": "DOUBLE", "currency": "VARCHAR", "status": "VARCHAR", "ingested_at": "TIMESTAMP"},
        "fx_rates": {"rate_date": "DATE", "currency": "VARCHAR", "rate_to_usd": "DOUBLE", "ingested_at": "TIMESTAMP"},
        "web_sessions": {"session_date": "DATE", "channel": "VARCHAR", "sessions": "BIGINT", "ingested_at": "TIMESTAMP"},
        "products": {"product_id": "VARCHAR", "category": "VARCHAR", "list_price_usd": "DOUBLE", "updated_at": "TIMESTAMP"},
    }
    with tempfile.TemporaryDirectory() as tmp:
        for name, cols in specs.items():
            path = Path(tmp) / f"{name}.csv"
            with path.open("w", newline="") as fh:
                csv.writer(fh).writerows(tables[name])
            spec = ", ".join(f"'{k}': '{v}'" for k, v in cols.items())
            con.execute(f"CREATE TABLE raw.{name} AS SELECT * FROM read_csv('{path.as_posix()}', "
                        f"header=false, delim=',', quote='\"', columns={{{spec}}})")
    if "currency_code" not in w.file_at("db/orders_schema.sql", w.now):
        con.execute("ALTER TABLE raw.orders DROP COLUMN currency_code")


# ---------------------------------------------------------------- pipeline runs
def count(con, sql: str) -> int:
    return con.execute(sql).fetchone()[0]


def run_pipelines(w: World, con):
    rng = w.rng
    flaky = {(w.days[9], "build_category_sales"), (w.days[27], "ingest_fx_rates"), (w.days[rng.randrange(30, 45)], "ingest_web_sessions")}
    by_day = {"ingest_fx_rates": ("raw.fx_rates", "rate_date"),
              "ingest_web_sessions": ("raw.web_sessions", "session_date"),
              "ingest_orders": ("raw.orders", "CAST(order_ts AS DATE)"),
              "ingest_payments": ("raw.payments", "CAST(paid_at AS DATE)")}

    for ds in w.days:
        run_day = ds + timedelta(days=1)
        for name, hhmm, inputs, outputs in PIPELINES:
            start = at(run_day, hhmm) + timedelta(seconds=rng.randrange(0, 50))
            end = start + timedelta(seconds=rng.randrange(40, 280))
            error = w.fail_runs.get((name, ds))
            rows_read = rows_written = 0

            if name == "ingest_payments":
                token_time = max([r for r in w.restarts if r <= start], default=at(w.days[0], "00:00"))
                binding = [b for b in w.yaml_at("infra/iam_bindings.yaml", token_time)["bindings"]
                           if "ingest-payments" in b["member"]][0]
                if "roles/secretmanager.secretAccessor" not in binding["roles"]:
                    error = ("403 PERMISSION_DENIED: secretmanager.versions.access denied on "
                             "projects/shop-data/secrets/payment-gateway-key")
                    con.execute(f"DELETE FROM raw.payments WHERE CAST(paid_at AS DATE) = DATE '{ds}'")

            if name in SQL_FILE:
                table = outputs[0].split(":")[1]
                column = "session_date" if table.endswith("funnel") else "payment_date" if table == "staging.payments" else "order_date"
                if not error:
                    sql = w.file_at(SQL_FILE[name], start).replace("{{ ds }}", str(ds)).replace("{{ run_ts }}", sql_ts(start))
                    con.execute(sql)
                    rows_written = count(con, f"SELECT COUNT(*) FROM {table} WHERE {column} = DATE '{ds}'")
                    visible = f"AND ingested_at <= TIMESTAMP '{sql_ts(start)}'"
                    read_sql = {
                        "transform_staging_orders": f"SELECT COUNT(*) FROM raw.orders WHERE CAST(order_ts AS DATE)=DATE '{ds}' {visible}",
                        "transform_staging_order_items": f"SELECT COUNT(*) FROM raw.order_items JOIN raw.orders o USING(order_id) WHERE CAST(o.order_ts AS DATE)=DATE '{ds}' {visible}",
                        "transform_staging_payments": f"SELECT COUNT(*) FROM raw.payments WHERE CAST(paid_at AS DATE)=DATE '{ds}' {visible}",
                        "build_category_sales": f"SELECT COUNT(*) FROM staging.order_items WHERE order_date=DATE '{ds}'",
                    }.get(name, f"SELECT COUNT(*) FROM staging.orders WHERE order_date=DATE '{ds}'")
                    rows_read = count(con, read_sql)
            elif name == "ingest_products":
                rows_read = rows_written = count(con, "SELECT COUNT(*) FROM raw.products")
            elif not error:
                table, column = by_day[name]
                rows_written = rows_read = count(con, f"SELECT COUNT(*) FROM {table} WHERE {column} = DATE '{ds}'")

            if name == "ingest_orders":
                available, _, cap = w.source_counts[ds]
                if not error:
                    rows_read = available if available > cap else rows_written
                w.log(start + timedelta(seconds=20), "INFO", name, "source fetch complete",
                      available=rows_read, fetched=rows_written, limit=cap)
                if rows_read > rows_written:
                    w.log(start + timedelta(seconds=21), "WARNING", name, "page cap reached",
                          limit=cap, remaining=rows_read - rows_written)
                if ds == w.slow_ingest_day:
                    end = at(run_day, "05:39")
                    for i in range(14):
                        w.log(start + timedelta(minutes=3 + i * 19), "WARNING", name, "upload part retry",
                              target="object-storage", status_code=503, attempt=i + 1)
            if name == "ingest_fx_rates" and not error:
                v5 = w.fx_provider_v5_from and ds >= w.fx_provider_v5_from
                w.log(start + timedelta(seconds=9), "INFO", name, "rates received", source="fx-provider",
                      api_version="5" if v5 else "4", base="USD", currencies=len(FX))

            run = {"run_id": f"run_{rng.getrandbits(40):010x}", "pipeline": name, "status": "success",
                   "started_at": start, "ended_at": end, "rows_read": rows_read, "rows_written": rows_written,
                   "error": None, "inputs": inputs, "outputs": outputs, "_ds": ds}
            w.log(start, "INFO", name, "run started", run_id=run["run_id"], data_date=str(ds))
            if (ds, name) in flaky and not error:
                failed = dict(run, run_id=f"run_{rng.getrandbits(40):010x}", status="failed", rows_read=0,
                              rows_written=0, error="ConnectionResetError: connection reset by peer",
                              ended_at=start + timedelta(seconds=15))
                w.runs.append(failed)
                w.log(failed["ended_at"], "ERROR", name, "run failed", run_id=failed["run_id"], error=failed["error"])
                run["started_at"] = start + timedelta(seconds=60)
                run["ended_at"] = end + timedelta(seconds=60)
            if error:
                run.update(status="failed", rows_read=0, rows_written=0, error=error,
                           ended_at=start + timedelta(seconds=12))
                w.log(run["ended_at"], "ERROR", name, "run failed", run_id=run["run_id"], error=error)
            else:
                w.log(run["ended_at"], "INFO", name, "run finished", run_id=run["run_id"],
                      rows_read=rows_read, rows_written=rows_written)
            w.runs.append(run)


def telemetry(w: World):
    """Operational noise: worker restarts, sporadic warnings, API probes."""
    rng = w.rng
    for r in w.restarts:
        w.log(r, "INFO", "batch-worker", "worker restarted", reason="scheduled node maintenance")
    noise = [("warehouse-api", "slow query", {"duration_ms": 31000}), ("fx-provider", "rate limited, retrying", {"status_code": 429}),
             ("shop-api", "connection reset, retrying", {"attempt": 1}), ("web-analytics", "report sampling applied", {"sample_rate": 0.9})]
    for ds in w.days + [w.today]:
        for _ in range(rng.randrange(0, 4)):
            service, message, fields = rng.choice(noise)
            ts = at(ds, "00:00") + timedelta(seconds=rng.randrange(0, 86400))
            if ts < w.now:
                w.log(ts, "WARNING", service, message, **fields)
    probes = [("shop-api", "GET /v1/orders", 180), ("payment-gateway", "GET /v1/transactions", 240),
              ("fx-provider", "GET /v1/rates", 120), ("web-analytics", "GET /v1/report", 300),
              ("object-storage", "PUT /upload", 90), ("warehouse-api", "POST /query", 800)]
    ts = at(w.days[0], "00:00")
    outage = None
    if w.slow_ingest_day:
        outage = (at(w.slow_ingest_day + timedelta(days=1), "00:45"), at(w.slow_ingest_day + timedelta(days=1), "05:30"))
    while ts < w.now:
        in_outage = outage and outage[0] <= ts <= outage[1]
        if ts.minute == 0 or in_outage:
            for service, endpoint, latency in probes:
                status, ms = 200, int(latency * rng.uniform(0.7, 1.4))
                if rng.random() < 0.002:
                    status = 500
                if in_outage and service == "object-storage":
                    status, ms = rng.choice([503, 503, 503, 200]), rng.randrange(9000, 30000)
                w.api.append({"timestamp": ts, "service": service, "endpoint": endpoint,
                              "status_code": status, "latency_ms": ms})
        ts += timedelta(minutes=15)


# ---------------------------------------------------------------- signal + output
def make_signal(w: World, con, spec: dict) -> Signal:
    ds, kind = spec["date"], spec["kind"]

    def value(d: date) -> float:
        if kind == "paid_ratio":
            sql = "SELECT paid_ratio FROM analytics.payment_reconciliation WHERE order_date=?"
        elif kind == "orders":
            sql = "SELECT SUM(orders) FROM analytics.daily_revenue WHERE order_date=?"
        else:
            sql = "SELECT SUM(revenue_usd) FROM analytics.daily_revenue WHERE order_date=?"
            if spec.get("country"):
                sql += f" AND country='{spec['country']}'"
        row = con.execute(sql, [d]).fetchone()
        return float(row[0] or 0) if row else 0.0

    if spec.get("baseline") == "trailing_3d":
        history, label = [value(ds - timedelta(days=i)) for i in (1, 2, 3)], "trailing 3-day average"
    else:
        history, label = [value(ds - timedelta(days=7 * i)) for i in (1, 2, 3, 4)], "same-weekday average"
    observed, expected = round(value(ds), 4), round(sum(history) / len(history), 4)
    table = "analytics.payment_reconciliation" if kind == "paid_ratio" else "analytics.daily_revenue"
    metric = kind + (f"[country={spec['country']}]" if spec.get("country") else "")
    direction = "above" if observed > expected else "below"
    return Signal(
        id="sig-" + hashlib.sha256(f"{observed}|{expected}|{ds}".encode()).hexdigest()[:10],
        detected_at=iso(w.now - timedelta(minutes=30)), asset=f"table:{table}", metric=metric,
        observed=observed, expected=expected,
        description=f"{metric} in {table} for {ds} is {observed:g}, {direction} the {label} of {expected:g}.")


def write_jsonl(path: Path, rows: list[dict]):
    with path.open("w", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def build(scenario_id: str, scenario, out_dir: Path, seed: int = 0) -> Path:
    today, fault = scenario
    w = World(scenario_id, today, seed)
    background(w)
    truth = fault(w)
    out_dir.mkdir(parents=True, exist_ok=True)
    db = out_dir / "warehouse.duckdb"
    for stale in (db, out_dir / "warehouse.duckdb.wal"):
        stale.unlink(missing_ok=True)

    tables = generate_sources(w)
    con = duckdb.connect(str(db))
    try:
        con.execute("SET threads=1")
        con.execute(TABLE_DDL)
        load_raw(con, w, tables)
        run_pipelines(w, con)
        telemetry(w)
        signal = make_signal(w, con, truth["signal"])
        con.execute("CHECKPOINT")
    finally:
        con.close()

    root = truth.get("root")
    if isinstance(root, tuple):  # (pipeline, data date) -> run id
        root = next(r["run_id"] for r in w.runs if (r["pipeline"], r["_ds"]) == root and r["status"] == "failed")

    write_jsonl(out_dir / "changes.jsonl", w.change_records())
    write_jsonl(out_dir / "logs.jsonl", [dict(x, timestamp=iso(x["timestamp"])) for x in
                                         sorted(w.logs, key=lambda x: x["timestamp"]) if x["timestamp"] < w.now])
    write_jsonl(out_dir / "pipeline_runs.jsonl", [
        {k: (iso(v) if isinstance(v, datetime) else v) for k, v in r.items() if k != "_ds"}
        for r in sorted(w.runs, key=lambda r: r["started_at"])])
    write_jsonl(out_dir / "api_status.jsonl", [dict(x, timestamp=iso(x["timestamp"])) for x in w.api])
    for rel in FILES:
        path = out_dir / "code" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(w.file_at(rel, w.now), newline="\n", encoding="utf-8")

    (out_dir / "ground_truth.json").write_text(json.dumps({
        "scenario_id": scenario_id, "status": truth["status"], "category": truth["category"],
        "where": truth["where"], "root_change_id": root, "explanation": truth["explanation"],
        "signal": signal.model_dump(mode="json")}, indent=2) + "\n", encoding="utf-8")
    config = out_dir / "config.yaml"
    config.write_text(f'mode: local\nnow: "{iso(w.now)}"\nlocal: {{world_dir: "."}}\n'
                      'llm: {provider: gemini, model: ""}\n', encoding="utf-8")
    return config
