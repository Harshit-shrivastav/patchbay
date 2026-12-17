---
name: security-audit
description: Security guidance for reviewing a change before it ships, written for an agent repairing code rather than for a scanner.
---

# security-audit

Read this when a repair touches input handling, file paths, shell commands, credentials or
anything that leaves the process. A fix that turns a failing test green while opening a hole
is a worse outcome than the failing test.

## The five questions

1. **Where does the input come from?** Trace it back to a boundary: an HTTP request, a file,
   a queue, a command line, a model reply. Anything crossing a boundary is untrusted,
   including a value the agent wrote itself two steps ago.
2. **What does it reach?** A path, a shell, a database, a template, a URL. Name the sink
   before changing the code that feeds it.
3. **What did the repair widen?** Compare the diff against the smallest change that fixes the
   bug. A new parameter, a relaxed check or a broader exception handler is a change in
   surface area and has to be justified.
4. **What happens on the bad input?** The fix must handle the hostile case, not only the
   failing one. If a test only proves the happy path, say so.
5. **What is logged?** Secrets, tokens, full request bodies and personal data do not belong
   in a log line, an exception message or a trace attribute.

## Rules for this agent

- Never interpolate a value into a shell string. Pass a list and let the call avoid the shell.
- Resolve a path and confirm it stays inside the repo before reading or writing it. `..` and
  symlinks are the same bug.
- Do not weaken an assertion, skip a test or catch a broad exception to make a suite green.
  If the test is wrong, say so in the hypothesis and fix the test deliberately.
- Do not add a dependency to fix a bug in one line of code.
- When a repair touches auth, permissions, crypto or secrets, stop and describe the risk in
  the finish summary even if the tests pass.

## Reporting

State the risk in one sentence a non-specialist can act on: what an attacker controls, what
it reaches, and what you changed to close it.
