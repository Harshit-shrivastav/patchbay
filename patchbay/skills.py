"""Skills: instructions a run follows, loaded from a directory or a git repo.

A skill is context, not code. It is a directory with a SKILL.md carrying YAML
frontmatter (name, description) and companion markdown that the instructions
pull in when they need it. patchbay never executes a script a skill ships: it
lists them, shows them, and only the person can run one, after an explicit yes.

Install layout:

    ~/.patchbay/skills/<name>/
        SKILL.md
        SOURCE.json      where it came from, which commit, which licence
        ...companion files

Everything is copied, nothing is imported, and every read is confined to the
skill's own directory.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

SKILLS_DIR = Path.home() / ".patchbay" / "skills"
PRELOADED_DIR = Path(__file__).parent / "skills_preloaded"

MAX_FILES = 800
MAX_BYTES = 24 * 1024 * 1024
SCRIPT_SUFFIXES = {".sh", ".bash", ".py", ".cjs", ".mjs", ".js", ".rb", ".pl"}
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class SkillError(RuntimeError):
    pass


@dataclass
class Skill:
    name: str
    description: str = ""
    body: str = ""
    path: Path = field(default_factory=Path)
    source: str = ""
    commit: str = ""
    licence: str = ""
    files: list[str] = field(default_factory=list)

    @property
    def scripts(self) -> list[str]:
        return [f for f in self.files if Path(f).suffix.lower() in SCRIPT_SUFFIXES]

    @property
    def companions(self) -> list[str]:
        return [f for f in self.files if Path(f).suffix.lower() in (".md", ".txt")]


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """The tiny YAML subset a SKILL.md actually uses.

    Handles what real catalogues ship: `key: value`, quoted values, block
    scalars (`key: >` and friends), and plain multi-line values (a description
    that wraps over several indented lines). Indented keys belong to the key
    above them, so a nested `metadata:` block can never shadow `name` or
    `description`.
    """
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: dict[str, str] = {}
    key: str | None = None
    block: list[str] = []

    def flush() -> None:
        nonlocal key, block
        if key is not None:
            joined = " ".join(part for part in block if part).strip()
            if joined:
                meta[key] = joined
        key, block = None, []

    for raw in parts[1].splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t":
            if key is not None:
                block.append(raw.strip())
            continue
        flush()
        if ":" not in raw:
            continue
        name, value = raw.split(":", 1)
        value = value.strip()
        if value in ("", "|", ">", "|-", ">-", "|+", ">+"):
            key = name.strip()
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        meta[name.strip()] = value
    flush()
    return meta, parts[2].lstrip("\n")


def safe_child(root: Path, relative: str) -> Path:
    """Resolve a path inside root, or refuse. No .., no absolute, no symlink out."""
    if not relative or relative.startswith(("/", "\\")):
        raise SkillError(f"refusing absolute path {relative!r}")
    candidate = (root / relative).resolve()
    root_resolved = root.resolve()
    if root_resolved != candidate and root_resolved not in candidate.parents:
        raise SkillError(f"refusing a path outside the skill: {relative!r}")
    return candidate


def find_skill_mds(root: Path) -> list[Path]:
    """Every skill in a tree: a repo can hold one, or a whole catalogue of them.

    A skill is a directory with SKILL.md, found at the root, one level down
    (skills/<name>/SKILL.md, <name>/SKILL.md) or two (<group>/<name>/SKILL.md).
    Matches are de-duplicated by directory so nested patterns cannot list a
    skill twice, and the order is stable so a repo always installs the same way.
    """
    if (root / "SKILL.md").is_file():
        return [root / "SKILL.md"]
    seen: dict[Path, Path] = {}
    for pattern in ("skills/*/SKILL.md", "*/SKILL.md", "*/*/SKILL.md"):
        for found in sorted(root.glob(pattern)):
            if found.is_file():
                seen.setdefault(found.parent.resolve(), found)
    return [seen[key] for key in sorted(seen)]


def find_skill_md(root: Path) -> Path | None:
    """The single SKILL.md in a tree, or None when there is not exactly one."""
    found = find_skill_mds(root)
    return found[0] if len(found) == 1 else None


def _copy_tree(source: Path, target: Path) -> list[str]:
    """Copy a skill directory, refusing anything that tries to leave it."""
    files: list[str] = []
    total = 0
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if any(part in (".git", "__pycache__", ".DS_Store") for part in relative.parts):
            continue
        if relative.is_absolute() or ".." in relative.parts:
            raise SkillError(f"refusing to install {relative}: it escapes the skill directory")
        if path.is_symlink():
            resolved = path.resolve()
            if source.resolve() not in resolved.parents and resolved != source.resolve():
                raise SkillError(f"refusing symlink {relative}: it points outside the skill")
            continue
        if path.is_dir():
            continue
        total += path.stat().st_size
        if total > MAX_BYTES:
            raise SkillError(f"skill is larger than {MAX_BYTES // (1024 * 1024)} MB")
        if len(files) >= MAX_FILES:
            raise SkillError(f"skill has more than {MAX_FILES} files")
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        files.append(str(relative))
    return files


def _read_source(source: str, name: str | None, workdir: Path) -> tuple[Path, str, str]:
    """Return (directory holding the skill, origin string, commit)."""
    if source.startswith(("http://", "https://", "git@", "ssh://")):
        if not (source.endswith(".git") or "github.com" in source or source.startswith("git@")):
            raise SkillError(
                "only git URLs are supported; give a repo URL or a local path"
            )
        target = workdir / "clone"
        try:
            subprocess.run(
                ["git", "clone", "--depth", "1", source, str(target)],
                check=True, capture_output=True, text=True, timeout=180,
            )
        except subprocess.CalledProcessError as exc:
            raise SkillError(f"git clone failed: {(exc.stderr or '').strip()[:300]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise SkillError("git clone timed out") from exc
        commit = ""
        try:
            commit = subprocess.run(
                ["git", "-C", str(target), "rev-parse", "HEAD"],
                check=True, capture_output=True, text=True, timeout=30,
            ).stdout.strip()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            commit = ""
        return target, source, commit

    path = Path(source).expanduser()
    if not path.is_dir():
        raise SkillError(f"no such directory: {path}")
    return path, str(path.resolve()), ""


def _install_one(
    skill_md: Path, source_dir: Path, origin: str, commit: str, root: Path,
    name: str | None = None,
) -> Skill:
    """Copy one skill directory in, with its source and licence recorded."""
    meta, body = parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
    chosen = (name or meta.get("name") or skill_md.parent.name).strip().lower()
    if not SAFE_NAME.match(chosen):
        raise SkillError(
            f"unsafe skill name {chosen!r}: use lowercase letters, digits, dot, dash or underscore"
        )
    if (root / chosen).exists():
        raise SkillError(f"a skill named {chosen!r} is already installed; remove it first")

    staging = root / f".staging-{chosen}"
    if staging.exists():
        shutil.rmtree(staging)
    files = _copy_tree(skill_md.parent, staging)

    licence = ""
    for candidate in ("LICENSE", "LICENCE", "LICENSE.md", "LICENCE.md", "COPYING"):
        if (staging / candidate).exists():
            licence = candidate
            break
    if not licence:
        for candidate in ("LICENSE", "LICENCE", "LICENSE.md", "LICENCE.md", "COPYING"):
            if (source_dir / candidate).is_file():
                shutil.copy2(source_dir / candidate, staging / candidate)
                licence = candidate
                files.append(candidate)
                break

    declared = (meta.get("license") or meta.get("licence") or "").strip()
    declared = (meta.get("license") or meta.get("licence") or "").strip()
    (staging / "SOURCE.json").write_text(json.dumps({
        "name": chosen,
        "source": origin,
        "commit": commit,
        "licence_file": licence,
        "licence": f"{declared}, declared in the skill's own frontmatter" if declared else "",
        "licence": f"{declared}, declared in the skill's own frontmatter" if declared else "",
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "description": meta.get("description", ""),
    }, indent=2))
    files.append("SOURCE.json")
    staging.rename(root / chosen)
    return load(chosen, skills_dir=root)


def install_many(source: str, name: str | None = None, skills_dir: Path | None = None) -> list[Skill]:
    """Install every skill a source holds, from a local directory or a git repository.

    One source can be one skill or a catalogue of them: a repo with
    skills/<name>/SKILL.md in it installs each skill separately, under the name
    in its own frontmatter. A name override only makes sense when the source
    holds exactly one skill.
    """
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    root.mkdir(parents=True, exist_ok=True)
    workdir = root / ".tmp-install"
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)

    try:
        source_dir, origin, commit = _read_source(source, name, workdir)
        found = find_skill_mds(source_dir)
        if not found:
            raise SkillError(
                "no SKILL.md found. A skill is a directory with SKILL.md at its root "
                "(or one level down, as in skills/<name>/SKILL.md)."
            )
        if name and len(found) > 1:
            names = ", ".join(sorted(p.parent.name for p in found)[:8])
            raise SkillError(
                f"this source holds {len(found)} skills ({names}); "
                "add them all, or point at one skill's directory"
            )
        installed = [
            _install_one(skill_md, source_dir, origin, commit, root, name)
            for skill_md in found
        ]
        return installed
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        for leftover in root.glob(".staging-*"):
            shutil.rmtree(leftover, ignore_errors=True)


def install(source: str, name: str | None = None, skills_dir: Path | None = None) -> Skill:
    """Install a single skill. A source holding several is refused: use install_many."""
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    found = find_skill_mds(Path(source).expanduser()) if not str(source).startswith(
        ("http://", "https://", "git@", "ssh://")
    ) and Path(source).expanduser().is_dir() else []
    if len(found) > 1:
        names = ", ".join(sorted(p.parent.name for p in found)[:8])
        raise SkillError(
            f"this source holds {len(found)} skills ({names}); "
            "use install_many() or point at one skill's directory"
        )
    return install_many(source, name=name, skills_dir=root)[0]


def load(name: str, skills_dir: Path | None = None) -> Skill:
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    if not SAFE_NAME.match(name):
        raise SkillError(f"unsafe skill name {name!r}")
    path = root / name
    skill_md = path / "SKILL.md"
    if not skill_md.is_file():
        raise SkillError(f"no skill named {name!r} in {root}")
    meta, body = parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
    source_meta = {}
    if (path / "SOURCE.json").exists():
        try:
            source_meta = json.loads((path / "SOURCE.json").read_text())
        except (json.JSONDecodeError, OSError):
            source_meta = {}
    files = [
        str(p.relative_to(path))
        for p in sorted(path.rglob("*"))
        if p.is_file() and not p.is_symlink()
    ]
    return Skill(
        name=name,
        description=meta.get("description", source_meta.get("description", "")),
        body=body,
        path=path,
        source=source_meta.get("source") or source_meta.get("upstream", ""),
        commit=source_meta.get("commit", ""),
        licence=source_meta.get("licence_file") or source_meta.get("licence", ""),
        files=files,
    )


def installed(skills_dir: Path | None = None) -> list[Skill]:
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    if not root.exists():
        return []
    out = []
    for path in sorted(root.iterdir()):
        if not path.is_dir() or path.name.startswith("."):
            continue
        try:
            out.append(load(path.name, skills_dir=root))
        except SkillError:
            continue
    return out


def group_by_source(found: list[Skill]) -> list[tuple[str, list[Skill]]]:
    """Group skills by where they came from, so a 67-skill catalogue reads as one block."""
    groups: dict[str, list[Skill]] = {}
    for skill in found:
        origin = skill.source or "local"
        if skill.commit:
            origin += "@" + skill.commit[:8]
        groups.setdefault(origin, []).append(skill)
    return sorted(groups.items(), key=lambda pair: (pair[0] == "local", pair[0]))


def remove(name: str, skills_dir: Path | None = None) -> bool:
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    if not SAFE_NAME.match(name):
        raise SkillError(f"unsafe skill name {name!r}")
    target = root / name
    if not target.is_dir():
        return False
    shutil.rmtree(target)
    return True


def ensure_preloaded(skills_dir: Path | None = None) -> list[str]:
    """Install the skills that ship with patchbay, once, without overwriting edits."""
    root = Path(skills_dir) if skills_dir else SKILLS_DIR
    root.mkdir(parents=True, exist_ok=True)
    added = []
    if not PRELOADED_DIR.exists():
        return added
    for source in sorted(PRELOADED_DIR.iterdir()):
        if not source.is_dir() or (root / source.name).exists():
            continue
        try:
            _copy_tree(source, root / source.name)
            added.append(source.name)
        except SkillError:
            continue
    return added


def read_companion(skill: Skill, relative: str) -> str:
    """Read one companion file, confined to the skill directory."""
    path = safe_child(skill.path, relative)
    if not path.is_file():
        raise SkillError(f"no file {relative!r} in skill {skill.name!r}")
    return path.read_text(encoding="utf-8", errors="replace")


def prompt_text(skill: Skill, limit: int = 7000) -> str:
    """What a run is given: the skill's own instructions, trimmed, with an index."""
    body = skill.body.strip()
    if len(body) > limit:
        body = body[:limit] + "\n\n[skill text truncated; read the rest with skill_file]"
    companions = [f for f in skill.companions if f != "SKILL.md"]
    index = ""
    if companions:
        shown = ", ".join(companions[:40])
        index = f"\n\nCompanion files you can open with skill_file: {shown}"
    return (
        f"Skill in force: {skill.name}\n"
        f"{skill.description}\n\n"
        f"{body}{index}"
    )
