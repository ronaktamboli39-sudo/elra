import os

import pytest

from rca.safety import PathRejected, redact, safe_path


def test_paths_blocked(tmp_path):
    base = tmp_path / "code"
    base.mkdir()
    (base / "a.sql").write_text("select 1")
    (tmp_path / "ground_truth.json").write_text("{}")
    (tmp_path / "other.txt").write_text("x")
    os.symlink(tmp_path / "ground_truth.json", base / "innocent.sql")
    os.link(tmp_path / "ground_truth.json", base / "hard.sql")
    os.symlink(tmp_path / "other.txt", base / "out.sql")
    assert safe_path(base, "a.sql").read_text() == "select 1"
    for bad in ["../ground_truth.json", "..\\ground_truth.json", "/etc/passwd", "~/x", "C:\\x", "",
                "a\x00b", "GROUND_TRUTH.JSON", "innocent.sql", "hard.sql", "out.sql", "x/../../other.txt"]:
        with pytest.raises(PathRejected):
            safe_path(base, bad)


def test_redaction():
    raw = {"author": "jane.doe@example.com", "api_key": "abc123",
           "message": "password=hunter2x Bearer abcdefghijklmnop postgres://u:pw@db/x AIza" + "a" * 30,
           "columns": {"token": {"nulls": 3}}, "when": "2026-01-15T12:00:00Z"}
    out = redact(raw)
    text = str(out)
    for secret in ["jane.doe", "abc123", "hunter2x", "abcdefghijklmnop", ":pw@", "AIzaaaa"]:
        assert secret not in text
    assert out["columns"]["token"] == {"nulls": 3}
    assert out["when"] == raw["when"]
