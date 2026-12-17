"""Approval before an edit: the preview, the question, and the exact undo."""

from __future__ import annotations

import io

import pytest

from patchbay.agent import RepairAgent
from patchbay.config import load_settings
from patchbay.shell import Shell
from patchbay.tui import Renderer


def settings_for(tmp_path, approval=True):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    settings = load_settings(repo=repo, profile_name="stub", isolate=False)
    settings.require_approval = approval
    settings.memory_path = tmp_path / "memory.json"
    settings.runs_dir = tmp_path / "runs"
    settings.dsn = None
    return settings


def agent_for(tmp_path, approval=True):
    settings = settings_for(tmp_path, approval)
    renderer = Renderer(stream=io.StringIO(), color=False, quiet=True)
    return RepairAgent(settings, renderer=renderer), settings


def test_preview_shows_added_and_removed_lines():
    stream = io.StringIO()
    Renderer(stream=stream, color=False).patch("pkg/calc.py", "return a - b", "return a + b")
    out = stream.getvalue()
    assert "-return a - b" in out
    assert "+return a + b" in out
    assert "pkg/calc.py" in out


def test_confirm_is_yes_when_nobody_is_watching():
    renderer = Renderer(stream=io.StringIO(), color=False)
    assert renderer.confirm("apply?") is True


def test_confirm_remembers_always(monkeypatch):
    renderer = Renderer(stream=io.StringIO(), color=False)
    renderer.stream.isatty = lambda: True
    monkeypatch.setattr("builtins.input", lambda: "a")
    assert renderer.confirm("apply?") is True
    assert renderer.always is True
    assert renderer.confirm("apply again?") is True


def test_confirm_can_say_no(monkeypatch):
    renderer = Renderer(stream=io.StringIO(), color=False)
    renderer.stream.isatty = lambda: True
    monkeypatch.setattr("builtins.input", lambda: "n")
    assert renderer.confirm("apply?") is False


def test_no_snapshot_when_approval_is_off(tmp_path):
    agent, _ = agent_for(tmp_path, approval=False)
    assert agent._snapshot_for_edit("replace_lines", {"path": "pkg/calc.py"}) is None


def test_snapshot_keeps_the_previous_text(tmp_path):
    agent, _ = agent_for(tmp_path)
    snapshot = agent._snapshot_for_edit("replace_lines", {"path": "pkg/calc.py"})
    assert snapshot["before"].startswith("def add")


def test_declined_edit_is_undone_exactly(tmp_path):
    agent, settings = agent_for(tmp_path)
    before = (settings.repo / "pkg" / "calc.py").read_text()
    snapshot = agent._snapshot_for_edit("replace_lines", {"path": "pkg/calc.py"})
    (settings.repo / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n")

    agent.renderer.confirm = lambda question: False
    result = agent._approve_edit({"path": "pkg/calc.py"}, snapshot, result=_ok())
    assert result.ok is False
    assert "declined" in result.text
    assert (settings.repo / "pkg" / "calc.py").read_text() == before


def test_accepted_edit_stays(tmp_path):
    agent, settings = agent_for(tmp_path)
    snapshot = agent._snapshot_for_edit("replace_lines", {"path": "pkg/calc.py"})
    (settings.repo / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    agent.renderer.confirm = lambda question: True
    result = agent._approve_edit({"path": "pkg/calc.py"}, snapshot, result=_ok())
    assert result.ok is True
    assert "return a + b" in (settings.repo / "pkg" / "calc.py").read_text()


def _ok():
    from patchbay.tools import ToolResult

    return ToolResult(ok=True, text="edited")


def test_shell_asks_before_editing(tmp_path):
    def build_settings(repo=".", profile=None, **kwargs):
        return settings_for(tmp_path)

    shell = Shell(build_settings, echo=lambda *_: None)
    assert shell.settings().require_approval is True


def test_provider_preset_sets_a_model_and_says_when_the_key_is_missing(tmp_path):
    def build_settings(repo=".", profile=None, **kwargs):
        return settings_for(tmp_path)

    shell = Shell(build_settings, echo=lambda *_: None)
    out = shell.handle("/provider tokenrouter")
    assert "deepseek" in out
    assert "/key add tokenrouter" in out


def test_first_run_hint_only_when_there_is_no_key(tmp_path, monkeypatch):
    from patchbay import keys

    monkeypatch.setattr(keys, "KEY_DIR", tmp_path / ".patchbay")
    monkeypatch.setattr(keys, "KEY_FILE", tmp_path / ".patchbay" / "keys.json")
    for prov in keys.PROVIDERS.values():
        monkeypatch.delenv(prov.env, raising=False)

    def build_settings(repo=".", profile=None, **kwargs):
        return settings_for(tmp_path)

    shell = Shell(build_settings, echo=lambda *_: None)
    assert "/key add" in shell.first_run_hint()
    keys.set_key("openai", "sk-test-1234")
    assert shell.first_run_hint() == ""
