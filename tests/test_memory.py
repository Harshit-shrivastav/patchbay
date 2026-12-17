import json
from pathlib import Path

from patchbay.memory import (
    Failure,
    MemoryStore,
    Recipe,
    normalize_message,
    parse_failure,
    signature,
)

PYTEST_OUTPUT = """
=========================== short test summary info ============================
FAILED tests/test_coupons.py::test_percent_off_is_numeric - AssertionError: p...
FAILED tests/test_pricing.py::test_coupon_applies_percentage - TypeError: '<'...
4 failed, 8 passed in 0.03s
tests/test_pricing.py:38: in test_total_with_coupon_and_shipping
shoplite/pricing.py:34: in total
shoplite/pricing.py:25: in apply_coupon
E       TypeError: '<' not supported between instances of 'float' and 'str'
"""


def test_parse_failure_reads_pytest_output():
    failure = parse_failure(PYTEST_OUTPUT)
    assert failure.exception_type == "TypeError"
    assert "tests/test_pricing.py::test_coupon_applies_percentage" in failure.test_ids
    assert "pricing.py:apply_coupon" in failure.frames


def test_signature_ignores_line_numbers_and_counts():
    """The same bug after unrelated edits above it must still match."""
    moved = PYTEST_OUTPUT.replace("shoplite/pricing.py:25", "shoplite/pricing.py:41").replace(
        "4 failed, 8 passed", "4 failed, 9 passed"
    )
    assert signature(parse_failure(PYTEST_OUTPUT))[0] == signature(parse_failure(moved))[0]


def test_signature_separates_different_bugs():
    other = PYTEST_OUTPUT.replace("TypeError", "KeyError").replace(
        "test_percent_off_is_numeric", "test_lookup_missing"
    )
    assert signature(parse_failure(PYTEST_OUTPUT))[0] != signature(parse_failure(other))[0]


def test_normalize_message_flattens_noise():
    assert normalize_message("list index 42 out of range in /tmp/x/y.py") == (
        "list index <n> out of range in <n>"
    )
    assert normalize_message("KeyError: 7 at /srv/app/mod.py") == "KeyError: <n> at <n>"
    assert normalize_message("KeyError: 7 at /srv/app/mod.py") == "KeyError: <n> at <n>"


def test_store_round_trip(tmp_path: Path):
    path = tmp_path / "memory.json"
    store = MemoryStore(path)
    recipe = Recipe(edits=[{"path": "a.py", "old": "x", "new": "y"}], attempts=1, tokens=100)
    store.record_success("abc123", "TypeError at pricing.py:apply_coupon", recipe)
    store.record_hit("abc123")

    reloaded = MemoryStore(path)
    entry = reloaded.lookup("abc123")
    assert entry is not None
    assert entry.hits == 1
    assert entry.recipe.edits[0]["new"] == "y"


def test_two_misses_drop_the_recipe(tmp_path: Path):
    store = MemoryStore(tmp_path / "memory.json")
    store.record_success("sig", "human", Recipe(edits=[{"path": "a", "old": "b", "new": "c"}]))
    store.record_miss("sig")
    assert store.lookup("sig") is not None
    store.record_miss("sig")
    assert store.lookup("sig") is None


def test_empty_store_is_not_an_error(tmp_path: Path):
    store = MemoryStore(tmp_path / "nothing-here.json")
    assert store.entries() == []
