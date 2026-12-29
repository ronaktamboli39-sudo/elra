"""One derived check over the read-only tools: is data being lost or emptied upstream?

A job can succeed and still drop rows, so run status alone proves nothing.
"""
from __future__ import annotations

from datetime import date, timedelta
from statistics import median

from rca.contracts import ToolResult, ToolSpec
from rca.detect.engine import DEFAULTS, _metrics

_RECENT_DAYS = 4


class HealthConnector:
    name = "health"

    def __init__(self, connectors: list):
        self.by_tool = {t.name: c for c in connectors for t in c.tools()}

    def tools(self):
        return [ToolSpec(name="upstream_health",
                         description="Row loss per job and rises in empty values, upstream of an asset. "
                                     "Findings must be explained before concluding there is no incident.",
                         parameters={"type": "object", "properties": {"asset": {"type": "string"}}})]

    def _get(self, tool, **args):
        result = self.by_tool[tool].call(tool, args)
        return result.data if result.ok else {}

    def call(self, tool, args):
        try:
            asset = (args or {}).get("asset")
            asset = asset if asset and asset != "unknown" else None
            lineage = self._get("get_lineage", **({"asset": asset} if asset else {}))
            upstream = set(lineage.get("upstream") or []) | ({asset} if asset else set())
            findings = self._row_loss(upstream) + self._nulls(upstream)
            shifts = self._shifts(upstream)
        except Exception as exc:  # a connector never raises
            return ToolResult(ok=False, summary="health check failed", error=str(exc)[:300])
        summary = ("UPSTREAM ANOMALIES: " + "; ".join(f["finding"] for f in findings[:6])
                   if findings else "no row loss or rise in empty values found upstream")
        if shifts:  # measured movements, including per segment; not faults by themselves
            summary += ". Measured shifts: " + "; ".join(shifts[:6])
        return ToolResult(ok=True, summary=summary[:1500], data={"findings": findings, "shifts": shifts[:20]})

    def _shifts(self, upstream):
        def run(tool, **args):
            return self._get(tool, **args)

        out = []
        for table in sorted(a for a in upstream if a.startswith("table:"))[:10]:
            profile = self._get("table_profile", asset=table, days=42)
            if profile.get("buckets") and profile.get("time_column"):
                today = date.fromisoformat(str(max(b["period"] for b in profile["buckets"]))[:10]) + timedelta(1)
                out += [a.text for a in _metrics(table, profile, run, today, DEFAULTS)]
        return out

    def _row_loss(self, upstream):
        runs = self._get("pipeline_runs", since_hours=24 * 45, limit=5000).get("runs") or []
        series: dict[str, dict[str, list]] = {}
        for r in runs:
            name = r.get("pipeline")
            if not r.get("rows_read") or r.get("rows_written") is None:
                continue
            if upstream and f"pipeline:{name}" not in upstream and not upstream & set(r.get("outputs") or []):
                continue
            series.setdefault(name, {}).setdefault(str(r["started_at"])[:10], []).append(
                r["rows_written"] / r["rows_read"])
        out = []
        for name, days in sorted(series.items()):
            ordered = sorted(days)
            old, new = ordered[:-_RECENT_DAYS], ordered[-_RECENT_DAYS:]
            if len(old) < 5:
                continue
            usual = median(median(days[d]) for d in old)
            low = [d for d in new if median(days[d]) < 0.9 * usual]
            if usual >= 0.5 and low:  # only jobs that normally keep most rows
                worst = min(median(days[d]) for d in low)
                out.append({"asset": f"pipeline:{name}", "since": low[0],
                            "finding": f"job {name} keeps {worst:.0%} of rows (usually {usual:.0%}) since {low[0]}"})
        return out

    def _nulls(self, upstream):
        tables = sorted((a for a in upstream if a.startswith("table:")),
                        key=lambda a: (not a.startswith("table:raw."), a))[:8]
        out = []
        for table in tables:
            buckets = self._get("table_profile", asset=table, days=30).get("buckets") or []
            buckets = sorted((b for b in buckets if b.get("row_count", 0) >= 20), key=lambda b: b["period"])
            if len(buckets) < _RECENT_DAYS + 5:
                continue
            old, new = buckets[:-_RECENT_DAYS], buckets[-_RECENT_DAYS:]
            for column in sorted(new[-1].get("columns", {})):
                def share(b, column=column):
                    return (b["columns"].get(column, {}).get("nulls") or 0) / b["row_count"]

                usual = median(share(b) for b in old)
                high = [b for b in new if share(b) - usual >= 0.08]
                if high:
                    worst = max(share(b) for b in high)
                    since = str(high[0]["period"])[:10]
                    out.append({"asset": table, "since": since, "finding":
                                f"{table}.{column} empty in {worst:.0%} of rows (usually {usual:.0%}) since {since}"})
        return out
