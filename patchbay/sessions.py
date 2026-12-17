"""Sessions: what happened in an interactive shell, kept so /resume works.

One JSON file per session under ~/.patchbay/sessions. Small, append-only in
spirit: the shell rewrites the file after each line, which is cheap at this size
and survives a kill -9.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

SESSIONS_DIR = Path.home() / ".patchbay" / "sessions"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


@dataclass
class Session:
    id: str = ""
    started: str = ""
    repo: str = ""
    provider: str = ""
    model: str = ""
    entries: list[dict] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.id:
            self.id = uuid.uuid4().hex[:8]
        if not self.started:
            self.started = _now()

    def say(self, kind: str, text: str) -> None:
        self.entries.append({"ts": _now(), "kind": kind, "text": text})

    def add_run(self, run_id: str) -> None:
        if run_id and run_id not in self.runs:
            self.runs.append(run_id)

    @property
    def title(self) -> str:
        for entry in self.entries:
            if entry["kind"] == "request":
                return entry["text"][:60]
        return "(empty session)"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "started": self.started,
            "repo": self.repo,
            "provider": self.provider,
            "model": self.model,
            "entries": self.entries,
            "runs": self.runs,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Session":
        return cls(
            id=data.get("id", ""),
            started=data.get("started", ""),
            repo=data.get("repo", ""),
            provider=data.get("provider", ""),
            model=data.get("model", ""),
            entries=list(data.get("entries", [])),
            runs=list(data.get("runs", [])),
        )


class SessionStore:
    def __init__(self, directory: Path | str | None = None):
        self.dir = Path(directory) if directory else SESSIONS_DIR

    def path_for(self, session_id: str) -> Path:
        return self.dir / f"{session_id}.json"

    def save(self, session: Session) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.path_for(session.id)
        path.write_text(json.dumps(session.to_dict(), indent=2))
        return path

    def load(self, session_id: str) -> Session:
        path = self.path_for(session_id)
        if not path.exists():
            raise FileNotFoundError(f"no session {session_id!r} in {self.dir}")
        return Session.from_dict(json.loads(path.read_text()))

    def list(self) -> list[Session]:
        if not self.dir.exists():
            return []
        out = []
        for path in sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                out.append(Session.from_dict(json.loads(path.read_text())))
            except (json.JSONDecodeError, OSError):
                continue
        return out

    def latest(self) -> Session | None:
        sessions = self.list()
        return sessions[0] if sessions else None
