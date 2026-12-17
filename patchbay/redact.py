"""Keeping secrets out of journals, traces and reports.

A repair run reads source files and tool output, and both can contain a key that
somebody pasted into a config. Nothing that looks like a credential is allowed
to reach a journal file or a Sentry span, so everything that leaves the process
passes through `redact()` first.
"""

from __future__ import annotations

import re

PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    ("groq_key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL)),
    ("sentry_dsn", re.compile(r"https://[0-9a-f]{32}@[A-Za-z0-9.\-]+\.ingest\.[a-z0-9.]+/\d+")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{12,}")),
    ("assignment", re.compile(
        r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY)[A-Z0-9_]*)"
        r"\s*[:=]\s*['\"]?([^\s'\"#,]{8,})"
    )),
)


def redact(text: str, extra: tuple[str, ...] = ()) -> str:
    """Replace anything that looks like a credential with a labelled placeholder."""
    if not text:
        return text
    result = text
    for name, pattern in PATTERNS:
        if name == "assignment":
            result = pattern.sub(lambda m: f"{m.group(1)}=[redacted:{name}]", result)
        else:
            result = pattern.sub(f"[redacted:{name}]", result)
    for literal in extra:
        if literal and len(literal) >= 8:
            result = result.replace(literal, "[redacted:custom]")
    return result


def redact_obj(value, extra: tuple[str, ...] = ()):
    """Redact every string inside a nested structure (dicts, lists, tuples)."""
    if isinstance(value, str):
        return redact(value, extra)
    if isinstance(value, dict):
        return {k: redact_obj(v, extra) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_obj(v, extra) for v in value]
    return value
