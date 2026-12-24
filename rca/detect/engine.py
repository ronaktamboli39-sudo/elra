from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median

from rca.connectors.base import parse_time
from rca.contracts import Signal

from .stats import expected_and_scale

log = logging.getLogger("rca.detect")

DEFAULTS = {"history_days": 42, "recent_days": 3, "min_history": 7, "z": 5.0, "volume_change": 0.3,
            "null_jump": 0.05, "duplicate_rate": 0.02, "distribution_change": 0.3, "min_errors": 5,
            "min_api_failures": 3,
            "aggregate_rows": 50, "metric_z": 3.5, "metric_change": 0.2, "segment_z": 4.0, "segment_change": 0.4}


@dataclass
class Anomaly:
    asset: str
    metric: str
    observed: float | None
    expected: float | None
    text: str
    severity: float  # 0..1
    when: str
    business: bool = False  # a metric in a summary table: the headline symptom


class _Tools:
    def __init__(self, connectors):
        self.by_name = {t.name: c for c in connectors for t in c.tools()}
        self.ok = self.failed = 0

    def __call__(self, tool: str, **args):
        connector = self.by_name.get(tool)
        if connector is None:
            return None
        result = connector.call(tool, args)
        if result.ok:
            self.ok += 1
            return result.data
        self.failed += 1
        log.warning("detection: %s failed: %s", tool, result.error)
        return None


def _severity(base: float, strength: float) -> float:
    return round(base * (0.6 + 0.4 * max(0.0, min(1.0, strength))), 3)


def _volume(asset, rows, today, cfg):
    """rows: {day: row_count} for days that have data."""
    if not rows:
        return []
    end = today - timedelta(days=1)
    start = min(rows)
    series = {start + timedelta(i): rows.get(start + timedelta(i), 0) for i in range((end - start).days + 1)}
    recent = [end - timedelta(i) for i in range(cfg["recent_days"])]
    history = {d: v for d, v in series.items() if d < min(recent)}
    if len(history) < cfg["min_history"]:
        return []
    last_data = max((d for d in rows if d < today), default=None)
    missing, worst = [], None
    for d in sorted(recent):
        value = series[d]
        exp, scale = expected_and_scale(history, d, 1.0)
        scale = max(scale, exp ** 0.5, 0.05 * exp)
        z = (value - exp) / scale
        change = abs(value - exp) / max(exp, 1)
        if abs(z) >= cfg["z"] and change >= cfg["volume_change"] and abs(value - exp) >= 5:
            if value == 0 and (last_data is None or d > last_data):
                missing.append(d)
            if worst is None or change > worst[0]:
                worst = (change, d, value, exp)
    if missing and missing[-1] == end and today not in rows:
        since = f"since {last_data}" if last_data else "in the window"
        age = (today - last_data).days if last_data else len(series)
        return [Anomaly(asset, "freshness", float(age), 1.0, f"{asset} has no new data {since}",
                        _severity(0.9, age / 3), str(missing[0]))]
    if worst:
        change, d, value, exp = worst
        word = "dropped" if value < exp else "spiked"
        return [Anomaly(asset, "row_count", float(value), float(exp),
                        f"{asset} row count {word} to {value} (expected about {exp:.0f}) on {d}",
                        _severity(0.8, change), str(d))]
    return []


