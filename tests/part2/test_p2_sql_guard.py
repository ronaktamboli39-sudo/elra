import pytest

pytest.importorskip("sqlglot")

from rca.safety import SQLRejected, guard_sql  # noqa: E402

TABLES = {"raw.orders", "staging.orders"}

GOOD = [
    "SELECT * FROM raw.orders",
    "select count(*), max(id) from raw.orders where id > 1 group by all",
    "WITH a AS (SELECT * FROM raw.orders) SELECT * FROM a",
    "SELECT id FROM raw.orders UNION ALL SELECT id FROM staging.orders",
    "SELECT o.id FROM raw.orders o JOIN staging.orders s USING (id); -- trailing",
]
BAD = [
    "DELETE FROM raw.orders", "DROP TABLE raw.orders", "INSERT INTO raw.orders VALUES (1)",
    "UPDATE raw.orders SET id=1", "CREATE TABLE t AS SELECT 1", "ALTER TABLE raw.orders ADD x INT",
    "TRUNCATE TABLE raw.orders", "SELECT 1; DROP TABLE raw.orders", "SELECT * INTO t FROM raw.orders",
    "COPY raw.orders TO 'x.csv'", "ATTACH 'x.db'", "PRAGMA show_tables", "SET enable_external_access=true",
    "INSTALL httpfs", "LOAD httpfs", "EXPORT DATABASE 'd'", "CALL pragma_version()",
    "SELECT * FROM read_csv('/etc/passwd')", "SELECT * FROM read_text('ground_truth.json')",
    "SELECT * FROM read_json_auto('ground_truth.json')", "SELECT * FROM 'ground_truth.json'",
    'SELECT * FROM "ground_truth.json"', "SELECT * FROM glob('*')", "SELECT * FROM duckdb_secrets()",
    "SELECT getenv('HOME')", "SELECT (SELECT content FROM read_blob('x'))",
    "SELECT * FROM raw.orders WHERE id IN (SELECT * FROM read_parquet('x'))",
    "SELECT * FROM range(1000000000)", "WITH RECURSIVE t AS (SELECT 1) SELECT * FROM t",
    "WITH a AS (SELECT * FROM b), b AS (SELECT 1) SELECT * FROM a",
    "SELECT * FROM (WITH x AS (SELECT 1) SELECT * FROM x) q, x",
    "SELECT * FROM information_schema.tables", "SELECT * FROM unknown.table1", "SELECT my_udf(1)",
    "", "not sql at all (",
]


@pytest.mark.parametrize("sql", GOOD)
def test_good(sql):
    assert guard_sql(sql, "duckdb", TABLES)


@pytest.mark.parametrize("sql", BAD)
def test_bad(sql):
    with pytest.raises(SQLRejected):
        guard_sql(sql, "duckdb", TABLES)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM EXTERNAL_QUERY('c', 'select 1')", "SELECT * FROM ML.PREDICT(MODEL `m.x`, TABLE raw.orders)",
    "SELECT ds.fn(1)", "DECLARE x INT64; SELECT x", "EXPORT DATA OPTIONS(uri='gs://b/*') AS SELECT 1",
    "SELECT * FROM `otherproject.raw.orders`",
])
def test_bad_bigquery(sql):
    with pytest.raises(SQLRejected):
        guard_sql(sql, "bigquery", TABLES, "myproject")
