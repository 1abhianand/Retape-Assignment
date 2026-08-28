"""Walk the account date by date and decide whether a payment plan survives.

Fee timing is the subtle part
-----------------------------
It is tempting to collect the program fee greedily -- take as much as the balance
allows on the earliest date -- and call that optimal because the objective is "as
early as possible". It is not. Taking fee early lowers the balance on every date
in between, so a committed debit landing later can be pushed negative by a fee
that a later collection would have left alone. Greedy therefore reports some
offers infeasible when a valid schedule exists.

The correct rule is a suffix minimum. Let ``net(d)`` be the balance on date ``d``
with the creditor payments and bank fees applied but no fee taken at all. A fee
schedule is a non-decreasing cumulative function ``F`` that only steps on cadence
dates, ends at the full fee, and must satisfy ``F(d) <= net(d)`` everywhere.

Because ``F`` never decreases, ``F(d)`` is bounded by *every* later ``net``, not
just its own. That gives the pointwise maximum directly::

    F(d) = min(total_fee, min(net(x) for x in days from d onward))

This is non-decreasing by construction (a minimum over a shrinking suffix only
grows), it is achievable, and it dominates every other valid schedule at every
date at once. So it is simultaneously the earliest possible collection *and*
feasible whenever any collection is -- no search, still one pass, and correct.
"""

from __future__ import annotations

from feasibility.domain import (
    PaymentPlan,
    ScheduleEntry,
    Settlement,
    Simulation,
    Timeline,
)


class LedgerSimulator:
    """Runs payment plans against one fixed timeline."""

    def __init__(self, timeline: Timeline, settlement: Settlement) -> None:
        self._timeline = timeline
        self._settlement = settlement

    def run(self, plan: PaymentPlan) -> Simulation | None:
        """The schedule this plan produces, or None if it cannot be afforded."""
        net = self._net_balances(plan)
        if net is None:
            return None                     # went negative before any fee

        fee_at_cadence = self._fee_profile(net)
        if fee_at_cadence is None:
            return None                     # fee cannot be fully collected in time

        return self._build(plan, net, fee_at_cadence)

    # -- steps ------------------------------------------------------------

    def _net_balances(self, plan: PaymentPlan) -> list[int] | None:
        """Balance on each day with payments and bank fees applied, no fee taken."""
        balance = self._timeline.opening_balance
        bank_fee = self._settlement.bank_fee_cents
        net: list[int] = []

        for day in self._timeline.days:
            balance += day.credits          # credits before debits on the same date
            balance -= day.debits
            if day.cadence_index is not None and day.cadence_index < plan.count:
                balance -= plan.payments[day.cadence_index] + bank_fee
            if balance < 0:
                return None
            net.append(balance)
        return net

    def _fee_profile(self, net: list[int]) -> list[int] | None:
        """Cumulative fee collected as at each cadence date, or None if it cannot
        all be collected by the horizon."""
        fee_total = self._settlement.program_fee_cents

        suffix_min = [0] * len(net)
        running = net[-1] if net else 0
        for i in range(len(net) - 1, -1, -1):
            running = min(running, net[i])
            suffix_min[i] = running

        profile = [
            min(fee_total, suffix_min[i])
            for i, day in enumerate(self._timeline.days)
            if day.is_cadence
        ]
        if not profile or profile[-1] < fee_total:
            return None
        return profile

    def _build(
        self, plan: PaymentPlan, net: list[int], fee_at_cadence: list[int]
    ) -> Simulation:
        bank_fee = self._settlement.bank_fee_cents
        entries: list[ScheduleEntry] = []
        collected = 0
        cadence_seen = 0

        for i, day in enumerate(self._timeline.days):
            if not day.is_cadence:
                continue
            taken = fee_at_cadence[cadence_seen] - collected
            collected = fee_at_cadence[cadence_seen]
            cadence_seen += 1

            paying = day.cadence_index is not None and day.cadence_index < plan.count
            payment = plan.payments[day.cadence_index] if paying else 0
            # A fee-only date carries no bank fee.
            charge = bank_fee if paying else 0

            if payment or taken:
                entries.append(
                    ScheduleEntry(
                        date=day.date,
                        creditor_payment_cents=payment,
                        program_fee_cents=taken,
                        bank_fee_cents=charge,
                        balance_cents=net[i] - collected,
                    )
                )

        return Simulation(
            plan=plan,
            entries=tuple(entries),
            fee_profile=tuple(fee_at_cadence),
        )
