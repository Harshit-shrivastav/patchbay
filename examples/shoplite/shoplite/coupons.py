"""Coupon rules.

Coupons come from the ops spreadsheet, exported as JSON, so every value in here
arrives as a string. That is the whole story of the bug this repo ships with.
"""

from __future__ import annotations

from .models import Coupon

COUPONS: dict[str, Coupon] = {
    "WELCOME15": Coupon(code="WELCOME15", percent="15", min_subtotal="0"),
    "FLAT5": Coupon(code="FLAT5", percent="5", min_subtotal="5000"),
    "STUDENT25": Coupon(code="STUDENT25", percent="25", min_subtotal="0"),
}


class UnknownCoupon(KeyError):
    pass


def lookup(code: str) -> Coupon:
    try:
        return COUPONS[code.strip().upper()]
    except KeyError as exc:
        raise UnknownCoupon(code) from exc


def percent_off(code: str) -> float:
    """Percentage discount for a coupon code."""
    coupon = lookup(code)
    return coupon.percent


def min_subtotal(code: str) -> float:
    coupon = lookup(code)
    return coupon.min_subtotal
