# Demo

Three ways to see it, cheapest first.

## 1. The recorded session

`patchbay-demo.cast` is an asciinema v2 recording of a real shell session: the
prompt, `/skill` listing five installed skills, `/skill use security-audit`, then
a repair run with the live view, the coloured diff, the approval prompt answered
yes, the verdict and the Sentry trace id.

```
pip install asciinema
asciinema play patchbay-demo.cast
```

The model in that recording is the recorded one (`stub-replay`), because the free
provider was returning 503s when it was captured. Everything else is the real
program: the real shell, the real demo repo, the real diff, the real approval
gate, the real trace id. Say so when you show it.

## 2. Reproduce it in about a second, no key

```
scripts/setup-demo-repo.sh /tmp/demo        # a git repo holding the bug, broken
cd /tmp/demo
patchbay fix --dry-run --no-memory          # scripted model, no network
```

Expected: `fixed` in 1 attempt, 7 model calls, and the coupon tests go from 4
failing to 12 passing. `--dry-run` replays a recorded action sequence, which is
also how the test suite exercises every path.

## 3. Reproduce it with a real model

```
patchbay key add tokenrouter                # or openai, anthropic, gemini, groq, openrouter
export SENTRY_DSN=https://...@o123.ingest.us.sentry.io/456
patchbay
patchbay demo> /provider tokenrouter
patchbay demo> the coupon parser breaks when it gets the ops export
```

Measured on the free TokenRouter model, same bug:

| run | status | attempts | model calls | tokens | wall clock |
| --- | --- | --- | --- | --- | --- |
| cold, before the two fixes | fixed | 1 | 8 | 18,782 | 60.1s |
| cold, after | fixed | 1 | 7 | 14,789 | 47.9s |
| cold, after (second run) | fixed | 1 | 7 | 14,856 | 61.4s |
| cold, later build | fixed | 1 | 6 | 12,618 | 56.5s |
| same failure again, from memory | fixed-from-memory | 0 | 0 | 0 | 0.3s |

The later cold run's trace id: 5e04d53ff3874b1c874f8d8c604ad93d

The numbers come from `~/.patchbay/runs/*.json` and the Sentry traces they point
at. `patchbay report --compare` prints the cold-against-memory table;
`patchbay report --html out.html` writes the same thing as one page.

## The bug in the demo repo

`examples/shoplite` is a small cart library. A coupon export arrives with strings
where floats were expected, so `pricing.apply_coupon` raises `TypeError` and 4 of
12 tests fail. A patch at the crash site fixes 3 of them. The fourth needs the
root cause: `coupons.percent_off` and `coupons.min_subtotal` returning raw
strings. That shape is deliberate: it is what makes the loop revert a plausible
first patch and diagnose again.

`scripts/setup-demo-repo.sh` rebuilds that repo from plain files, because the
example ships without its `.git` (a nested repository would clone as an empty
directory). Run it fresh before each demo so the tree is in the broken state.
