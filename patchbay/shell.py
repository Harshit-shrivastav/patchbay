"""The interactive shell: bare `patchbay` drops you here.

One loop, slash commands, and a live view of every run. A line that does not
start with a slash is a request: it starts a repair run with that line as the
task note, which is how you actually use the thing.

Nothing here prompts for a secret on the command line. `/key add` reads it
through getpass and it never reaches the session transcript.
"""

from __future__ import annotations

import getpass
import shlex
import time
from pathlib import Path

from . import keys, report, sessions, trace
from .agent import RepairAgent
from .config import PROFILES, Settings
from .tui import Renderer

BANNER = """patchbay {version} - repair failing builds, traced in Sentry

type /help for commands, or describe what is failing and press enter.
"""

HELP = """commands
  /help                 this list
  /status               repo, provider, model, session, budget
  /repo [PATH]          show or set the repository to work in
  /provider [NAME]      show or switch provider (openai, anthropic, gemini, groq, openrouter, tokenrouter, ollama, stub)
  /model [NAME]         show or set the model for the current provider
  /key list             which providers have a key, where it came from, masked
  /key add NAME         store a key for a provider, verified with a live call
  /key test NAME        re-check a stored key
  /key rm NAME          delete a stored key
  /run [COMMAND]        run the test suite and show the failure, no model calls
  /fix [--apply]        run the repair loop on the current repo
  /memory [forget SIG]  what failures it already knows, or forget one
  /report [--compare|--waste|--html PATH]
  /sessions             past sessions
  /resume [ID]          continue a session
  /config               effective settings and where each value came from
  /doctor               environment checks
  /clear                clear the screen
  /quit                 leave

Anything you type that is not a command is a request: it runs the repair loop
with your words as the task note.
"""


