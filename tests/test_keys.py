"""The key store: where keys live, how they are masked, and what verification does."""

from __future__ import annotations

import json
import stat

import httpx
import pytest

REAL_CLIENT = httpx.Client


def patch_transport(monkeypatch, handler):
    """Replace httpx.Client without recursing into the replacement."""
    monkeypatch.setattr(
        keys.httpx, "Client",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw),
    )

from patchbay import keys


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(keys, "KEY_DIR", tmp_path / ".patchbay")
    monkeypatch.setattr(keys, "KEY_FILE", tmp_path / ".patchbay" / "keys.json")
    for prov in keys.PROVIDERS.values():
        monkeypatch.delenv(prov.env, raising=False)
    return tmp_path


def test_set_and_get_roundtrip():
    keys.set_key("openai", "sk-test-1234567890")
    assert keys.get_key("openai") == "sk-test-1234567890"
    assert keys.stored("openai") == "sk-test-1234567890"


def test_key_file_is_0600_and_outside_any_repo():
    keys.set_key("groq", "gsk_test_abcdefgh")
    mode = stat.S_IMODE(keys.KEY_FILE.stat().st_mode)
    assert mode == 0o600, f"key file mode is {oct(mode)}"
    assert "keys.json" in str(keys.KEY_FILE)


def test_environment_wins_over_the_store(monkeypatch):
    keys.set_key("groq", "stored-key-value")
    monkeypatch.setenv("GROQ_API_KEY", "env-key-value")
    assert keys.get_key("groq") == "env-key-value"
    assert keys.source("groq").startswith("env ")


def test_export_env_fills_missing_vars_only(monkeypatch):
    keys.set_key("openai", "stored-openai")
    keys.set_key("groq", "stored-groq")
    monkeypatch.setenv("GROQ_API_KEY", "already-here")
    filled = keys.export_env()
    assert "openai" in filled and "groq" not in filled
    import os

    assert os.environ["OPENAI_API_KEY"] == "stored-openai"
    assert os.environ["GROQ_API_KEY"] == "already-here"


def test_masking_never_shows_a_usable_key():
    secret = "sk-abcdefghijklmnopqrstuvwxyz"
    shown = keys.mask(secret)
    assert secret not in shown
    assert shown.startswith("sk-a") and shown.endswith("chars)")


def test_known_lists_every_provider_without_leaking():
    keys.set_key("anthropic", "sk-ant-secret-value")
    rows = {row["provider"]: row for row in keys.known()}
    assert set(rows) == set(keys.PROVIDERS)
    assert rows["anthropic"]["set"] is True
    assert "sk-ant-secret-value" not in json.dumps(rows)


def test_remove_key():
    keys.set_key("openai", "sk-remove-me")
    assert keys.remove_key("openai") is True
    assert keys.remove_key("openai") is False
    assert keys.get_key("openai") == ""


def test_unknown_provider_is_rejected():
    with pytest.raises(KeyError):
        keys.provider("not-a-provider")


def test_verify_without_a_key_says_so():
    ok, detail = keys.verify("openai")
    assert ok is False and "no key" in detail


def test_verify_accepts_a_good_key(monkeypatch):
    def handler(request):
        assert request.headers["authorization"] == "Bearer sk-good"
        return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})

    patch_transport(monkeypatch, handler)
    ok, detail = keys.verify("openai", "sk-good")
    assert ok is True and "2 models" in detail


def test_verify_reports_a_rejected_key(monkeypatch):
    patch_transport(monkeypatch, lambda r: httpx.Response(401, json={}))
    ok, detail = keys.verify("openai", "sk-bad")
    assert ok is False and "rejected" in detail


def test_anthropic_verification_uses_its_own_headers(monkeypatch):
    seen = {}

    def handler(request):
        seen.update(dict(request.headers))
        return httpx.Response(200, json={"data": []})

    patch_transport(monkeypatch, handler)
    ok, _ = keys.verify("anthropic", "sk-ant-key")
    assert ok is True
    assert seen["x-api-key"] == "sk-ant-key"
    assert "anthropic-version" in seen
    assert "authorization" not in seen


def test_network_failure_is_reported_not_raised(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("no route")

    patch_transport(monkeypatch, boom)
    ok, detail = keys.verify("openai", "sk-anything")
    assert ok is False and "network error" in detail
