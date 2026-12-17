# patchbay

An agent that repairs failing builds and test suites, and keeps a record of what it did.

Point it at a repo with a broken test suite. It reproduces the failure, reads the code, states
a hypothesis before touching anything, makes one small edit, reruns the tests, and repeats
until the suite is green or a budget stops it. Every model call, tool call and token count is
traced with Sentry's Agent Tracing, so a run can be read afterwards instead of guessed at.

```
pip install -e .
patchbay fix --repo /path/to/repo --profile openai --test-command "python -m pytest -q"
```

## What it actually does

- **Reproduces first.** It runs the suite and parses the failure: exception type, message,
  failing test ids, the top traceback frames. Nothing is edited before that.
- **Hypothesis before edit.** The first edit of every attempt is refused until the model has
  recorded what it thinks is broken and why. That one rule removes most of the flailing.
- **Small edits.** `replace_in_file` and `replace_lines` are exact-match edits, and a single
  edit may not rewrite more than `--max-patch-lines` lines (200 by default).
- **Isolated by default.** The run happens in a detached git worktree, so the working tree is
  untouched unless you pass `--apply`. A declined edit is restored byte for byte.
- **Remembers.** A failure signature is built from the exception, the normalised message, the
  failing test ids and the traceback frames with line numbers stripped. When a signature
  matches a stored recipe the edits are replayed and verified against the failing tests only.
  A recipe is stored only after a targeted rerun proves it, and two misses drop it.
- **Writes it down.** Each run leaves a journal (JSON) with every step, the token counts, the
  cost and the Sentry trace id. `patchbay report` reads those back.

## Requirements

- Python 3.10 or newer
- `git` on the PATH (the isolated worktree needs it)
- A key for any OpenAI-compatible endpoint, Anthropic, Gemini, Groq or OpenRouter. It runs
  fine on a free open-weight model; the numbers in the write-up came from
  `deepseek-v4.1-flash` over TokenRouter's free tier.
- Optional: a Sentry DSN. Without one, tracing is off and everything else works.

```
export OPENAI_API_KEY=...        # or ANTHROPIC_API_KEY, GEMINI_API_KEY, GROQ_API_KEY, ...
patchbay fix --repo . --test-command "npm test"
```

## Commands

```
patchbay                      interactive shell
patchbay fix --repo DIR       repair a failing suite
patchbay report               what the recorded runs did
patchbay report --traces      one line per run with its Sentry trace id
patchbay report --waste       where the tokens went
patchbay memory               the failure memory it has learned
patchbay detect --repo DIR    the test command it would pick
patchbay doctor               config, key, DSN
patchbay skill list|show|scripts|add|run
```

Inside the shell: `/provider`, `/model`, `/key`, `/run`, `/fix`, `/memory`, `/report`,
`/sessions`, `/resume`, `/skill`, `/config`, `/doctor`, `/help`, `/quit`.

## Skills

A skill is a folder with a `SKILL.md` (name and description in YAML frontmatter) plus
companion markdown it pulls in only when it needs it. A skill is context, not code: patchbay
lists the scripts a skill ships but never runs one by itself.

```
patchbay skill add https://github.com/org/some-skills     # a repo holding one skill or many
patchbay skill add ./local/skill-folder                   # or a directory
patchbay skill use security-audit                          # attach to the next run
```

Five packs ship with it: `code-review`, `test-writing`, `dependency-audit`, `refactor` and
`security-audit`. Anything else is one `skill add` away, which is why the bundled set stays
small.

## Tracing

`sentry-sdk` is initialised once per process from `SENTRY_DSN`. Agent Tracing is on, with
`traces_sample_rate=1.0`, and the span shape is the loop itself:

- one `gen_ai.invoke_agent` span per run
- one `gen_ai.chat` span per model call, with `gen_ai.usage.input_tokens` and
  `output_tokens` from what the provider returned, plus the model and finish reason
- one `gen_ai.execute_tool` span per tool call, carrying the tool name, its arguments and its
  result, so a failed call is a failed span rather than a gap
- attributes the code adds: failure signature, memory hit, attempt number, skills in force,
  and the cost computed from the provider's own token counts

The trace id is written into the run journal before the run ends, so `patchbay report
--traces` can print a link for every run, including the ones that crashed.

## Development

```
pip install -e ".[dev]"
python -m pytest -q
```

The demo bug lives in `examples/shoplite`; `scripts/setup-demo-repo.sh /tmp/demo` builds a
fresh git repo holding it in its broken state, and `patchbay fix --dry-run` replays a recorded
action sequence against it with no key and no network.

## About this build

The original version of this project was written on 10 December 2026 for the Sentry Agent
Tracing Challenge and lived in a scratch directory that was not kept. This repository is that
source reconstructed from the session transcript and then completed against its own test
suite. Two things from the original are not here: the Sentry project's data, and two
third-party skill packs that were vendored in by hand. The `security-audit` pack is written
for this project rather than vendored from elsewhere. Everything else, including the failure
memory, the isolation, the tracing and the report, is the code that produced the traces in
the write-up.

MIT licensed.