def _quality(asset, buckets, today, cfg):
    days = {d: b for d, b in buckets.items() if d < today and b["row_count"] >= 10}
    recent = [today - timedelta(i) for i in range(1, cfg["recent_days"] + 1)]
    # today's partial data is fine for rates, though not for volume
    if today in buckets and buckets[today]["row_count"] >= 10:
        days[today] = buckets[today]
        recent.append(today)
    history = {d: b for d, b in days.items() if d < today - timedelta(cfg["recent_days"])}
    current = {d: days[d] for d in recent if d in days}
    if len(history) < cfg["min_history"] or not current:
        return []
    out: dict[str, Anomaly] = {}

    def keep(metric, value, exp, text, base, strength, d):
        item = Anomaly(asset, metric, float(value), float(exp), f"{text} on {d}", _severity(base, strength), str(d))
        if metric not in out or item.severity > out[metric].severity:
            out[metric] = item

    def dup_rate(b):
        return b["duplicate_rows"] / b["row_count"]

    base_dups = [dup_rate(b) for b in history.values()]
    for d, b in current.items():
        rate, typical = dup_rate(b), median(base_dups)
        if rate > max(typical + cfg["duplicate_rate"], 1.5 * max(base_dups)):
            keep("duplicate_rows", rate, typical, f"{asset} has {rate:.1%} fully duplicated rows", 0.85, rate * 5, d)

    columns = set().union(*(b["columns"] for b in history.values()))
    for col in sorted(columns):
        hist = {d: (b["columns"][col], b["row_count"]) for d, b in history.items() if col in b["columns"]}
        if len(hist) < cfg["min_history"]:
            continue
        null_rates = [s["nulls"] / n for s, n in hist.values()]
        base_null = median(null_rates)
        key_rates = [s["duplicates"] / max(n - s["nulls"], 1) for s, n in hist.values() if s.get("duplicates") is not None]
        filled = median((n - s["nulls"]) / n for s, n in hist.values())
        unique_key = filled >= 0.5 and len(key_rates) == len(hist) and median(key_rates) <= 0.01 and max(key_rates) <= 0.02
        means, lows, highs = {}, {}, {}
        for d, (s, n) in hist.items():
            if s.get("sum") is not None and n > s["nulls"]:
                means[d] = float(s["sum"]) / (n - s["nulls"])
                lows[d], highs[d] = float(s["min"]), float(s["max"])
        order = sorted(means)
        sequential = len(order) > 2 and sum(lows[b] > highs[a] for a, b in zip(order, order[1:])) >= 0.8 * (len(order) - 1)

        for d, b in current.items():
            s, n = b["columns"].get(col), b["row_count"]
            if s is None:
                continue
            rate = s["nulls"] / n
            noise = (max(base_null * (1 - base_null), 0.01) / n) ** 0.5
            if rate - base_null > max(cfg["null_jump"], cfg["z"] * noise, 1.5 * (max(null_rates) - base_null)):
                keep(f"null_rate:{col}", rate, base_null,
                     f"{asset}.{col} null rate rose to {rate:.1%} from {base_null:.1%}", 0.85, rate - base_null, d)
            if unique_key and s.get("duplicates") is not None:
                key_rate = s["duplicates"] / max(n - s["nulls"], 1)
                if key_rate > max(0.05, 2 * max(key_rates)):
                    keep(f"duplicates:{col}", key_rate, median(key_rates),
                         f"{asset}.{col}, normally unique, has {key_rate:.1%} duplicates", 0.8, key_rate * 3, d)
            if means and not sequential and s.get("sum") is not None and n > s["nulls"]:
                mean = float(s["sum"]) / (n - s["nulls"])
                exp, scale = expected_and_scale(means, d, 0.0)
                scale = max(scale, 0.03 * abs(exp), 1e-9)
                change = abs(mean - exp) / max(abs(exp), 1e-9)
                if abs(mean - exp) / scale >= cfg["z"] and change >= cfg["distribution_change"]:
                    keep(f"mean:{col}", mean, exp, f"{asset}.{col} mean moved to {mean:.4g} from about {exp:.4g}",
                         0.75, change, d)
                if float(s["min"]) < 0 <= min(lows.values()):
                    keep(f"min:{col}", s["min"], min(lows.values()),
                         f"{asset}.{col} has negative values for the first time", 0.75, 0.5, d)
    return list(out.values())


_NAME = re.compile(r"^[A-Za-z_]\w*$")


