"""Tracing: Sentry spans for the run, and a local journal for the numbers.

The Sentry side follows the Agent Tracing manual instrumentation contract:
one gen_ai.invoke_agent span per repair, a gen_ai.chat child per model call, a
gen_ai.execute_tool child per tool call, and token usage on both. The local
journal is the same data in a file, so `patchbay report` can do arithmetic over
it without asking Sentry for anything.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import sentry_sdk

from . import __version__

AGENT_NAME = "Patchbay"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def init_sentry(settings) -> bool:
    """Initialise the SDK. Returns False when there is no DSN, which is fine:
    the agent still runs, it just has no permanent record."""
    if not settings.dsn:
        return False
    sentry_sdk.init(
        dsn=settings.dsn,
        release=f"patchbay@{__version__}",
        environment=settings.environment,
        traces_sample_rate=1.0,
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    )
    sentry_sdk.set_tag("patchbay.repo", settings.repo.name)
    sentry_sdk.set_user({"username": "harshit"})
    return True


class Recorder:
    """One repair run: the journal that backs the terminal view and the report."""

    def __init__(self, settings, signature: str = "", signature_human: str = ""):
        self.settings = settings
        self.run_id = uuid.uuid4().hex[:12]
        self.started_at = time.time()
        self.started_iso = _now()
        self.steps: list[dict[str, Any]] = []
        self.attempts = 0
        self.model_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.status = "running"
        self.signature = signature
        self.signature_human = signature_human
        self.memory_hit = False
        self.memory_outcome = ""
        self.fixed_at_attempt: int | None = None
        self.notes: list[str] = []
        self.conversation_id = ""
        self.trace_id = ""
        self.trace_url = ""

    # -- recording ---------------------------------------------------------
    def step(self, kind: str, name: str, **fields) -> dict:
        entry = {
            "n": len(self.steps) + 1,
            "kind": kind,
            "name": name,
            "ts": _now(),
            **fields,
        }
        self.steps.append(entry)
        return entry

    def note(self, text: str) -> None:
        self.notes.append(text)

    @property
    def cost_usd(self) -> float:
        return self.settings.profile.cost_usd(self.input_tokens, self.output_tokens)

    @property
    def duration_s(self) -> float:
        return time.time() - self.started_at

    def payload(self) -> dict:
        return {
            "run_id": self.run_id,
            "started": self.started_iso,
            "repo": str(self.settings.repo),
            "repo_name": self.settings.repo.name,
            "test_command": self.settings.test_command,
            "profile": self.settings.profile.name,
            "model": self.settings.profile.model,
            "signature": self.signature,
            "signature_human": self.signature_human,
            "memory_hit": self.memory_hit,
            "memory_outcome": self.memory_outcome,
            "status": self.status,
            "attempts": self.attempts,
            "fixed_at_attempt": self.fixed_at_attempt,
            "model_calls": self.model_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "duration_s": round(self.duration_s, 2),
            "conversation_id": self.conversation_id,
            "trace_id": self.trace_id,
            "notes": self.notes,
            "steps": self.steps,
        }

    def save(self) -> Path:
        runs_dir = Path(self.settings.runs_dir)
        runs_dir.mkdir(parents=True, exist_ok=True)
        path = runs_dir / f"{self.run_id}.json"
        path.write_text(json.dumps(self.payload(), indent=2))
        return path


def _hex32(trace_id) -> str:
    """Sentry hands back either an int or a 32-char hex string depending on SDK version."""
    if isinstance(trace_id, str):
        return trace_id.lower()
    return format(trace_id, "032x")


@contextmanager
def agent_span(recorder: Recorder, input_text: str):
    """The gen_ai.invoke_agent span. Everything else nests inside it."""
    messages = [{"role": "user", "parts": [{"type": "text", "content": input_text}]}]
    with sentry_sdk.start_span(
        name=f"invoke_agent {AGENT_NAME}",
        attributes={
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.pipeline.name": "build-repair",
            "gen_ai.input.messages": json.dumps(messages),
            "patchbay.run_id": recorder.run_id,
            "patchbay.repo": recorder.settings.repo.name,
            "patchbay.failure_signature": recorder.signature,
        },
    ) as span:
        if getattr(span, "trace_id", None):
            recorder.trace_id = _hex32(span.trace_id)
            template = getattr(recorder.settings, "trace_url_template", "")
            if template:
                recorder.trace_url = template.replace("{trace_id}", recorder.trace_id)
        yield span
        span.set_attribute(
            "gen_ai.output.messages",
            json.dumps(
                [
                    {
                        "role": "assistant",
                        "parts": [
                            {
                                "type": "text",
                                "content": f"{recorder.status} in {recorder.attempts} attempt(s), "
                                f"{recorder.model_calls} model call(s), "
                                f"{recorder.input_tokens + recorder.output_tokens} tokens",
                            }
                        ],
                    }
                ]
            ),
        )
        span.set_attribute("gen_ai.usage.input_tokens", recorder.input_tokens)
        span.set_attribute("gen_ai.usage.output_tokens", recorder.output_tokens)
        span.set_attribute("patchbay.status", recorder.status)
        span.set_attribute("patchbay.attempts", recorder.attempts)
        span.set_attribute("patchbay.memory_hit", recorder.memory_hit)
        span.set_attribute("patchbay.tokens_total", recorder.input_tokens + recorder.output_tokens)
        span.set_attribute("patchbay.cost_usd", round(recorder.cost_usd, 6))
        if getattr(recorder.settings, "skill_names", None):
            span.set_attribute("patchbay.skills", ",".join(recorder.settings.skill_names))
        if not recorder.status.startswith("fixed"):
            span.status = "error"
            span.set_attribute("error.type", f"patchbay.{recorder.status}")
    # The root span only closes when this block exits, and a span that is still
    # open when the flush runs can be dropped on the way out. That is how a run
    # once left a trace id in its journal that resolved to an empty page, so the
    # flush belongs here, after the span is closed, not inside _finish.
    flush()


@contextmanager
def chat_span(recorder: Recorder, system: str, messages: list[dict], tools: list[dict]):
    """One model request. Ends before any tool runs, so model latency stays clean."""
    model = recorder.settings.profile.model
    provider = recorder.settings.profile.provider
    input_messages = [
        {
            "role": m["role"],
            "parts": [{"type": "text", "content": m.get("content", "")}],
        }
        for m in messages
    ]
    with sentry_sdk.start_span(
        name=f"chat {model}",
        attributes={
            "sentry.op": "gen_ai.chat",
            "gen_ai.operation.name": "chat",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.provider.name": provider,
            "gen_ai.request.model": model,
            "gen_ai.request.temperature": recorder.settings.profile.temperature,
            "gen_ai.request.max_tokens": recorder.settings.profile.max_output_tokens,
            "gen_ai.system_instructions": system,
            "gen_ai.input.messages": json.dumps(input_messages),
            "gen_ai.tool.definitions": json.dumps(tools),
            "patchbay.step": len(recorder.steps) + 1,
            "patchbay.attempt": recorder.attempts,
        },
    ) as span:
        if getattr(span, "trace_id", None):
            recorder.trace_id = _hex32(span.trace_id)
        yield span


@contextmanager
def tool_span(recorder: Recorder, name: str, description: str, args: dict):
    with sentry_sdk.start_span(
        name=f"execute_tool {name}",
        attributes={
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.tool.name": name,
            "gen_ai.tool.description": description,
            "gen_ai.tool.call.arguments": json.dumps(args, default=str)[:8000],
            "patchbay.attempt": recorder.attempts,
        },
    ) as span:
        if getattr(span, "trace_id", None):
            recorder.trace_id = _hex32(span.trace_id)
        yield span


def set_conversation(recorder: Recorder, conversation_id: str) -> None:
    """Group every run on the same failure into one Sentry Conversation, so the
    cold run and the warm memory run sit side by side with their token counts."""
    recorder.conversation_id = conversation_id
    try:
        sentry_sdk.ai.set_conversation_id(conversation_id)
    except Exception:  # older SDKs, or no DSN: not worth failing a repair over
        pass


def flush() -> None:
    try:
        sentry_sdk.flush(timeout=5)
    except Exception:
        pass


def as_dict(completion) -> dict:
    return asdict(completion)
