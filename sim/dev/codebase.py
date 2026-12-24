"""The simulated shop's repository (initial state) and pipeline definitions.

The generator executes these files: SQL is run as written and the YAML/JSON settings
drive ingestion, so a change to a file really changes the data.
"""

# name, start time (UTC), inputs, outputs
PIPELINES = [
    ("ingest_fx_rates", "00:15", ["service:fx-provider"], ["table:raw.fx_rates"]),
    ("ingest_products", "00:20", ["service:shop-api"], ["table:raw.products"]),
    ("ingest_web_sessions", "00:30", ["service:web-analytics"], ["table:raw.web_sessions"]),
    ("ingest_orders", "01:00", ["service:shop-api"], ["table:raw.orders", "table:raw.order_items"]),
    ("ingest_payments", "01:15", ["service:payment-gateway"], ["table:raw.payments"]),
    ("transform_staging_orders", "02:00", ["table:raw.orders", "table:raw.fx_rates"], ["table:staging.orders"]),
    ("transform_staging_order_items", "02:10", ["table:raw.order_items", "table:staging.orders", "table:raw.fx_rates"], ["table:staging.order_items"]),
    ("transform_staging_payments", "02:15", ["table:raw.payments", "table:raw.fx_rates"], ["table:staging.payments"]),
    ("build_daily_revenue", "03:00", ["table:staging.orders"], ["table:analytics.daily_revenue"]),
    ("build_category_sales", "03:05", ["table:staging.order_items", "table:raw.products"], ["table:analytics.category_sales"]),
    ("build_payment_reconciliation", "03:10", ["table:staging.orders", "table:staging.payments"], ["table:analytics.payment_reconciliation"]),
    ("build_channel_funnel", "03:15", ["table:staging.orders", "table:raw.web_sessions"], ["table:analytics.channel_funnel"]),
]

SQL_FILE = {
    "transform_staging_orders": "sql/staging_orders.sql",
    "transform_staging_order_items": "sql/staging_order_items.sql",
    "transform_staging_payments": "sql/staging_payments.sql",
    "build_daily_revenue": "sql/daily_revenue.sql",
    "build_category_sales": "sql/category_sales.sql",
    "build_payment_reconciliation": "sql/payment_reconciliation.sql",
    "build_channel_funnel": "sql/channel_funnel.sql",
}

TABLE_DDL = """
CREATE SCHEMA raw; CREATE SCHEMA staging; CREATE SCHEMA analytics;
CREATE TABLE staging.orders(order_id VARCHAR, customer_id VARCHAR, order_ts TIMESTAMP, order_date DATE,
  country VARCHAR, channel VARCHAR, platform VARCHAR, status VARCHAR, amount_usd DOUBLE);
CREATE TABLE staging.order_items(order_id VARCHAR, order_date DATE, product_id VARCHAR, quantity INTEGER, amount_usd DOUBLE);
CREATE TABLE staging.payments(payment_id VARCHAR, order_id VARCHAR, payment_date DATE, method VARCHAR, amount_usd DOUBLE);
CREATE TABLE analytics.daily_revenue(order_date DATE, country VARCHAR, orders BIGINT, revenue_usd DOUBLE);
CREATE TABLE analytics.category_sales(order_date DATE, category VARCHAR, units BIGINT, revenue_usd DOUBLE);
CREATE TABLE analytics.payment_reconciliation(order_date DATE, orders BIGINT, ordered_usd DOUBLE, paid_usd DOUBLE, unpaid_orders BIGINT, paid_ratio DOUBLE);
CREATE TABLE analytics.channel_funnel(session_date DATE, channel VARCHAR, sessions BIGINT, orders BIGINT, conversion DOUBLE);
"""

