"""The repair loop.

One run: read the failure, try memory, then iterate model -> tool -> verify
until the suite is green or a budget stops it. Every step goes through the
recorder, so the terminal view, the local report and the Sentry trace all
describe the same run.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import isolation, runners, trace
from .memory import Failure, MemoryStore, Recipe, parse_failure, signature
from .model import Completion, ModelError, build_client, parse_action
from .tools import Repo, ToolResult, call_tool, tool_definitions
from .tui import Renderer

SYSTEM_PROMPT = """You are Patchbay, an agent that repairs failing builds and test suites.

You work one step at a time. Every reply is exactly one JSON object, nothing else:
{"tool": "<tool name>", "args": {...}, "thought": "<one sentence>"}

Tools:
{tools}

Rules you cannot break:
1. State a hypothesis with report_hypothesis before you edit anything. A wrong
   hypothesis you then test is fine. An edit with no hypothesis is not.
2. Read before you edit. Use read_file on the file named in the traceback.
3. Make the smallest change that fixes the cause. Do not reformat, rename or
   "improve" anything else.
4. Run the tests after each edit. Call finish only when the tests pass.
5. If the failure is environmental (a missing binary, no network, a package that
   cannot install), call give_up with the reason instead of guessing.
6. Do not re-read files whose contents you already have.
"""


@dataclass
class RunResult:
    status: str
    attempts: int
    model_calls: int
    tokens: int
    cost_usd: float
    duration_s: float
    hypothesis: str = ""
    edits: list | None = None
    journal_path: str = ""
    trace_id: str = ""
    trace_url: str = ""
    workspace: str = ""
    changed_files: list | None = None
    diff: str = ""


class RepairAgent:
    def __init__(self, settings, renderer: Renderer | None = None, client=None, memory=None,
                 workspace: isolation.Workspace | None = None):
        self.settings = settings
        self.renderer = renderer or Renderer()
        self.client = client or build_client(settings)
        self.memory = memory if memory is not None else MemoryStore(settings.memory_path)
        # every run happens in a detached worktree unless isolation is turned off
        self.workspace = workspace or isolation.create(settings.repo, settings.isolate)
        command = settings.test_command or runners.detect_test_command(self.workspace.path)
        self.test_command = command
        settings.test_command = command
        self.repo = Repo(
            self.workspace.path, command, max_patch_lines=settings.budget.max_patch_lines
        )

    # -- approval ----------------------------------------------------------
    def _snapshot_for_edit(self, tool_name: str, args: dict) -> dict | None:
        """What the file says before an edit, so a decline can put it back exactly.

        None means there is nothing to ask about: approval is off, or the tool is
        not an edit, or the file does not exist yet.
        """
        if not getattr(self.settings, "require_approval", False):
            return None
        path = (args or {}).get("path")
        if not path:
            return None
        target = self.repo._safe_path(path)
        if not target.exists():
            return None
        return {"path": path, "before": target.read_text()}

    def _approve_edit(self, args: dict, snapshot: dict | None, result: ToolResult) -> ToolResult:
        """Show the diff, ask, and undo it byte for byte when the answer is no."""
        if snapshot is None or not result.ok:
            return result
        target = self.repo._safe_path(snapshot["path"])
        self.renderer.patch(snapshot["path"], snapshot["before"], target.read_text())
        if self.renderer.confirm("apply this edit?"):
            return result
        target.write_text(snapshot["before"])
        return ToolResult(
            False,
            f"declined: {snapshot['path']} was restored byte for byte; "
            "nothing changed. Propose a different edit.",
        )

    # -- context -----------------------------------------------------------
    def _system(self) -> str:
        tool_docs = "\n".join(
            f"- {t['name']}({', '.join(f'{k}' for k in t['arguments']) or ''}): {t['description']}"
            for t in tool_definitions()
        )
        return SYSTEM_PROMPT.replace("{tools}", tool_docs)

    def _opening_message(self, failure: Failure, initial_output: str) -> str:
        tail = "\n".join(initial_output.strip().splitlines()[-45:])
        message = (
            f"Repository: {self.settings.repo.name}\n"
            f"Test command: {self.settings.test_command}\n"
            f"Failing tests: {', '.join(failure.test_ids) or 'unknown'}\n"
            f"Traceback frames: {', '.join(failure.frames) or 'unknown'}\n\n"
            f"Failure output (tail):\n{tail}\n\n"
            "Start by reading the file in the first traceback frame."
        )
        attached = self._attached_skills()
        if attached:
            message += "\n\n" + "\n\n".join(attached)
        return message

    def _attached_skills(self) -> list[str]:
        """The instruction packs this run follows, in the order they were attached."""
        from . import skills as skills_mod

        blocks = []
        for name in getattr(self.settings, "skill_names", []) or []:
            try:
                skill = skills_mod.load(name, skills_dir=self.settings.skills_dir)
            except Exception:
                continue
            blocks.append(
                f"Skill in force: {skill.name}\n"
                + skills_mod.prompt_text(skill, limit=6000)
            )
        return blocks

    # -- verification ------------------------------------------------------
    def _verify_targeted(self, failure: Failure) -> ToolResult:
        """Prove the fix on the tests that were failing, not just on a green suite."""
        if not failure.test_ids:
            return self.repo.run_tests()
        runner = runners.runner_for_command(self.test_command)
        if runner is None:
            return self.repo.run_tests(extra_args=" ".join(failure.test_ids[:6]))
        command = runner.targeted_command(failure.test_ids[:6])
        previous = self.repo.test_command
        self.repo.test_command = command
        try:
            return self.repo.run_tests()
        finally:
            self.repo.test_command = previous

    def _revert(self, edits_before: int, new_files: list[str]) -> None:
        """Put the tree back the way it was before an attempt."""
        del self.repo.state.edits[edits_before:]
        if (self.settings.repo / ".git").exists():
            subprocess.run(
                ["git", "checkout", "--", "."],
                cwd=self.settings.repo,
                capture_output=True,
                text=True,
            )
        for rel in new_files:
            path = self.settings.repo / rel
            if path.exists():
                path.unlink()
        self.repo.state.read_hashes.clear()
        self.repo.state.edited_ranges.clear()

    # -- memory replay -----------------------------------------------------
    def _try_memory(self, entry, recorder: trace.Recorder, failure: Failure) -> bool:
        recorder.memory_hit = True
        self.renderer.memory_hit(entry.human, entry.recipe.attempts, entry.recipe.tokens)
        edits_before = len(self.repo.state.edits)
        new_files: list[str] = []
        # Replaying a stored fix is an edit like any other, but it does not need a
        # fresh hypothesis: the hypothesis is the recorded one.
        self.repo.state.hypothesis = entry.recipe.summary or "replaying a stored fix"
        for edit in entry.recipe.edits:
            path = edit.get("path", "")
            if edit.get("old") is None:
                self.repo.write_file(path, edit.get("new", ""))
                new_files.append(path)
            else:
                result = self.repo.replace_in_file(path, edit["old"], edit["new"])
                if not result.ok:
                    recorder.note(f"memory recipe edit failed: {result.text}")
                    self.renderer.memory_miss("the stored edit no longer applies")
                    self.memory.record_miss(recorder.signature, keep=False)
                    self._revert(edits_before, new_files)
                    return False
        with trace.tool_span(
            recorder,
            "memory_replay",
            "Apply the edits from a failure this agent has already fixed and verified.",
            {"signature": recorder.signature, "edits": len(entry.recipe.edits)},
        ) as replay_span:
            self.renderer.tool("memory_replay", f"{len(entry.recipe.edits)} edit(s)", 0.0, True)
            replay_span.set_attribute(
                "gen_ai.tool.call.result",
                json.dumps({"applied": len(entry.recipe.edits), "recipe_attempts": entry.recipe.attempts,
                            "recipe_tokens": entry.recipe.tokens}),
            )
            replay_span.set_attribute("patchbay.memory.hits_before", entry.hits)
        check = self._verify_targeted(failure)
        ok = self.repo.state.last_test_ok
        recorder.step(
            "memory",
            "replay",
            edits=len(entry.recipe.edits),
            ok=bool(ok),
            detail=check.text[-800:],
        )
        if ok:
            self.memory.record_hit(recorder.signature)
            recorder.memory_outcome = "hit"
            return True
        self.memory.record_miss(recorder.signature)
        recorder.memory_outcome = "miss"
        self.renderer.memory_miss("the stored edit did not turn the tests green")
        self._revert(edits_before, new_files)
        return False

    # -- the loop ----------------------------------------------------------
    def run(self, max_attempts: int | None = None, use_memory: bool = True) -> RunResult:
        budget = self.settings.budget
        if max_attempts:
            budget.max_attempts = max_attempts

        if not self.test_command:
            self.renderer.header(self.settings.repo.name, self.settings.profile.model)
            self.renderer.line(
                "no test command: none was given and none could be detected "
                "(looked for pytest, jest, cargo, go and gradle)",
                "bad",
            )
            return RunResult("no-test-command", 0, 0, 0, 0.0, 0.0, workspace=str(self.workspace.path))

        initial = self.repo.run_tests()
        if initial.ok:
            self.renderer.header(self.settings.repo.name, self.settings.profile.model)
            self.renderer.line("the suite is already green; nothing to repair", "warn")
            return RunResult("already-green", 0, 0, 0, 0.0, 0.0)

        raw_output = self.repo.state.last_test_output or initial.text
        failure = parse_failure(raw_output)
        runner = runners.runner_for_command(self.test_command)
        if runner is not None:
            extra = [i for i in runners.extract_ids(runner.name, raw_output) if i not in failure.test_ids]
            failure.test_ids = sorted(set(failure.test_ids) | set(extra))
        sig, human = signature(failure)
        recorder = trace.Recorder(self.settings, sig, human)
        trace.set_conversation(recorder, f"patchbay:{self.settings.repo.name}:{sig}")

        self.renderer.header(self.settings.repo.name, self.settings.profile.model)
        self.renderer.failure(human, failure.test_ids, sig)
        self.renderer.tool("run_tests", "initial failure", 0.0, False)

        with trace.agent_span(recorder, self._opening_message(failure, initial.text)) as span:
            if use_memory:
                entry = self.memory.lookup(sig)
                if entry and entry.recipe.edits:
                    if self._try_memory(entry, recorder, failure):
                        recorder.status = "fixed-from-memory"
                        recorder.fixed_at_attempt = 0
                        self.renderer.verdict(
                            "fixed from memory", 0, 0, 0.0, recorder.duration_s, sig
                        )
                        return self._finish(recorder, span, fixed=True)

            messages: list[dict] = [
                {"role": "user", "content": self._opening_message(failure, initial.text)}
            ]
            attempt = 0
            idle_attempts = 0
            while attempt < budget.max_attempts:
                attempt += 1
                recorder.attempts = attempt
                edits_before = len(self.repo.state.edits)
                new_files: list[str] = []
                self.repo.state.hypothesis = ""
                self.renderer.attempt(attempt, budget.max_attempts)
                edits_this_attempt = 0
                turn = 0

                while turn < 8:
                    turn += 1
                    if recorder.model_calls >= budget.max_model_calls:
                        return self._stop(recorder, span, "budget:model_calls")
                    if recorder.input_tokens + recorder.output_tokens >= budget.max_tokens:
                        return self._stop(recorder, span, "budget:tokens")
                    if recorder.duration_s >= budget.max_seconds:
                        return self._stop(recorder, span, "budget:seconds")

                    with trace.chat_span(
                        recorder, self._system(), messages, tool_definitions()
                    ) as chat:
                        self.renderer.thinking()
                        started = time.time()
                        try:
                            completion: Completion = self.client.complete(
                                self._system(), messages
                            )
                        except ModelError as exc:
                            chat.status = "error"
                            chat.set_attribute("error.type", type(exc).__name__)
                            chat.set_attribute("sentry.status.message", str(exc)[:500])
                            recorder.step("model", "error", error=str(exc)[:500])
                            self.renderer.model_error(str(exc))
                            return self._stop(recorder, span, "model_error", error=str(exc))
                        latency = time.time() - started
                        recorder.model_calls += 1
                        recorder.input_tokens += completion.usage.input_tokens
                        recorder.output_tokens += completion.usage.output_tokens
                        chat.set_attribute("gen_ai.response.model", completion.model)
                        chat.set_attribute("gen_ai.response.id", completion.response_id)
                        chat.set_attribute("gen_ai.response.finish_reasons", json.dumps([completion.finish_reason]))
                        chat.set_attribute("gen_ai.usage.input_tokens", completion.usage.input_tokens)
                        chat.set_attribute("gen_ai.usage.output_tokens", completion.usage.output_tokens)
                        if completion.usage.reasoning_tokens:
                            chat.set_attribute(
                                "gen_ai.usage.reasoning.output_tokens",
                                completion.usage.reasoning_tokens,
                            )
                        output_parts = []
                        try:
                            action = parse_action(completion.text)
                            tool_name = str(action.get("tool") or action.get("args", {}).get("tool") or "")
                            args = action.get("args") or {}
                            thought = str(action.get("thought", ""))
                            output_parts.append(
                                {
                                    "type": "tool_call",
                                    "id": completion.response_id,
                                    "name": tool_name,
                                    "arguments": args,
                                }
                            )
                            if thought:
                                output_parts.append({"type": "text", "content": thought})
                            parse_error = ""
                        except ValueError as exc:
                            tool_name, args, thought = "", {}, ""
                            parse_error = str(exc)
                            output_parts.append(
                                {"type": "text", "content": completion.text[:400]}
                            )
                        chat.set_attribute(
                            "gen_ai.output.messages",
                            json.dumps(
                                [{"role": "assistant", "parts": output_parts}], default=str
                            ),
                        )
                    recorder.step(
                        "model",
                        "chat",
                        model=completion.model,
                        latency_ms=round(latency * 1000),
                        input_tokens=completion.usage.input_tokens,
                        output_tokens=completion.usage.output_tokens,
                        tool=tool_name,
                        thought=thought[:300],
                        parse_error=parse_error,
                    )
                    self.renderer.model_call(
                        completion.usage.input_tokens,
                        completion.usage.output_tokens,
                        latency,
                        recorder.cost_usd,
                    )
                    if parse_error:
                        self.renderer.broken_reply(parse_error)
                        messages.append({"role": "assistant", "content": completion.text[:600]})
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "Your reply was not a JSON action. Reply with exactly one "
                                    'JSON object like {"tool": "read_file", "args": {"path": "x.py"}}.'
                                ),
                            }
                        )
                        continue
                    if thought:
                        self.renderer.thought(thought)

                    if tool_name in ("finish", "give_up"):
                        if tool_name == "finish":
                            verify = self._verify_targeted(failure)
                            if self.repo.state.last_test_ok:
                                recorder.status = "fixed"
                                recorder.fixed_at_attempt = attempt
                                self.renderer.tool("verify", "targeted re-run passed", 0.0, True)
                                return self._finish(recorder, span, fixed=True)
                            self.renderer.tool("verify", "targeted re-run still failing", 0.0, False)
                            messages.append(
                                {
                                    "role": "user",
                                    "content": (
                                        "You called finish, but the failing tests still fail:\n"
                                        + verify.text[-1500:]
                                    ),
                                }
                            )
                            continue
                        recorder.status = "gave-up"
                        self.renderer.verdict("gave up", attempt, recorder.model_calls,
                                              recorder.cost_usd, recorder.duration_s, sig)
                        recorder.step("agent", "give_up", reason=args.get("reason", ""))
                        return self._finish(recorder, span, fixed=False)

                    with trace.tool_span(
                        recorder, tool_name or "unknown", self._tool_description(tool_name), args
                    ) as tspan:
                        started = time.time()
                        snapshot = self._snapshot_for_edit(tool_name or "", args)
                        result = call_tool(self.repo, tool_name, args)
                        if snapshot is not None:
                            result = self._approve_edit(args, snapshot, result)
                        duration = time.time() - started
                        tspan.set_attribute("gen_ai.tool.call.result", json.dumps(
                            {"ok": result.ok, "text": result.text[:4000]}, default=str))
                        if not result.ok:
                            tspan.status = "error"
                            tspan.set_attribute("error.type", "tool_error")
                            tspan.set_attribute("sentry.status.message", result.text[:300])
                    recorder.step(
                        "tool",
                        tool_name or "unknown",
                        args=args,
                        ok=result.ok,
                        duration_ms=round(duration * 1000),
                        result_chars=len(result.text),
                        result_head=result.text[:400],
                        cached=bool(result.meta.get("cached")),
                        tokens_saved=int(result.meta.get("tokens_saved", 0)),
                    )
                    self.renderer.tool(
                        tool_name or "unknown", self._summarize(tool_name, args), duration, result.ok
                    )
                    if tool_name == "report_hypothesis":
                        self.renderer.hypothesis(self.repo.state.hypothesis)
                    if tool_name in ("replace_in_file", "write_file") and result.ok:
                        edits_this_attempt += 1
                        if args.get("path") and args.get("old") is None:
                            new_files.append(args["path"])
                    if tool_name == "run_tests":
                        if self.repo.state.last_test_ok:
                            recorder.status = "fixed"
                            recorder.fixed_at_attempt = attempt
                            verify = self._verify_targeted(failure)
                            if self.repo.state.last_test_ok:
                                self.renderer.verdict(
                                    "fixed", attempt, recorder.model_calls,
                                    recorder.cost_usd, recorder.duration_s, sig,
                                )
                                return self._finish(recorder, span, fixed=True)
                            self.renderer.tool("verify", "targeted re-run still failing", 0.0, False)
                    messages.append({"role": "assistant", "content": completion.text[:800]})
                    messages.append(
                        {
                            "role": "user",
                            "content": f"Result of {tool_name}:\n{result.text[:6000]}",
                        }
                    )
                    messages = self._trim(messages)

                if edits_this_attempt == 0:
                    idle_attempts += 1
                    if idle_attempts >= 2:
                        return self._stop(recorder, span, "no-progress")
                else:
                    idle_attempts = 0
                # attempt did not go green: undo it and try again with the knowledge
                if attempt < budget.max_attempts:
                    self._revert(edits_before, new_files)
                    self.renderer.revert()
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "That attempt did not turn the tests green, so your edits were "
                                "reverted. The failure output is unchanged. Try a different "
                                "hypothesis, and read a different file if you were guessing."
                            ),
                        }
                    )
            return self._stop(recorder, span, "budget:attempts")

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _tool_description(name: str) -> str:
        for spec in tool_definitions():
            if spec["name"] == name:
                return spec["description"]
        return ""

    @staticmethod
    def _summarize(name: str, args: dict) -> str:
        if name in ("read_file", "replace_in_file", "write_file"):
            return str(args.get("path", ""))
        if name == "search_code":
            return str(args.get("pattern", ""))[:60]
        if name == "report_hypothesis":
            return str(args.get("hypothesis", ""))[:70]
        if name == "run_tests":
            return str(args.get("extra_args", "")) or "full suite"
        return ""

    @staticmethod
    def _trim(messages: list[dict], keep: int = 6, elide_at: int = 320) -> list[dict]:
        """Keep the opening message and the last few exchanges in full, and cut
        older tool output down to its first lines. Old tool results are the
        biggest driver of prompt growth in a repair loop: they get resent on
        every call long after they stopped being useful."""
        if len(messages) <= keep + 1:
            return messages
        head, tail = messages[0], messages[-keep:]
        trimmed = [head]
        for message in messages[1:-keep]:
            content = message.get("content", "")
            if message["role"] == "user" and len(content) > elide_at:
                trimmed.append(
                    {
                        "role": "user",
                        "content": content[:elide_at]
                        + f"\n... ({len(content) - elide_at} chars elided, already seen)",
                    }
                )
            else:
                trimmed.append(message)
        return trimmed + list(tail)

    def _stop(self, recorder: trace.Recorder, span, reason: str, error: str = "") -> RunResult:
        recorder.status = reason
        recorder.note(f"stopped: {reason}")
        self.renderer.verdict(reason, recorder.attempts, recorder.model_calls,
                              recorder.cost_usd, recorder.duration_s, recorder.signature)
        return self._finish(recorder, span, fixed=False)

    def _finish(self, recorder: trace.Recorder, span, fixed: bool) -> RunResult:
        # A memory replay must not overwrite the recipe it just replayed: the
        # evidence that matters is what the original fix cost.
        if fixed and recorder.status == "fixed" and self.repo.state.edits:
            recipe = Recipe(
                edits=self.repo.state.edits,
                summary=self.repo.state.hypothesis,
                attempts=recorder.attempts,
                model_calls=recorder.model_calls,
                tokens=recorder.input_tokens + recorder.output_tokens,
                duration_s=round(recorder.duration_s, 2),
                repo=self.settings.repo.name,
                model=self.settings.profile.model,
            )
            self.memory.record_success(recorder.signature, recorder.signature_human, recipe)
        path = recorder.save()
        # trace.flush() is deliberately not here: _finish runs inside the root
        # span, and flushing there can drop it. agent_span flushes on exit.
        self.renderer.trace_id = recorder.trace_id
        self.renderer.trace_id = recorder.trace_id
        self.renderer.saved(str(path))
        return RunResult(
            status=recorder.status,
            attempts=recorder.attempts,
            model_calls=recorder.model_calls,
            tokens=recorder.input_tokens + recorder.output_tokens,
            cost_usd=recorder.cost_usd,
            duration_s=recorder.duration_s,
            hypothesis=self.repo.state.hypothesis,
            edits=self.repo.state.edits,
            journal_path=str(path),
            trace_id=recorder.trace_id,
            trace_url=recorder.trace_url,
            workspace=str(self.workspace.path),
            changed_files=self.workspace.changed_files(),
            diff=self.workspace.diff(),
        )
