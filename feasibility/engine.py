"""Settlement feasibility and fee engine -- the public entry point.

``evaluate_offer`` answers two questions. Can this settlement be paid out of the
client's escrow account without the balance ever going negative, and if so on what
schedule? If not, what is the least extra money that would make it work?

Structure
---------
``SettlementEngine`` is a thin facade over five collaborators, each replaceable on
its own:

    TimelineBuilder   -> one date-ordered view of the account
    FloorPolicy       -> the minimum payment at each position
    shapes.REGISTRY   -> the even / balloon / staircase strategies
    LedgerSimulator   -> walks a plan, places the fee, returns a schedule
    SchedulePreference-> picks between valid schedules
    FundingSearch     -> Part 2, reusing Part 1 as a yes/no oracle

Adding a creditor shape means adding a strategy class and registering it; nothing
else in this file changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from feasibility.domain import ScheduleEntry, Settlement, Simulation
from feasibility.floors import FloorPolicy
from feasibility.funding import NO_FINITE_AMOUNT, FundingOption, FundingSearch
from feasibility.models import Client, CreditorRules, Offer
from feasibility.ranking import SchedulePreference
from feasibility.shapes import plans_for
from feasibility.simulate import LedgerSimulator
from feasibility.timeline import TimelineBuilder

__all__ = [
    "NO_FINITE_AMOUNT",
    "AdditionalFunds",
    "FundsOption",
    "Result",
    "ScheduleRow",
    "SettlementEngine",
    "evaluate_offer",
]

# The output shape below is fixed by ASSIGNMENT.md section 9. ScheduleRow and
# FundsOption are kept as the serialization-facing names; internally the engine
# works with domain.ScheduleEntry and funding.FundingOption.
ScheduleRow = ScheduleEntry
FundsOption = FundingOption


@dataclass
class AdditionalFunds:
    lump_sum: FundsOption
    monthly_increment: FundsOption


@dataclass
class Result:
    feasible: bool
    # One of "even", "staircase", or "balloon" — the shape your solution produced
    # (driven by the creditor flags). None when infeasible.
    pay_shape_used: str | None = None
    schedule: list[ScheduleRow] | None = None
    additional_funds: AdditionalFunds | None = None

    def to_dict(self) -> dict:
        out: dict = {"feasible": self.feasible, "pay_shape_used": self.pay_shape_used}
        out["schedule"] = (
            [
                {
                    "date": r.date.isoformat(),
                    "creditor_payment_cents": r.creditor_payment_cents,
                    "program_fee_cents": r.program_fee_cents,
                    "bank_fee_cents": r.bank_fee_cents,
                    "balance_cents": r.balance_cents,
                }
                for r in self.schedule
            ]
            if self.schedule is not None
            else None
        )
        if self.additional_funds is None:
            out["additional_funds"] = None
        else:
            def opt(o: FundsOption) -> dict:
                d = {
                    "amount_cents": o.amount_cents,
                    "within_guardrail": o.within_guardrail,
                    "reason": o.reason,
                }
                if o.date is not None:
                    d["date"] = o.date.isoformat()
                if o.num_drafts is not None:
                    d["num_drafts"] = o.num_drafts
                return d

            out["additional_funds"] = {
                "lump_sum": opt(self.additional_funds.lump_sum),
                "monthly_increment": opt(self.additional_funds.monthly_increment),
            }
        return out


class SettlementEngine:
    """Evaluates one offer against one client's account."""

    def __init__(self, client: Client, offer: Offer, rules: CreditorRules) -> None:
        self._client = client
        self._offer = offer
        self._rules = rules
        self._settlement = Settlement.of(offer, rules)
        self._floors = FloorPolicy(rules)
        self._builder = TimelineBuilder(client, offer)

    # -- Part 1 -----------------------------------------------------------

    @property
    def max_payment_count(self) -> int:
        """Payments are consecutive from the first cadence date, so the count is
        capped by the creditor's limits *and* by how many cadence dates fit
        before the horizon."""
        return min(
            self._rules.max_payments,
            self._rules.max_terms,
            len(self._builder.cadence_dates()),
        )

    def best_schedule(self, builder: TimelineBuilder | None = None) -> Simulation | None:
        """The preferred affordable schedule, or None if nothing fits."""
        cap = self.max_payment_count
        if cap <= 0 or self._settlement.offer_total_cents <= 0:
            return None

        simulator = LedgerSimulator((builder or self._builder).build(), self._settlement)
        preference = SchedulePreference(cap)

        survivors: list[Simulation] = []
        for count in range(1, cap + 1):
            for plan in plans_for(
                self._settlement.offer_total_cents, count, self._rules, self._floors
            ):
                simulation = simulator.run(plan)
                if simulation is not None:
                    survivors.append(simulation)

        return preference.best(survivors)

    # -- Part 2 -----------------------------------------------------------

    def _funding(self) -> AdditionalFunds:
        search = FundingSearch(
            client=self._client,
            rules=self._rules,
            settlement=self._settlement,
            builder=self._builder,
            is_feasible=lambda builder: self.best_schedule(builder) is not None,
        )
        return AdditionalFunds(
            lump_sum=search.lump_sum(),
            monthly_increment=search.monthly_increment(),
        )

    # -- entry ------------------------------------------------------------

    def evaluate(self) -> Result:
        best = self.best_schedule()
        if best is not None:
            return Result(
                feasible=True,
                pay_shape_used=best.plan.shape,
                schedule=list(best.entries),
                additional_funds=None,
            )
        return Result(
            feasible=False,
            pay_shape_used=None,
            schedule=None,
            additional_funds=self._funding(),
        )


def evaluate_offer(client: Client, offer: Offer, rules: CreditorRules) -> Result:
    """Evaluate a single offer. See ASSIGNMENT.md for the full specification."""
    return SettlementEngine(client, offer, rules).evaluate()
