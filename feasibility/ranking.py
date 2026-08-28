"""How the engine chooses between schedules that are all valid.

The stated objective -- collect the program fee as early as possible -- is a
*partial* order, not a total one. Several schedules collect the whole fee on the
very first payment date and tie outright. The assignment's own worked
micro-example shows this: it pays [5000, 10000, 10000] where
[2500, 11250, 11250] is equally valid, uses the same number of levels, keeps the
early payments lower, and also clears the full fee on date one.

So a tie-break is required, and it is a judgement call rather than a derivation.
Ours is deliberately ordered to follow the spec's own words where they exist.
"""

from __future__ import annotations

from feasibility.domain import Simulation


class SchedulePreference:
    """Ranks simulations. Lower sort key wins.

    1. **Most fee collected earliest**, compared cadence date by cadence date.
       This is the stated objective and always dominates.
    2. **Then the lexicographically smallest payment vector** -- the spec's own
       principle, "keep creditor payments as low as the rules allow early on".
       This is where we differ from the worked micro-example, and we chose the
       stated principle over the illustration.
    3. **Then the fewest payments**, since every extra payment date costs another
       bank fee, which is real money out of the same account.
    """

    def __init__(self, max_count: int) -> None:
        self._max_count = max_count

    def key(self, simulation: Simulation) -> tuple:
        plan = simulation.plan
        padding = (0,) * (self._max_count - plan.count)
        return (
            tuple(-collected for collected in simulation.fee_profile),
            plan.payments + padding,
            plan.count,
        )

    def best(self, simulations: list[Simulation]) -> Simulation | None:
        return min(simulations, key=self.key, default=None)
