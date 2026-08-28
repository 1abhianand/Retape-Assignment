"""The minimum a creditor payment may be at each position.

Kept as its own policy object because it is the one piece of creditor rule
interpretation that every payment shape has to agree on. A new kind of floor rule
(a ceiling, a percentage-of-balance minimum) is added here and every shape picks
it up for free.
"""

from __future__ import annotations

from functools import lru_cache

from feasibility.models import CreditorRules


class FloorPolicy:
    """Combines the base minimum, the token-pay allowance and the tier step-ups.

    The floor at a position is the maximum of three rules:

    * ``min_payment_cents`` -- the base minimum;
    * the token-pay rule -- only ``max_token_pays`` payments may sit *at* the base
      minimum, so any position past the allowance must strictly exceed it;
    * ``min_payment_tiers`` -- an explicit step-up from a given payment onward.

    Because payments never decrease, every payment equal to the base minimum is
    necessarily a prefix of the schedule. That is what makes the token-pay rule
    exactly equivalent to "positions past the allowance have a floor one cent
    higher" -- if payment n were at the base minimum, so would be every payment
    before it, which is already more token pays than allowed.
    """

    def __init__(self, rules: CreditorRules) -> None:
        self._base = rules.min_payment_cents
        self._token_allowance = rules.max_token_pays
        self._tiers = tuple(sorted(tuple(t) for t in rules.min_payment_tiers))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FloorPolicy) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def _key(self) -> tuple:
        return (self._base, self._token_allowance, self._tiers)

    @lru_cache(maxsize=None)
    def for_count(self, count: int) -> tuple[int, ...]:
        """The floor at each of ``count`` positions, never decreasing."""
        floors: list[int] = []
        for position in range(1, count + 1):
            floor = self._base
            if position > self._token_allowance:
                floor = self._base + 1     # must strictly exceed the base minimum
            for from_position, min_cents in self._tiers:
                if position >= from_position:
                    floor = max(floor, min_cents)
            floors.append(floor)
        for i in range(1, count):
            floors[i] = max(floors[i], floors[i - 1])
        return tuple(floors)

    def accepts(self, payments: tuple[int, ...], total: int) -> bool:
        """Full structural check: exact sum, non-decreasing, every floor cleared."""
        if not payments or sum(payments) != total:
            return False
        if any(later < earlier for earlier, later in zip(payments, payments[1:])):
            return False
        return all(p >= f for p, f in zip(payments, self.for_count(len(payments))))
