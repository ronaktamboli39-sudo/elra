"""Twelve small fault functions. Ids are neutral so they reveal nothing to the agent."""
from __future__ import annotations

from datetime import date

from .world import World, at


def truth(status, category, where, explanation, signal, root=None):
    return {"status": status, "category": category, "where": where, "explanation": explanation,
            "signal": signal, "root": root}


def revenue(day, **extra):
    return {"kind": "revenue_usd", "date": day, **extra}


def duplicate_payments(w: World):
    w.duplicate_payments_from = w.day(-3)
    w.commit(at(w.day(-4), "15:10"), "commit", "omar", "tidy header of payments transform",
             ["table:staging.payments"],
             [("sql/staging_payments.sql", "INSERT INTO staging.payments", "-- captured payments only\nINSERT INTO staging.payments")])
    return truth("diagnosed", "data_quality", "table:raw.payments",
                 f"raw.payments contains duplicated payment_id rows for data dates from {w.day(-3)}, "
                 "which inflates paid_usd in the reconciliation.",
                 {"kind": "paid_ratio", "date": w.day(-1)})


def source_column_rename(w: World):
    change = w.commit(
        at(w.day(-4), "16:20"), "schema", "mobile-team", "align order payload naming with public API v2",
        ["table:raw.orders"],
        [("db/orders_schema.sql", "  ingested_at TIMESTAMP\n", "  ingested_at TIMESTAMP,\n  currency_code VARCHAR\n"),
         ("services/mobile_checkout/serializer.py", '"currency": order.currency,', '"currency_code": order.currency,')])
    return truth("diagnosed", "schema_change", "table:raw.orders",
                 "Mobile checkout began writing currency_code instead of currency; the FX inner join in "
                 "staging_orders drops those rows.", revenue(w.day(-1)), change)


def status_filter(w: World):
    change = w.commit(
        at(w.day(-3), "14:20"), "commit", "priya", "cleanup: make order status filter explicit",
        ["table:staging.orders", "pipeline:transform_staging_orders"],
        [("sql/staging_orders.sql", "AND o.status <> 'cancelled'", "AND o.status = 'completed'")])
    w.commit(at(w.day(-3), "17:05"), "deploy", "ci", "release 1.14.2", [],
             [("deploy/release.yaml", "version: 1.14.1", "version: 1.14.2")])
    return truth("diagnosed", "code_change", "table:staging.orders",
                 "The status filter in staging_orders.sql now keeps only completed orders and drops shipped ones.",
                 revenue(w.day(-1)), change)


def batch_cap(w: World):
    change = w.commit(
        at(w.day(-6), "11:30"), "config", "omar", "tune ingest batch sizing for worker memory",
        ["pipeline:ingest_orders"], [("config/ingest_orders.yaml", "max_rows_per_run: 5000", "max_rows_per_run: 455")])
    return truth("diagnosed", "config_change", "pipeline:ingest_orders",
                 "max_rows_per_run was lowered to 455; it only bites when weekend volume exceeds it, "
                 "so ingest_orders truncated the weekend extracts.", {"kind": "orders", "date": w.day(-1)}, change)


def transform_failure(w: World):
    ds = w.day(-1)
    w.fail_runs[("transform_staging_orders", ds)] = (
        "TransactionException: could not serialize access to staging.orders due to concurrent update")
    w.commit(at(w.day(-2), "13:00"), "commit", "lena", "comment daily revenue model", ["table:analytics.daily_revenue"],
             [("sql/daily_revenue.sql", "INSERT INTO analytics.daily_revenue", "-- one row per day and country\nINSERT INTO analytics.daily_revenue")])
    return truth("diagnosed", "pipeline_failure", "pipeline:transform_staging_orders",
                 f"The transform_staging_orders run for {ds} failed; downstream builds ran on an empty partition.",
                 revenue(ds), ("transform_staging_orders", ds))


def storage_outage(w: World):
    ds = w.day(-1)
    w.slow_ingest_day = ds
    w.commit(at(w.day(-2), "15:40"), "commit", "lena", "comment daily revenue model", ["table:analytics.daily_revenue"],
             [("sql/daily_revenue.sql", "INSERT INTO analytics.daily_revenue", "-- one row per day and country\nINSERT INTO analytics.daily_revenue")])
    return truth("diagnosed", "infrastructure", "service:object-storage",
                 "Object storage returned 503 overnight; ingest_orders finished at 05:39, after the 02:00 "
                 f"transform had already processed only part of {ds}.", revenue(ds))


def revoked_secret_access(w: World):
    change = w.commit(
        at(w.day(-5), "11:00"), "iam", "secops-bot", "access review: prune bindings",
        ["pipeline:ingest_payments"],
        [("infra/iam_bindings.yaml",
          "ingest-payments@shop-data.iam\n    roles:\n      - roles/bigquery.dataEditor\n      - roles/secretmanager.secretAccessor\n",
          "ingest-payments@shop-data.iam\n    roles:\n      - roles/bigquery.dataEditor\n")])
    w.restarts.append(at(w.day(-2), "00:05"))  # cached credentials are dropped here
    return truth("diagnosed", "permission_auth", "pipeline:ingest_payments",
                 "secretAccessor was removed from the ingest-payments service account; after the worker restart "
                 "dropped its cached key, ingest_payments failed with 403.",
                 {"kind": "paid_ratio", "date": w.day(-1)}, change)


