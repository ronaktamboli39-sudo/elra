"""Attempts writes as the viewer account; every one must be refused.
Run with your own ADC (not already impersonating)."""
import argparse, sys, uuid


def probe(fn, denied) -> str:
    try:
        fn()
    except denied:
        return "PASS (refused)"
    except Exception as exc:
        return f"INCONCLUSIVE ({type(exc).__name__}: {exc})"
    return "FAIL (write allowed)"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--project", required=True)
    p.add_argument("--table", required=True, help="existing dataset.table")
    p.add_argument("--location", default="US")
    a = p.parse_args()
    import google.auth
    from google.auth import impersonated_credentials
    from google.api_core.exceptions import Forbidden
    from google.cloud import bigquery, logging
    source, _ = google.auth.default()
    creds = impersonated_credentials.Credentials(
        source_credentials=source,
        target_principal=f"rca-viewer@{a.project}.iam.gserviceaccount.com",
        target_scopes=["https://www.googleapis.com/auth/cloud-platform"])
    bq = bigquery.Client(project=a.project, credentials=creds, location=a.location)
    table = f"`{a.project}.{a.table}`"
    # Positive control: without a working read, refusals prove nothing.
    bq.get_table(f"{a.project}.{a.table}")
    list(bq.query("SELECT 1").result())
    print("control read: OK")
    name = f"rca_probe_{uuid.uuid4().hex[:8]}"
    dataset = a.table.split(".")[0]
    log = logging.Client(project=a.project, credentials=creds).logger(name)
    probes = {
        "create dataset": lambda: bq.create_dataset(name),
        "create table": lambda: bq.query(f"CREATE TABLE `{a.project}.{dataset}.{name}` (x INT64)").result(),
        "delete rows": lambda: bq.query(f"DELETE FROM {table} WHERE FALSE").result(),
        "write log": lambda: log.log_text("probe"),
    }
    results = {k: probe(f, Forbidden) for k, f in probes.items()}
    for k, v in results.items():
        print(f"{k}: {v}")
    ok = all(v.startswith("PASS") for v in results.values())
    if not ok:
        print(f"Check for leftover resources named {name} and remove them as admin.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