class Shell:
    def __init__(
        self,
        build_settings,
        renderer: Renderer | None = None,
        secret_fn=None,
        session_store: sessions.SessionStore | None = None,
        echo=print,
    ):
        self.build_settings = build_settings
        self.renderer = renderer or Renderer()
        self.secret_fn = secret_fn or (lambda prompt: getpass.getpass(prompt))
        self.store = session_store or sessions.SessionStore()
        self.echo = echo
        self.repo: Path = Path.cwd()
        self.provider = "stub"
        self.model = ""
        self.session = sessions.Session(repo=str(self.repo))
        self.last_result = None
        self.running = True

    # -- helpers ----------------------------------------------------------
    def settings(self, **overrides) -> Settings:
        settings = self.build_settings(
            repo=str(self.repo), profile=self.provider, **overrides
        )
        if self.model:
            settings.profile.model = self.model
        settings.skill_names = list(getattr(self, "skills", []) or [])
        return settings

    def _record(self, kind: str, text: str) -> None:
        self.session.say(kind, text)
        try:
            self.store.save(self.session)
        except OSError:
            pass

    def banner(self) -> str:
        from . import __version__

        return BANNER.format(version=__version__)

    # -- the loop ---------------------------------------------------------
    def run(self) -> int:
        self.echo(self.banner())
        while self.running:
            try:
                line = input("patchbay> ").strip()
            except (EOFError, KeyboardInterrupt):
                self.echo("")
                break
            if not line:
                continue
            out = self.handle(line)
            if out:
                self.echo(out)
        if readline is not None and history is not None:
            try:
                readline.write_history_file(str(history))
            except OSError:
                pass
        return 0

    def handle(self, line: str) -> str:
        """One line in, text out. Kept free of TTY assumptions so it is testable."""
        line = line.strip()
        if not line:
            return ""
        if line.startswith("/"):
            return self._command(line)
        return self._request(line)

    # -- commands ---------------------------------------------------------
    def _command(self, line: str) -> str:
        try:
            parts = shlex.split(line)
        except ValueError:
            parts = line.split()
        name, args = parts[0].lower(), parts[1:]

        handlers = {
            "/help": lambda: HELP,
            "/?": lambda: HELP,
            "/quit": self._quit,
            "/exit": self._quit,
            "/q": self._quit,
            "/clear": lambda: "\033[2J\033[H",
            "/status": self._status,
            "/repo": lambda: self._repo(args),
            "/provider": lambda: self._provider(args),
            "/model": lambda: self._model(args),
            "/key": lambda: self._key(args),
            "/run": lambda: self._run_tests(args),
            "/fix": lambda: self._fix(args),
            "/memory": lambda: self._memory(args),
            "/report": lambda: self._report(args),
            "/sessions": self._sessions,
            "/resume": lambda: self._resume(args),
            "/config": self._config,
            "/skill": lambda: self._skill(args),
            "/doctor": self._doctor,
        }
        handler = handlers.get(name)
        if handler is None:
            return f"unknown command {name}; /help lists them"
        try:
            return handler()
        except Exception as exc:  # a shell that dies on a typo is useless
            return f"{name}: {exc.__class__.__name__}: {exc}"

    def _quit(self) -> str:
        self.running = False
        self._record("system", "quit")
        return "bye"

    def _status(self) -> str:
        settings = self.settings()
        return (
            f"repo      {self.repo}\n"
            f"provider  {self.provider}\n"
            f"model     {settings.profile.model or '(unset)'}\n"
            f"session   {self.session.id} ({len(self.session.entries)} entries)\n"
            f"budget    {settings.budget.max_attempts} attempts, "
            f"{settings.budget.max_model_calls} calls, {settings.budget.max_tokens} tokens, "
            f"{settings.budget.max_seconds}s\n"
            f"sentry    {'on' if settings.dsn else 'off (no DSN)'}"
        )

    def _repo(self, args: list[str]) -> str:
        if not args:
            return f"repo {self.repo}"
        target = Path(args[0]).expanduser().resolve()
        if not target.is_dir():
            return f"no such directory: {target}"
        self.repo = target
        self.session.repo = str(target)
        self._record("system", f"repo {target}")
        return f"repo {target}"

    def first_run_hint(self) -> str:
        """The one line worth printing on start: how to give it a key."""
        if any(keys.get_key(name) for name in keys.PROVIDERS):
            return ""
        return (
            "no provider key yet. Give it one with /key add <provider> "
            "(openai, anthropic, gemini, groq, openrouter, tokenrouter), "
            "or export the provider's env var."
        )

    def _skill(self, args: list[str]) -> str:
        """`/skill` lists, `use` attaches, `off` drops, `show` describes."""
        from . import skills as skills_mod

        if not hasattr(self, "skills") or self.skills is None:
            self.skills = []
        if not args:
            found = skills_mod.installed()
            if not found:
                return "no skills installed. Add one with: /skill add <git url or directory>"
            lines = ["installed skills:"]
            for skill in found:
                mark = "*" if skill.name in self.skills else " "
                lines.append(f" {mark} {skill.name:<22} {skill.description[:56]}")
            lines.append("attach one with /skill use <name>; * means in force")
            return "\n".join(lines)
        verb = args[0].lower()
        rest = args[1:]
        if verb == "use":
            if not rest:
                return "usage: /skill use <name>"
            name = rest[0]
            try:
                skill = skills_mod.load(name)
            except Exception:
                return f"no skill named {name!r}; /skill lists them"
            if skill.name not in self.skills:
                self.skills.append(skill.name)
            self.settings().skill_names = list(self.skills)
            self._record("system", f"skill use {skill.name}")
            return f"skill {skill.name} in force for the next run"
        if verb == "off":
            self.skills = []
            self.settings().skill_names = []
            self._record("system", "skill off")
            return "skills off"
        if verb == "show":
            if not rest:
                return "usage: /skill show <name>"
            try:
                skill = skills_mod.load(rest[0])
            except Exception as exc:
                return str(exc)
            return (
                f"{skill.name}: {skill.description}\n"
                f"  licence {skill.licence or 'MIT'}, commit {skill.commit or '(local)'}\n"
                f"  {len(skill.files)} files, {len(skill.scripts)} scripts\n"
                f"  {skill.path}"
            )
        if verb == "add":
            if not rest:
                return "usage: /skill add <git url or directory>"
            try:
                added = skills_mod.install_many(rest[0])
            except Exception as exc:
                return str(exc)
            if not added:
                return "nothing to install; every skill in that source is already here"
            return (
                f"installed {len(added)} skill{'s' if len(added) != 1 else ''}: "
                + ", ".join(s.name for s in added)
            )
        return f"unknown /skill command {verb}; try list, use, off, show, add"

    def _provider(self, args: list[str]) -> str:
        if not args:
            return f"provider {self.provider} (model {self.model or 'default'})"
        name = args[0].lower()
        if name not in PROFILES:
            return f"unknown provider {name}; known: {', '.join(sorted(PROFILES))}"
        self.provider = name
        self.model = ""
        self.session.provider = name
        self._record("system", f"provider {name}")
        out = f"provider {name}, model {PROFILES[name].model}"
        if not keys.get_key(name):
            out += f"\nno key for {name} yet: run /key add {name}"
        return out

    def _model(self, args: list[str]) -> str:
        if not args:
            return f"model {self.model or PROFILES.get(self.provider, PROFILES['stub']).model}"
        self.model = args[0]
        self.session.model = self.model
        self._record("system", f"model {self.model}")
        return f"model {self.model}"

    def _key(self, args: list[str]) -> str:
        if not args or args[0] == "list":
            lines = ["provider      set  from                    key"]
            for row in keys.known():
                lines.append(
                    f"{row['provider']:<13} {'yes' if row['set'] else 'no ':<4} "
                    f"{row['from'] or '-':<23} {row['key']}"
                )
            return "\n".join(lines)

        action = args[0]
        if len(args) < 2:
            return f"usage: /key {action} PROVIDER"
        name = args[1]

        if action == "add":
            try:
                secret = self.secret_fn(f"{name} key (input hidden): ")
            except (EOFError, KeyboardInterrupt):
                return "cancelled"
            if not secret.strip():
                return "cancelled, nothing saved"
            keys.set_key(name, secret)
            self._record("system", f"key added for {name}")
            ok, detail = keys.verify(name)
            return f"saved for {name} at 0600 in {keys.KEY_FILE}\ncheck: {detail}"
        if action == "test":
            ok, detail = keys.verify(name)
            return f"{'ok' if ok else 'failed'}: {detail}"
        if action in ("rm", "remove", "delete"):
            return f"removed {name}" if keys.remove_key(name) else f"no stored key for {name}"
        return f"unknown /key action {action}"

    def _run_tests(self, args: list[str]) -> str:
        settings = self.settings()
        command = " ".join(args) if args else settings.test_command
        if not command:
            from .runners import detect

            runner = detect(self.repo)
            command = runner.command if runner else ""
        if not command:
            return "no test command; pass one: /run pytest -q"
        from .tools import run_command

        started = time.time()
        code, output = run_command(command, self.repo)
        took = time.time() - started
        self._record("test", f"{command} -> {code} in {took:.1f}s")
        head = "\n".join(output.splitlines()[-25:])
        return f"$ {command}\nexit {code} in {took:.1f}s\n{head}"

    def _fix(self, args: list[str]) -> str:
        apply_changes = "--apply" in args
        settings = self.settings()
        renderer = self.renderer
        client = self._scripted_client(settings)
        agent = RepairAgent(settings, renderer=renderer, client=client)
        result = agent.run(
            max_attempts=settings.budget.max_attempts, use_memory=True
        )
        trace.flush()
        self.last_result = result
        self.session.add_run(self.session.id and getattr(result, "run_id", "") or "")
        self._record("run", f"{result.status} in {result.attempts} attempt(s), {result.tokens} tokens")
        if apply_changes and result.changed_files:
            applied = agent.workspace.apply_to_origin()
            self._record("system", f"applied {', '.join(applied)}")
            agent.workspace.cleanup()
            return f"applied {len(applied)} file(s)"
        agent.workspace.cleanup()
        tail = f"trace {result.trace_url or result.trace_id or '(none)'}"
        return f"{result.status}: {result.attempts} attempt(s), {result.model_calls} calls, {result.tokens} tokens\n{tail}"

    def _memory(self, args: list[str]) -> str:
        from .memory import MemoryStore

        store = MemoryStore(Path(self.settings().memory_path))
        entries = store.all()
        if args and args[0] in ("forget", "rm") and len(args) > 1:
            removed = store.forget(args[1])
            return f"forgot {args[1]}" if removed else f"no memory for {args[1]}"
        if not entries:
            return "memory is empty; it learns after a fix is proven by a targeted rerun"
        lines = ["signature   hits  misses  fix"]
        for entry in entries:
            lines.append(
                f"{entry.signature[:12]:<12} {entry.hits:<5} {entry.misses:<7} "
                f"{(entry.recipe.summary if entry.recipe else '(dropped)')[:60]}"
            )
        return "\n".join(lines)

    def _report(self, args: list[str]) -> str:
        settings = self.settings()
        runs = report.load_runs(settings.runs_dir)
        if not runs:
            return "no runs recorded yet"
        if "--compare" in args:
            return report.fmt_compare(runs)
        if "--waste" in args:
            return report.fmt_waste(runs)
        if "--html" in args:
            target = args[args.index("--html") + 1] if len(args) > args.index("--html") + 1 else "patchbay-report.html"
            path = Path(target).expanduser()
            path.write_text(report.write_html(runs))
            return f"report written to {path}"
        return report.fmt_table(runs)

    def _sessions(self) -> str:
        items = self.store.list()
        if not items:
            return "no sessions yet"
        lines = ["id        started            repo                          entries  title"]
        for item in items[:15]:
            lines.append(
                f"{item.id:<9} {item.started:<18} {Path(item.repo).name or '-':<29} "
                f"{len(item.entries):<8} {item.title}"
            )
        return "\n".join(lines)

    def _resume(self, args: list[str]) -> str:
        if args:
            session = self.store.load(args[0])
        else:
            session = self.store.latest()
            if session is None:
                return "no sessions to resume"
        self.session = session
        if session.repo:
            self.repo = Path(session.repo)
        if session.provider in PROFILES:
            self.provider = session.provider
        if session.model:
            self.model = session.model
        recent = [e for e in session.entries if e["kind"] in ("request", "run")][-5:]
        lines = [f"resumed {session.id} in {session.repo or '(no repo)'}"]
        lines += [f"  {e['ts']} {e['kind']}: {e['text'][:80]}" for e in recent]
        return "\n".join(lines)

    def _config(self) -> str:
        settings = self.settings()
        rows = [
            ("repo", str(settings.repo)),
            ("test_command", settings.test_command or "(auto-detect)"),
            ("profile", settings.profile.name),
            ("model", settings.profile.model),
            ("base_url", settings.profile.base_url),
            ("api key env", settings.profile.api_key_env or "(none)"),
            ("key source", self._key_source()),
            ("dsn", "set" if settings.dsn else "(none)"),
            ("runs dir", str(settings.runs_dir)),
            ("key store", str(keys.KEY_FILE)),
            ("sessions", str(self.store.dir)),
        ]
        return "\n".join(f"{name:<14} {value}" for name, value in rows)

    def _scripted_client(self, settings):
        """The stub profile in a shell means the demo script, not an empty model."""
        if settings.profile.name != "stub":
            return None
        from .cli import _dry_run_script
        from .model import StubClient

        return StubClient(_dry_run_script())

    def _key_source(self) -> str:
        try:
            return keys.source(self.provider) or "(none)"
        except KeyError:
            return "(this profile takes no key)"

    def _doctor(self) -> str:
        from .cli import doctor_lines

        return "\n".join(doctor_lines(self.settings()))

    # -- a bare line is a request -----------------------------------------
    def _request(self, text: str) -> str:
        self._record("request", text)
        settings = self.settings()
        settings.task_note = text
        agent = RepairAgent(
            settings, renderer=self.renderer, client=self._scripted_client(settings)
        )
        result = agent.run(max_attempts=settings.budget.max_attempts, use_memory=True)
        trace.flush()
        self.last_result = result
        self._record(
            "run",
            f"{result.status}: {result.attempts} attempt(s), {result.model_calls} calls, "
            f"{result.tokens} tokens, {result.duration_s:.1f}s",
        )
        agent.workspace.cleanup()
        return ""
