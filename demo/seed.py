"""Seeds demo datasets and injects 2 faults. Uses ADMIN credentials from
DEMO_ADMIN_KEY_FILE, which the agent never reads."""
import argparse, os


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--project", required=True)
    p.add_argument("--location", default="US")
    a = p.parse_args()
    key = os.environ.get("DEMO_ADMIN_KEY_FILE")
    if not key:
        raise SystemExit("Set DEMO_ADMIN_KEY_FILE to an admin service-account key (kept outside this repo).")
    from google.oauth2 import service_account
    from google.api_core.exceptions import BadRequest
    from google.cloud import bigquery, logging
    creds = service_account.Credentials.from_service_account_file(
        key, scopes=["https://www.googleapis.com/auth/cloud-platform"])
    bq = bigquery.Client(project=a.project, credentials=creds, location=a.location)
    log = logging.Client(project=a.project, credentials=creds).logger("demo-pipeline")
    run = lambda sql: bq.query(sql).result()
    for ds in ("demo_raw", "demo_analytics"):
        bq.create_dataset(ds, exists_ok=True)

    def build(src, dst):
        run(f"CREATE OR REPLACE TABLE demo_analytics.{dst} AS "
            f"SELECT event_date, SUM(amount) AS total FROM demo_raw.{src} GROUP BY event_date")

    for src, dst in (("orders", "daily_revenue"), ("payments", "daily_payments")):
        run(f"CREATE OR REPLACE TABLE demo_raw.{src} AS SELECT id, "
            "DATE_SUB(CURRENT_DATE(), INTERVAL MOD(id, 14) DAY) AS event_date, "
            "CAST(10 + MOD(id, 90) AS NUMERIC) AS amount FROM UNNEST(GENERATE_ARRAY(1, 5000)) AS id")
        build(src, dst)
    # Fault 1: today's upstream amounts arrive as NULL; the job still "succeeds".
    run("UPDATE demo_raw.orders SET amount = NULL WHERE event_date = CURRENT_DATE()")
    build("orders", "daily_revenue")
    log.log_struct({"message": "daily_revenue build succeeded"}, severity="INFO")
    # Fault 2: a column rename breaks the downstream build.
    run("ALTER TABLE demo_raw.payments RENAME COLUMN amount TO amount_usd")
    try:
        build("payments", "daily_payments")
        raise SystemExit("Fault 2 did not fail as expected.")
    except BadRequest as exc:
        log.log_struct({"message": f"daily_payments build failed: {exc.message}"}, severity="ERROR")
    print("Seeded. Faults injected: NULL amounts (orders), renamed column (payments).")


if __name__ == "__main__":
    main()
