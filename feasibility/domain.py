"""Value objects shared across the engine.

All immutable. Nothing here knows how to compute anything -- these are the nouns
the policies and services in the other modules operate on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from feasibility.models import CreditorRules, Offer
from feasibility.money import offer_total_cents, program_fee_cents


@dataclass(frozen=True)
class Day:
    """One date on the escrow account with its fixed, unmodifiable movements."""

    date: date
    credits: int
    debits: int
    cadence_index: int | None   # position in the payment cadence, or None

    @property
    def is_cadence(self) -> bool:
        return self.cadence_index is not None


@dataclass(frozen=True)
class Timeline:
    """Every date that matters, in order, plus the balance we start from."""

    days: tuple[Day, ...]
    opening_balance: int
    horizon: date


@dataclass(frozen=True)
class Settlement:
    """The money facts of one offer, derived once and passed around."""

    offer_total_cents: int
    program_fee_cents: int
    bank_fee_cents: int

    @classmethod
    def of(cls, offer: Offer, rules: CreditorRules) -> "Settlement":
        return cls(
            offer_total_cents=offer_total_cents(offer),
            program_fee_cents=program_fee_cents(offer, rules),
            bank_fee_cents=rules.bank_fee_cents,
        )


@dataclass(frozen=True)
class PaymentPlan:
    """A candidate vector of creditor payments, tagged with the shape that built it."""

    shape: str
    payments: tuple[int, ...]

    @property
    def count(self) -> int:
        return len(self.payments)

    @property
    def levels(self) -> int:
        """Distinct payment amounts -- what ``max_segments`` caps."""
        return len(set(self.payments))


@dataclass(frozen=True)
class ScheduleEntry:
    """One cadence date that actually carried money."""

    date: date
    creditor_payment_cents: int
    program_fee_cents: int
    bank_fee_cents: int
    balance_cents: int


@dataclass(frozen=True)
class Simulation:
    """The outcome of running one plan against one timeline."""

    plan: PaymentPlan
    entries: tuple[ScheduleEntry, ...]
    # Cumulative fee collected as at each cadence date. This is the objective:
    # larger, earlier values are better.
    fee_profile: tuple[int, ...]
