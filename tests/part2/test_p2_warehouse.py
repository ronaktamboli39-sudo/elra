"""Tiny hand-made world in real DuckDB."""
import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("sqlglot")

from rca.connectors import build_connectors  # noqa: E402
from rca.detect import detect  # noqa: E402


def make(tmp_path, broken):
    con = duckdb.connect(str(tmp_path / "warehouse.duckdb"))
    con.execute("CREATE SCHEMA raw; CREATE TABLE raw.t (id BIGINT, \"at\" TIMESTAMP, amount DOUBLE, email VARCHAR)")
    con.execute("""INSERT INTO raw.t SELECT i, TIMESTAMP '2025-12-10' + INTERVAL (i // 50) DAY + INTERVAL 1 HOUR,
                   10 + i % 7, 'u' || i || '@x.com' FROM range(1800) r(i)""")
    if broken:
        con.execute("UPDATE raw.t SET amount = NULL WHERE CAST(\"at\" AS DATE) = DATE '2026-01-14'")
    con.close()
    cfg = {"mode": "local", "now": "2026-01-15T12:00:00Z", "local": {"world_dir": str(tmp_path)}}
    return cfg, build_connectors(cfg)


def test_tools(tmp_path):
    _, connectors = make(tmp_path, False)
    w = connectors[0]
    for tool, args in [("list_tables", {}), ("get_schema", {"asset": "table:raw.t"}),
                       ("table_profile", {"asset": "table:raw.t"}),
                       ("compare_periods", {"asset": "table:raw.t", "current_start": "2026-01-14",
                                            "current_end": "2026-01-14", "baseline_start": "2026-01-01",
                                            "baseline_end": "2026-01-07"}),
                       ("run_query", {"sql": "SELECT * FROM raw.t", "limit": 5})]:
        result = w.call(tool, args)
        assert result.ok, (tool, result.error)
        assert "@x.com" not in str(result.data)
    assert not w.call("run_query", {"sql": "DELETE FROM raw.t"}).ok
    with pytest.raises(Exception):
        w.b.query("DELETE FROM raw.t")
    with pytest.raises(Exception):
        w.b.query("SELECT * FROM read_csv('/etc/passwd')")


def test_healthy(tmp_path):
    cfg, connectors = make(tmp_path, False)
    assert detect(connectors, cfg) == []


def test_null_spike(tmp_path):
    cfg, connectors = make(tmp_path, True)
    assert [s.metric for s in detect(connectors, cfg)] == ["null_rate:amount"]


def test_second_connector_set_in_same_process(tmp_path):
    cfg, first = make(tmp_path, False)
    assert first[0].call("list_tables", {}).ok
    second = build_connectors(cfg)[0].call("list_tables", {})
    assert second.ok, second.error
