"""One small fault function per scenario. Ids are deliberately meaningless."""
from __future__ import annotations

from datetime import timedelta

from .world import CITIES, Plan


def _days(n: int) -> timedelta:
    return timedelta(days=n)


def kestrel(p: Plan) -> None:
    """Row-level security silently hides EU riders from the batch account."""
    d = p.last - _days(p.rng.randint(1, 3))
    p.riders_filtered_from = d
    ddl = ("CREATE ROW ACCESS POLICY rider_residency_eu ON raw.riders\n"
           "  GRANT TO ('group:eu-privacy@rideco.example')\n  FILTER USING (region = 'EU');\n"
           "CREATE ROW ACCESS POLICY rider_general ON raw.riders\n"
           "  GRANT TO ('group:analysts@rideco.example', 'serviceAccount:etl-batch@rideco.iam.gserviceaccount.com')\n"
           "  FILTER USING (region != 'EU');\n")
    p.files["policies/riders.sql"] = ddl
    root = p.change(d, 17, "iam", "mbaran", "data residency: access policies for rider records",
                    ["table:raw.riders"], ["policies/riders.sql"], "".join(f"+{x}\n" for x in ddl.splitlines()))
    p.change(d, 14, "deploy", "ci-bot", "release ingest-trips 2.8.1", ["pipeline:ingest_trips"], [], "image: ingest-trips:2.8.0 -> 2.8.1")
    p.change(d - _days(1), 10, "config", "asoto", "surge: raise cap in Santiago", ["service:pricing"],
             ["config/surge.yaml"], "-  santiago: 1.8\n+  santiago: 2.0")
    p.files["config/surge.yaml"] = "caps:\n  default: 1.8\n  santiago: 2.0\n"
    p.truth = dict(status="diagnosed", category="permission_auth", where="table:raw.riders", root_change_id=root,
                   explanation="A row access policy stops etl-batch from reading EU riders. The inner join in "
                               "build_trips_enriched then drops all EU trips; jobs still succeed.")
    p.signal = dict(asset="table:analytics.city_daily", metric="gross_usd",
                    sql="SELECT metric_date, SUM(gross_usd) FROM analytics.city_daily GROUP BY 1",
                    text="Total gross bookings for {day} are far from the same-weekday average.")


def heron(p: Plan) -> None:
    """FX provider silently switches one currency to a per-100-units quote."""
    currency = p.rng.choice(["JPY", "CLP", "KES"])
    d = p.last - _days(p.rng.randint(1, 3))
    p.fx_scale = (currency, d, 100.0)
    p.root_run = ("ingest_fx_rates", d)
    p.change(d - _days(1), 16, "commit", "lchen", "payouts: round amounts to cents",
             ["pipeline:build_driver_payouts"], ["sql/build_driver_payouts.sql"],
             "-  SUM(e.fare_usd * CASE WHEN t.tier = 'gold' THEN 0.80 ELSE 0.75 END) AS payout_usd\n+  ROUND(SUM(e.fare_usd * CASE WHEN t.tier = 'gold' THEN 0.80 ELSE 0.75 END), 2) AS payout_usd")
    p.change(d, 9, "deploy", "ci-bot", "release driver-app 5.12.0", ["service:driver-app"], [], "version: 5.11.3 -> 5.12.0")
    p.truth = dict(status="diagnosed", category="upstream_source", where="table:raw.fx_rates",
                   explanation=f"From rate_date {d} the FX provider returned {currency} per 100 units, so "
                               f"usd_per_unit is 100x too high and flows into fares, payments and payouts.")
    p.signal = dict(asset="table:analytics.driver_payouts", metric="payout_usd",
                    sql="SELECT metric_date, SUM(payout_usd) FROM analytics.driver_payouts GROUP BY 1",
                    text="Total driver payouts computed for {day} are far from the same-weekday average.")


def plover(p: Plan) -> None:
    """A join change that only bites once many drivers have no tier yet (delayed effect)."""
    d = p.last - _days(p.rng.randint(11, 15))
    p.tier_inner_from = d
    cities = sorted(p.rng.sample([c.id for c in CITIES], 2))
    p.recruits = (p.last - _days(2), cities)
    root = p.change(d, 15, "commit", "rdiaz", "payouts: simplify tier lookup",
                    ["pipeline:build_driver_payouts"], ["sql/build_driver_payouts.sql"],
                    "-  COALESCE(t.tier, 'standard') AS tier,\n+  t.tier AS tier,\n"
                    "-LEFT JOIN raw.driver_tiers t\n+JOIN raw.driver_tiers t")
    names = ", ".join(c.name for c in CITIES if c.id in cities)
    p.change(p.last - _days(3), 12, "config", "growth-bot", f"referral bonus on for {names}",
             ["service:driver-onboarding"], ["config/referrals.yaml"], f"+enabled_cities: {cities}")
    p.files["config/referrals.yaml"] = f"enabled_cities: {cities}\nbonus_usd: 40\n"
    p.change(p.last - _days(1), 11, "commit", "lchen", "city_daily: tidy column order comment",
             ["pipeline:build_city_daily"], ["sql/build_city_daily.sql"], "+-- columns follow the dashboard order")
    p.truth = dict(status="diagnosed", category="code_change", where="pipeline:build_driver_payouts",
                   root_change_id=root,
                   explanation="An inner join replaced LEFT JOIN + default tier, so drivers without a tier row are "
                               "left out of payouts. It became large when newly recruited drivers started driving "
                               "before the weekly tier sync.")
    p.signal = dict(asset="table:analytics.driver_payouts", metric="paid_trip_coverage",
                    sql="SELECT c.metric_date, p.n / c.n FROM "
                        "(SELECT metric_date, SUM(completed_trips) n FROM analytics.city_daily GROUP BY 1) c JOIN "
                        "(SELECT metric_date, SUM(trips) n FROM analytics.driver_payouts GROUP BY 1) p USING (metric_date)",
                    text="Share of completed trips present in driver payouts for {day} is low; drivers report missing earnings.")