FILES = {
"sql/staging_orders.sql": """-- Daily incremental load of staging.orders (amounts converted to USD).
INSERT INTO staging.orders
SELECT o.order_id, o.customer_id, o.order_ts, CAST(o.order_ts AS DATE) AS order_date,
       o.country, o.channel, o.platform, o.status,
       ROUND(o.total_amount * f.rate_to_usd, 2) AS amount_usd
FROM raw.orders o
JOIN raw.fx_rates f
  ON f.currency = o.currency AND f.rate_date = CAST(o.order_ts AS DATE)
WHERE CAST(o.order_ts AS DATE) = DATE '{{ ds }}'
  AND o.ingested_at <= TIMESTAMP '{{ run_ts }}'
  AND o.status <> 'cancelled'
ORDER BY o.order_id;
""",
"sql/staging_order_items.sql": """INSERT INTO staging.order_items
SELECT i.order_id, o.order_date, i.product_id, i.quantity,
       ROUND(i.quantity * i.unit_price * f.rate_to_usd, 2) AS amount_usd
FROM raw.order_items i
JOIN staging.orders o ON o.order_id = i.order_id
JOIN raw.fx_rates f ON f.currency = i.currency AND f.rate_date = o.order_date
WHERE o.order_date = DATE '{{ ds }}'
ORDER BY i.order_id, i.line_no;
""",
"sql/staging_payments.sql": """INSERT INTO staging.payments
SELECT p.payment_id, p.order_id, CAST(p.paid_at AS DATE) AS payment_date, p.method,
       ROUND(p.amount * f.rate_to_usd, 2) AS amount_usd
FROM raw.payments p
JOIN raw.fx_rates f
  ON f.currency = p.currency AND f.rate_date = CAST(p.paid_at AS DATE)
WHERE CAST(p.paid_at AS DATE) = DATE '{{ ds }}'
  AND p.ingested_at <= TIMESTAMP '{{ run_ts }}'
  AND p.status = 'captured'
ORDER BY p.payment_id;
""",
"sql/daily_revenue.sql": """INSERT INTO analytics.daily_revenue
SELECT order_date, country, COUNT(*) AS orders, ROUND(SUM(amount_usd), 2) AS revenue_usd
FROM staging.orders
WHERE order_date = DATE '{{ ds }}'
GROUP BY order_date, country
ORDER BY order_date, country;
""",
"sql/category_sales.sql": """INSERT INTO analytics.category_sales
SELECT i.order_date, p.category, SUM(i.quantity) AS units, ROUND(SUM(i.amount_usd), 2) AS revenue_usd
FROM staging.order_items i
JOIN raw.products p ON p.product_id = i.product_id
WHERE i.order_date = DATE '{{ ds }}'
GROUP BY i.order_date, p.category
ORDER BY i.order_date, p.category;
""",
"sql/payment_reconciliation.sql": """INSERT INTO analytics.payment_reconciliation
WITH paid AS (
  SELECT order_id, SUM(amount_usd) AS paid_usd FROM staging.payments GROUP BY order_id
)
SELECT o.order_date, COUNT(*) AS orders,
       ROUND(SUM(o.amount_usd), 2) AS ordered_usd,
       ROUND(SUM(COALESCE(p.paid_usd, 0)), 2) AS paid_usd,
       COUNT(*) FILTER (WHERE p.order_id IS NULL) AS unpaid_orders,
       ROUND(SUM(COALESCE(p.paid_usd, 0)) / NULLIF(SUM(o.amount_usd), 0), 4) AS paid_ratio
FROM staging.orders o
LEFT JOIN paid p ON p.order_id = o.order_id
WHERE o.order_date = DATE '{{ ds }}'
GROUP BY o.order_date;
""",
"sql/channel_funnel.sql": """INSERT INTO analytics.channel_funnel
SELECT s.session_date, s.channel, s.sessions, COUNT(o.order_id) AS orders,
       ROUND(COUNT(o.order_id) * 1.0 / NULLIF(s.sessions, 0), 5) AS conversion
FROM raw.web_sessions s
LEFT JOIN staging.orders o ON o.order_date = s.session_date AND o.channel = s.channel
WHERE s.session_date = DATE '{{ ds }}'
GROUP BY s.session_date, s.channel, s.sessions
ORDER BY s.session_date, s.channel;
""",
"db/orders_schema.sql": """-- Source-aligned schema of raw.orders
CREATE TABLE raw.orders (
  order_id VARCHAR,
  customer_id VARCHAR,
  order_ts TIMESTAMP,
  status VARCHAR,
  currency VARCHAR,
  country VARCHAR,
  channel VARCHAR,
  platform VARCHAR,
  total_amount DOUBLE,
  ingested_at TIMESTAMP
);
""",
"services/mobile_checkout/serializer.py": '''"""Order payload written by the mobile checkout service."""


def serialize(order):
    return {
        "order_id": order.id,
        "customer_id": order.customer_id,
        "order_ts": order.created_at,
        "status": order.status,
        "currency": order.currency,
        "country": order.country,
        "total_amount": order.total,
    }
''',
"pipelines/ingest.py": '''"""Daily extract of the previous day's records from each source into raw.*"""
import yaml


def ingest_orders(client, warehouse, ds):
    cfg = yaml.safe_load(open("config/ingest_orders.yaml"))
    rows = client.fetch_orders(ds, order_by="order_ts")
    warehouse.load("raw.orders", rows[: cfg["max_rows_per_run"]])
''',
"config/ingest_orders.yaml": """source: shop-api
endpoint: /v1/orders
max_rows_per_run: 5000
request_timeout_s: 60
log_level: INFO
""",
"infra/iam_bindings.yaml": """project: shop-data
bindings:
  - member: serviceAccount:ingest-orders@shop-data.iam
    roles:
      - roles/bigquery.dataEditor
      - roles/secretmanager.secretAccessor
  - member: serviceAccount:ingest-payments@shop-data.iam
    roles:
      - roles/bigquery.dataEditor
      - roles/secretmanager.secretAccessor
  - member: serviceAccount:transform@shop-data.iam
    roles:
      - roles/bigquery.dataEditor
  - member: group:analysts@shop.example
    roles:
      - roles/bigquery.dataViewer
""",
"marketing/campaigns.yaml": """campaigns:
  - name: spring_social
    channel: paid_social
    start_date: 2026-01-05
    end_date: 2026-04-30
  - name: newsletter
    channel: email
    start_date: 2025-09-01
    end_date: 2026-12-31
""",
"catalog/price_list.yaml": """# Multipliers applied by the storefront to base list prices
electronics_multiplier: 1.00
home_multiplier: 1.00
apparel_multiplier: 1.00
beauty_multiplier: 1.00
""",
"deploy/release.yaml": """pipeline_image: shop-pipelines
version: 1.14.0
""",
"dashboards/exec_overview.json": """{
  "title": "Executive overview",
  "refresh_minutes": 60,
  "panels": ["revenue", "orders", "conversion"]
}
""",
"requirements.txt": """duckdb==1.1.3
requests==2.32.3
pyyaml==6.0.2
""",
"README.md": """# Shop data pipelines
Daily batch: sources -> raw -> staging -> analytics. Schedules: config/pipelines.yaml.
Owner: data-platform team.
""",
}

FILES["config/pipelines.yaml"] = "# daily schedule (UTC)\npipelines:\n" + "".join(
    f"  - name: {n}\n    start: \"{t}\"\n    inputs: [{', '.join(repr(x) for x in i)}]\n"
    f"    outputs: [{', '.join(repr(x) for x in o)}]\n"
    for n, t, i, o in PIPELINES
)
