"""Model backends.

One narrow interface, two implementations: a real OpenAI-compatible client with
retries and rate-limit handling, and a scripted stub. The stub exists so the
loop, the tracing and the tests can run with no network and no key, and so a
recorded run can be replayed exactly.
"""

from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass, field

import httpx

from .config import ModelProfile, RetryPolicy


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class Completion:
    text: str
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    response_id: str = ""
    finish_reason: str = "stop"
    attempts: int = 1
    raw: dict = field(default_factory=dict)


class ModelError(RuntimeError):
    """A provider failure, classified so the loop knows whether to stop.

    kind is one of: auth, rate_limited, server, network, payload.
    """

    def __init__(self, message: str, kind: str = "server", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status

    @property
    def retryable(self) -> bool:
        return self.kind in ("rate_limited", "server", "network")


def _classify(status: int, body: str) -> ModelError:
    lowered = body.lower()
    if status in (401, 403) or "unauthorized" in lowered or "invalid api key" in lowered:
        return ModelError(f"{status} from provider: {body[:400]}", "auth", status)
    if status == 429 or "rate limit" in lowered or "quota" in lowered:
        return ModelError(f"{status} from provider: {body[:400]}", "rate_limited", status)
    if 500 <= status < 600:
        return ModelError(f"{status} from provider: {body[:400]}", "server", status)
    return ModelError(f"{status} from provider: {body[:400]}", "payload", status)


class OpenAICompatClient:
    """Talks to any /chat/completions endpoint: Gemini, Groq, OpenRouter, vLLM.

    Retries rate limits and server errors with exponential backoff and honours
    Retry-After when the provider sends it. Auth errors are never retried: the
    same key will fail the same way, and retrying only burns time.
    """

    def __init__(
        self,
        profile: ModelProfile,
        api_key: str | None,
        retry: RetryPolicy | None = None,
        sleep=time.sleep,
    ):
        if not api_key:
            raise ModelError(
                f"{profile.api_key_env} is not set; export it or pass --profile stub",
                "auth",
            )
        self.profile = profile
        self.api_key = api_key
        self.retry = retry or RetryPolicy()
        self._sleep = sleep

    def _payload(self, system: str, messages: list[dict]) -> dict:
        return {
            "model": self.profile.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": self.profile.temperature,
            "max_tokens": self.profile.max_output_tokens,
        }

    def complete(self, system: str, messages: list[dict]) -> Completion:
        url = f"{self.profile.base_url.rstrip('/')}/chat/completions"
        payload = self._payload(system, messages)
        last: ModelError | None = None
        for attempt in range(1, self.retry.attempts + 1):
            try:
                response = httpx.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=self.retry.timeout,
                )
            except httpx.HTTPError as exc:
                last = ModelError(f"request to {url} failed: {exc}", "network")
            else:
                if response.status_code < 400:
                    return self._parse(response, attempt)
                last = _classify(response.status_code, response.text)
                if not last.retryable:
                    raise last
                retry_after = response.headers.get("retry-after")
                delay = self._delay(attempt, retry_after)
            if attempt < self.retry.attempts:
                self._sleep(self._delay(attempt, None))
        raise last or ModelError("provider call failed", "server")

    def _delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), self.retry.max_delay)
            except ValueError:
                pass
        base = self.retry.base_delay * (2 ** (attempt - 1))
        return min(base + random.uniform(0, 0.4), self.retry.max_delay)

    def _parse(self, response, attempt: int) -> Completion:
        try:
            data = response.json()
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
        except (ValueError, KeyError, IndexError) as exc:
            raise ModelError(
                f"unexpected provider payload: {response.text[:400]}", "payload"
            ) from exc
        raw_usage = data.get("usage") or {}
        usage = Usage(
            input_tokens=int(raw_usage.get("prompt_tokens") or 0),
            output_tokens=int(raw_usage.get("completion_tokens") or 0),
            reasoning_tokens=int(
                (raw_usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
                or 0
            ),
        )
        return Completion(
            text=text,
            usage=usage,
            model=data.get("model") or self.profile.model,
            response_id=data.get("id", ""),
            finish_reason=choice.get("finish_reason") or "stop",
            attempts=attempt,
            raw=data,
        )


class AnthropicClient:
    """Anthropic's messages API. Same interface, different wire format.

    The loop speaks one flat text protocol, so tool results become user turns
    labelled as tool output. That keeps the agent logic provider-neutral.
    """

    def __init__(self, profile: ModelProfile, api_key: str, retry: RetryPolicy):
        self.profile = profile
        self.api_key = api_key
        self.retry = retry
        self._sleep = time.sleep

    def _messages(self, messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for message in messages:
            role = message.get("role", "user")
            content = message.get("content", "")
            if isinstance(content, list):
                content = "\n".join(
                    part.get("text", "") for part in content if isinstance(part, dict)
                )
            if role == "system":
                continue
            if role == "tool":
                out.append({"role": "user", "content": f"[tool result] {content}"})
            elif role in ("user", "assistant"):
                out.append({"role": role, "content": str(content)})
            else:
                out.append({"role": "user", "content": str(content)})
        if not out or out[0]["role"] != "user":
            out.insert(0, {"role": "user", "content": "Begin."})
        # the API wants alternating turns
        merged: list[dict] = []
        for message in out:
            if merged and merged[-1]["role"] == message["role"]:
                merged[-1]["content"] += "\n\n" + message["content"]
            else:
                merged.append(dict(message))
        return merged

    def complete(self, system: str, messages: list[dict]) -> Completion:
        url = f"{self.profile.base_url.rstrip('/')}/v1/messages"
        payload = {
            "model": self.profile.model,
            "max_tokens": self.profile.max_output_tokens,
            "temperature": self.profile.temperature,
            "system": system,
            "messages": self._messages(messages),
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        last: ModelError | None = None
        for attempt in range(1, self.retry.attempts + 1):
            try:
                response = httpx.post(url, json=payload, headers=headers, timeout=self.retry.timeout)
            except httpx.HTTPError as exc:
                last = ModelError(f"request to {url} failed: {exc}", "network")
            else:
                if response.status_code < 400:
                    body = response.json()
                    text = "".join(
                        block.get("text", "")
                        for block in body.get("content", [])
                        if isinstance(block, dict)
                    )
                    usage = body.get("usage", {}) or {}
                    return Completion(
                        text=text,
                        usage=Usage(
                            input_tokens=int(usage.get("input_tokens", 0) or 0),
                            output_tokens=int(usage.get("output_tokens", 0) or 0),
                        ),
                        model=body.get("model", self.profile.model),
                        response_id=body.get("id", ""),
                        finish_reason=body.get("stop_reason", "stop"),
                        attempts=attempt,
                        raw=body,
                    )
                last = _classify(response.status_code, response.text)
                if not last.retryable:
                    raise last
            if attempt < self.retry.attempts:
                self._sleep(self._delay(attempt, None))
        raise last or ModelError("provider call failed", "server")

    def _delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 30.0)
            except ValueError:
                pass
        base = min(self.retry.base_delay * (2 ** (attempt - 1)), self.retry.max_delay)
        return base + random.uniform(0, base / 2)


class StubClient:
    """Replays canned actions so the harness is testable without a provider."""

    def __init__(self, script: list[dict] | None = None, chars_per_token: int = 4, fail_times: int = 0):
        self.script = script or []
        self.index = 0
        self.chars_per_token = chars_per_token
        self.fail_times = fail_times
        self.calls = 0
        self.profile = ModelProfile(
            name="stub", base_url="", model="stub-replay", api_key_env="", provider="stub"
        )

    def complete(self, system: str, messages: list[dict]) -> Completion:
        self.calls += 1
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ModelError("429 from provider: rate limited", "rate_limited", 429)
        if self.index >= len(self.script):
            action = {"tool": "give_up", "args": {"reason": "stub script exhausted"}}
        else:
            action = self.script[self.index]
            self.index += 1
        text = json.dumps(action)
        prompt_chars = len(system) + sum(len(json.dumps(m)) for m in messages)
        return Completion(
            text=text,
            usage=Usage(
                input_tokens=max(1, prompt_chars // self.chars_per_token),
                output_tokens=max(1, len(text) // self.chars_per_token),
            ),
            model="stub-replay",
            response_id=f"stub-{self.index}",
        )


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def parse_action(text: str) -> dict:
    """Pull one JSON action out of a model reply.

    Models wrap JSON in prose or fences often enough that a strict json.loads
    fails maybe one reply in ten. Failing that way costs a whole attempt, so the
    parse is tolerant and the failure is reported as a broken tool call.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("empty reply")
    candidates = [text]
    candidates.extend(re.findall(r"```(?:json)?\s*(.*?)```", text, re.DOTALL))
    match = _JSON_BLOCK.search(text)
    if match:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and ("tool" in data or "args" in data):
            return data
    raise ValueError(f"no JSON action in reply: {text[:200]!r}")


def build_client(settings):
    if settings.profile.name == "stub":
        return StubClient()
    if settings.profile.provider == "anthropic":
        return AnthropicClient(settings.profile, settings.api_key, settings.retry)
    return OpenAICompatClient(settings.profile, settings.api_key, settings.retry)
