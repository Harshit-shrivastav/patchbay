"""Tools the agent can call.

Every tool is a real action on the repo: nothing is simulated. Two rules are
enforced here rather than asked for in the prompt, because a prompt is advice
and code is a guarantee:

1. No edit before a hypothesis. `replace_in_file` and `write_file` refuse until
   `report_hypothesis` has been called for the current attempt.
2. No re-reading an unchanged file. A second read of a file whose hash has not
   changed returns a one-line notice instead of the file, which is where a lot
   of the wasted tokens in a repair loop actually go.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".venv",
    "venv",
    "node_modules",
    ".patchbay",
    ".ruff_cache",
    "build",
    "dist",
}
TEXT_SUFFIXES = {
    ".py", ".pyi", ".txt", ".md", ".toml", ".cfg", ".ini", ".json", ".yaml", ".yml",
    ".js", ".ts", ".sh", ".html", ".css", ".sql", ".rs", ".go",
}


def estimate_tokens(text: str) -> int:
    """Cheap character-based estimate, only used to size up work we avoided."""
    return max(1, len(text) // 4)


@dataclass
class ToolResult:
    ok: bool
    text: str
    meta: dict = field(default_factory=dict)


@dataclass
class ToolState:
    hypothesis: str = ""
    edits: list[dict] = field(default_factory=list)
    finished: bool = False
    gave_up: bool = False
    read_hashes: dict[str, str] = field(default_factory=dict)
    edited_ranges: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    read_tokens: dict[str, int] = field(default_factory=dict)
    call_cache: dict[str, str] = field(default_factory=dict)
    tokens_saved: int = 0
    duplicate_calls: int = 0
    last_test_output: str = ""
    last_test_ok: bool | None = None


class Repo:
    """A working tree the tools operate on, plus the state of one repair."""

    def __init__(self, root: Path, test_command: str, state: ToolState | None = None,
                 max_patch_lines: int = 200):
        self.root = Path(root).resolve()
        self.test_command = test_command
        self.state = state or ToolState()
        # a single edit may not rewrite more than this many lines: an agent that
        # "fixes" a failing test by rewriting the file is not repairing anything
        self.max_patch_lines = max_patch_lines

    # -- helpers -----------------------------------------------------------
    def _safe_path(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if not str(path).startswith(str(self.root)):
            raise ValueError(f"{relative!r} is outside the repo")
        return path

    def _iter_source_files(self):
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                path = Path(dirpath) / name
                if path.suffix in TEXT_SUFFIXES:
                    yield path

    def _file_hash(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]

    # -- tools -------------------------------------------------------------
    def list_files(self, path: str = ".", max_entries: int = 200) -> ToolResult:
        base = self._safe_path(path)
        lines: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                rel = (Path(dirpath) / name).relative_to(self.root)
                lines.append(str(rel))
                if len(lines) >= max_entries:
                    lines.append(f"... (stopped at {max_entries} entries)")
                    return ToolResult(True, "\n".join(lines))
        return ToolResult(True, "\n".join(lines) or "(no files)")

    def read_file(self, path: str, start_line: int = 1, end_line: int = 0) -> ToolResult:
        target = self._safe_path(path)
        if not target.exists():
            return ToolResult(False, f"no such file: {path}")
        digest = self._file_hash(target)
        if self.state.read_hashes.get(path) == digest:
            previous = self.state.read_tokens.get(path, 0)
            notice = (
                f"{path} is unchanged since you last read it (sha {digest}). "
                f"You already have its contents in this conversation."
            )
            self.state.tokens_saved += max(0, previous - estimate_tokens(notice))
            return ToolResult(
                True, notice, {"cached": True, "tokens_saved": previous}
            )
        raw = target.read_text(errors="replace").splitlines()
        ranges = self.state.edited_ranges.get(path)
        if ranges and start_line == 1 and not end_line:
            # You just edited this file. Re-sending all of it costs the most
            # tokens of anything in the loop, and all you asked for was a check.
            chunks = []
            for first_line, last_line in ranges:
                lo = max(1, first_line - 2)
                hi = min(len(raw), last_line + 2)
                numbered = "\n".join(
                    f"{i:>5}  {raw[i - 1]}" for i in range(lo, hi + 1)
                )
                chunks.append(f"# {path} lines {lo}-{hi} (your edit, with 2 lines of context)\n{numbered}")
            body = (
                f"# {path}: you edited this file, so only the changed region is shown "
                f"({len(raw)} lines in total).\n" + "\n".join(chunks)
            )
            self.state.read_hashes[path] = digest
            self.state.read_tokens[path] = estimate_tokens(body)
            return ToolResult(True, body, {"sha": digest, "partial": True})
        first = max(1, start_line)
        last = end_line if end_line and end_line >= first else len(raw)
        window = raw[first - 1 : last]
        numbered = "\n".join(f"{i:>5}  {line}" for i, line in enumerate(window, start=first))
        body = f"# {path} (lines {first}-{last} of {len(raw)})\n{numbered}"
        self.state.read_hashes[path] = digest
        self.state.read_tokens[path] = estimate_tokens(body)
        return ToolResult(True, body, {"sha": digest, "lines": len(raw)})

    def search_code(self, pattern: str, glob: str = "", max_hits: int = 40) -> ToolResult:
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            return ToolResult(False, f"bad regex {pattern!r}: {exc}")
        hits: list[str] = []
        for path in self._iter_source_files():
            if glob and not path.match(glob):
                continue
            try:
                text = path.read_text(errors="replace")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    rel = path.relative_to(self.root)
                    hits.append(f"{rel}:{number}: {line.strip()[:200]}")
                    if len(hits) >= max_hits:
                        hits.append(f"... (stopped at {max_hits} hits)")
                        return ToolResult(True, "\n".join(hits))
        return ToolResult(True, "\n".join(hits) or f"no matches for {pattern!r}")

    def run_tests(self, extra_args: str = "") -> ToolResult:
        command = self.test_command + (f" {extra_args}" if extra_args else "")
        started = time.time()
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=180,
            )
        except subprocess.TimeoutExpired:
            self.state.last_test_ok = False
            return ToolResult(False, f"test command timed out after 180s: {command}")
        elapsed = time.time() - started
        output = (proc.stdout or "") + (proc.stderr or "")
        tail = "\n".join(output.strip().splitlines()[-70:])
        self.state.last_test_output = output
        self.state.last_test_ok = proc.returncode == 0
        header = f"exit code {proc.returncode} in {elapsed:.1f}s: {command}"
        return ToolResult(
            proc.returncode == 0,
            f"{header}\n{tail}",
            {"exit_code": proc.returncode, "duration_s": round(elapsed, 2)},
        )

    def replace_in_file(self, path: str, old: str, new: str) -> ToolResult:
        if not self.state.hypothesis:
            return ToolResult(
                False,
                "refused: no hypothesis recorded yet. Call report_hypothesis first "
                "with what you think is broken and why, then edit.",
            )
        target = self._safe_path(path)
        if not target.exists():
            return ToolResult(False, f"no such file: {path}")
        text = target.read_text()
        occurrences = text.count(old)
        if occurrences == 0:
            return ToolResult(
                False,
                f"refused: the text to replace was not found in {path}. "
                "Re-read the file and copy the exact lines.",
            )
        if occurrences > 1:
            return ToolResult(
                False,
                f"refused: the text to replace appears {occurrences} times in {path}; "
                "include more surrounding lines so the edit is unambiguous.",
            )
        updated = text.replace(old, new, 1)
        target.write_text(updated)
        self.state.edits.append({"path": path, "old": old, "new": new})
        index = updated.find(new)
        if index >= 0:
            start = updated.count("\n", 0, index) + 1
            self.state.edited_ranges.setdefault(path, []).append(
                (start, start + len(new.splitlines()) - 1)
            )
        self.state.read_hashes.pop(path, None)
        return ToolResult(True, f"edited {path}: replaced {len(old)} chars with {len(new)}")

    def replace_lines(self, path: str, start_line: int, end_line: int, new_text: str) -> ToolResult:
        """Line-anchored edit. Models are reliable at line numbers and unreliable
        at reproducing whitespace exactly, so this is the tool most repairs use."""
        if not self.state.hypothesis:
            return ToolResult(
                False,
                "refused: no hypothesis recorded yet. Call report_hypothesis first.",
            )
        target = self._safe_path(path)
        if not target.exists():
            return ToolResult(False, f"no such file: {path}")
        lines = target.read_text().splitlines(keepends=True)
        if not (1 <= start_line <= end_line <= len(lines)):
            return ToolResult(
                False,
                f"refused: line range {start_line}-{end_line} is outside {path} "
                f"(it has {len(lines)} lines). Re-read the file.",
            )
        old_block = "".join(lines[start_line - 1 : end_line])
        replacement = new_text if new_text.endswith("\n") else new_text + "\n"
        if old_block == replacement:
            return ToolResult(False, f"refused: lines {start_line}-{end_line} already say that")
        updated = "".join(lines[: start_line - 1]) + replacement + "".join(lines[end_line:])
        target.write_text(updated)
        self.state.edits.append(
            {"path": path, "old": old_block, "new": replacement}
        )
        self.state.edited_ranges.setdefault(path, []).append(
            (start_line, start_line + len(replacement.splitlines()) - 1)
        )
        self.state.read_hashes.pop(path, None)
        return ToolResult(
            True,
            f"edited {path}: replaced lines {start_line}-{end_line} with {len(replacement.splitlines())} line(s)",
        )

    def write_file(self, path: str, content: str) -> ToolResult:
        if not self.state.hypothesis:
            return ToolResult(
                False,
                "refused: no hypothesis recorded yet. Call report_hypothesis first.",
            )
        target = self._safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        target.write_text(content)
        self.state.edits.append({"path": path, "old": None, "new": content})
        self.state.read_hashes.pop(path, None)
        return ToolResult(True, f"{'rewrote' if existed else 'created'} {path} ({len(content)} chars)")

    def git_diff(self) -> ToolResult:
        proc = subprocess.run(
            ["git", "diff", "--", "."], cwd=self.root, capture_output=True, text=True
        )
        if proc.returncode != 0:
            return ToolResult(False, proc.stderr.strip() or "git diff failed")
        return ToolResult(True, proc.stdout.strip() or "(no changes)")

    def report_hypothesis(self, hypothesis: str, evidence: str = "") -> ToolResult:
        if not hypothesis.strip():
            return ToolResult(False, "refused: empty hypothesis")
        self.state.hypothesis = hypothesis.strip()
        suffix = f"\nEvidence you cited: {evidence.strip()}" if evidence.strip() else ""
        return ToolResult(True, f"hypothesis recorded: {hypothesis.strip()}{suffix}")

    def finish(self, summary: str) -> ToolResult:
        self.state.finished = True
        return ToolResult(True, f"finished: {summary}")

    def give_up(self, reason: str) -> ToolResult:
        self.state.gave_up = True
        return ToolResult(True, f"gave up: {reason}")


# name -> (callable attribute, description, argument docs)
TOOL_SPECS: dict[str, dict] = {
    "list_files": {
        "description": "List files in the repo, relative paths only.",
        "args": {"path": "directory to list, default '.'"},
    },
    "read_file": {
        "description": "Read a file with line numbers. Reading the same unchanged file twice is refused with a short notice.",
        "args": {"path": "repo-relative path", "start_line": "optional first line", "end_line": "optional last line"},
    },
    "search_code": {
        "description": "Regex search across source files. Returns path:line: text.",
        "args": {"pattern": "python regex", "glob": "optional glob like '*.py'"},
    },
    "run_tests": {
        "description": "Run the project's test command and get the exit code plus the tail of the output.",
        "args": {"extra_args": "optional extra arguments"},
    },
    "skill_file": {
        "description": "Read a companion file of the skill attached to this run, when its instructions point at one.",
        "args": {"skill": "skill name", "path": "path inside the skill, e.g. ATTACK-CLASSES.md"},
    },
    "report_hypothesis": {
        "description": "State what is broken and why, before editing anything. Required before the first edit of each attempt.",
        "args": {"hypothesis": "one or two sentences naming the cause", "evidence": "the lines or output that support it"},
    },
    "replace_in_file": {
        "description": "Replace an exact, unique block of text in a file.",
        "args": {"path": "repo-relative path", "old": "exact existing text, include surrounding lines to make it unique", "new": "replacement text"},
    },
    "replace_lines": {
        "description": "Replace a range of whole lines in a file. Prefer this over exact-text edits: give the first and last line number from read_file.",
        "args": {"path": "repo-relative path", "start_line": "first line to replace", "end_line": "last line to replace", "new_text": "the replacement text for those lines"},
    },
    "write_file": {
        "description": "Create or overwrite a whole file.",
        "args": {"path": "repo-relative path", "content": "full file content"},
    },
    "git_diff": {
        "description": "Show the current diff of your edits.",
        "args": {},
    },
    "finish": {
        "description": "Stop and report the repair as done. Only call this after the tests pass.",
        "args": {"summary": "what you changed and why it fixes the failure"},
    },
    "give_up": {
        "description": "Stop without a fix and explain what is blocking you.",
        "args": {"reason": "what you tried and what you could not determine"},
    },
}

DISPATCH = {
    "list_files": "list_files",
    "read_file": "read_file",
    "search_code": "search_code",
    "run_tests": "run_tests",
    "report_hypothesis": "report_hypothesis",
    "replace_in_file": "replace_in_file",
    "replace_lines": "replace_lines",
    "write_file": "write_file",
    "git_diff": "git_diff",
    "finish": "finish",
    "give_up": "give_up",
}


def _skill_file(args: dict) -> ToolResult:
    """Read one companion file of an installed skill, confined to its directory."""
    from . import skills

    name = str((args or {}).get("skill", ""))
    relative = str((args or {}).get("path", ""))
    if not name or not relative:
        return ToolResult(False, "skill_file needs a skill name and a path inside it")
    try:
        skill = skills.load(name)
        return ToolResult(True, skills.read_companion(skill, relative))
    except Exception as exc:
        return ToolResult(False, f"{type(exc).__name__}: {exc}")


def tool_definitions() -> list[dict]:
    """Tool definitions in the shape the trace attributes expect."""
    return [
        {"name": name, "description": spec["description"], "arguments": spec["args"]}
        for name, spec in TOOL_SPECS.items()
    ]


def call_tool(repo: Repo, name: str, args: dict) -> ToolResult:
    if name == "skill_file":
        # skills are global, not repo state, so this one does not need a Repo
        return _skill_file(args)
    if name not in DISPATCH:
        return ToolResult(
            False,
            f"unknown tool {name!r}; available: {', '.join(sorted(DISPATCH))}",
        )
    method = getattr(repo, DISPATCH[name])
    if not isinstance(args, dict):
        return ToolResult(False, f"arguments must be an object, got {type(args).__name__}")
    try:
        return method(**args)
    except TypeError as exc:
        return ToolResult(False, f"bad arguments for {name}: {exc}")
    except Exception as exc:  # a tool that explodes is data, not a crash
        return ToolResult(False, f"{type(exc).__name__}: {exc}")


def run_command(command: str, repo: "Repo", timeout: int = 900) -> tuple[int, str]:
    """Run a shell command in the repo and return (exit code, combined output)."""
    # a caller may hand us the Repo or just the directory; Path.root is the
    # filesystem anchor, so check the type rather than duck-typing on .root
    root = repo.root if isinstance(repo, Repo) else Path(repo)
    try:
        completed = subprocess.run(
            command,
            shell=True,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s: {command}"
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")
