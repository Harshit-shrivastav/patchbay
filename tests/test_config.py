import pytest

from patchbay.config import PROFILES, load_settings


def test_defaults_without_a_config_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = load_settings(repo=tmp_path, profile_name="stub")
    assert settings.profile.name == "stub"
    assert settings.budget.max_attempts == 4
    assert settings.isolate is True


def test_toml_config_is_read(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".patchbay.toml").write_text(
        'profile = "stub"\ntest_command = "python -m pytest -q"\nenvironment = "ci"\n'
        '[budget]\nmax_attempts = 2\nmax_tokens = 5000\n'
        '[retry]\nattempts = 5\n'
    )
    settings = load_settings(repo=tmp_path)
    assert settings.profile.name == "stub"
    assert settings.test_command == "python -m pytest -q"
    assert settings.budget.max_attempts == 2
    assert settings.retry.attempts == 5


def test_flags_beat_the_config_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".patchbay.toml").write_text('profile = "stub"\n[budget]\nmax_attempts = 2\n')
    settings = load_settings(repo=tmp_path, max_attempts=7)
    assert settings.budget.max_attempts == 7


def test_env_overrides_model(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATCHBAY_MODEL", "some/other-model")
    settings = load_settings(repo=tmp_path, profile_name="stub")
    assert settings.profile.model == "some/other-model"


def test_env_override_does_not_leak_into_the_profile_table(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATCHBAY_MODEL", "leaky-model")
    load_settings(repo=tmp_path, profile_name="gemini")
    assert PROFILES["gemini"].model == "gemini-2.5-flash"


def test_unknown_profile_is_a_clean_error(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(SystemExit):
        load_settings(repo=tmp_path, profile_name="nope")


def test_broken_toml_is_a_clean_error(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".patchbay.toml").write_text("profile = [unclosed")
    with pytest.raises(SystemExit):
        load_settings(repo=tmp_path)


def test_cost_comes_from_the_price_table():
    assert PROFILES["gemini"].cost_usd(1_000_000, 1_000_000) > 0


def test_free_model_costs_nothing():
    assert PROFILES["tokenrouter"].cost_usd(50_000, 5_000) == 0.0
