# Attack classes worth checking in a repair

Short forms, each with the symptom a reviewer can spot in a diff.

- **Path traversal.** Input joined into a path without resolving and confirming containment.
  Symptom: `os.path.join(root, user_value)` with no check that the result starts with root.
- **Command injection.** A value interpolated into a shell string, or `shell=True` with a
  string built from input. Symptom: f-strings inside `subprocess.run(..., shell=True)`.
- **Template injection.** User text compiled as a template instead of passed as data.
- **Deserialisation.** `pickle`, `yaml.load` without `SafeLoader`, `eval` on anything that
  crossed a boundary.
- **SSRF.** A URL taken from input and fetched without an allowlist, especially with
  redirects followed.
- **Credential exposure.** Secrets in logs, in exception text, in trace attributes, in a
  committed config, or in a filename.
- **Authorisation by obscurity.** A check that the caller *can* see the object but not that
  they *may* act on it.
- **Race on check-then-act.** A permission or existence check followed by an operation that
  assumes it still holds.

For each: the fix is to constrain at the boundary, not to sanitise at the sink.
