from shoplite import pricing
from shoplite.models import Cart, Item


def test_cart_add_and_remove():
    cart = Cart()
    cart.add(Item("pen", 20.0, 3))
    cart.add(Item("pad", 150.0))
    assert len(cart.items) == 2
    cart.remove("pen")
    assert [item.sku for item in cart.items] == ["pad"]


def test_cart_total_without_coupon():
    cart = Cart()
    cart.add(Item("chair", 4500.0))
    assert pricing.total(cart) == 4549.0
