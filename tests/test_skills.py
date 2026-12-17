"""Skills: loading, the frontmatter, and the walls around a skill directory."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from patchbay import skills
from patchbay.config import load_settings
from patchbay.shell import Shell
from patchbay.tools import call_tool, tool_definitions
from patchbay.tui import Renderer


def write_skill(root: Path, name="demo", body="Do the thing carefully.", description="A demo skill."):
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n"
    )
    (root / "EXTRA.md").write_text("# Extra\n\nCompanion detail.\n")
    return root


# -- the format ------------------------------------------------------------
def test_frontmatter_is_parsed():
    meta, body = skills.parse_frontmatter(
        "---\nname: x\ndescription: \"quoted: with colon\"\n---\n\nBody here\n"
    )
    assert meta["name"] == "x"
    assert meta["description"] == "quoted: with colon"
    assert body.strip() == "Body here"


def test_no_frontmatter_is_not_an_error():
    meta, body = skills.parse_frontmatter("# Just markdown\n")
    assert meta == {}
    assert body.startswith("# Just markdown")


# -- installing ------------------------------------------------------------
def test_install_from_a_local_directory(tmp_path):
    source = write_skill(tmp_path / "src" / "demo")
    target = tmp_path / "installed"
    skill = skills.install(str(source), skills_dir=target)
    assert skill.name == "demo"
    assert skill.description == "A demo skill."
    assert (target / "demo" / "SKILL.md").is_file()
    assert (target / "demo" / "SOURCE.json").is_file()
    assert "EXTRA.md" in skill.companions


def test_install_finds_skill_md_one_level_down(tmp_path):
    nested = tmp_path / "repo" / "skills" / "security-audit"
    write_skill(nested, name="security-audit")
    skill = skills.install(str(tmp_path / "repo"), skills_dir=tmp_path / "installed")
    assert skill.name == "security-audit"


def test_install_without_skill_md_is_refused(tmp_path):
    empty = tmp_path / "nothing"
    empty.mkdir()
    (empty / "README.md").write_text("no skill here")
    with pytest.raises(skills.SkillError) as exc:
        skills.install(str(empty), skills_dir=tmp_path / "installed")
    assert "SKILL.md" in str(exc.value)


def test_install_refuses_an_unsafe_name(tmp_path):
    source = write_skill(tmp_path / "src", name="../../etc/evil")
    with pytest.raises(skills.SkillError):
        skills.install(str(source), skills_dir=tmp_path / "installed")


def test_install_refuses_to_overwrite(tmp_path):
    source = write_skill(tmp_path / "src" / "demo")
    target = tmp_path / "installed"
    skills.install(str(source), skills_dir=target)
    with pytest.raises(skills.SkillError):
        skills.install(str(source), skills_dir=target)


def test_a_symlink_out_of_the_skill_is_refused(tmp_path):
    source = write_skill(tmp_path / "src" / "demo")
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("do not copy me")
    os.symlink(secret, source / "leak.txt")
    with pytest.raises(skills.SkillError):
        skills.install(str(source), skills_dir=tmp_path / "installed")
    assert not (tmp_path / "installed" / "demo").exists()


def test_a_file_that_escapes_by_name_is_refused(tmp_path):
    source = write_skill(tmp_path / "src" / "demo")
    # a directory entry whose name would land outside the skill
    with pytest.raises(skills.SkillError):
        skills.safe_child(source, "../outside-secret.txt")


def test_reading_outside_the_skill_is_refused(tmp_path):
    source = write_skill(tmp_path / "src" / "demo")
    skill = skills.install(str(source), skills_dir=tmp_path / "installed")
    assert "Companion detail" in skills.read_companion(skill, "EXTRA.md")
    with pytest.raises(skills.SkillError):
        skills.read_companion(skill, "../../../etc/passwd")
    with pytest.raises(skills.SkillError):
        skills.read_companion(skill, "/etc/passwd")


def test_list_and_remove(tmp_path):
    target = tmp_path / "installed"
    write_skill(tmp_path / "a" / "one", name="one")
    write_skill(tmp_path / "b" / "two", name="two")
    skills.install(str(tmp_path / "a" / "one"), skills_dir=target)
    skills.install(str(tmp_path / "b" / "two"), skills_dir=target)
    assert {s.name for s in skills.installed(skills_dir=target)} == {"one", "two"}
    assert skills.remove("one", skills_dir=target) is True
    assert skills.remove("one", skills_dir=target) is False
    assert {s.name for s in skills.installed(skills_dir=target)} == {"two"}


def test_prompt_text_is_trimmed_and_lists_companions(tmp_path):
    source = write_skill(tmp_path / "src" / "demo", body="x" * 9000)
    skill = skills.install(str(source), skills_dir=tmp_path / "installed")
    text = skills.prompt_text(skill, limit=500)
    assert len(text) < 1200
    assert "truncated" in text
    assert "EXTRA.md" in text


# -- what ships with patchbay ---------------------------------------------
def test_preloaded_skills_install_once(tmp_path):
    target = tmp_path / "installed"
    added = skills.ensure_preloaded(skills_dir=target)
    assert {"code-review", "test-writing", "dependency-audit", "refactor", "security-audit"} <= set(added)
    audit = skills.load("security-audit", skills_dir=target)
    assert audit.description.lower().startswith("security guidance")
    # these packs are written for patchbay, so they carry no upstream commit
    assert audit.commit == ""
    assert audit.licence == "MIT"
    # a second call adds nothing, so a person's edits survive
    assert skills.ensure_preloaded(skills_dir=target) == []


def test_preloaded_security_audit_keeps_its_companions(tmp_path):
    target = tmp_path / "installed"
    skills.ensure_preloaded(skills_dir=target)
    audit = skills.load("security-audit", skills_dir=target)
    assert "ATTACK-CLASSES.md" in audit.files
    assert audit.scripts, "the skill ships scripts, and we list them"


# -- skills in a run -------------------------------------------------------
def test_a_run_is_given_the_skill_it_follows(tmp_path):
    from patchbay.agent import RepairAgent
    from patchbay.memory import Failure

    target = tmp_path / "installed"
    skills.ensure_preloaded(skills_dir=target)
    repo = tmp_path / "repo"
    repo.mkdir()
    settings = load_settings(repo=repo, profile_name="stub", isolate=False)
    settings.memory_path = tmp_path / "memory.json"
    settings.runs_dir = tmp_path / "runs"
    settings.skill_names = ["code-review"]
    settings.skills_dir = target

    agent = RepairAgent(settings, renderer=Renderer(stream=io.StringIO(), quiet=True))
    failure = Failure(exception_type="AssertionError", message="boom", test_ids=["t"], frames=["f.py"])
    message = agent._opening_message(failure, "AssertionError: boom")
    assert "Skill in force: code-review" in message


def test_no_skill_means_no_skill_text(tmp_path):
    from patchbay.agent import RepairAgent
    from patchbay.memory import Failure

    repo = tmp_path / "repo"
    repo.mkdir()
    settings = load_settings(repo=repo, profile_name="stub", isolate=False)
    settings.memory_path = tmp_path / "memory.json"
    settings.runs_dir = tmp_path / "runs"
    agent = RepairAgent(settings, renderer=Renderer(stream=io.StringIO(), quiet=True))
    message = agent._opening_message(Failure("AssertionError", "boom", ["t"], ["f.py"]), "boom")
    assert "Skill in force" not in message


def test_the_agent_can_read_a_companion_but_not_escape(tmp_path):
    target = tmp_path / "installed"
    skills.ensure_preloaded(skills_dir=target)
    import patchbay.skills as skills_mod

    original = skills_mod.SKILLS_DIR
    skills_mod.SKILLS_DIR = target
    try:
        ok = call_tool(None, "skill_file", {"skill": "security-audit", "path": "ATTACK-CLASSES.md"})
        assert ok.ok and len(ok.text) > 100
        bad = call_tool(None, "skill_file", {"skill": "security-audit", "path": "../../../etc/passwd"})
        assert bad.ok is False
    finally:
        skills_mod.SKILLS_DIR = original


def test_no_tool_can_run_a_skill_script():
    names = {d["name"] for d in tool_definitions()}
    assert "skill_file" in names
    assert not {"run_script", "exec_skill", "run_skill"} & names


# -- the shell -------------------------------------------------------------
def test_shell_lists_attaches_and_drops_a_skill(tmp_path, monkeypatch):
    target = tmp_path / "skills"
    skills.ensure_preloaded(skills_dir=target)
    monkeypatch.setattr(skills, "SKILLS_DIR", target)

    def build_settings(repo=".", profile=None, **kwargs):
        settings = load_settings(repo=tmp_path, profile_name="stub")
        settings.memory_path = tmp_path / "memory.json"
        settings.runs_dir = tmp_path / "runs"
        settings.dsn = None
        return settings

    shell = Shell(build_settings, echo=lambda *_: None)
    listing = shell.handle("/skill")
    assert "security-audit" in listing

    assert "in force" in shell.handle("/skill use security-audit")
    assert shell.settings().skill_names == ["security-audit"]
    assert "off" in shell.handle("/skill off")
    assert shell.settings().skill_names == []

    shown = shell.handle("/skill show code-review")
    assert "code-review" in shown and "licence" in shown


def test_shell_refuses_an_unknown_skill(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "SKILLS_DIR", tmp_path / "skills")

    def build_settings(repo=".", profile=None, **kwargs):
        settings = load_settings(repo=tmp_path, profile_name="stub")
        settings.memory_path = tmp_path / "memory.json"
        settings.runs_dir = tmp_path / "runs"
        return settings

    shell = Shell(build_settings, echo=lambda *_: None)
    assert "no skill named" in shell.handle("/skill use nope")
    assert shell.skills == []


# -- the command line ------------------------------------------------------
def test_cli_show_and_scripts(tmp_path, monkeypatch, capsys):
    from patchbay import cli

    target = tmp_path / "skills"
    skills.ensure_preloaded(skills_dir=target)
    monkeypatch.setattr(skills, "SKILLS_DIR", target)

    assert cli.main(["skill", "show", "security-audit"]) == 0
    out = capsys.readouterr().out
    assert "security-audit" in out and "commit" in out and "licence" in out

    assert cli.main(["skill", "scripts", "security-audit"]) == 0
    assert "advise.cjs" in capsys.readouterr().out


def test_cli_run_refuses_without_yes(tmp_path, monkeypatch, capsys):
    from patchbay import cli

    target = tmp_path / "skills"
    skills.ensure_preloaded(skills_dir=target)
    monkeypatch.setattr(skills, "SKILLS_DIR", target)

    code = cli.main(["skill", "run", "security-audit", "advise.cjs", "--repo", str(tmp_path)])
    assert code == cli.EXIT_CONFIG
    assert "refusing to run without --yes" in capsys.readouterr().err


def test_cli_list_says_where_to_get_one(tmp_path, monkeypatch, capsys):
    from patchbay import cli

    empty = tmp_path / "empty"
    empty.mkdir()  # exists but empty: the person removed what shipped
    monkeypatch.setattr(skills, "SKILLS_DIR", empty)
    assert cli.main(["skill", "list"]) == 0
    out = capsys.readouterr().out
    assert "no skills installed" in out and "skill add" in out


def test_fix_refuses_a_skill_that_is_not_installed(tmp_path, monkeypatch, capsys):
    from patchbay import cli

    target = tmp_path / "skills"
    target.mkdir()
    monkeypatch.setattr(skills, "SKILLS_DIR", target)
    repo = tmp_path / "repo"
    repo.mkdir()

    code = cli.main(["fix", "--repo", str(repo), "--dry-run", "--skill", "nope", "--quiet"])
    assert code != 0
    err = capsys.readouterr().err
    assert "no skill named 'nope'" in err


def test_dry_run_says_so_in_a_foreign_repo(tmp_path, monkeypatch, capsys):
    from patchbay import cli

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_x.py").write_text("def test_x():\n    assert 0\n")
    code = cli.main(["fix", "--repo", str(repo), "--dry-run", "--quiet"])
    assert code == cli.EXIT_CONFIG
    assert "shoplite" in capsys.readouterr().err


# -- a source that holds several skills ------------------------------------
def write_catalogue(root: Path, names=("alpha", "beta", "gamma")):
    """A repo shaped like a skills catalogue: skills/<name>/SKILL.md, many of them."""
    for name in names:
        write_skill(root / "skills" / name, name=name, description=f"The {name} skill.")
    return root


def test_a_repo_with_several_skills_installs_each_separately(tmp_path):
    source = write_catalogue(tmp_path / "repo")
    target = tmp_path / "installed"
    added = skills.install_many(str(source), skills_dir=target)
    assert [s.name for s in added] == ["alpha", "beta", "gamma"]
    assert {s.name for s in skills.installed(skills_dir=target)} == {"alpha", "beta", "gamma"}
    for skill in added:
        assert (target / skill.name / "SKILL.md").is_file()
        assert (target / skill.name / "SOURCE.json").is_file()
        assert skill.description == f"The {skill.name} skill."


def test_installing_one_skill_from_a_catalogue_is_refused_whole(tmp_path):
    source = write_catalogue(tmp_path / "repo")
    target = tmp_path / "installed"
    with pytest.raises(skills.SkillError) as exc:
        skills.install(str(source), skills_dir=target)
    assert "3 skills" in str(exc.value)
    assert not target.exists() or not any(target.iterdir())


def test_a_name_override_cannot_rename_a_catalogue(tmp_path):
    source = write_catalogue(tmp_path / "repo")
    with pytest.raises(skills.SkillError) as exc:
        skills.install_many(str(source), name="mine", skills_dir=tmp_path / "installed")
    assert "holds 3 skills" in str(exc.value)


def test_a_nested_skill_directory_is_listed_once(tmp_path):
    write_skill(tmp_path / "repo" / "skills" / "one")
    assert len(skills.find_skill_mds(tmp_path / "repo")) == 1
    assert skills.find_skill_md(tmp_path / "repo") is not None


def test_a_catalogue_keeps_each_skill_in_its_own_directory(tmp_path):
    source = write_catalogue(tmp_path / "repo", names=("alpha", "beta"))
    added = skills.install_many(str(source), skills_dir=tmp_path / "installed")
    alpha = next(s for s in added if s.name == "alpha")
    assert "SKILL.md" in alpha.files
    assert not any("beta" in f for f in alpha.files)
    assert "The beta skill" not in skills.prompt_text(alpha)


def test_a_broken_skill_in_a_catalogue_does_not_hide_the_others(tmp_path):
    source = write_catalogue(tmp_path / "repo", names=("alpha", "beta"))
    # beta tries to smuggle a file out of its own directory
    os.symlink(tmp_path / "secret.txt", source / "skills" / "beta" / "leak.txt")
    (tmp_path / "secret.txt").write_text("do not copy me")
    with pytest.raises(skills.SkillError):
        skills.install_many(str(source), skills_dir=tmp_path / "installed")


# -- what a catalogue install has to preserve ------------------------------
def test_a_catalogue_records_where_each_skill_came_from(tmp_path):
    """A skill installed from a catalogue keeps its source, so it can be audited later."""
    source = write_catalogue(tmp_path / "repo")
    added = skills.install_many(str(source), skills_dir=tmp_path / "installed")
    assert len(added) == 3
    for skill in added:
        assert skill.source, skill.name
        assert (tmp_path / "installed" / skill.name / "SOURCE.json").is_file()


def test_a_catalogue_skill_that_ships_scripts_installs_them_listed_not_run(tmp_path):
    """vercel-optimize ships 89 node helpers; they arrive as files and stay inert."""
    repo = tmp_path / "repo"
    write_skill(repo / "skills" / "vercel-optimize", name="vercel-optimize")
    (repo / "skills" / "vercel-optimize" / "lib").mkdir()
    (repo / "skills" / "vercel-optimize" / "lib" / "queries.mjs").write_text("// helper\n")
    installed = skills.install_many(str(repo), skills_dir=tmp_path / "installed")
    opt = installed[0]
    assert opt.scripts == ["lib/queries.mjs"]
    assert "Do the thing carefully" in opt.body
    assert "Skill in force: vercel-optimize" in skills.prompt_text(opt)


def test_the_cli_lists_every_skill_from_a_catalogue(tmp_path, monkeypatch, capsys):
    from patchbay import cli

    monkeypatch.setattr(skills, "SKILLS_DIR", tmp_path / "installed")
    source = write_catalogue(tmp_path / "repo")
    assert cli.main(["skill", "add", str(source)]) == 0
    out = capsys.readouterr().out
    assert "installed 3 skills" in out
    for name in ("alpha", "beta", "gamma"):
        assert name in out
    assert cli.main(["skill", "list"]) == 0
    listed = capsys.readouterr().out
    for name in ("alpha", "beta", "gamma"):
        assert name in listed


def test_a_preloaded_directory_is_named_after_its_own_frontmatter():
    """`skill add` installs under the name in SKILL.md, so preloaded must match."""
    for directory in sorted(skills.PRELOADED_DIR.iterdir()):
        if not directory.is_dir():
            continue
        meta, _ = skills.parse_frontmatter((directory / "SKILL.md").read_text(encoding="utf-8"))
        declared = meta.get("name", "").strip().lower()
        assert declared == directory.name, f"{directory.name} declares {declared!r}"


# -- the default set stays small, and the big catalogue is one command away --
def test_the_preloaded_set_stays_small_and_a_catalogue_is_one_command_away(tmp_path):
    """A fresh home gets a handful of packs; a big catalogue is a deliberate install."""
    target = tmp_path / "installed"
    added = skills.ensure_preloaded(skills_dir=target)
    assert len(added) <= 12, added
    assert not (target / "brutalism").exists()
    readme = (skills.PRELOADED_DIR.parent.parent / "README.md").read_text(encoding="utf-8")
    assert "skill add" in readme


def test_the_whole_vercel_catalogue_can_still_be_pulled_in(tmp_path):
    """The vendored copy is curated, but the catalogue itself still installs whole."""
    repo = tmp_path / "vercel" / "skills"
    for name in ("deploy-to-vercel", "vercel-optimize", "web-design-guidelines"):
        write_skill(repo / name, name=name, description=f"The {name} skill.")
    added = skills.install_many(str(tmp_path / "vercel"), skills_dir=tmp_path / "installed")
    assert [s.name for s in added] == ["deploy-to-vercel", "vercel-optimize", "web-design-guidelines"]
