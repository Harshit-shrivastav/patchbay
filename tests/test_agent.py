"""End-to-end tests of the loop with the scripted model: no network, no key."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from patchbay.agent import RepairAgent
from patchbay.config import Budget, ModelProfile, Settings
from patchbay.memory import MemoryStore
from patchbay.model import StubClient
from patchbay.tui import Renderer

REPO_SRC = Path(__file__).resolve().parents[1] / "examples" / "shoplite"

FIX_SCRIPT = [
    {"tool": "list_files", "args": {}, "thought": "look at the layout"},
    {"tool": "read_file", "args": {"path": "shoplite/pricing.py"}, "thought": "traceback points here"},
    {"tool": "read_file", "args": {"path": "shoplite/coupons.py"}, "thought": "where the value comes from"},
    {"tool": "report_hypothesis", "args": {
        "hypothesis": "coupons.py returns the raw strings from the ops export, so pricing compares and divides a str",
        "evidence": "TypeError comparing float and str at pricing.apply_coupon"}, "thought": "cause is upstream"},
    {"tool": "replace_in_file", "args": {
        "path": "shoplite/coupons.py",
        "old": "    coupon = lookup(code)\n    return coupon.percent\n\n\ndef min_subtotal(code: str) -> float:\n    coupon = lookup(code)\n    return coupon.min_subtotal",
        "new": "    coupon = lookup(code)\n    return float(coupon.percent)\n\n\ndef min_subtotal(code: str) -> float:\n    coupon = lookup(code)\n    return float(coupon.min_subtotal)"},
     "thought": "cast at the boundary where the strings enter"},
    {"tool": "run_tests", "args": {}, "thought": "verify"},
]


def make_settings(repo: Path, tmp: Path, budget: Budget | None = None) -> Settings:
    profile = ModelProfile(name="stub", base_url="", model="stub-replay", api_key_env="", provider="stub")
    return Settings(
        repo=repo,
        test_command="python -m pytest -q",
        profile=profile,
        budget=budget or Budget(),
        dsn=None,
        memory_path=tmp / "memory.json",
        runs_dir=tmp / "runs",
        isolate=False,
    )


def copy_repo(tmp: Path) -> Path:
    target = tmp / "shoplite"
    shutil.copytree(REPO_SRC, target, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    # a working tree carries the example's own .git, so HEAD is the broken state.
    # A fresh clone ships it as plain files, so build the repo the isolation layer
    # needs and make the broken state its first commit.
    if (target / ".git").exists():
        subprocess.run(["git", "checkout", "--", "."], cwd=target, check=True)
    else:
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=target, check=True)
    subprocess.run(["git", "add", "-A"], cwd=target, check=False)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "broken"],
        cwd=target, check=False,
    )
    return target


def run_agent(repo: Path, tmp: Path, script, use_memory=True, budget=None):
    settings = make_settings(repo, tmp, budget)
    client = StubClient(script)
    agent = RepairAgent(settings, renderer=Renderer(quiet=True, color=False), client=client)
    return agent.run(use_memory=use_memory)


@pytest.fixture()
def sandbox(tmp_path):
    return tmp_path


def test_cold_run_fixes_the_suite(sandbox):
    repo = copy_repo(sandbox)
    result = run_agent(repo, sandbox, FIX_SCRIPT)
    assert result.status == "fixed", result.status
    check = subprocess.run(["python", "-m", "pytest", "-q"], cwd=repo, capture_output=True, text=True)
    assert check.returncode == 0, check.stdout[-800:]
    assert result.model_calls >= 3
    assert result.edits, "the fix should be recorded as edits"


def test_journal_is_written_with_steps(sandbox):
    repo = copy_repo(sandbox)
    result = run_agent(repo, sandbox, FIX_SCRIPT)
    journal = Path(result.journal_path)
    assert journal.exists()
    import json

    data = json.loads(journal.read_text())
    assert data["status"] == "fixed"
    assert data["model_calls"] >= 3
    assert data["input_tokens"] > 0
    kinds = {step["kind"] for step in data["steps"]}
    assert {"model", "tool"} <= kinds


def test_second_run_is_answered_from_memory(sandbox):
    repo = copy_repo(sandbox)
    first = run_agent(repo, sandbox, FIX_SCRIPT)
    assert first.status == "fixed"

    # put the bug back, exactly as a new checkout would arrive
    subprocess.run(["git", "checkout", "--", "."], cwd=repo, check=True)
    second = run_agent(repo, sandbox, [])  # no scripted model calls available
    assert second.status == "fixed-from-memory", second.status
    assert second.model_calls == 0
    assert second.tokens == 0


def test_memory_can_be_disabled(sandbox):
    repo = copy_repo(sandbox)
    run_agent(repo, sandbox, FIX_SCRIPT)
    subprocess.run(["git", "checkout", "--", "."], cwd=repo, check=True)
    result = run_agent(repo, sandbox, FIX_SCRIPT, use_memory=False)
    assert result.status == "fixed"
    assert result.model_calls >= 3


def test_wrong_patch_is_reverted_and_retried(sandbox):
    """A crash-site patch fixes two of the four failing tests. The attempt ends
    without green, so the loop must undo it and look for the real cause."""
    wrong_attempt = [
        {"tool": "read_file", "args": {"path": "shoplite/pricing.py"}, "thought": "read"},
        {"tool": "report_hypothesis", "args": {"hypothesis": "compare as floats at the crash site"}, "thought": "quick patch"},
        {"tool": "replace_in_file", "args": {
            "path": "shoplite/pricing.py",
            "old": "    if amount < coupons.min_subtotal(code):",
            "new": "    if amount < float(coupons.min_subtotal(code)):"}, "thought": "cast here"},
        {"tool": "run_tests", "args": {}, "thought": "check"},
        {"tool": "read_file", "args": {"path": "shoplite/coupons.py"}, "thought": "hmm"},
        {"tool": "run_tests", "args": {}, "thought": "check again"},
        {"tool": "run_tests", "args": {}, "thought": "check again"},
        {"tool": "run_tests", "args": {}, "thought": "check again"},
    ]
    repo = copy_repo(sandbox)
    result = run_agent(repo, sandbox, wrong_attempt + FIX_SCRIPT)
    assert result.status == "fixed", result.status
    assert result.attempts >= 2
    pricing = (repo / "shoplite" / "pricing.py").read_text()
    coupons = (repo / "shoplite" / "coupons.py").read_text()
    assert "float(coupons.min_subtotal(code))" not in pricing, "the wrong patch should be reverted"
    assert "float(coupon.percent)" in coupons


def test_budget_stops_the_loop(sandbox):
    repo = copy_repo(sandbox)
    result = run_agent(repo, sandbox, FIX_SCRIPT, budget=Budget(max_model_calls=2))
    assert result.status.startswith("budget")
    assert result.model_calls <= 2


def test_give_up_is_recorded(sandbox):
    repo = copy_repo(sandbox)
    result = run_agent(repo, sandbox, [{"tool": "give_up", "args": {"reason": "no idea"}, "thought": "stuck"}])
    assert result.status == "gave-up"


def test_no_memory_after_failed_run(sandbox):
    repo = copy_repo(sandbox)
    run_agent(repo, sandbox, [{"tool": "give_up", "args": {"reason": "x"}, "thought": "y"}])
    store = MemoryStore(sandbox / "memory.json")
    assert store.entries() == []
