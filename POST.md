---
title: I built an agent that fixes failing builds, and Sentry showed me where it was wasting money
published: false
tags: devchallenge, sentrychallenge
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

patchbay is a command line agent that repairs a failing test suite. You point it at a repo with a broken build, it reproduces the failure, reads the code, forms a hypothesis before touching anything, makes one small edit, reruns the tests, and repeats until the suite is green or a budget stops it.

It is not a wrapper around an agent framework. The loop, the tools, the failure memory and the run journal are mine. Two outside pieces: the Sentry Python SDK for tracing, and a plain HTTP call to an OpenAI-compatible model. It runs on an open-weight model (DeepSeek V4.1 Flash over TokenRouter's free tier), which is what the numbers below are measured on, and it works the same with OpenAI, Anthropic, Gemini, Groq or OpenRouter keys.

It has an interactive shell with slash commands, a live view that streams every model call and tool call as it happens, a coloured diff you approve before it is applied, and a skills system for loading instruction packs from a git repo. In CI the same loop runs non-interactive with JSON output and meaningful exit codes.

Safety, because an agent that edits code needs it: runs happen in a detached git worktree, so your working tree is untouched unless you pass `--apply`; a declined edit is restored byte for byte; secrets are scrubbed from journals, spans and reports; a patch is capped at 200 changed lines by default; edits outside the repo are refused.

## Demo

The recording below is one uninterrupted session: `/provider tokenrouter`, the failure typed in plain words, then the whole repair with the live view, the diff, the approval prompt, the rerun and the verdict. The model is real, the tokens and latencies on screen are the ones the provider returned, and the trace id printed at the end is the trace this post links to.

- **Demo video:** [TODO before publishing: upload `patchbay-demo.mp4` (89 frames, 73.6s) and paste the link here]
- **Reproduce it in about a second, no key and no network:** `scripts/setup-demo-repo.sh /tmp/demo && cd /tmp/demo && patchbay fix --dry-run --no-memory`. `--dry-run` replays a recorded action sequence, which is also how the test suite exercises every path.
- **The same session as a still:** the shell screenshot further down.

That recorded run: 8 model calls, 17,145 tokens in and 888 out, 73.6 seconds, fixed on the first attempt, and one wasted tool call you can watch it make and recover from (more on that in Bonus).

## Code

Not public yet, so this section is the only one I am leaving open. Every number in this post comes from the run journals and the Sentry traces they point at; the screenshots below are those traces, and each one is labelled with its trace id.

## How I Traced My Agent with Sentry

The SDK is `sentry-sdk` 3.0.2, initialised once per process with the DSN from the environment. Agent Tracing is on through `data_collection={"gen_ai": {...}}` (3.x removed `send_default_pii`), and `traces_sample_rate=1.0` because I want every run, not a sample.

The span shape is the loop itself:

- one `gen_ai.invoke_agent` span per run, named for the agent and carrying the repo and the model
- one `gen_ai.chat` span per model call, with `gen_ai.usage.input_tokens` and `output_tokens` from what the provider actually returned, plus the model name and finish reason. The SDK's own `http.client` span sits under it, so latency is attributable to the request itself
- one `gen_ai.execute_tool` span per tool call, with the tool name, its arguments and its result, so a failed call is visible as a failed span rather than a gap
- extra attributes I add myself: the failure signature, whether the run was a memory hit, the attempt number, the skills in force, and the dollar cost computed from the provider's own numbers

Two details that mattered. The trace id is written into the run journal before the run ends, so `patchbay report --traces` can print a clickable link for every run, including the ones that crashed. And the flush runs after the root span closes, not inside the run; that is the fix described below.

Traces land in the project's AI Agents dashboard (Overview, Models, Tools), and the same runs appear as conversations with their message counts and tool chips.

## What the Traces Showed

### 1. How the agent performs

One cold run of the demo bug, on the free model, after the two fixes in this section:

| | cold run | same failure again |
| --- | --- | --- |
| model calls | 6 | 0 |
| tokens | 12,618 | 0 |
| wall clock | 56.5s | 0.3s |
| cost | $0.00 (free tier) | $0.00 |

Across twenty runs in the dashboard, the estimated cost was **$0.00394** and there were **84 tool calls**, broken down as `read_file` 33, `run_tests` 18, `report_hypothesis` 12, and the rest spread over `replace_lines`, `list_files` and `memory_replay`. That breakdown is the useful part: 33 reads against 18 test runs says the agent spends its time looking, not testing, which is the right shape for a repair loop.

The second row is the failure memory. A failure signature is built from the exception type, the normalized message, the failing test ids and the top traceback frames, with line numbers stripped so an unrelated edit above the bug does not change it. When a signature matches a stored recipe, the edits are replayed and verified by rerunning only the tests that were failing. A cold run costs 14,822 tokens and 54.6 seconds; the same failure the second time costs 0 tokens and 0.3 seconds. A recipe is only stored after a second, targeted run proves it, and two misses drop it.

### 2. What went wrong

I instrumented first, then read my own traces, and two wastes were obvious the moment I looked.

**It re-read a file it had just edited.** After an edit, the next model call asked for the same file again and the tool returned the whole thing. One step in the trace: 2,683 tokens and 13.7 seconds to be told what the agent had just written itself.

**The prompt grew without bound.** Every tool result was resent forever. The first call was 1,217 prompt tokens; by the end of the run it was 2,950, and most of that was text the model had already seen and acted on.

A third problem was in the tracing itself: the flush happened inside the run, before the root span closed, so a run that ended early could land in Sentry as a trace with no spans at all. I found it because a failed run's trace id resolved to an empty page. Without the trace id in the journal I would never have noticed.

### 3. How I fixed it

After an edit, `read_file` now returns only the edited lines with two lines of context, and refuses to re-read an unchanged file at all. Tool results older than the last six messages are cut to 320 characters. The flush moved to after the run returns, which is one line and fixed the empty traces.

Measured on the same failure, same model, before and after:

| | before | after (two runs) |
| --- | --- | --- |
| tokens | 18,782 | 14,789 / 14,856 |
| model calls | 8 | 7 |
| wall clock | 60.1s | 47.9s / 61.4s |
| prompt growth | 1,217 → 2,950 | 1,217 → 2,405 → 2,252 |

A later run on the same bug, after the trace and skill work, came in at 6 model calls, 12,618 tokens and 56.5 seconds, with the whole repair on one trace: `5e04d53ff3874b1c874f8d8c604ad93d`.

21% fewer tokens, and the prompt now flattens instead of climbing. The honest caveat: the model also took one fewer step after the change, so part of the drop is a shorter path. The flat prompt growth is the part that is purely the fix. A later cold run on the same bug came in at 6 calls and 12,618 tokens, and the live run in the demo took 8 calls and 18,033 because it spent one call on a bad path; token counts move with the model's own choices, which is exactly why the controlled pair above is the claim.

## Traces and Screenshots

The project is private, so the trace itself needs a Sentry login. Everything the trace shows is in the screenshot below and in the span list here.

**The repair, end to end, 39 spans, 0 issues, trace `5e04d53ff3874b1c874f8d8c604ad93d`:**

Read top to bottom it is the loop: `gen_ai.chat` 3.36s, `read_file` 0.25s, `chat` 12.20s, `read_file` 0.32s, `chat` 6.89s, `read_file` 0.33s, `chat` 11.37s, `report_hypothesis` 0.07s, `chat` 4.80s, `replace_lines` 0.44s, `chat` 17.26s, `run_tests` with its `subprocess` children. Every model call has its own `http.client` child span, so tokens and latency sit on the same bar as the reasoning that caused them.

**The run in the demo recording, trace `4b28d909f10b43bfbb589eed0e7aa42d`:** 8 model calls, 17,145 tokens in, 888 out, 73.6 seconds, and the one failed `read_file` visible next to its retry.

![Sentry trace waterfall for the repair run](TODO-before-publishing: trace screenshot)

**The AI Agents dashboard, where the 84 tool calls and the cost line come from:**

![Sentry AI Agents dashboard](TODO-before-publishing: dashboard screenshot)

**The shell, mid-run, from the live session:**

![patchbay shell during a live repair run](TODO-before-publishing: shell screenshot)

## Bonus

**A broken tool call, caught in the trace.** In the recorded run the first `read_file` was handed the full traceback path (`tests/test_coupons.py::test_percent_off_is_numeric`) and failed in 0ms; the model retried with `shoplite/pricing.py` and carried on. That is 1 wasted call out of 8, visible as an error span next to its successful retry, and it is the kind of thing that is invisible without a trace and obvious with one. The fix on my side is to hand the model the file path, not the node id.

**Wasted tokens, found and removed.** The re-read after an edit, 2,683 tokens and 13.7 seconds for a file the agent had just written, and the unbounded prompt growth from 1,217 to 2,950. Together they were 21% of the run.

**Conversations.** The Conversations view is where the 20 runs and their tool chips live, and it is how I spotted that two runs with the same failure signature took very different paths: one 0.75ms and seven messages, one 56 seconds and six messages. The fast one was a memory replay; the slow one was the model thinking. Seeing them side by side is what convinced me the failure memory was worth keeping.

## What I would do next

- Prove the fix on a repo I did not write. The demo bug is mine, and a bug you wrote is a bug you already understand.
- The four non-pytest runners (jest, cargo, go, gradle) are detected and unit tested, but I have not run them against a real repo of each kind.
- A cost budget per repo, not just per run, so a loop that keeps failing the same test cannot spend all afternoon on it.
