# Recovery status

Source recovered from the archived build transcript of the 10 December build agent
(every `write`, `edit` and file-writing shell command replayed in order). The tree is a
mid-afternoon snapshot: the tests are from the final build, parts of the code are older.

## Test state

    PYTHONPATH=.:examples/shoplite python3 -m pytest tests

- test_agent 8 passed (was 8 failed), test_tools 15 passed, test_keys 13 passed,
  test_memory 7 passed, test_config 9, test_isolation 5, test_redact 7, test_runners 9
- test_approval: 9 failed - needs `RepairAgent._snapshot_for_edit`, `_approve_edit`,
  `Shell.first_run_hint`, and `/provider` telling the person to run `/key add`
- test_report_cli: 2 failed
- test_skills: 14 failed - `Shell._skill`, the `/skill` shell command, and two vendored
  skill packs (design catalogue, vercel skills) that were cloned from a directory that no
  longer exists and cannot be recovered from the transcript
- test_shell: hangs partway (one test blocks; suspect `/run` waiting on a command)

Already added to close the skew: `Renderer.patch`, `Renderer.confirm` (+ `always`),
`Repo(max_patch_lines=...)`, `tools.run_command`, `MemoryStore.all`.

## Before anything is published

- strip the Sentry DSN (`~/.patchbay/dsn`, config defaults) and any key material
- no credentials, no tokens, no account identifiers in the tree
