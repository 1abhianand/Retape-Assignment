"""Part 2: the least extra money that makes an unaffordable offer work.

Both minima are found by binary search over the Part 1 solver, used as a yes/no
oracle. That is valid because feasibility is *monotone in money*: extra funds only
ever raise the running balance on the dates they land and every date after, so
they can never turn an affordable plan unaffordable. About 25 probes each.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Callable

from feasibility.domain import Settlement
from feasibility.models import Client, CreditorRules
from feasibility.money import pct_of
from feasibility.timeline import TimelineBuilder

#: Reported as the amount when no finite sum of money can rescue the offer. The
#: spec assumes a finite answer always exists; some creditor rules make a schedule
#: impossible regardless of funding, and inventing a number there would be a lie.
NO_FINITE_AMOUNT = -1


@dataclass(frozen=True)
class FundingOption:
    amount_cents: int
    within_guardrail: bool
    reason: str
    date: date | None = None
    num_drafts: int | None = None


class FundingSearch:
    """Finds the minimum lump sum and the minimum uniform draft increase."""

    def __init__(
        self,
        client: Client,
        rules: CreditorRules,
        settlement: Settlement,
        builder: TimelineBuilder,
        is_feasible: Callable[[TimelineBuilder], bool],
    ) -> None:
        self._client = client
        self._rules = rules
        self._settlement = settlement
        self._builder = builder
        self._is_feasible = is_feasible

    # -- public -----------------------------------------------------------

    def lump_sum(self) -> FundingOption:
        when = self._builder.earliest_fundable_date()
        amount = self._search(lambda x: self._builder.with_lump(x, when))
        if amount is None:
            return FundingOption(NO_FINITE_AMOUNT, False, self._structural_reason(), date=when)

        cap = pct_of(0.65, self._settlement.offer_total_cents)
        within = amount <= cap
        reason = (
            ""
            if within
            else f"lump sum {amount} exceeds the cap of {cap} (0.65 x offer total)"
        )
        return FundingOption(amount, within, reason, date=when)

    def monthly_increment(self) -> FundingOption:
        drafts = self._builder.future_draft_dates()
        if not drafts:
            return FundingOption(
                NO_FINITE_AMOUNT, False,
                "no drafts fall after as_of_date to increase",
                num_drafts=0,
            )

        amount = self._search(lambda x: self._builder.with_draft_bump(x))
        if amount is None:
            return FundingOption(
                NO_FINITE_AMOUNT, False, self._structural_reason(), num_drafts=len(drafts)
            )

        cap = max(10000, pct_of(0.40, self._client.draft_amount_cents))
        within = amount <= cap
        reason = (
            ""
            if within
            else f"monthly increment {amount} exceeds the cap of {cap} "
            f"(max of 10000 and 0.40 x draft amount)"
        )
        return FundingOption(amount, within, reason, num_drafts=len(drafts))

    # -- internals --------------------------------------------------------

    def _ceiling(self) -> int:
        """Enough money to cover every obligation outright.

        If the offer is still unschedulable with this much cash landing on the
        earliest usable date, the blocker is structural rather than financial.
        """
        committed = sum(
            entry.amount_cents
            for entry in self._client.ledger
            if entry.type == "debit" and entry.date > self._client.as_of_date
        )
        dates = max(len(self._builder.cadence_dates()), 1)
        return (
            self._settlement.offer_total_cents
            + self._settlement.program_fee_cents
            + self._settlement.bank_fee_cents * dates
            + committed
            + 1
        )

    def _search(self, inject: Callable[[int], TimelineBuilder]) -> int | None:
        ceiling = self._ceiling()
        if not self._is_feasible(inject(ceiling)):
            return None
        low, high = 0, ceiling
        while low < high:
            mid = (low + high) // 2
            if self._is_feasible(inject(mid)):
                high = mid
            else:
                low = mid + 1
        return low

    def _structural_reason(self) -> str:
        from feasibility.shapes import plans_for

        if not self._builder.cadence_dates():
            return (
                "no creditor payment date falls between as_of_date and the horizon, "
                "so the settlement cannot be scheduled at all"
            )
        cap = min(
            self._rules.max_payments,
            self._rules.max_terms,
            len(self._builder.cadence_dates()),
        )
        total = self._settlement.offer_total_cents
        if not any(plans_for(total, k, self._rules) for k in range(1, cap + 1)):
            return (
                "the creditor's floors, segment cap and exact-sum rule admit no "
                "valid payment vector at any allowed payment count"
            )
        return "no schedule is affordable at any level of additional funding"
