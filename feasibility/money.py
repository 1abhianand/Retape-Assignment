"""Money arithmetic in integer cents.

The spec requires round-half-up ("a .5 always rounds away from zero") and warns
explicitly against the language default. Python's built-in ``round`` is
round-half-to-even (``round(0.5) == 0``), so it is never used here.

Percentages arrive as JSON floats. ``0.1 * 3`` style drift is avoided by routing
the multiplication through ``Decimal(str(pct))``, which reads the number the way
it was written in the file rather than the way binary floating point stores it.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cycle guard, types only
    from feasibility.models import CreditorRules, Offer


def round_half_up(value: Decimal | float | int) -> int:
    """Round to the nearest integer, ties away from zero."""
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def pct_of(pct: float, cents: int) -> int:
    """``round_half_up(pct * cents)`` without binary floating point drift."""
    return round_half_up(Decimal(str(pct)) * cents)


def creditor_balance_of(offer: "Offer") -> int:
    """The creditor's balance, under either of the two field names in play.

    ASSIGNMENT.md renames the offer's balance field to ``creditor_balance_cents``,
    but the provided loader and all four case files still write
    ``current_balance_cents``. Accept whichever one is present.
    """
    for name in ("creditor_balance_cents", "current_balance_cents"):
        value = getattr(offer, name, None)
        if value is not None:
            return int(value)
    raise AttributeError("offer carries no creditor balance field")


def offer_total_cents(offer: "Offer") -> int:
    """What we must pay the creditor: settlement_pct x creditor balance."""
    return pct_of(offer.settlement_pct, creditor_balance_of(offer))


def program_fee_cents(offer: "Offer", rules: "CreditorRules") -> int:
    """Our total fee: program_fee_pct x the debt's original balance."""
    return pct_of(rules.program_fee_pct, offer.original_balance_cents)
