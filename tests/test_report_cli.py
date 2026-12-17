"""`patchbay report` variants, including the trace list the write-up needs."""

from __future__ import annotations

import json

import pytest

from patchbay import cli


@pytest.fixture
def runs_dir(tmp_path, monkeypatch):
    target = tmp_path / "runs"
    target.mkdir()
    (target / "aaa.json").write_text(json.dumps({
        "run_id": "aaa", "status": "fixed", "input_tokens": 1200, "output_tokens": 300,
        "model_calls": 7, "attempts": 1, "duration_s": 12.0, "cost_usd": 0.0,
        "memory_hit": False, "trace_id": "abc123", "trace_url": "https://sentry.example/trace/abc123",
    }))
    (target / "bbb.json").write_text(json.dumps({
        "run_id": "bbb", "status": "fixed-from-memory", "input_tokens": 0, "output_tokens": 0,
        "model_calls": 0, "attempts": 0, "duration_s": 0.3, "cost_usd": 0.0,
        "memory_hit": True, "trace_id": "def456",
    }))
    monkeypatch.setenv("HOME", str(tmp_path))
    return target


def test_traces_lists_each_run_with_its_trace(tmp_path, runs_dir, monkeypatch, capsys):
    from patchbay import config

    monkeypatch.setattr(config, "runs_dir_for", lambda *a, **k: runs_dir, raising=False)
    monkeypatch.setattr("patchbay.report.load_runs", lambda _dir: [
        json.loads((runs_dir / "aaa.json").read_text()),
        json.loads((runs_dir / "bbb.json").read_text()),
    ])
    assert cli.main(["report", "--traces"]) == 0
    out = capsys.readouterr().out
    assert "https://sentry.example/trace/abc123" in out
    assert "trace def456" in out
    assert "1,500" in out


def test_json_report_is_the_raw_journals(runs_dir, monkeypatch, capsys):
    monkeypatch.setattr("patchbay.report.load_runs", lambda _dir: [
        json.loads((runs_dir / "aaa.json").read_text()),
    ])
    assert cli.main(["report", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["run_id"] == "aaa"
