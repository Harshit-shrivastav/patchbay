import pytest

from shoplite import coupons


def test_lookup_is_case_insensitive():
    assert coupons.lookup("welcome15").code == "WELCOME15"


def test_unknown_coupon_raises():
    with pytest.raises(coupons.UnknownCoupon):
        coupons.lookup("NOPE")


def test_percent_off_is_numeric():
    """Anything downstream multiplies by this, so it has to be a number."""
    value = coupons.percent_off("WELCOME15")
    assert isinstance(value, (int, float)), f"percent_off returned {type(value).__name__}"
    assert value == 15