def provider_quote_direction(w: World):
    w.fx_provider_v5_from = w.day(-2)
    return truth("diagnosed", "upstream_source", "service:fx-provider",
                 "fx-provider moved to api_version 5 and now returns units per USD instead of USD per unit, "
                 "inflating JPY amounts and deflating EUR/GBP.", revenue(w.day(-1)))


def campaign_end(w: World):
    change = w.commit(
        at(w.day(-6), "09:30"), "config", "marketing-ops", "media plan: flight schedule update", ["table:raw.web_sessions"],
        [("marketing/campaigns.yaml", "start_date: 2026-01-05\n    end_date: 2026-04-30",
          f"start_date: 2026-01-05\n    end_date: {w.day(-6)}")])
    return truth("diagnosed", "business_change", "table:raw.web_sessions",
                 "The paid-social campaign ended, so paid_social sessions and orders fell while conversion and "
                 "pipeline fidelity stayed normal.", revenue(w.day(-1)), change)


def normal_monday(w: World):
    w.commit(at(w.day(-2), "12:00"), "commit", "priya", "comment funnel model", ["table:analytics.channel_funnel"],
             [("sql/channel_funnel.sql", "INSERT INTO analytics.channel_funnel", "-- sessions to orders\nINSERT INTO analytics.channel_funnel")])
    return truth("no_incident", "unknown", "unknown",
                 "Monday revenue is normal for a Monday; it only looks low against the weekend.",
                 revenue(w.day(-1), baseline="trailing_3d"))


def unexplained_country_drop(w: World):
    w.country_drop = ("GB", w.day(-3), 0.25)
    return truth("inconclusive", "unknown", "table:raw.orders",
                 "GB orders fell at source while sessions, pipelines, code and services show nothing. Storefront "
                 "and checkout telemetry is not available, so the cause cannot be determined.",
                 revenue(w.day(-1), country="GB"))


def price_cut_among_commits(w: World):
    change = w.commit(
        at(w.day(-5), "17:00"), "config", "catalog-team", "catalog: Q2 assortment refresh", ["table:raw.products"],
        [("catalog/price_list.yaml", "electronics_multiplier: 1.00", "electronics_multiplier: 0.65")])
    # red herrings: all behaviour-preserving
    w.commit(at(w.day(-2), "16:00"), "commit", "priya", "refactor currency conversion join in orders transform",
             ["table:staging.orders"],
             [("sql/staging_orders.sql", "ON f.currency = o.currency AND f.rate_date = CAST(o.order_ts AS DATE)",
               "ON f.rate_date = CAST(o.order_ts AS DATE) AND f.currency = o.currency")])
    w.commit(at(w.day(-2), "16:30"), "commit", "omar", "revenue rounding cleanup", ["table:analytics.daily_revenue"],
             [("sql/daily_revenue.sql", "ROUND(SUM(amount_usd), 2)", "ROUND(SUM(amount_usd), 2)::DOUBLE")])
    w.commit(at(w.day(-2), "18:00"), "deploy", "ci", "release 1.15.0", ["pipeline:transform_staging_orders"],
             [("deploy/release.yaml", "version: 1.14.1", "version: 1.15.0")])
    w.commit(at(w.day(-1), "08:00"), "config", "omar", "raise ingest batch ceiling", ["pipeline:ingest_orders"],
             [("config/ingest_orders.yaml", "max_rows_per_run: 5000", "max_rows_per_run: 8000")])
    return truth("diagnosed", "business_change", "table:raw.products",
                 "The catalog team cut electronics prices by 35%; order counts are unchanged and the recent "
                 "code changes do not alter results.", revenue(w.day(-1)), change)


# id -> (date of "now", fault). 2026-03-09 is a Monday.
SCENARIOS = {
    "d_01": (date(2026, 3, 11), duplicate_payments),
    "d_02": (date(2026, 3, 11), source_column_rename),
    "d_03": (date(2026, 3, 11), status_filter),
    "d_04": (date(2026, 3, 9), batch_cap),
    "d_05": (date(2026, 3, 11), transform_failure),
    "d_06": (date(2026, 3, 12), storage_outage),
    "d_07": (date(2026, 3, 11), revoked_secret_access),
    "d_08": (date(2026, 3, 11), provider_quote_direction),
    "d_09": (date(2026, 3, 11), campaign_end),
    "d_10": (date(2026, 3, 10), normal_monday),
    "d_11": (date(2026, 3, 11), unexplained_country_drop),
    "d_12": (date(2026, 3, 11), price_cut_among_commits),
}
