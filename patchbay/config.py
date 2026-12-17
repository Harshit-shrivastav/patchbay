"""Runtime configuration.

Resolution order, lowest priority first:

1. built-in defaults
2. a config file: `.patchbay.toml` in the repo, or `--config PATH`
3. environment variables (`PATCHBAY_MODEL`, `PATCHBAY_BASE_URL`, `SENTRY_DSN`, ...)
4. command-line flags

The API key is never read from a config file. It comes from the environment
variable named by the profile, so a config can be committed and a key cannot.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on 3.10 only
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore


# List prices, US dollars per million tokens, used only to put a dollar figure
# next to a run. Token counts themselves always come from the provider.
PRICE_TABLE = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "qwen/qwen3-coder": (0.20, 0.80),
    "deepseek/deepseek-chat": (0.25, 1.00),
    "deepseek-v4.1-flash": (0.14, 0.28),
    "deepseek/deepseek-v4.1-flash-1017-free": (0.0, 0.0),
}


@dataclass
class ModelProfile:
    name: str
    base_url: str
    model: str
    api_key_env: str
    provider: str = "openai"
    temperature: float = 0.2
    max_output_tokens: int = 1200

    def cost_usd(self, input_tokens: int, output_tokens: int) -> float:
        prices = PRICE_TABLE.get(self.model)
        input_price, output_price = prices if prices else (0.0, 0.0)
        return (input_tokens / 1_000_000) * input_price + (
            output_tokens / 1_000_000
        ) * output_price


PROFILES: dict[str, ModelProfile] = {
    # Google AI Studio exposes an OpenAI-compatible surface, so one client
    # works against it and against everything else here.
    "gemini": ModelProfile(
        name="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-2.5-flash",
        api_key_env="GEMINI_API_KEY",
        provider="google",
    ),
    "tokenrouter": ModelProfile(
        name="tokenrouter",
        base_url="https://api.tokenrouter.com/v1",
        model="deepseek/deepseek-v4.1-flash-1017-free",
        api_key_env="TOKENROUTER_API_KEY",
        provider="tokenrouter",
    ),
    "tokenrouter": ModelProfile(
        name="tokenrouter",
        base_url="https://api.tokenrouter.com/v1",
        model="deepseek/deepseek-v4.1-flash-1017-free",
        api_key_env="TOKENROUTER_API_KEY",
        provider="tokenrouter",
        temperature=0.2,
        max_output_tokens=1200,
    ),
    "openai": ModelProfile(
        name="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
        api_key_env="OPENAI_API_KEY",
        provider="openai",
    ),
    "anthropic": ModelProfile(
        name="anthropic",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-4-5",
        api_key_env="ANTHROPIC_API_KEY",
        provider="anthropic",
    ),
    "groq": ModelProfile(
        name="groq",
        base_url="https://api.groq.com/openai/v1",
        model="llama-3.3-70b-versatile",
        api_key_env="GROQ_API_KEY",
        provider="groq",
    ),
    "openrouter": ModelProfile(
        name="openrouter",
        base_url="https://openrouter.ai/api/v1",
        model="qwen/qwen3-coder",
        api_key_env="OPENROUTER_API_KEY",
        provider="openrouter",
    ),
    "ollama": ModelProfile(
        name="ollama",
        base_url="http://localhost:11434/v1",
        model="qwen2.5-coder:7b",
        api_key_env="OLLAMA_API_KEY",
        provider="ollama",
    ),
    "stub": ModelProfile(
        name="stub",
        base_url="",
        model="stub-replay",
        api_key_env="",
        provider="stub",
    ),
}


@dataclass
class Budget:
    """Hard stops for a repair run. A loop without a stop condition is a bug."""

    max_attempts: int = 4
    max_model_calls: int = 14
    max_tokens: int = 90_000
    max_seconds: float = 300.0
    max_patch_lines: int = 200


@dataclass
class RetryPolicy:
    attempts: int = 3
    base_delay: float = 1.5
    max_delay: float = 20.0
    timeout: float = 90.0


@dataclass
class Settings:
    repo: Path = field(default_factory=Path.cwd)
    test_command: str = ""
    profile: ModelProfile = field(default_factory=lambda: PROFILES["gemini"])
    budget: Budget = field(default_factory=Budget)
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    dsn: str | None = None
    environment: str = "demo"
    trace_url_template: str = ""  # e.g. https://org.sentry.io/explore/traces/trace/{trace_id}/?project=123
    memory_path: Path = field(
        default_factory=lambda: Path.home() / ".patchbay" / "memory.json"
    )
    runs_dir: Path = field(
        default_factory=lambda: Path.home() / ".patchbay" / "runs"
    )
    summary_path: Path | None = None
    task_note: str = ""  # what the person asked for, when they asked in words
    json_output: bool = False
    isolate: bool = True
    redact_extra: tuple[str, ...] = ()
    # skills attached to this run: instruction packs the agent follows
    skill_names: list[str] = field(default_factory=list)
    skills_dir: Path | None = None

    @property
    def api_key(self) -> str | None:
        if not self.profile.api_key_env:
            return None
        return os.environ.get(self.profile.api_key_env)

    def resolve(self) -> "Settings":
        """Apply environment overrides last, so CI can repoint a run."""
        if env_model := os.environ.get("PATCHBAY_MODEL"):
            self.profile.model = env_model
        if env_base := os.environ.get("PATCHBAY_BASE_URL"):
            self.profile.base_url = env_base.rstrip("/")
        if env_key := os.environ.get("PATCHBAY_API_KEY_ENV"):
            self.profile.api_key_env = env_key
        if tmpl := os.environ.get("PATCHBAY_TRACE_URL"):
            self.trace_url_template = tmpl
        if dsn := os.environ.get("SENTRY_DSN"):
            self.dsn = dsn
        if not self.dsn:
            dsn_file = Path.home() / ".patchbay" / "dsn"
            if dsn_file.exists():
                self.dsn = dsn_file.read_text().strip() or None
        if env_test := os.environ.get("PATCHBAY_TEST_COMMAND"):
            self.test_command = env_test
        return self


def _read_config_file(path: Path) -> dict:
    if not path.exists():
        return {}
    raw = path.read_text()
    if path.suffix == ".json":
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"config file {path} is not valid JSON: {exc}")
    if tomllib is None:
        raise SystemExit(
            f"{path} is TOML but no TOML parser is available; "
            "install tomli (pip install tomli) or use a JSON config"
        )
    try:
        return tomllib.loads(raw)
    except Exception as exc:  # tomllib.TOMLDecodeError
        raise SystemExit(f"config file {path} is not valid TOML: {exc}")


def find_config_file(repo: Path, explicit: str | None = None) -> Path | None:
    if explicit:
        path = Path(explicit)
        if not path.exists():
            raise SystemExit(f"config file not found: {path}")
        return path
    for name in (".patchbay.toml", ".patchbay.json"):
        candidate = Path(repo) / name
        if candidate.exists():
            return candidate
    default = Path.home() / ".patchbay" / "config.toml"
    if default.exists():
        return default
    return None


def load_settings(repo: Path | None = None, config_path: str | None = None, **overrides) -> Settings:
    repo = Path(repo or overrides.pop("repo", Path.cwd())).resolve()
    config_file = find_config_file(repo, config_path)
    data: dict = _read_config_file(config_file) if config_file else {}

    profile_name = overrides.pop("profile_name", None) or data.get("profile", "gemini")
    base = PROFILES.get(profile_name)
    if base is None:
        raise SystemExit(
            f"unknown profile {profile_name!r}; known: {', '.join(sorted(PROFILES))}"
        )
    # copy so one run's env overrides never leak into the module-level profile
    profile = ModelProfile(**{**base.__dict__})
    for key in ("model", "base_url", "api_key_env", "provider", "temperature", "max_output_tokens"):
        if key in data and data[key] is not None:
            setattr(profile, key, data[key])

    budget = Budget(**{**{k: v for k, v in data.get("budget", {}).items() if k in Budget.__dataclass_fields__}})
    retry = RetryPolicy(**{**{k: v for k, v in data.get("retry", {}).items() if k in RetryPolicy.__dataclass_fields__}})

    settings = Settings(
        repo=repo,
        profile=profile,
        budget=budget,
        retry=retry,
        test_command=data.get("test_command", "") or "",
        environment=data.get("environment", "demo"),
        isolate=bool(data.get("isolate", True)),
    )
    if memory := data.get("memory_path"):
        settings.memory_path = Path(memory).expanduser()
    if runs := data.get("runs_dir"):
        settings.runs_dir = Path(runs).expanduser()
    if dsn := data.get("dsn"):
        settings.dsn = dsn
    redact = data.get("redact", {})
    if isinstance(redact, dict) and redact.get("extra"):
        settings.redact_extra = tuple(redact["extra"])

    for key, value in overrides.items():
        if value is None:
            continue
        if hasattr(settings, key):
            setattr(settings, key, value)
        elif hasattr(settings.budget, key):
            setattr(settings.budget, key, value)
    return settings.resolve()
