"""Finding the tests.

A repair tool that only knows pytest is a tool for Python repos. This module
looks at what a repo actually contains and picks the command, plus the way to
rerun just the tests that were failing, which is what the verification pass
needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Runner:
    name: str
    command: str
    # how to run only the given test ids; {ids} is replaced with a joined list
    targeted: str
    marker: str  # a file whose presence suggests this runner

    def targeted_command(self, ids: list[str]) -> str:
        joined = " ".join(ids)
        return self.targeted.format(ids=joined)


RUNNERS: tuple[Runner, ...] = (
    Runner(
        name="pytest",
        command="python -m pytest -q",
        targeted="python -m pytest -q {ids}",
        marker="pytest.ini",
    ),
    Runner(
        name="jest",
        command="npx --no-install jest --ci",
        targeted="npx --no-install jest --ci {ids}",
        marker="jest.config.js",
    ),
    Runner(
        name="cargo",
        command="cargo test --quiet",
        targeted="cargo test --quiet {ids}",
        marker="Cargo.toml",
    ),
    Runner(
        name="go",
        command="go test ./...",
        targeted="go test -run '{ids}' ./...",
        marker="go.mod",
    ),
    Runner(
        name="gradle",
        command="./gradlew test --console=plain",
        targeted="./gradlew test --console=plain --tests '{ids}'",
        marker="build.gradle",
    ),
)


def _has(repo: Path, *names: str) -> bool:
    return any((repo / name).exists() for name in names)


def _package_json_has_tests(repo: Path) -> bool:
    package = repo / "package.json"
    if not package.exists():
        return False
    try:
        return '"test"' in package.read_text(errors="replace")
    except OSError:
        return False


def detect(repo: Path) -> Runner | None:
    """Pick a runner from what is in the repo, cheapest signal first."""
    repo = Path(repo)
    if _has(repo, "pytest.ini", "conftest.py", "pyproject.toml", "setup.cfg", "tox.ini"):
        if _has(repo, "pyproject.toml"):
            try:
                text = (repo / "pyproject.toml").read_text(errors="replace")
            except OSError:
                text = ""
            if "[tool.pytest" in text or "[tool.pytest.ini_options]" in text or "pytest" in text:
                return RUNNERS[0]
        if _has(repo, "pytest.ini", "conftest.py", "setup.cfg", "tox.ini"):
            return RUNNERS[0]
    if _has(repo, "tests") and any((repo / "tests").glob("test_*.py")):
        return RUNNERS[0]
    if any(repo.glob("**/test_*.py")) or any(repo.glob("**/*_test.py")):
        return RUNNERS[0]
    if _has(repo, "Cargo.toml"):
        return next(r for r in RUNNERS if r.name == "cargo")
    if _has(repo, "go.mod"):
        return next(r for r in RUNNERS if r.name == "go")
    if _has(repo, "build.gradle", "build.gradle.kts", "gradlew"):
        return next(r for r in RUNNERS if r.name == "gradle")
    if _has(repo, "jest.config.js", "jest.config.ts") or _package_json_has_tests(repo):
        return next(r for r in RUNNERS if r.name == "jest")
    return None


def detect_test_command(repo: Path) -> str:
    runner = detect(Path(repo))
    return runner.command if runner else ""


def runner_for_command(command: str) -> Runner | None:
    """Map a user-supplied command back to a runner so verification can narrow it."""
    lowered = (command or "").lower()
    if "pytest" in lowered:
        return RUNNERS[0]
    if "jest" in lowered or "npm test" in lowered or "yarn test" in lowered:
        return RUNNERS[1]
    if "cargo test" in lowered:
        return RUNNERS[2]
    if "go test" in lowered:
        return RUNNERS[3]
    if "gradlew" in lowered or "gradle test" in lowered:
        return RUNNERS[4]
    return None


_JEST_ID = re.compile(r"^FAIL\s+(\S+\.(?:js|jsx|ts|tsx))", re.MULTILINE)
_CARGO_ID = re.compile(r"^test (\S+) \.\.\. FAILED", re.MULTILINE)
_GO_ID = re.compile(r"^--- FAIL: (\w+)", re.MULTILINE)


def extract_ids(runner_name: str, output: str) -> list[str]:
    """Test ids for the verification pass, per runner."""
    ids: list[str] = []
    if runner_name == "jest":
        ids = sorted({m.group(1) for m in _JEST_ID.finditer(output)})
    elif runner_name == "cargo":
        ids = sorted({m.group(1) for m in _CARGO_ID.finditer(output)})
    elif runner_name == "go":
        ids = sorted({m.group(1) for m in _GO_ID.finditer(output)})
    return ids
