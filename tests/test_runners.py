from patchbay import runners


def test_detects_pytest_from_conftest(tmp_path):
    (tmp_path / "conftest.py").write_text("")
    assert runners.detect(tmp_path).name == "pytest"


def test_detects_pytest_from_tests_directory(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    assert runners.detect(tmp_path).name == "pytest"


def test_detects_cargo(tmp_path):
    (tmp_path / "Cargo.toml").write_text("[package]\nname='x'\n")
    assert runners.detect(tmp_path).name == "cargo"


def test_detects_go(tmp_path):
    (tmp_path / "go.mod").write_text("module x\n")
    assert runners.detect(tmp_path).name == "go"


def test_detects_gradle(tmp_path):
    (tmp_path / "build.gradle").write_text("plugins {}\n")
    assert runners.detect(tmp_path).name == "gradle"


def test_detects_jest_from_package_json(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts": {"test": "jest"}}')
    assert runners.detect(tmp_path).name == "jest"


def test_no_runner_is_none(tmp_path):
    assert runners.detect(tmp_path) is None


def test_targeted_commands_use_the_ids():
    pytest_runner = runners.runner_for_command("python -m pytest -q")
    assert pytest_runner.targeted_command(["tests/test_a.py::test_b"]).endswith("tests/test_a.py::test_b")
    go_runner = runners.runner_for_command("go test ./...")
    assert "-run" in go_runner.targeted_command(["TestThing"])


def test_extract_ids_per_runner():
    assert runners.extract_ids("jest", "FAIL src/a.test.js\nPASS src/b.test.js") == ["src/a.test.js"]
    assert runners.extract_ids("cargo", "test math::adds ... FAILED") == ["math::adds"]
    assert runners.extract_ids("go", "--- FAIL: TestSum (0.00s)") == ["TestSum"]
