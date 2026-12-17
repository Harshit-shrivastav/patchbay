"""Provider keys kept on this machine, not in the repo and not in a log.

A key can come from the environment (the CI path) or from the local key store
(the interactive path). The store lives outside any repository, the directory is
0700 and the file 0600, and nothing ever prints a key back in full.

Verification is a real call to the provider, because a key that has never been
used is a guess. `--no-verify` exists for offline setup, and it says so.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

import httpx

KEY_DIR = Path.home() / ".patchbay"
KEY_FILE = KEY_DIR / "keys.json"


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    env: str
    base_url: str
    default_model: str
    api: str  # openai | anthropic | gemini
    verify_url: str


PROVIDERS: dict[str, Provider] = {
    "openai": Provider(
        "openai", "OpenAI", "OPENAI_API_KEY", "https://api.openai.com/v1",
        "gpt-4o-mini", "openai", "https://api.openai.com/v1/models",
    ),
    "anthropic": Provider(
        "anthropic", "Anthropic", "ANTHROPIC_API_KEY", "https://api.anthropic.com",
        "claude-sonnet-4-5", "anthropic", "https://api.anthropic.com/v1/models",
    ),
    "gemini": Provider(
        "gemini", "Google Gemini", "GEMINI_API_KEY",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-2.5-flash", "gemini",
        "https://generativelanguage.googleapis.com/v1beta/models",
    ),
    "groq": Provider(
        "groq", "Groq", "GROQ_API_KEY", "https://api.groq.com/openai/v1",
        "llama-3.3-70b-versatile", "openai", "https://api.groq.com/openai/v1/models",
    ),
    "openrouter": Provider(
        "openrouter", "OpenRouter", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1",
        "anthropic/claude-sonnet-4.5", "openai", "https://openrouter.ai/api/v1/auth/key",
    ),
    "tokenrouter": Provider(
        "tokenrouter", "TokenRouter", "TOKENROUTER_API_KEY", "https://api.tokenrouter.com/v1",
        "deepseek/deepseek-v4.1-flash-1017-free", "openai",
        "https://api.tokenrouter.com/v1/models",
    ),
}


def provider(name: str) -> Provider:
    key = name.strip().lower()
    if key not in PROVIDERS:
        raise KeyError(f"unknown provider {name!r}; known: {', '.join(sorted(PROVIDERS))}")
    return PROVIDERS[key]


def mask(secret: str) -> str:
    """Enough to recognise a key, never enough to use one."""
    if not secret:
        return "(not set)"
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}...{secret[-4:]} ({len(secret)} chars)"


def _read_store() -> dict:
    if not KEY_FILE.exists():
        return {}
    try:
        data = json.loads(KEY_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_store(data: dict) -> None:
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    try:
        KEY_DIR.chmod(stat.S_IRWXU)
    except OSError:
        pass
    tmp = KEY_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, KEY_FILE)
    try:
        KEY_FILE.chmod(0o600)
    except OSError:
        pass


def set_key(name: str, secret: str) -> Provider:
    prov = provider(name)
    secret = secret.strip()
    if not secret:
        raise ValueError("empty key")
    data = _read_store()
    data[prov.name] = secret
    _write_store(data)
    return prov


def remove_key(name: str) -> bool:
    prov = provider(name)
    data = _read_store()
    if prov.name not in data:
        return False
    del data[prov.name]
    _write_store(data)
    return True


def stored(name: str) -> str:
    return _read_store().get(provider(name).name, "")


def get_key(name: str) -> str:
    """Environment first, then the local store. CI overrides the machine."""
    prov = provider(name)
    return os.environ.get(prov.env, "") or stored(prov.name)


def source(name: str) -> str:
    prov = provider(name)
    if os.environ.get(prov.env):
        return f"env {prov.env}"
    if stored(prov.name):
        return f"key store {KEY_FILE}"
    return ""


def known() -> list[dict]:
    rows = []
    for prov in PROVIDERS.values():
        secret = get_key(prov.name)
        rows.append({
            "provider": prov.name,
            "label": prov.label,
            "set": bool(secret),
            "from": source(prov.name),
            "key": mask(secret),
            "default_model": prov.default_model,
        })
    return rows


def export_env() -> list[str]:
    """Put stored keys where the model clients look, without overwriting the env.

    Returns the provider names it filled, so a caller can report what happened
    without printing a key.
    """
    filled = []
    for prov in PROVIDERS.values():
        if os.environ.get(prov.env):
            continue
        secret = stored(prov.name)
        if secret:
            os.environ[prov.env] = secret
            filled.append(prov.name)
    return filled


def verify(name: str, secret: str = "", timeout: float = 15.0) -> tuple[bool, str]:
    """Make one real call to the provider. A key nobody used is a guess."""
    prov = provider(name)
    secret = secret or get_key(prov.name)
    if not secret:
        return False, "no key to check"

    headers: dict[str, str] = {}
    url = prov.verify_url
    if prov.api == "anthropic":
        headers = {"x-api-key": secret, "anthropic-version": "2023-06-01"}
    elif prov.api == "gemini":
        headers = {"x-goog-api-key": secret}
    else:
        headers = {"Authorization": f"Bearer {secret}"}

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return False, f"network error: {exc.__class__.__name__}: {exc}"

    if response.status_code == 200:
        count = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                for field in ("data", "models"):
                    if isinstance(body.get(field), list):
                        count = f", {len(body[field])} models visible"
                        break
                if isinstance(body.get("data"), dict) and "label" in body["data"]:
                    count = f", key label {body['data'].get('label')!r}"
        except ValueError:
            pass
        return True, f"accepted by {prov.label}{count}"
    if response.status_code in (401, 403):
        return False, f"rejected ({response.status_code}): the provider does not accept this key"
    if response.status_code == 429:
        return True, "accepted, but rate limited right now (429)"
    return False, f"unexpected {response.status_code}: {response.text[:160]}"