def _shift(asset, metric, series, today, cfg, z_min, change_min):
    """Flag the largest recent move of a daily total away from its same-weekday baseline."""
    recent = [today - timedelta(i) for i in range(1, cfg["recent_days"] + 1)]
    history = {d: v for d, v in series.items() if d < min(recent)}
    if len(history) < cfg["min_history"]:
        return []
    worst = None
    for d in recent:
        if d not in series:
            continue
        exp, scale = expected_and_scale(history, d, 0.0)
        scale = max(scale, 0.05 * abs(exp), 1e-9)
        if all(v == int(v) for v in history.values()):  # counts: allow Poisson noise
            scale = max(scale, abs(exp) ** 0.5)
        change = abs(series[d] - exp) / max(abs(exp), 1e-9)
        if abs(series[d] - exp) / scale >= z_min and change >= change_min and (worst is None or change > worst[0]):
            worst = (change, d, series[d], exp)
    if not worst:
        return []
    change, d, value, exp = worst
    word = "dropped" if value < exp else "rose"
    return [Anomaly(asset, metric, float(value), float(exp),
                    f"{asset} {metric} {word} to {value:.6g} (expected about {exp:.6g}) on {d}",
                    _severity(0.85, change), str(d), True)]


def _metrics(asset, profile, tools, today, cfg):
    """Totals and per-segment totals for summary tables, which have too few rows for row-level checks."""
    buckets = {date.fromisoformat(b["period"]): b for b in profile["buckets"]}
    done = {d: b for d, b in buckets.items() if d < today}
    if len(done) < cfg["min_history"] or median(b["row_count"] for b in done.values()) >= cfg["aggregate_rows"]:
        return []
    out = []
    columns = sorted(set().union(*(b["columns"] for b in done.values())))
    numeric = [c for c in columns if any(b["columns"].get(c, {}).get("sum") is not None for b in done.values())
               and not c.lower().endswith("id")]
    for col in numeric:
        series = {d: float(b["columns"][col]["sum"]) for d, b in done.items()
                  if b["columns"].get(col, {}).get("sum") is not None}
        out += _shift(asset, col, series, today, cfg, cfg["metric_z"], cfg["metric_change"])

    name, clock = asset.removeprefix("table:"), profile["time_column"]
    schema = tools("get_schema", asset=asset) or {"columns": []}
    for segment in (c["name"] for c in schema["columns"] if c["type"].upper() in ("VARCHAR", "STRING")):
        distinct = max((b["columns"].get(segment, {}).get("distinct") or 0) for b in done.values())
        parts = [*name.split("."), clock, segment]
        if segment == clock or not 2 <= distinct <= 8 or not all(map(_NAME.match, parts)):
            continue
        days = min(cfg["history_days"], 190 // distinct)
        for col in (c for c in numeric if _NAME.match(c)):
            data = tools("run_query", limit=200, sql=(
                f"SELECT CAST({clock} AS DATE) AS d, {segment} AS s, SUM({col}) AS v FROM {name} "
                f"WHERE CAST({clock} AS DATE) >= DATE '{today - timedelta(days)}' "
                f"AND CAST({clock} AS DATE) < DATE '{today}' GROUP BY 1, 2"))
            if not data or data["truncated"]:
                continue
            groups: dict = {}
            for r in data["rows"]:
                if r["s"] is not None and r["v"] is not None:
                    groups.setdefault(r["s"], {})[date.fromisoformat(str(r["d"])[:10])] = float(r["v"])
            for value, series in sorted(groups.items()):
                out += _shift(asset, f"{col}[{segment}={value}]", series, today, cfg,
                              cfg["segment_z"], cfg["segment_change"])
    return out


def _runs(runs, now, cfg):
    by_pipeline: dict = {}
    for r in runs:
        by_pipeline.setdefault(r["pipeline"], []).append(r)
    out = []
    for name, items in by_pipeline.items():
        items.sort(key=lambda r: parse_time(r["started_at"]))
        asset = f"pipeline:{name}"
        finished = [r for r in items if r["status"] in ("success", "failed")]
        last = finished[-1] if finished else None
        if last and last["status"] == "failed" and now - parse_time(last["started_at"]) <= timedelta(hours=48):
            streak = next((i for i, r in enumerate(reversed(finished)) if r["status"] != "failed"), len(finished))
            out.append(Anomaly(asset, "run_status", float(streak), 0.0,
                               f"{asset} latest run {last['run_id']} failed: {str(last.get('error'))[:200]}",
                               _severity(0.95, streak / 3), last["started_at"]))
        durations = [(parse_time(r["ended_at"]) - parse_time(r["started_at"])).total_seconds()
                     for r in finished if r.get("ended_at")]
        if items[-1]["status"] == "running" and durations:
            age = (now - parse_time(items[-1]["started_at"])).total_seconds()
            limit = max(3 * median(durations), 3600)
            if age > limit:
                out.append(Anomaly(asset, "run_duration", age, median(durations),
                                   f"{asset} run {items[-1]['run_id']} appears stuck", _severity(0.8, age / limit / 3),
                                   items[-1]["started_at"]))
        good = [r for r in finished if r["status"] == "success" and r.get("rows_written") is not None]
        if len(good) > 5 and now - parse_time(good[-1]["started_at"]) <= timedelta(hours=48):
            latest, when = good[-1]["rows_written"], parse_time(good[-1]["started_at"]).date()
            history = {}
            for r in good[:-1]:
                history[parse_time(r["started_at"]).date()] = r["rows_written"]
            if len(history) >= 5:
                exp, scale = expected_and_scale(history, when, 1.0)
                scale = max(scale, abs(exp) ** 0.5, 0.05 * abs(exp))
                if exp > 0 and latest < 0.5 * exp and (exp - latest) / scale >= cfg["z"]:
                    out.append(Anomaly(asset, "rows_written", float(latest), float(exp),
                                       f"{asset} succeeded but wrote {latest} rows (usually about {exp:.0f})",
                                       _severity(0.85, 1 - latest / exp), good[-1]["started_at"]))
    return out


def _errors(data, cfg, now):
    counts: dict = {}
    for c in data["counts"]:
        counts.setdefault(c["service"], {})[c["window"]] = c["count"]
    out, n = [], data["full_windows"]
    for service, by_window in counts.items():
        current = by_window.get(0, 0)
        history = [by_window.get(w, 0) for w in range(1, n)]
        typical = median(history) if len(history) >= 3 else 0
        scale = max(1.4826 * median(abs(v - typical) for v in history) if history else 0, typical ** 0.5, 1)
        if current >= cfg["min_errors"] and current > max(3 * typical, typical + cfg["z"] * scale):
            out.append(Anomaly(f"service:{service}", "error_count", float(current), float(typical),
                               f"service:{service} logged {current} errors in 24h (usually {typical:g})",
                               _severity(0.7, current / (current + 10 * typical + 10)), now.isoformat()))
    return out


def _api(data, cfg, now):
    grouped: dict = {}
    for s in data["summary"]:
        grouped.setdefault((s["service"], s["endpoint"]), {})[s["window"]] = s
    out = []
    for (service, endpoint), windows in grouped.items():
        cur = windows.get(0)
        if not cur:
            continue
        rate = cur["failures"] / cur["total"]
        past = [w for k, w in windows.items() if k > 0]
        base = sum(w["failures"] for w in past) / max(sum(w["total"] for w in past), 1)
        sustained = cur["failures"] >= cfg["min_api_failures"] and rate >= 0.2 and rate > base + 0.15
        if sustained or (cur["probe"] and cur["failures"] == cur["total"]):
            out.append(Anomaly(f"service:{service}", f"api_failure_rate:{endpoint}", round(rate, 3), round(base, 3),
                               f"service:{service} {endpoint} failing {rate:.0%} of calls", _severity(0.8, rate),
                               now.isoformat()))
    return out


def _schema(changes):
    pattern = re.compile(r"(?i)\b(drop(ped)?|rename[sd]?|remove[sd]?|alter\s+column|type\s+change[d]?|delete[sd]?)\b")
    return [Anomaly(asset, "schema_change", None, None,
                    f"{asset} schema changed: {c.get('summary', '')[:200]}", 0.6, c["timestamp"])
            for c in changes if pattern.search(f"{c.get('summary', '')} {c.get('diff', '')}")
            for asset in (c.get("assets") or ["unknown"])]


def _group(anomalies, edges):
    """Cluster anomalies whose assets are at most two lineage hops apart."""
    near: dict = {}
    parents: dict = {}
    for e in edges:
        near.setdefault(e["from"], set()).add(e["to"])
        near.setdefault(e["to"], set()).add(e["from"])
        parents.setdefault(e["to"], set()).add(e["from"])
    assets = {a.asset for a in anomalies}
    root = {a: a for a in assets}

    def find(a):
        while root[a] != a:
            a = root[a]
        return a

    for a in sorted(assets):
        one = near.get(a, set())
        reach = one.union(*(near.get(n, set()) for n in one))
        for other in reach & assets:
            root[find(other)] = find(a)
    groups: dict = {}
    for item in anomalies:
        groups.setdefault(find(item.asset), []).append(item)

    def depth_among(asset):
        seen, todo = set(), [asset]
        while todo:
            for p in parents.get(todo.pop(), ()):
                if p not in seen:
                    seen.add(p)
                    todo.append(p)
        return len((seen & assets) - {asset})

    ranked = []
    for items in groups.values():
        items.sort(key=lambda a: (-a.severity, a.asset, a.metric))
        headline = [a for a in items if a.business]
        if headline:  # report what the business sees; the agent traces it upstream
            primary = min(headline, key=lambda a: ("[" in a.metric, -a.severity, a.asset, a.metric))
        else:
            strong = [a for a in items if a.severity >= 0.8 * items[0].severity]
            primary = min(strong, key=lambda a: (depth_among(a.asset), -a.severity, a.asset, a.metric))
        ranked.append((items[0].severity, primary, [a for a in items if a is not primary]))
    ranked.sort(key=lambda g: (-g[0], g[1].asset))
    return ranked


def detect(connectors, config: dict) -> list[Signal]:
    cfg = {**DEFAULTS, **(config.get("detect") or {})}
    now = parse_time(config.get("now"))
    today = now.date()
    tools = _Tools(connectors)
    found: list[Anomaly] = []

    def guarded(label, fn):
        try:  # one odd source must not hide the others
            found.extend(fn())
        except Exception as err:
            log.warning("detection check %s failed: %s", label, type(err).__name__)

    for table in (tools("list_tables") or {}).get("tables", []):
        profile = tools("table_profile", asset=table["asset"], days=cfg["history_days"])
        if not profile or not profile.get("time_column"):
            continue

        def table_checks(profile=profile, asset=table["asset"]):
            buckets = {date.fromisoformat(b["period"]): b for b in profile["buckets"]}
            rows = {d: b["row_count"] for d, b in buckets.items()}
            return (_volume(asset, rows, today, cfg) + _quality(asset, buckets, today, cfg)
                    + _metrics(asset, profile, tools, today, cfg))

        guarded(table["asset"], table_checks)

    runs = tools("pipeline_runs", since_hours=24 * 30, limit=5000)
    if runs:
        guarded("runs", lambda: _runs(runs["runs"], now, cfg))
    logs = tools("search_logs", severity="ERROR", since_hours=24 * 14, limit=1)
    if logs:
        guarded("logs", lambda: _errors(logs, cfg, now))
    api = tools("api_status", since_hours=24 * 7)
    if api:
        guarded("api", lambda: _api(api, cfg, now))
    changes = tools("list_changes", since_hours=72, type="schema")
    if changes:
        def schema_checks():
            full = [tools("get_diff", change_id=c["change_id"]) or c for c in changes["changes"][:20]]
            return _schema(full)
        guarded("schema", schema_checks)

    if tools.failed and not tools.ok:
        raise RuntimeError("detection could not read any source; this is not a healthy result")

    lineage = tools("get_lineage") or {"edges": []}
    signals = []
    for severity, primary, related in _group(found, lineage["edges"]):
        text = f"[severity {severity:.2f}] {primary.text}"
        if related:
            text += ". Related: " + "; ".join(a.text for a in related[:6])
        digest = hashlib.sha1(f"{primary.asset}|{primary.metric}|{primary.when}".encode()).hexdigest()[:10]
        signals.append(Signal(id=f"sig-{digest}", detected_at=now, asset=primary.asset, metric=primary.metric,
                              observed=primary.observed, expected=primary.expected, description=text))
    return signals
