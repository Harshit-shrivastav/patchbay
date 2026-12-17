import pytest

from shoplite import pricing
from shoplite.models import Cart, Item


def test_subtotal_sums_line_totals():
    items = [Item("a", 1200.0, 2), Item("b", 350.5)]
    assert pricing.subtotal(items) == 2750.5


def test_shipping_is_free_over_threshold():
    items = [Item("desk", 6000.0)]
    assert pricing.shipping_fee(items) == 0.0


def test_shipping_is_charged_under_threshold():
    items = [Item("mug", 300.0)]
    assert pricing.shipping_fee(items) == 49.0


def test_empty_cart_has_no_shipping():
    assert pricing.shipping_fee([]) == 0.0


def test_coupon_applies_percentage():
    assert pricing.apply_coupon(5000.0, "WELCOME15") == 4250.0


def test_coupon_below_minimum_is_ignored():
    assert pricing.apply_coupon(1000.0, "FLAT5") == 1000.0


def test_total_with_coupon_and_shipping():
    cart = Cart()
    cart.add(Item("lamp", 2500.0, 2))
    cart.add(Item("bulb", 100.0, 5))
    # 5500 subtotal, 15% off, free shipping over 5000
    assert pricing.total(cart, "WELCOME15") == 4675.0
