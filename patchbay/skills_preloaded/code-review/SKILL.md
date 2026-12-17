---
name: code-review
description: Review a change for correctness before it lands. Use when asked to review a diff, a pull request or a patch, or when a fix needs a second look before it is trusted.
---

# Code review

Read the change as a claim about behaviour, then look for the case where the claim is false.

## Order

1. Read the diff with the surrounding function, not the diff alone. A line that looks right can be wrong in its context.
2. Name what the change promises: which inputs, which outputs, which errors. Write it in one sentence before judging the code.
3. Look for the case the promise misses: empty input, one item, a null, a duplicate, a very large value, a failure halfway through, a second call.
4. Check the boundary the change touches: who calls it, what they assume, whether the assumption still holds.
5. Only then read style. Style never blocks a merge; a wrong result does.

## What a finding needs

A file and line, the input that triggers it, what happens instead of what was promised, and the smallest change that fixes it. A finding without a triggering input is a suspicion: say so, and say what would confirm it.

## Report shape

- One line per finding, most serious first.
- Say plainly when the change is correct. Inventing a finding to look thorough is a defect of its own.
