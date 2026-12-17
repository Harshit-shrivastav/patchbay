"""Cart pricing: subtotal, shipping, coupons, total."""

from __future__ import annotations

from . import coupons
from .models import Cart, Item

FREE_SHIPPING_OVER = 5000.0
SHIPPING_FEE = 49.0


def subtotal(items: list[Item]) -> float:
    return round(sum(item.line_total for item in items), 2)


def shipping_fee(items: list[Item]) -> float:
    if not items:
        return 0.0
    return 0.0 if subtotal(items) >= FREE_SHIPPING_OVER else SHIPPING_FEE


def apply_coupon(amount: float, code: str) -> float:
    """Return the amount after the coupon's percentage discount."""
    percent = coupons.percent_off(code)
    if amount < coupons.min_subtotal(code):
        return amount
    discount = amount * (percent / 100)
    return round(amount - discount, 2)


def total(cart: Cart, code: str | None = None) -> float:
    amount = subtotal(cart.items)
    if code:
        amount = apply_coupon(amount, code)
    return round(amount + shipping_fee(cart.items), 2)
