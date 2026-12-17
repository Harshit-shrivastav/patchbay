---
name: refactor
description: Change structure without changing behaviour. Use when asked to clean up, split or rename code, or when a fix needs a smaller seam first.
---

# Refactor

Behaviour is the contract. Every step either preserves it provably or is not a refactor.

## Steps

1. Pin the behaviour first: a test, or a recorded input and output. If nothing pins it, write the test before touching the code.
2. Make the smallest structural change that helps. One idea per step.
3. Run the tests after every step, not at the end. A refactor that breaks and is then fixed is not a refactor, it is a rewrite.
4. Keep the diff readable: no unrelated renames, no reformatting of untouched lines, no dependency changes.
5. If a step needs a behaviour change to work, stop: that is a feature or a fix, and it belongs in its own change.

## Signals that the seam is wrong

A function with more than four parameters, a boolean flag that switches whole paths, a test that needs a database to check arithmetic, a name with "and" in it. Fix the seam first, then the thing you were asked to fix.
