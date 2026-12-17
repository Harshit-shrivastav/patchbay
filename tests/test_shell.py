"""The interactive shell and its sessions, driven without a terminal."""

from __future__ import annotations

import pytest

from patchbay import keys, sessions
from patchbay.config import load_settings
from patchbay.shell import HELP, Shell


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(keys, "KEY_DIR", tmp_path / ".patchbay")
    monkeypatch.setattr(keys, "KEY_FILE", tmp_path / ".patchbay" / "keys.json")
    monkeypatch.setattr(sessions, "SESSIONS_DIR", tmp_path / "sessions")
    for prov in keys.PROVIDERS.values():
        monkeypatch.delenv(prov.env, raising=False)
    return tmp_path


def make_shell(tmp_path, secret="sk-test-value", secret_fn=None):
    def build_settings(repo=".", profile=None, **kwargs):
        settings = load_settings(repo=tmp_path, profile_name=profile or "stub")
        # keep every shell test off the real memory store and run journals
        settings.memory_path = tmp_path / "memory.json"
        settings.runs_dir = tmp_path / "runs"
        settings.dsn = None
        return settings

    store = sessions.SessionStore(tmp_path / "sessions")
    return Shell(
        build_settings,
        secret_fn=secret_fn or (lambda prompt: secret),
        session_store=store,
        echo=lambda *_: None,
    )


def test_help_lists_every_command():
    shell = make_shell(None or __import__("pathlib").Path("."))
    for command in ("/repo", "/provider", "/key", "/run", "/fix", "/memory", "/report",
                    "/sessions", "/resume", "/config", "/doctor", "/quit"):
        assert command in HELP
    assert "patchbay" in shell.banner()


def test_unknown_command_is_answered_not_raised(tmp_path):
    shell = make_shell(tmp_path)
    assert "unknown command" in shell.handle("/nonsense")


def test_status_and_config_report_the_current_state(tmp_path):
    shell = make_shell(tmp_path)
    shell.handle("/provider openai")
    status = shell.handle("/status")
    assert "provider  openai" in status
    config = shell.handle("/config")
    assert "api key env" in config and "OPENAI_API_KEY" in config


def test_provider_switch_rejects_unknown_names(tmp_path):
    shell = make_shell(tmp_path)
    out = shell.handle("/provider bananas")
    assert "unknown provider" in out
    assert shell.provider == "stub"


def test_model_switch(tmp_path):
    shell = make_shell(tmp_path)
    shell.handle("/provider groq")
    shell.handle("/model llama-3.1-8b-instant")
    assert shell.model == "llama-3.1-8b-instant"
    assert "llama-3.1-8b-instant" in shell.handle("/model")


def test_repo_switch_refuses_a_missing_directory(tmp_path):
    shell = make_shell(tmp_path)
    assert "no such directory" in shell.handle("/repo /definitely/not/here")
    assert "repo" in shell.handle("/repo")


def test_key_add_stores_and_never_echoes_the_secret(tmp_path):
    shell = make_shell(tmp_path, secret="sk-super-secret-999")
    out = shell.handle("/key add openai")
    assert "sk-super-secret-999" not in out
    assert keys.get_key("openai") == "sk-super-secret-999"
    listing = shell.handle("/key list")
    assert "openai" in listing and "sk-super-secret-999" not in listing


def test_key_add_cancel(tmp_path):
    shell = make_shell(tmp_path, secret_fn=lambda prompt: (_ for _ in ()).throw(EOFError()))
    assert "cancelled" in shell.handle("/key add gemini")
    assert keys.get_key("gemini") == ""


def test_key_remove(tmp_path):
    shell = make_shell(tmp_path)
    shell.handle("/key add groq")
    assert "removed" in shell.handle("/key rm groq")


def test_memory_command_on_an_empty_store(tmp_path):
    shell = make_shell(tmp_path)
    assert "empty" in shell.handle("/memory")


def test_report_with_no_runs(tmp_path, monkeypatch):
    from patchbay import shell as shell_module

    monkeypatch.setattr(shell_module.report, "load_runs", lambda runs_dir: [])
    shell = make_shell(tmp_path)
    assert "no runs recorded" in shell.handle("/report")


def test_sessions_are_listed_and_resumed(tmp_path):
    shell = make_shell(tmp_path)
    shell.handle("/repo " + str(tmp_path))
    shell.handle("/provider gemini")
    first_id = shell.session.id
    out = shell.handle("/sessions")
    assert first_id in out
    assert "resumed" in shell.handle("/resume " + first_id)


def test_resume_with_no_sessions(tmp_path):
    shell = make_shell(tmp_path)
    assert "no sessions" in shell.handle("/resume")


def test_quit_stops_the_loop(tmp_path):
    shell = make_shell(tmp_path)
    assert shell.handle("/quit") == "bye"
    assert shell.running is False


def test_session_records_commands_but_not_keys(tmp_path):
    shell = make_shell(tmp_path, secret="sk-never-recorded")
    shell.handle("/key add openai")
    blob = str([e for e in shell.session.entries])
    assert "sk-never-recorded" not in blob


def test_quoted_paths_survive_shlex(tmp_path):
    target = tmp_path / "a dir"
    target.mkdir()
    shell = make_shell(tmp_path)
    out = shell.handle(f'/repo "{target}"')
    assert str(target) in out


def test_a_bare_line_is_recorded_as_a_request(tmp_path):
    shell = make_shell(tmp_path)
    # the run itself needs a repo with a failing suite; the recording is what matters here
    try:
        shell.handle("the coupon parser is broken")
    except Exception:
        pass
    assert any(e["kind"] == "request" for e in shell.session.entries)


def test_run_uses_the_detected_command(tmp_path, monkeypatch):
    """`/run` with no argument must run the repo's own suite, not crash on the runner object."""
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\ntestpaths=['tests']\n")

    def build_settings(repo_arg=".", profile=None, **kwargs):
        settings = load_settings(repo=repo, profile_name="stub")
        settings.memory_path = tmp_path / "memory.json"
        settings.runs_dir = tmp_path / "runs"
        settings.dsn = None
        return settings

    shell = Shell(build_settings, echo=lambda *_: None)
    shell.repo = repo
    out = shell.handle("/run")
    assert "pytest" in out
    assert "exit 0" in out or "passed" in out


def test_skill_add_installs_every_skill_in_a_catalogue(tmp_path, monkeypatch):
    from patchbay import skills as skills_mod

    monkeypatch.setattr(skills_mod, "SKILLS_DIR", tmp_path / "installed")
    repo = tmp_path / "repo"
    for name in ("alpha", "beta", "gamma"):
        directory = repo / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: The {name} skill.\n---\n\nDo the thing.\n"
        )
    shell = make_shell(tmp_path)
    out = shell._skill(["add", str(repo)])
    assert "installed 3 skills" in out
    for name in ("alpha", "beta", "gamma"):
        assert name in out
    assert {s.name for s in skills_mod.installed(skills_dir=tmp_path / "installed")} == {
        "alpha", "beta", "gamma"
    }
