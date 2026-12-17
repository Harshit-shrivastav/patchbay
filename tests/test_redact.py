from patchbay.redact import redact, redact_obj


def test_api_keys_are_removed():
    out = redact("key sk-abcdefghijklmnopqrstuvwx and gsk_abcdefghijklmnopqrstuvwx")
    assert "sk-abcdef" not in out and "gsk_abcdef" not in out
    assert "[redacted:" in out


def test_env_assignment_is_removed():
    assert "verysecretvalue" not in redact("OPENAI_API_KEY=sk-verysecretvalue1234")


def test_sentry_dsn_is_removed():
    assert "ingest" not in redact("https://0123456789abcdef0123456789abcdef@o000.ingest.us.sentry.io/000")


def test_private_key_block_is_removed():
    assert "abc" not in redact("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----")


def test_ordinary_text_survives():
    text = "def apply_coupon(amount, code): return amount"
    assert redact(text) == text


def test_nested_structures_are_redacted():
    payload = {"args": {"path": "a.py", "old": "TOKEN=abcdefghijklmnop"}, "n": 3}
    out = redact_obj(payload)
    assert "abcdefghijklmnop" not in str(out)
    assert out["n"] == 3


def test_custom_literals_are_redacted():
    assert redact("value 44.243.133.162 here", ("44.243.133.162",)) == "value [redacted:custom] here"
