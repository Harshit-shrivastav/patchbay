"""Isolation.

The agent edits files and runs build commands. Doing that in the user's working
tree means an interrupted run leaves half a patch behind. So a run happens in a
detached git worktree of HEAD (or a temp copy when the repo is not git), and the
user's tree is only touched when they ask for the result with `--apply`.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Workspace:
    path: Path
    origin: Path
    kind: str  # "worktree" or "copy" or "in-place"
    branch: str = ""

    def cleanup(self) -> None:
        if self.kind == "worktree":
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(self.path)],
                cwd=self.origin,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "worktree", "prune"], cwd=self.origin, capture_output=True, text=True
            )
        elif self.kind == "copy" and self.path.exists():
            shutil.rmtree(self.path, ignore_errors=True)

    def diff(self) -> str:
        proc = subprocess.run(
            ["git", "diff", "--", "."], cwd=self.path, capture_output=True, text=True
        )
        return proc.stdout if proc.returncode == 0 else ""

    def changed_files(self) -> list[str]:
        proc = subprocess.run(
            ["git", "status", "--porcelain"], cwd=self.path, capture_output=True, text=True
        )
        if proc.returncode != 0:
            return []
        files = []
        for line in proc.stdout.splitlines():
            if not line.strip():
                continue
            path = line[3:].strip()
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            files.append(path)
        return files

    def apply_to_origin(self) -> list[str]:
        """Copy the changed files back into the original tree. Explicit, never implicit."""
        copied = []
        if self.kind == "in-place" or self.path.resolve() == self.origin.resolve():
            # the run edited the tree directly; there is nothing to copy back
            return copied
        for rel in self.changed_files():
            src = self.path / rel
            dst = self.origin / rel
            if src.resolve() == dst.resolve():
                continue
            if not src.exists():
                if dst.exists():
                    dst.unlink()
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied.append(rel)
        return copied


def _is_git(repo: Path) -> bool:
    return (Path(repo) / ".git").exists()


def create(repo: Path, isolate: bool = True) -> Workspace:
    repo = Path(repo).resolve()
    if not isolate:
        return Workspace(path=repo, origin=repo, kind="in-place")
    if _is_git(repo):
        name = f"patchbay-{uuid.uuid4().hex[:8]}"
        target = Path(tempfile.gettempdir()) / name
        proc = subprocess.run(
            ["git", "worktree", "add", "--detach", str(target), "HEAD"],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            return Workspace(path=target, origin=repo, kind="worktree")
        # fall through to a copy: an old git, a dirty index, a bare repo
    target = Path(tempfile.mkdtemp(prefix="patchbay-copy-"))
    shutil.copytree(
        repo,
        target,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", "node_modules", ".venv"),
    )
    if _is_git(repo):
        subprocess.run(["git", "init", "-q"], cwd=target, capture_output=True, text=True)
        subprocess.run(["git", "add", "-A"], cwd=target, capture_output=True, text=True)
        subprocess.run(
            ["git", "-c", "user.email=patchbay@local", "-c", "user.name=patchbay",
             "commit", "-qm", "patchbay snapshot"],
            cwd=target, capture_output=True, text=True,
        )
    return Workspace(path=target, origin=repo, kind="copy")
