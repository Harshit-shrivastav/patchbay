# Changelog

## 0.5.0

- Fixed: the flush ran inside the root span, so a run could reach Sentry as a
  trace with no spans, or not at all. It now runs after the span closes.
- Fixed: the end-to-end tests needed the example's nested git repo, so `pytest`
  failed on a fresh clone. They now build the repo themselves.
- `search_code` tool, and the prompt trim that cuts old tool output.

## 0.4.0

- Interactive shell on bare `patchbay`: slash commands, a live view, a coloured
  patch preview and approval before every edit. `patchbay shell -c "/status"`
  runs one command for scripts and tests.
- `patchbay key add|list|test|rm`: provider keys stored at 0600 outside any repo,
  each one checked with a real call before it is accepted. Never printed in full,
  never written to a session, journal or log.
- Provider profiles for OpenAI and Anthropic, with a real Anthropic messages
  client rather than an OpenAI-shaped guess.
- Skills: `patchbay skill add|list|show|rm|scripts|run`, `/skill` in the shell.
  A skill is instructions, not code; a script it ships is shown and only a person
  can run it, after an explicit yes. Five ship with patchbay, including
  Cloudflare's security-audit vendored at b76cf16 under its MIT licence.
- Every run records its Sentry trace id and a clickable trace URL.
- `patchbay report --traces` and `--json` for the numbers behind a write-up.
- Fixed: a run that ended early could reach Sentry as a trace with no spans.
- Fixed: `--no-isolate --apply` tried to copy a file onto itself.
- Fixed: the installed wheel was missing four of the five preloaded skills.

## 0.3.0

- Test runner detection for pytest, jest, cargo, go and gradle, with targeted
  reruns of only the tests that failed.
- CI mode: `--ci`, `--json`, `--summary`, exit codes 0/1/2/3, a composite action
  and an example workflow.
- Isolation in a detached git worktree with `--apply`, secret redaction, a patch
  size cap, and edits outside the repo refused.
- Standalone HTML report, config file, retries with backoff, provider profiles.

## 0.2.0

- Failure-signature memory: a repeated failure is replayed and verified, not
  re-diagnosed.
- Two token wastes found in the traces and fixed: re-reading an edited file, and
  an unbounded prompt.

## 0.1.0

- The loop, the tools, the Sentry spans and the run journal.
