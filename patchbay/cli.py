"""Command line entry point.

    patchbay fix                      repair the repo in the current directory
    patchbay fix --dry-run            same loop, scripted model, no network
    patchbay fix --ci --summary out.json
    patchbay report --waste           where the tokens went
    patchbay report --html report.html
    patchbay memory                   what failures it already knows how to fix
    patchbay detect                   which test command it would use

Exit codes, for CI:

    0  the suite is green, either because it already was or because the agent fixed it
    1  not fixed: gave up, or a budget stopped the run
    2  configuration problem: bad config file, no test command, unknown profile
    3  the model refused us: auth or quota, which retrying cannot fix
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from pathlib import Path

from . import __version__, report, runners, trace
from .agent import RepairAgent
from .config import PROFILES, load_settings
from .memory import MemoryStore
from .model import ModelError, StubClient
from .tui import Renderer

EXIT_OK = 0
EXIT_NOT_FIXED = 1
EXIT_CONFIG = 2
EXIT_MODEL_AUTH = 3


def _settings_from_args(args):
    settings = load_settings(
        repo=Path(args.repo).resolve() if getattr(args, "repo", None) else Path.cwd(),
        config_path=getattr(args, "config", None),
        profile_name=getattr(args, "profile", None),
        test_command=getattr(args, "test_command", None),
        isolate=(False if getattr(args, "no_isolate", False) else None),
        json_output=bool(getattr(args, "json", False) or getattr(args, "ci", False)),
    )
    for flag, attr in (
        ("max_attempts", "max_attempts"),
        ("max_tokens", "max_tokens"),
        ("max_model_calls", "max_model_calls"),
        ("max_seconds", "max_seconds"),
        ("max_patch_lines", "max_patch_lines"),
    ):
        value = getattr(args, flag, None)
        if value:
            setattr(settings.budget, attr, value)
    if getattr(args, "summary", None):
        settings.summary_path = Path(args.summary)
    return settings


def _dry_run_script() -> list[dict]:
    return [
        {"tool": "list_files", "args": {}, "thought": "see what the repo holds"},
        {"tool": "read_file", "args": {"path": "shoplite/pricing.py"}, "thought": "the traceback points here"},
        {"tool": "read_file", "args": {"path": "shoplite/coupons.py"}, "thought": "and the value comes from here"},
        {"tool": "report_hypothesis",
         "args": {"hypothesis": "coupons.py returns the raw strings from the ops export, so pricing compares a float to a str",
                  "evidence": "TypeError at pricing.apply_coupon comparing amount to min_subtotal"},
         "thought": "the crash site is downstream of the cause"},
        {"tool": "run_tests", "args": {}, "thought": "confirm the failure before touching code"},
        {"tool": "replace_in_file", "args": {
            "path": "shoplite/coupons.py",
            "old": "    coupon = lookup(code)\n    return coupon.percent\n\n\ndef min_subtotal(code: str) -> float:\n    coupon = lookup(code)\n    return coupon.min_subtotal",
            "new": "    coupon = lookup(code)\n    return float(coupon.percent)\n\n\ndef min_subtotal(code: str) -> float:\n    coupon = lookup(code)\n    return float(coupon.min_subtotal)"},
         "thought": "cast at the boundary where the strings enter"},
        {"tool": "run_tests", "args": {}, "thought": "verify"},
    ]


def _write_summary(settings, result, extra: dict) -> None:
    if not settings.summary_path:
        return
    payload = {
        "patchbay_version": __version__,
        "status": result.status,
        "fixed": result.status.startswith("fixed") or result.status == "already-green",
        "attempts": result.attempts,
        "model_calls": result.model_calls,
        "tokens": result.tokens,
        "cost_usd": round(result.cost_usd, 6),
        "duration_s": round(result.duration_s, 2),
        "repo": str(settings.repo),
        "workspace": result.workspace,
        "changed_files": result.changed_files or [],
        "hypothesis": result.hypothesis,
        "journal": result.journal_path,
        "trace_id": result.trace_id,
        "trace_url": result.trace_url,
        **extra,
    }
    settings.summary_path.parent.mkdir(parents=True, exist_ok=True)
    settings.summary_path.write_text(json.dumps(payload, indent=2))


def cmd_fix(args) -> int:
    try:
        settings = _settings_from_args(args)
    except SystemExit as exc:
        print(f"patchbay: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    quiet = args.quiet or args.ci
    renderer = Renderer(quiet=quiet, color=False if (args.no_color or args.ci) else None)
    trace.init_sentry(settings)

    for name in getattr(args, "skill", []) or []:
        try:
            from . import skills as skills_mod

            skill = skills_mod.load(name, skills_dir=settings.skills_dir)
        except Exception as exc:
            print(f"patchbay: {exc}", file=sys.stderr)
            return EXIT_CONFIG
        settings.skill_names.append(skill.name)

    client = None
    if args.dry_run:
        # the scripted sequence is the shoplite demo bug: a different repo would
        # replay edits that do not apply, so say so instead of failing obscurely
        if not (settings.repo / "shoplite").is_dir():
            print(
                "patchbay: --dry-run replays the recorded shoplite demo run, and "
                f"{settings.repo} is not that repo. Build it with "
                "scripts/setup-demo-repo.sh /tmp/demo, or drop --dry-run.",
                file=sys.stderr,
            )
            return EXIT_CONFIG
        from .config import PROFILES as _PROFILES

        settings.profile = _PROFILES["stub"]
        settings.profile = PROFILES["stub"]
        client = StubClient(_dry_run_script())

    try:
        agent = RepairAgent(settings, renderer=renderer, client=client)
    except ModelError as exc:
        print(f"patchbay: model unavailable: {exc}", file=sys.stderr)
        return EXIT_MODEL_AUTH

    result = agent.run(
        max_attempts=settings.budget.max_attempts, use_memory=not args.no_memory
    )
    # The root span only ends when agent.run returns, so the flush inside the
    # run happened too early to carry it. Flush once more before we exit, or a
    # failed run shows up in Sentry as a trace with no spans.
    trace.flush()

    applied: list[str] = []
    if args.apply and result.changed_files:
        applied = agent.workspace.apply_to_origin()
        renderer.line(f"applied {len(applied)} file(s) to {settings.repo}: {', '.join(applied)}", "good")

    if not args.keep_worktree and agent.workspace.kind != "in-place":
        agent.workspace.cleanup()

    _write_summary(settings, result, {"applied": applied, "model": settings.profile.model})

    if args.json or args.ci:
        print(json.dumps(
            {
                "status": result.status,
                "fixed": result.status.startswith("fixed") or result.status == "already-green",
                "attempts": result.attempts,
                "model_calls": result.model_calls,
                "tokens": result.tokens,
                "cost_usd": round(result.cost_usd, 6),
                "duration_s": round(result.duration_s, 2),
                "journal": result.journal_path,
                "trace_id": result.trace_id,
                "trace_url": result.trace_url,
                "changed_files": result.changed_files or [],
                "applied": applied,
            },
            indent=2,
        ))
    elif result.diff and not quiet:
        print(result.diff)

    if result.status.startswith("fixed") or result.status == "already-green":
        return EXIT_OK
    if result.status == "no-test-command":
        return EXIT_CONFIG
    if result.status in ("model_error", "model_auth"):
        return EXIT_MODEL_AUTH
    return EXIT_NOT_FIXED


def cmd_report(args) -> int:
    settings = _settings_from_args(args)
    runs = report.load_runs(settings.runs_dir)
    if args.html:
        path = report.write_html(runs, Path(args.html), settings)
        print(f"report written to {path}")
        return EXIT_OK
    if args.waste:
        print(report.fmt_waste(runs))
        return EXIT_OK
    if args.compare:
        print(report.fmt_compare(runs))
        return EXIT_OK
    if args.traces:
        if not runs:
            print("no runs recorded yet")
            return EXIT_OK
        print(f"{'run':<13}{'status':<20}{'tokens':>8}  trace")
        for run in runs:
            trace_url = run.get("trace_url") or ""
            trace_id = run.get("trace_id") or ""
            where = trace_url or (f"trace {trace_id}" if trace_id else "(no trace)")
            tokens = (run.get("input_tokens") or 0) + (run.get("output_tokens") or 0)
            print(f"{run.get('run_id',''):<13}{run.get('status',''):<20}{tokens:>8,}  {where}")
        return EXIT_OK
    if args.json:
        print(json.dumps(runs, indent=2))
        return EXIT_OK
    if args.traces:
        if not runs:
            print("no runs recorded yet")
            return EXIT_OK
        print(f"{'run':<13}{'status':<20}{'tokens':>8}  trace")
        for run in runs:
            trace_url = run.get("trace_url") or ""
            trace_id = run.get("trace_id") or ""
            where = trace_url or (f"trace {trace_id}" if trace_id else "(no trace)")
            tokens = (run.get("input_tokens") or 0) + (run.get("output_tokens") or 0)
            print(f"{run.get('run_id',''):<13}{run.get('status',''):<20}{tokens:>8,}  {where}")
        return EXIT_OK
    if args.json:
        print(json.dumps(runs, indent=2))
        return EXIT_OK
    print(report.fmt_table(runs))
    total = report.totals(runs)
    print()
    print(
        f"runs {total.runs} · fixed {total.fixed} ({total.from_memory} from memory) · "
        f"tokens {total.tokens:,} · cost ${total.cost:.4f} · "
        f"{total.seconds:.0f}s total · {total.cached_reads} re-reads refused "
        f"(~{total.tokens_saved:,} tokens saved) · {total.failed_tool_calls} failed tool calls"
    )
    if total.runs:
        print(f"memory hit rate {total.from_memory / total.runs * 100:.0f}%")
    return EXIT_OK


def cmd_memory(args) -> int:
    settings = _settings_from_args(args)
    store = MemoryStore(settings.memory_path)
    if args.forget:
        removed = store.forget(args.forget)
        print("forgotten" if removed else "no entry with that signature")
        return EXIT_OK if removed else EXIT_NOT_FIXED
    entries = store.entries()
    if args.json:
        print(json.dumps(
            [
                {
                    "signature": e.signature,
                    "failure": e.human,
                    "hits": e.hits,
                    "misses": e.misses,
                    "attempts": e.recipe.attempts,
                    "tokens": e.recipe.tokens,
                    "edits": len(e.recipe.edits),
                    "model": e.recipe.model,
                    "first_fixed_at": e.recipe.first_fixed_at,
                }
                for e in entries
            ],
            indent=2,
        ))
        return EXIT_OK
    if not entries:
        print(f"memory is empty ({store.path})")
        return EXIT_OK
    print(f"{len(entries)} known failure(s) in {store.path}\n")
    for entry in entries:
        print(f"{entry.signature}  {entry.human}")
        print(
            f"   fixed in {entry.recipe.attempts} attempt(s) for {entry.recipe.tokens:,} tokens"
            f" on {entry.recipe.model or 'unknown model'} · hits {entry.hits} · misses {entry.misses}"
        )
        print(f"   {len(entry.recipe.edits)} edit(s), first fixed {entry.recipe.first_fixed_at}")
        if entry.recipe.summary:
            print(f"   {entry.recipe.summary[:120]}")
    return EXIT_OK


def cmd_detect(args) -> int:
    repo = Path(args.repo).resolve()
    runner = runners.detect(repo)
    if runner is None:
        print("no test runner detected")
        return EXIT_CONFIG
    print(f"{runner.name}: {runner.command}")
    return EXIT_OK


def cmd_doctor(args) -> int:
    settings = _settings_from_args(args)
    print(f"patchbay {__version__}")
    print(f"repo            {settings.repo}")
    print(f"isolate         {settings.isolate}")
    print(f"profile         {settings.profile.name} ({settings.profile.model})")
    print(f"base url        {settings.profile.base_url or '(none, stub)'}")
    key_env = settings.profile.api_key_env
    key_state = "not needed" if not key_env else ("set" if os.environ.get(key_env) else "MISSING")
    print(f"api key         {key_env or '(none)'}: {key_state}")
    print(f"sentry dsn      {'set' if settings.dsn else 'not set'}")
    print(f"test command    {settings.test_command or runners.detect_test_command(settings.repo) or '(none detected)'}")
    print(f"memory store    {settings.memory_path}")
    print(f"runs dir        {settings.runs_dir}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="patchbay",
        description="Repair a failing build or test suite, with every model and tool call traced.",
    )
    parser.add_argument("--version", action="version", version=f"patchbay {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    fix = sub.add_parser("fix", help="run the repair loop against a repo")
    fix.add_argument("--repo", default=".", help="path to the repository")
    fix.add_argument("--test-command", default=None, help="command that reproduces the failure")
    fix.add_argument("--config", default=None, help="path to .patchbay.toml")
    fix.add_argument("--profile", choices=sorted(PROFILES), default=None, help="model endpoint preset")
    fix.add_argument("--max-attempts", type=int, default=None)
    fix.add_argument("--max-tokens", type=int, default=None)
    fix.add_argument("--max-model-calls", type=int, default=None)
    fix.add_argument("--max-seconds", type=float, default=None)
    fix.add_argument("--max-patch-lines", type=int, default=None)
    fix.add_argument("--no-memory", action="store_true", help="ignore stored fixes")
    fix.add_argument("--no-isolate", action="store_true", help="edit the repo in place instead of a worktree")
    fix.add_argument("--apply", action="store_true", help="copy the changed files back into the repo")
    fix.add_argument("--keep-worktree", action="store_true", help="leave the worktree in place")
    fix.add_argument("--summary", default=None, help="write a JSON run summary to this path")
    fix.add_argument("--dry-run", action="store_true", help="use the scripted model, no network")
    fix.add_argument("--skill", action="append", default=[], help="attach a skill to this run")
    fix.add_argument("--ci", action="store_true", help="non-interactive: quiet, JSON, summary")
    fix.add_argument("--quiet", action="store_true")
    fix.add_argument("--no-color", action="store_true")
    fix.add_argument("--json", action="store_true")
    fix.set_defaults(func=cmd_fix)

    rep = sub.add_parser("report", help="summarise recorded runs")
    rep.add_argument("--repo", default=".")
    rep.add_argument("--config", default=None)
    rep.add_argument("--waste", action="store_true", help="per-run token waste breakdown")
    rep.add_argument("--compare", action="store_true", help="cold runs against memory hits")
    rep.add_argument("--html", default=None, help="write a standalone HTML report here")
    rep.add_argument("--traces", action="store_true", help="one line per run with its Sentry trace")
    rep.add_argument("--json", action="store_true", help="the raw run journals, as JSON")
    rep.add_argument("--profile", default=None)
    rep.set_defaults(func=cmd_report)

    mem = sub.add_parser("memory", help="inspect or clear the failure memory")
    mem.add_argument("--repo", default=".")
    mem.add_argument("--config", default=None)
    mem.add_argument("--forget", default=None, help="signature to forget")
    mem.add_argument("--json", action="store_true")
    mem.add_argument("--profile", default=None)
    mem.set_defaults(func=cmd_memory)

    det = sub.add_parser("detect", help="show the test command that would be used")
    det.add_argument("--repo", default=".")
    det.set_defaults(func=cmd_detect)

    sk = sub.add_parser("skill", help="list, inspect, install and run skills")
    sk_sub = sk.add_subparsers(dest="skill_command")
    sk_list = sk_sub.add_parser("list", help="what is installed")
    sk_list.set_defaults(func=cmd_skill_list)
    sk_show = sk_sub.add_parser("show", help="one skill in full")
    sk_show.add_argument("name")
    sk_show.set_defaults(func=cmd_skill_show)
    sk_scripts = sk_sub.add_parser("scripts", help="the scripts a skill ships")
    sk_scripts.add_argument("name")
    sk_scripts.set_defaults(func=cmd_skill_scripts)
    sk_add = sk_sub.add_parser("add", help="install from a git URL or a directory")
    sk_add.add_argument("source")
    sk_add.add_argument("--name", default=None)
    sk_add.set_defaults(func=cmd_skill_add)
    sk_run = sk_sub.add_parser("run", help="run one of a skill's scripts yourself")
    sk_run.add_argument("name")
    sk_run.add_argument("script")
    sk_run.add_argument("--repo", default=".")
    sk_run.add_argument("--yes", action="store_true", help="confirm you read the script")
    sk_run.set_defaults(func=cmd_skill_run)

    doc = sub.add_parser("doctor", help="show configuration and check the key")
    doc.add_argument("--repo", default=".")
    doc.add_argument("--config", default=None)
    doc.add_argument("--profile", default=None)
    doc.set_defaults(func=cmd_doctor)
    return parser


def cmd_skill_list(args) -> int:
    from . import skills as skills_mod

    found = skills_mod.installed()
    if not found:
        print("no skills installed. Install one with: patchbay skill add <git url or directory>")
        return EXIT_OK
    for skill in found:
        print(f"{skill.name:<24} {skill.description[:60]}")
    print("\ninstall one with: patchbay skill add <git url or directory>")
    return EXIT_OK


def cmd_skill_show(args) -> int:
    from . import skills as skills_mod

    try:
        skill = skills_mod.load(args.name)
    except Exception as exc:
        print(f"patchbay: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    print(f"name        {skill.name}")
    print(f"description {skill.description}")
    print(f"source      {skill.source or 'shipped with patchbay'}")
    print(f"commit      {skill.commit or '(none: local)'}")
    print(f"licence     {skill.licence or 'MIT'}")
    print(f"path        {skill.path}")
    print(f"files       {len(skill.files)}")
    for name in skill.files:
        print(f"  {name}")
    return EXIT_OK


def cmd_skill_scripts(args) -> int:
    from . import skills as skills_mod

    try:
        skill = skills_mod.load(args.name)
    except Exception as exc:
        print(f"patchbay: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    if not skill.scripts:
        print(f"{skill.name} ships no scripts")
        return EXIT_OK
    for name in skill.scripts:
        print(name)
    return EXIT_OK


def cmd_skill_add(args) -> int:
    from . import skills as skills_mod

    try:
        added = skills_mod.install_many(args.source, name=args.name)
    except Exception as exc:
        print(f"patchbay: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    if added:
        print(f"installed {len(added)} skill{'s' if len(added) != 1 else ''}")
    for skill in added:
        print(f"  {skill.name}  (from {skill.source or 'a directory'})")
    return EXIT_OK


def cmd_skill_run(args) -> int:
    """Run a skill's script, only after a person has said they read it."""
    import subprocess

    from . import skills as skills_mod

    try:
        skill = skills_mod.load(args.name)
    except Exception as exc:
        print(f"patchbay: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    by_name = {str(pathlib.Path(f).name): f for f in skill.scripts}
    script = args.script if args.script in skill.scripts else by_name.get(args.script)
    if not script:
        print(f"patchbay: {args.name} has no script {args.script!r}", file=sys.stderr)
        return EXIT_CONFIG
    if not args.yes:
        print(
            f"patchbay: refusing to run without --yes. A skill is context, not code: "
            f"read {skill.path / script} first, then pass --yes.",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    path = skill.path / script
    runner = {".cjs": ["node"], ".mjs": ["node"], ".js": ["node"], ".py": ["python3"],
              ".sh": ["bash"], ".bash": ["bash"], ".rb": ["ruby"], ".pl": ["perl"]}
    command = runner.get(path.suffix, []) + [str(path)]
    if not command:
        print(f"patchbay: no runner for {path.suffix}", file=sys.stderr)
        return EXIT_CONFIG
    completed = subprocess.run(command, cwd=args.repo, text=True, capture_output=True)
    print(completed.stdout, end="")
    if completed.stderr:
        print(completed.stderr, end="", file=sys.stderr)
    return EXIT_OK if completed.returncode == 0 else EXIT_NOT_FIXED


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "ci", False) and not getattr(args, "summary", None):
        args.summary = "patchbay-summary.json"
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    raise SystemExit(main())
