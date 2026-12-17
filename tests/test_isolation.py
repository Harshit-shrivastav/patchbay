import subprocess

from patchbay import isolation


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("original\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
                   cwd=repo, check=True)
    return repo


def test_worktree_leaves_the_original_alone(tmp_path):
    repo = make_repo(tmp_path)
    workspace = isolation.create(repo)
    try:
        assert workspace.kind == "worktree"
        (workspace.path / "a.txt").write_text("changed\n")
        assert (repo / "a.txt").read_text() == "original\n"
        assert workspace.changed_files() == ["a.txt"]
    finally:
        workspace.cleanup()
    assert not workspace.path.exists()


def test_apply_copies_changes_back(tmp_path):
    repo = make_repo(tmp_path)
    workspace = isolation.create(repo)
    (workspace.path / "a.txt").write_text("changed\n")
    applied = workspace.apply_to_origin()
    workspace.cleanup()
    assert applied == ["a.txt"]
    assert (repo / "a.txt").read_text() == "changed\n"


def test_non_git_repo_falls_back_to_a_copy(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.txt").write_text("x\n")
    workspace = isolation.create(plain)
    try:
        assert workspace.kind == "copy"
        (workspace.path / "a.txt").write_text("y\n")
        assert (plain / "a.txt").read_text() == "x\n"
    finally:
        workspace.cleanup()


def test_in_place_is_available(tmp_path):
    repo = make_repo(tmp_path)
    workspace = isolation.create(repo, isolate=False)
    assert workspace.kind == "in-place"


def test_in_place_apply_is_a_no_op(tmp_path):
    """Running with --no-isolate edits the tree directly, so there is nothing to copy back."""
    from patchbay.isolation import create

    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "calc.py").write_text("x = 1\n")
    workspace = create(repo, isolate=False)
    assert workspace.kind == "in-place"
    assert workspace.apply_to_origin() == []
    assert (repo / "pkg" / "calc.py").read_text() == "x = 1\n"
