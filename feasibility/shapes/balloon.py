"""A final payment that absorbs the remaining balance."""

from __future__ import annotations

from typing import Iterable

from feasibility.models import CreditorRules
from feasibility.shapes.base import PaymentShape, ShapeContext


class BalloonShape(PaymentShape):
    """Every payment on its floor, with everything left over on the last one.

    This falls straight out of the objective rather than being a special case:
    floors early is the cheapest possible start, which leaves the most cash free
    for the program fee on the early dates.

    How token pays and tiers interact with the balloon: the floor vector is
    computed *first*, so the token-pay allowance and any tier step-up are already
    reflected in the early payments. The balloon then absorbs only what remains
    after every floor is satisfied. A balloon therefore never spends its token-pay
    allowance to buy itself a larger tail -- the allowance shapes the floors, and
    the tail is whatever is left.
    """

    name = "balloon"

    def applies_to(self, rules: CreditorRules) -> bool:
        # even_pays wins outright: section 5 says ballooning is irrelevant when
        # every payment must be equal.
        return rules.is_ballooning_allowed and not rules.even_pays

    def build(self, context: ShapeContext) -> Iterable[tuple[int, ...]]:
        floors = context.floor_list
        slack = context.total_cents - sum(floors)
        if slack < 0:
            return                      # floors alone already overshoot the offer
        yield floors[:-1] + (floors[-1] + slack,)
