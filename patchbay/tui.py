"""The live view.

Deliberately dependency-free: ANSI escapes, box drawing, no rich. It prints one
line per event as it happens, so a screen recording shows the loop working
rather than a wall of text appearing at the end. When stdout is not a TTY it
falls back to plain lines, which keeps CI logs readable.
"""

from __future__ import annotations

import shutil
import sys
import time

RESET = "\033[0m"
DIM = "\033[2m"
BOLD = "\033[1m"
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"
GREY = "\033[90m"


class Renderer:
    trace_id = ""
    def __init__(self, stream=None, color: bool | None = None, quiet: bool = False):
        self.stream = stream or sys.stdout
        self.color = self.stream.isatty() if color is None else color
        self.quiet = quiet
        self.width = min(shutil.get_terminal_size((118, 30)).columns, 118)
        # set when the person answers "always": every later edit in this session
        # goes through without asking again
        self.always = False

    # -- approval ----------------------------------------------------------
    def patch(self, path: str, old: str, new: str) -> None:
        """The diff a person is being asked to approve, before it is applied."""
        self.stream.write(f"  {path}\n")
        for line in (old or "").splitlines():
            self.stream.write(self._c(f"-{line}\n", RED))
        for line in (new or "").splitlines():
            self.stream.write(self._c(f"+{line}\n", GREEN))

    def confirm(self, question: str) -> bool:
        """Ask before an edit. Nobody watching means yes: a pipe or CI cannot answer."""
        if self.always:
            return True
        isatty = getattr(self.stream, "isatty", None)
        if not callable(isatty) or not isatty():
            return True
        self.stream.write(f"{question} [y/N/a] ")
        self.stream.flush()
        try:
            answer = input().strip().lower()
        except EOFError:
            return False
        if answer in ("a", "always"):
            self.always = True
            return True
        return answer in ("y", "yes")

    # -- plumbing ----------------------------------------------------------
    def _c(self, text: str, color: str) -> str:
        return f"{color}{text}{RESET}" if self.color else text

    def _fit(self, text: str) -> str:
        """Keep every line inside the terminal: a wrapped line breaks the columns."""
        import re as _re

        plain = _re.sub(r"\x1b\[[0-9;]*m", "", text)
        if len(plain) <= self.width:
            return text
        out, visible, index = [], 0, 0
        for match in _re.finditer(r"\x1b\[[0-9;]*m", text):
            chunk = text[index:match.start()]
            room = self.width - 1 - visible
            if len(chunk) >= room:
                out.append(chunk[:room])
                return "".join(out) + "…" + RESET
            out.append(chunk)
            visible += len(chunk)
            out.append(match.group(0))
            index = match.end()
        tail = text[index:]
        room = self.width - 1 - visible
        out.append(tail[:room] if len(tail) > room else tail)
        if len(tail) > room:
            out.append("…" + RESET)
        return "".join(out)

    def _emit(self, text: str = "") -> None:
        if self.quiet:
            return
        self.stream.write(self._fit(text) + "\n")
        self.stream.flush()

    def _rule(self, char: str = "─") -> None:
        self._emit(self._c(char * self.width, GREY))

    # -- events ------------------------------------------------------------
    def header(self, repo: str, model: str) -> None:
        self._emit()
        self._rule("━")
        left = self._c(" patchbay ", BOLD + MAGENTA)
        right = self._c(f"{repo}  ·  {model}", GREY)
        self._emit(f"{left}{right}")
        self._rule("━")

    def failure(self, human: str, test_ids: list[str], sig: str) -> None:
        self._emit(f" {self._c('failure', RED + BOLD)}   {human}")
        if test_ids:
            shown = ", ".join(test_ids[:4])
            more = f" (+{len(test_ids) - 4} more)" if len(test_ids) > 4 else ""
            self._emit(f" {self._c('tests', GREY)}     {shown}{more}")
        self._emit(f" {self._c('signature', GREY)} {self._c(sig, CYAN)}")
        self._emit()

    def attempt(self, number: int, total: int) -> None:
        self._emit(f" {self._c(f'attempt {number}/{total}', BOLD + BLUE)}")

    def thinking(self) -> None:
        if not self.quiet and self.color:
            self.stream.write(f"   {self._c('…', GREY)}")
            self.stream.flush()

    def thought(self, text: str) -> None:
        if self.quiet:
            return
        self.stream.write("\r" + " " * (self.width - 1) + "\r")
        self._emit(f"   {self._c('thought', GREY)}  {text}")

    def hypothesis(self, text: str) -> None:
        self.stream.write("\r" + " " * (self.width - 1) + "\r")
        self._emit(f"   {self._c('hypothesis', YELLOW + BOLD)} {text}")

    def model_call(self, input_tokens: int, output_tokens: int, latency: float, cost: float) -> None:
        if self.quiet:
            return
        self.stream.write("\r" + " " * (self.width - 1) + "\r")
        cost_text = f"${cost:.4f}" if cost else "free tier"
        self._emit(
            f"   {self._c('model', GREY)}    {input_tokens:,} in / {output_tokens:,} out"
            f"  {latency:.1f}s  {self._c(cost_text, GREEN)}"
        )

    def tool(self, name: str, summary: str, duration: float, ok: bool) -> None:
        if self.quiet:
            return
        mark = self._c("ok ", GREEN) if ok else self._c("err", RED)
        timing = f"{duration * 1000:.0f}ms" if duration else ""
        self._emit(f"   {self._c('tool', GREY)}     {name:<17} {summary[:48]:<48} {mark} {self._c(timing, GREY)}")

    def broken_reply(self, error: str) -> None:
        self._emit(f"   {self._c('bad reply', RED)} {error[:90]}")

    def revert(self) -> None:
        self._emit(f"   {self._c('reverted', YELLOW)} edits undone, retrying with a new hypothesis")

    def memory_hit(self, human: str, attempts: int, tokens: int) -> None:
        self._emit()
        self._emit(f" {self._c('memory hit', MAGENTA + BOLD)}  {human}")
        self._emit(f"   {self._c(f'this failure was fixed before in {attempts} attempt(s) for {tokens:,} tokens; replaying that repair', GREY)}")

    def memory_miss(self, reason: str) -> None:
        self._emit(f"   {self._c('memory miss', YELLOW)} {reason}")

    def model_error(self, message: str) -> None:
        self._emit(f" {self._c('model error', RED + BOLD)} {message[:200]}")

    def line(self, text: str, style: str = "info") -> None:
        color = {"info": GREY, "warn": YELLOW, "good": GREEN, "bad": RED}.get(style, GREY)
        self._emit(f" {self._c(text, color)}")

    def verdict(self, status: str, attempts: int, calls: int, cost: float, duration: float, sig: str) -> None:
        self._emit()
        good = status in ("fixed", "fixed-from-memory")
        label = self._c(" fixed ", GREEN + BOLD) if good else self._c(f" {status} ", YELLOW + BOLD)
        cost_text = f"${cost:.4f}" if cost else "free tier"
        self._emit(
            f"{label} {attempts} attempt(s) · {calls} model call(s) · "
            f"{cost_text} · {duration:.1f}s"
        )
        self._emit(f" {self._c('signature', GREY)} {sig}")

    def saved(self, path: str) -> None:
        self._emit(f" {self._c('journal', GREY)}   {path}")
        if getattr(self, "trace_id", ""):
            self._emit(f" {self._c('trace', GREY)}     {self.trace_id}")
        self._rule("━")
        self._emit()
