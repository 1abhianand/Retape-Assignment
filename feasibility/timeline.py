"""Builds the single date-ordered view of the escrow account.

Drafts land on the client's draft day; creditor payments and fees land on their
own monthly cadence. The two are independent, so the only safe way to check the
balance is to merge them and walk date by date.

``with_lump`` and ``with_draft_bump`` are how Part 2 asks "what if there were more
money?" -- they return a new timeline, so the feasibility search runs against
injected funds without a single line of duplicated simulation logic.
"""

from __future__ import annotations

from datetime import date, timedelta

from feasibility.domain import Day, Timeline
from feasibility.models import (
    Client,
    Offer,
    default_first_payment_date,
    monthly_payment_dates,
)


class TimelineBuilder:
    """Assembles a Timeline from a client and an offer, with optional extra funds."""

    def __init__(self, client: Client, offer: Offer) -> None:
        self._client = client
        self._offer = offer
        self._lump: tuple[int, date] | None = None
        self._draft_bump = 0

    # -- fluent injection used by Part 2 ----------------------------------

    def with_lump(self, amount: int, when: date) -> "TimelineBuilder":
        clone = self._clone()
        clone._lump = (amount, when)
        return clone

    def with_draft_bump(self, amount: int) -> "TimelineBuilder":
        clone = self._clone()
        clone._draft_bump = amount
        return clone

    def _clone(self) -> "TimelineBuilder":
        clone = TimelineBuilder(self._client, self._offer)
        clone._lump = self._lump
        clone._draft_bump = self._draft_bump
        return clone

    # -- the cadence ------------------------------------------------------

    def cadence_dates(self) -> list[date]:
        """Every cadence date that may carry a creditor payment or a fee.

        Starts at ``first_payment_date`` -- defaulting to the end of the first
        draft's month -- and recurs monthly through the horizon, inclusive.

        Assumption: a cadence date on or before ``as_of_date`` sits in the settled
        past and cannot carry a new payment, so it is dropped. None of the
        provided cases exercise this.
        """
        client, offer = self._client, self._offer
        start = offer.first_payment_date or default_first_payment_date(client)
        horizon = client.last_draft_date
        if start > horizon:
            return []
        span = (horizon.year - start.year) * 12 + (horizon.month - start.month) + 2
        return [
            when
            for when in monthly_payment_dates(start, max(span, 1))
            if client.as_of_date < when <= horizon
        ]

    # -- the drafts -------------------------------------------------------

    def future_draft_dates(self) -> list[date]:
        """The drafts Part 2 is allowed to top up.

        Section 3 says the ledger's credits *are* the drafts, so every credit
        dated after ``as_of_date`` counts -- both for the increment and for the
        reported ``num_drafts``.
        """
        return [
            entry.date
            for entry in self._client.ledger
            if entry.type == "credit" and entry.date > self._client.as_of_date
        ]

    def earliest_fundable_date(self) -> date:
        """Where a lump sum goes. Earlier money is weakly more useful, so the
        minimum lump is always achieved at the earliest date we may use."""
        future = [e.date for e in self._client.ledger if e.date > self._client.as_of_date]
        return min(future) if future else self._client.as_of_date + timedelta(days=1)

    # -- assembly ---------------------------------------------------------

    def build(self) -> Timeline:
        client = self._client
        credits: dict[date, int] = {}
        debits: dict[date, int] = {}

        for entry in client.ledger:
            # Entries on or before as_of_date are already inside
            # current_balance_cents; applying them again would double-count.
            if entry.date <= client.as_of_date:
                continue
            if entry.type == "credit":
                credits[entry.date] = (
                    credits.get(entry.date, 0) + entry.amount_cents + self._draft_bump
                )
            else:
                debits[entry.date] = debits.get(entry.date, 0) + entry.amount_cents

        if self._lump is not None:
            amount, when = self._lump
            credits[when] = credits.get(when, 0) + amount

        cadence = {when: i for i, when in enumerate(self.cadence_dates())}

        days = tuple(
            Day(
                date=when,
                credits=credits.get(when, 0),
                debits=debits.get(when, 0),
                cadence_index=cadence.get(when),
            )
            for when in sorted(set(credits) | set(debits) | set(cadence))
        )
        return Timeline(
            days=days,
            opening_balance=client.current_balance_cents,
            horizon=client.last_draft_date,
        )
