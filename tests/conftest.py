import pytest


@pytest.fixture(autouse=True)
def _traces_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("RCA_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("RCA_APPROVAL_DIR", str(tmp_path / "approvals"))
