---
name: test-writing
description: Write a test that pins a bug before fixing it. Use when a failure needs a regression test, or when asked to add tests for a change.
---

# Test writing

A test earns its place by failing for the right reason before the fix and passing after it.

## Steps

1. Reproduce by hand first: the smallest input that shows the wrong behaviour. If you cannot make it fail, you do not yet understand the bug.
2. Write the test with that input. Run it. It must fail, and the failure message must name the actual wrong value, not an import error or a typo.
3. Fix the code, not the test.
4. Run the test again. It passes. Run the whole suite: nothing else moved.
5. Break the fix on purpose, once, and confirm the test fails again. A test that passes either way is decoration.

## Rules

- One behaviour per test, named for the behaviour: `test_coupon_below_minimum_is_ignored`, not `test_coupon_2`.
- No sleeps, no network, no clock unless the test controls it.
- Assert on values, not on log lines or call counts, unless the call count is the behaviour.
- If a test needs a fixture with more than ten lines of setup, the code under test is asking for a smaller seam. Say so.
