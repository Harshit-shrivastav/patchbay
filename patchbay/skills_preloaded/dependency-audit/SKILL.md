---
name: dependency-audit
description: Check a project's dependencies for known vulnerabilities and whether the vulnerable code is reachable. Use when asked to audit dependencies, after a lockfile changes, or before a release.
---

# Dependency audit

A dependency advisory matters only when the vulnerable code is reachable from this project.

## Steps

1. Find the lockfiles: `requirements.txt`, `poetry.lock`, `package-lock.json`, `pnpm-lock.yaml`, `go.sum`, `Cargo.lock`. Read pinned versions, not ranges.
2. List direct dependencies first. A transitive dependency is fixed by moving the parent that pulls it.
3. For each direct dependency, check advisories by name and pinned version. Ask before any network call that sends package names out.
4. For each advisory, decide reachability: does this project call the affected function, with input an attacker controls? Name the call site or say you could not find one.
5. Rank by reachability, not by severity label. An unreachable critical is noise; a reachable medium is the finding.

## Report shape

`package version | advisory | reachable? | call site | smallest fix`. Give the upgrade that removes the advisory, and say what else that upgrade moves.
