# Deploy preparation

Everything here is prepared, nothing is published. Each part ends with the one step that needs Harshit's yes.

## Facts checked on 10 Dec 2026

| Check | Result |
| --- | --- |
| PyPI name `patchbay` | taken, existing package 0.0.6 "High level automation and device communication" |
| PyPI names `patchbay-agent`, `patchbay-cli`, `pb-fix` | free |
| GitHub `Harshit-shrivastav/patchbay` | free (404) |
| GitHub Pages on his account | already on for two repos, so Pages is available |
| Wheel build | `patchbay_agent-0.3.0-py3-none-any.whl` builds, 19 files, both console scripts present |

Consequence: the distribution is `patchbay-agent`, the import package stays `patchbay`, and the command is `patchbay` (also `pb`). Install line is `pip install patchbay-agent`. `pyproject.toml` already carries this name.

## 1. Public repo

Local repo is not initialised yet (`/downloads/patchbay` has no `.git`). Steps:

1. `git init -b main` in the project root, add `.gitignore` (below), commit.
2. Handle `examples/shoplite`: it is its own git repo holding the broken state. Committing it as-is makes a gitlink and a clone gets an empty folder. Ship it as plain files plus `scripts/setup-demo-repo.sh`, which copies them to a temp dir, runs `git init && git add -A && git commit -m "broken state"`, and prints the path. Then every demo run has a clean git repo at HEAD in the broken state, which is what isolation needs.
3. Create `Harshit-shrivastav/patchbay` (public), push.
4. Repo settings: description from `pyproject.toml`, topics `sentry`, `ai-agents`, `llm`, `cli`, `python`, `developer-tools`, licence MIT, and a link to the dev.to post once it exists.

`.gitignore`:

```
__pycache__/
*.pyc
build/
dist/
*.egg-info/
.patchbay/
.patchbay.toml
```

Public repo is a Representation action: it publishes his work under his name. Gate on his yes.

## 2. PyPI

PyPI requires 2FA on every account, and the account would be in his name, so account creation is his step, not mine.

Recommended route, trusted publishing, no token to store:

1. He creates the PyPI account (2FA on), verifies the email.
2. On PyPI: Publishing -> add a pending publisher: owner `Harshit-shrivastav`, repo `patchbay`, workflow `publish.yml`, environment `pypi`.
3. `.github/workflows/publish.yml` builds with `python -m build`, checks with `twine check dist/*`, uploads with `pypa/gh-action-pypi-publish` on a tag push. Needs `id-token: write`.

Fallback route, API token: he creates a project-scoped token after the first upload, stored in the vault as `PYPI_API_TOKEN`, never in the repo or a config file.

Local check before any of it: `scripts/build-wheel.sh`, then the wheel checks at the bottom of this file. `build` and `twine` are not installed in this sandbox, so `pip wheel` inside that script is what has actually run.

## 3. Demo page

Two tiers. Tier 1 is honest and free, Tier 2 is a real live run with caps.

**Tier 1, static page on GitHub Pages (recommended for the entry).** No server, no key, no abuse surface. Contents: a recorded terminal cast of one real run (the cold run, 7 model calls, 14,856 tokens, 61.4s), the Sentry trace link, the before/after table from `patchbay report --compare`, and the install line. Ships from `docs/` on `main`. Cost: zero, cannot be abused.

**Tier 2, live run.** Only worth it if he wants people to click a button. One small server holding the model key, running the built-in demo bug:

- visitors cannot supply a repo, only pick from three built-in broken examples; accepting arbitrary repos is arbitrary code execution on the box
- one run per visitor per 10 minutes, keyed on IP plus a cookie
- global queue depth 1, one run at a time, 3 waiting max, then "busy, try later"
- per-run ceilings: `--max-model-calls 8 --max-tokens 40000 --max-seconds 90 --max-attempts 2`
- hard daily cap of 100 runs, then the page shows the recorded cast instead
- if the free model starts failing, the page degrades to Tier 1 rather than falling back to a paid model silently

Cost at the free tier is $0. If it ever moved to a paid model, cap it at about $2/day, which at the measured ~15k tokens per run is roughly 100 runs.

Gate: creating the repo, publishing to PyPI and deploying the page all wait for his yes. Prepared, not done.

## Building the wheel

Use `scripts/build-wheel.sh`, never a bare `pip wheel .`. setuptools reuses
`build/lib` and does not delete files that have left the tree, so a stale
`build/` ships package data that no longer exists: after 72 skill directories
were removed from `skills_preloaded/`, a wheel built on the old `build/` still
carried all 81. The script removes `build/`, `dist/` and `*.egg-info` first, then
prints the wheel it made. After any change to `skills_preloaded/`, check the
wheel itself, not the source tree:

    python3 -m zipfile -l dist/patchbay_agent-*.whl | grep -c skills_preloaded
    python3 -m zipfile -e dist/patchbay_agent-*.whl /tmp/wcheck
    HOME=/tmp/fresh PYTHONPATH=/tmp/wcheck python3 -m patchbay.cli skill list