def osprey(p: Plan) -> None:
    """Amount column widened to text; comma decimals then become NULL."""
    d = p.last - _days(p.rng.randint(2, 4))
    p.comma_from = d
    root = p.change(d, 0, "schema", "kwrona", "payments ingest: keep gateway amount field as delivered",
                    ["table:raw.payments"], ["config/ingest_payments.yaml"],
                    "-  amount_local: FLOAT64\n+  amount_local: STRING\n"
                    "ALTER TABLE raw.payments ALTER COLUMN amount_local SET DATA TYPE STRING;")
    p.flaky.append(("ingest_fx_rates", d))
    p.change(d - _days(1), 13, "commit", "lchen", "city_daily: tidy column order comment",
             ["pipeline:build_city_daily"], ["sql/build_city_daily.sql"], "+-- columns follow the dashboard order")
    p.truth = dict(status="diagnosed", category="schema_change", where="table:raw.payments", root_change_id=root,
                   explanation="raw.payments.amount_local became STRING; paynova amounts arrive with a decimal "
                               "comma and TRY_CAST in build_payments_clean turns them into NULL.")
    p.signal = dict(asset="table:analytics.city_daily", metric="collected_usd",
                    sql="SELECT metric_date, SUM(collected_usd) FROM analytics.city_daily GROUP BY 1",
                    text="Total collected payments for {day} are far from the same-weekday average.")


def curlew(p: Plan) -> None:
    """Healthy: an ordinary Saturday peak, plus harmless noise."""
    p.change(p.last - _days(1), 16, "commit", "lchen", "payouts: round amounts to cents",
             ["pipeline:build_driver_payouts"], ["sql/build_driver_payouts.sql"],
             "-  SUM(e.fare_usd * CASE WHEN t.tier = 'gold' THEN 0.80 ELSE 0.75 END) AS payout_usd\n+  ROUND(SUM(e.fare_usd * CASE WHEN t.tier = 'gold' THEN 0.80 ELSE 0.75 END), 2) AS payout_usd")
    p.flaky.append(("ingest_payments", p.last))
    p.truth = dict(status="no_incident", category="unknown", where="unknown",
                   explanation="Normal weekly seasonality: Saturdays are always well above Thursdays.")
    p.signal = dict(asset="table:analytics.city_daily", metric="completed_trips", lag=2,
                    sql="SELECT metric_date, SUM(completed_trips) FROM analytics.city_daily GROUP BY 1",
                    text="Completed trips on {day} are much higher than two days earlier.")


def siskin(p: Plan) -> None:
    """Missing evidence: one city loses driver matches and nothing recorded explains it."""
    city = p.rng.choice(CITIES)
    d = p.last - _days(1)
    p.no_driver = (d, city.id)
    p.matcher_logs_until = p.last - _days(6)
    other = p.rng.choice([c for c in CITIES if c.id != city.id])
    p.change(d - _days(1), 10, "config", "asoto", f"surge: raise cap in {other.name}", ["service:pricing"],
             ["config/surge.yaml"], f"-  {other.name.lower()}: 1.8\n+  {other.name.lower()}: 2.0")
    p.files["config/surge.yaml"] = f"caps:\n  default: 1.8\n  {other.name.lower()}: 2.0\n"
    p.change(d, 8, "deploy", "ci-bot", "release rider-api 3.40.0", ["service:rider-api"], [], "version: 3.39.2 -> 3.40.0")
    p.truth = dict(status="inconclusive", category="unknown", where="unknown",
                   explanation=f"no_driver outcomes rose only in {city.name}. Matcher logs stopped before the onset "
                               "and driver availability is not collected, so the cause cannot be determined.")
    p.signal = dict(asset="table:analytics.city_daily", metric="completion_rate",
                    sql=f"SELECT metric_date, completion_rate FROM analytics.city_daily WHERE city_id = {city.id}",
                    text=f"Completion rate in {city.name} (city_id={city.id}) dropped on {{day}}.")


SCENARIOS = {
    "h_kestrel": ("2026-02-20T09:00:00Z", kestrel),
    "h_heron": ("2026-03-05T09:00:00Z", heron),
    "h_plover": ("2026-02-13T09:00:00Z", plover),  # Friday: last tier sync was Monday
    "h_osprey": ("2026-04-09T09:00:00Z", osprey),
    "h_curlew": ("2026-03-15T08:00:00Z", curlew),  # last data day is a Saturday
    "h_siskin": ("2026-01-28T09:00:00Z", siskin),
}
