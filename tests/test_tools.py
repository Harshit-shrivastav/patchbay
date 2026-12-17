from pathlib import Path

from patchbay.tools import Repo, ToolState, call_tool, estimate_tokens


def make_repo(tmp_path: Path) -> Repo:
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a - b\n")
    (tmp_path / "notes.txt").write_text("hello\n")
    return Repo(tmp_path, "python -m pytest -q", ToolState())


def test_read_file_is_numbered(tmp_path):
    repo = make_repo(tmp_path)
    result = repo.read_file("app.py")
    assert result.ok
    assert "1  def add(a, b):" in result.text


def test_second_read_of_unchanged_file_is_refused(tmp_path):
    repo = make_repo(tmp_path)
    (tmp_path / "app.py").write_text("\n".join(f"x{i} = {i}" for i in range(200)) + "\n")
    (tmp_path / "app.py").write_text("\n".join(f"x{i} = {i}" for i in range(200)) + "\n")
    first = repo.read_file("app.py")
    second = repo.read_file("app.py")
    assert second.ok
    assert "unchanged" in second.text
    assert second.meta["cached"] is True
    assert repo.state.tokens_saved >= 1
    assert len(second.text) < len(first.text)


def test_read_after_change_returns_content(tmp_path):
    repo = make_repo(tmp_path)
    repo.read_file("app.py")
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n")
    assert "return a + b" in repo.read_file("app.py").text


def test_edit_before_hypothesis_is_refused(tmp_path):
    repo = make_repo(tmp_path)
    result = repo.replace_in_file("app.py", "a - b", "a + b")
    assert not result.ok
    assert "hypothesis" in result.text
    assert "a - b" in (tmp_path / "app.py").read_text()


def test_edit_after_hypothesis_applies(tmp_path):
    repo = make_repo(tmp_path)
    repo.report_hypothesis("subtraction where addition was meant")
    result = repo.replace_in_file("app.py", "a - b", "a + b")
    assert result.ok
    assert "a + b" in (tmp_path / "app.py").read_text()
    assert repo.state.edits[0]["path"] == "app.py"


def test_ambiguous_edit_is_refused(tmp_path):
    repo = make_repo(tmp_path)
    (tmp_path / "dup.py").write_text("x = 1\nx = 1\n")
    repo.report_hypothesis("duplicate lines")
    result = repo.replace_in_file("dup.py", "x = 1", "x = 2")
    assert not result.ok
    assert "2 times" in result.text


def test_missing_edit_target_is_refused(tmp_path):
    repo = make_repo(tmp_path)
    repo.report_hypothesis("guess")
    result = repo.replace_in_file("app.py", "not in the file", "whatever")
    assert not result.ok
    assert "not found" in result.text


def test_search_code_reports_line_numbers(tmp_path):
    repo = make_repo(tmp_path)
    result = repo.search_code(r"def add")
    assert "app.py:1" in result.text


def test_unknown_tool_is_reported_not_raised(tmp_path):
    repo = make_repo(tmp_path)
    result = call_tool(repo, "make_coffee", {})
    assert not result.ok
    assert "unknown tool" in result.text


def test_bad_arguments_are_reported(tmp_path):
    repo = make_repo(tmp_path)
    result = call_tool(repo, "read_file", {"nope": 1})
    assert not result.ok
    assert "bad arguments" in result.text


def test_path_escape_is_blocked(tmp_path):
    repo = make_repo(tmp_path)
    result = call_tool(repo, "read_file", {"path": "../../etc/passwd"})
    assert not result.ok
    assert "outside the repo" in result.text


def test_token_estimate_is_sane():
    assert estimate_tokens("a" * 400) == 100


def test_replace_lines_edits_the_range(tmp_path):
    repo = make_repo(tmp_path)
    repo.report_hypothesis("line edit")
    result = repo.replace_lines("app.py", 2, 2, "    return a + b")
    assert result.ok
    assert "return a + b" in (tmp_path / "app.py").read_text()
    assert repo.state.edits[0]["old"] == "    return a - b\n"


def test_replace_lines_rejects_out_of_range(tmp_path):
    repo = make_repo(tmp_path)
    repo.report_hypothesis("line edit")
    result = repo.replace_lines("app.py", 1, 99, "x")
    assert not result.ok
    assert "outside" in result.text


def test_replace_lines_needs_a_hypothesis(tmp_path):
    repo = make_repo(tmp_path)
    result = repo.replace_lines("app.py", 2, 2, "    return a + b")
    assert not result.ok
    assert "hypothesis" in result.text
