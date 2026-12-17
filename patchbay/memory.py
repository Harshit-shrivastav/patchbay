"""Failure signatures and the memory of fixes that worked.

A failure signature is a stable hash of what makes a failure that failure: the
exception type, the message with its numbers and paths flattened, the failing
test ids, and the top frames of the traceback. Line numbers are deliberately
excluded, because the same bug moves around when a file is edited above it.

The store maps a signature to a verified repair: the edits that turned the suite
green, plus the evidence from the run that proved it. A later run with a
matching signature replays those edits and verifies them with the tests. If they
pass, the run needed no model call at all. If they fail, the recipe is
discarded and its confidence drops.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class Failure:
    exception_type: str = ""
    message: str = ""
    test_ids: list[str] = field(default_factory=list)
    frames: list[str] = field(default_factory=list)
    raw: str = ""


_FAILED_LINE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)")
_SHORT_LINE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)\s+-\s+(.*)$")
_EXC_LINE = re.compile(r"^E\s+([A-Za-z_][\w.]*(?:Error|Exception|Warning|Failure|Interrupt))(?::\s*(.*))?$")
_FRAME_LINE = re.compile(r"^(\S+\.py):(\d+): in (\w+)")
_PATH_NOISE = re.compile(r"0x[0-9a-f]+|(?:[A-Za-z]:)?(?:/[\w.\-]+)+/?|\b\d+\b")


def parse_failure(output: str) -> Failure:
    """Pull the useful parts out of pytest output. Tolerant of other runners:
    if nothing matches, the raw tail is still handed to the model."""
    failure = Failure(raw=output)
    test_ids: list[str] = []
    for line in output.splitlines():
        if match := _SHORT_LINE.match(line.strip()):
            test_ids.append(match.group(1))
            if not failure.message:
                failure.message = match.group(2).strip()
        elif match := _FAILED_LINE.match(line.strip()):
            test_ids.append(match.group(1))
        if match := _EXC_LINE.match(line.rstrip()):
            failure.exception_type = match.group(1)
            if match.group(2):
                failure.message = match.group(2).strip()
    frames = []
    for line in output.splitlines():
        if match := _FRAME_LINE.match(line.strip()):
            frames.append(f"{Path(match.group(1)).name}:{match.group(3)}")
    failure.test_ids = sorted(set(test_ids))
    failure.frames = frames[-6:]
    if not failure.exception_type:
        for line in reversed(output.splitlines()):
            if re.match(r"^[A-Za-z_][\w.]*(Error|Exception)\b", line.strip()):
                failure.exception_type = line.strip().split(":")[0]
                break
    return failure


def normalize_message(message: str) -> str:
    text = _PATH_NOISE.sub("<n>", message or "")

    return re.sub(r"\s+", " ", text).strip()[:160]


def signature(failure: Failure) -> tuple[str, str]:
    """Return (hash, human-readable label)."""
    key = {
        "exc": failure.exception_type,
        "msg": normalize_message(failure.message),
        "tests": failure.test_ids[:4],
        "frames": failure.frames[:3],
    }
    digest = hashlib.sha256(
        json.dumps(key, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    frame = failure.frames[0] if failure.frames else "no-frame"
    test = failure.test_ids[0] if failure.test_ids else "no-test"
    human = f"{failure.exception_type or 'failure'} at {frame} ({test})"
    return digest, human


@dataclass
class Recipe:
    edits: list[dict]
    summary: str = ""
    attempts: int = 0
    model_calls: int = 0
    tokens: int = 0
    duration_s: float = 0.0
    repo: str = ""
    model: str = ""
    first_fixed_at: str = ""


@dataclass
class MemoryEntry:
    signature: str
    human: str
    recipe: Recipe
    hits: int = 0
    misses: int = 0
    last_used: str = ""


class MemoryStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._data: dict[str, MemoryEntry] = {}
        self.load()

    def all(self) -> list[MemoryEntry]:
        """Every recipe this store holds, newest first by last use."""
        return sorted(self._data.values(), key=lambda e: e.recipe.last_used or "", reverse=True)

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return
        for sig, entry in raw.items():
            try:
                recipe = Recipe(**entry["recipe"])
                self._data[sig] = MemoryEntry(
                    signature=sig,
                    human=entry.get("human", ""),
                    recipe=recipe,
                    hits=entry.get("hits", 0),
                    misses=entry.get("misses", 0),
                    last_used=entry.get("last_used", ""),
                )
            except (KeyError, TypeError):
                continue

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            sig: {
                "human": entry.human,
                "recipe": asdict(entry.recipe),
                "hits": entry.hits,
                "misses": entry.misses,
                "last_used": entry.last_used,
            }
            for sig, entry in self._data.items()
        }
        self.path.write_text(json.dumps(payload, indent=2))

    def lookup(self, sig: str) -> MemoryEntry | None:
        return self._data.get(sig)

    def record_success(self, sig: str, human: str, recipe: Recipe) -> MemoryEntry:
        existing = self._data.get(sig)
        recipe.first_fixed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = MemoryEntry(
            signature=sig,
            human=human,
            recipe=recipe,
            hits=existing.hits if existing else 0,
            misses=existing.misses if existing else 0,
            last_used=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self._data[sig] = entry
        self.save()
        return entry

    def record_hit(self, sig: str) -> None:
        entry = self._data.get(sig)
        if entry:
            entry.hits += 1
            entry.last_used = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.save()

    def record_miss(self, sig: str, keep: bool = True) -> None:
        entry = self._data.get(sig)
        if not entry:
            return
        entry.misses += 1
        entry.last_used = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if not keep or entry.misses >= 2:
            # Two misses means the world moved on; stop offering this recipe.
            del self._data[sig]
        self.save()

    def forget(self, sig: str) -> bool:
        if sig in self._data:
            del self._data[sig]
            self.save()
            return True
        return False

    def entries(self) -> list[MemoryEntry]:
        return sorted(self._data.values(), key=lambda e: e.last_used, reverse=True)
