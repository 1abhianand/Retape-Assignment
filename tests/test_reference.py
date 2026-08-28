"""Exhaustive cross-check against a brute-force reference.

The engine enumerates payment vectors cleverly -- floors, cuts, a lexicographic
level search, a no-balloon constraint. Clever enumeration can silently *miss*
valid vectors, and no amount of validating the schedules it does emit would catch
that: every answer stays correct while some feasible offers get reported
infeasible.

So this compares the engine against an exhaustive reference on small inputs. The
engine is magnitude-agnostic, so using single-digit "cents" makes complete
enumeration tractable while exercising exactly the same code paths.

This is the test that caught the staircase search discarding a whole cut whenever
its cheapest completion happened to be a balloon.
"""

from __future__ import annotations

import random
from datetime import date

from feasibility.engine import evaluate_offer
from feasibility.floors import FloorPolicy
from feasibility.models import Client, CreditorRules, LedgerEntry, Offer
from feasibility.money import offer_total_cents, program_fee_cents
from feasibility.timeline import TimelineBuilder

CASES = 250
SEED = 11


def every_vector(total: int, count: int, rules: CreditorRules) -> list[tuple[int, ...]]:
    """Every non-decreasing vector summing exactly to total, floors respected."""
    floors = FloorPolicy(rules).for_count(count)
    found: list[tuple[int, ...]] = []

    def walk(index: int, previous: int, left: int, acc: list[int]) -> None:
        if index == count:
            if left == 0:
                found.append(tuple(acc))
            return
        low = max(previous, floors[index])
        for value in range(low, left // (count - index) + 1):
            walk(index + 1, value, left - value, acc + [value])

    walk(0, 0, total, [])
    return found


def shape_allows(payments: tuple[int, ...], rules: CreditorRules) -> bool:
    """The shape constraints from section 5, stated independently of the engine."""
    if rules.even_pays:
        return max(payments) - min(payments) <= 1
    if rules.is_ballooning_allowed:
        return True                                  # max_segments is ignored
    if len(set(payments)) > max(rules.max_segments, 1):
        return False
    if len(payments) >= 2 and payments[-1] > payments[-2] and payments.count(payments[-1]) == 1:
        floors = FloorPolicy(rules).for_count(len(payments))
        if payments[-1] > floors[-1] and payments[-1] - payments[-2] > 1:
            return False                             # a balloon without permission
    return True


def affordable(client: Client, offer: Offer, rules: CreditorRules, payments) -> bool:
    """Independent feasibility oracle.

    A fee schedule exists exactly when the balance before any fee never goes
    negative, *and* every date from the last cadence date onward can still carry
    the whole fee -- because by then the fee must be fully collected and it never
    comes back.
    """
    days = TimelineBuilder(client, offer).build().days
    fee = program_fee_cents(offer, rules)
    balance = client.current_balance_cents
    net: list[int] = []
    last_cadence = None

    for index, day in enumerate(days):
        balance += day.credits - day.debits
        if day.cadence_index is not None:
            if day.cadence_index < len(payments):
                balance -= payments[day.cadence_index] + rules.bank_fee_cents
            last_cadence = index
        if balance < 0:
            return False
        net.append(balance)

    if last_cadence is None:
        return False
    return min(net[last_cadence:]) >= fee


def tiny_case(rng: random.Random) -> tuple[Client, Offer, CreditorRules]:
    draft = rng.randint(3, 9)
    months = rng.randint(2, 4)
    ledger = [LedgerEntry(date(2026, 1 + i, 1), draft, "credit") for i in range(months + 1)]
    if rng.random() < 0.4:
        ledger.append(
            LedgerEntry(date(2026, 1 + rng.randint(0, months), 1), rng.randint(1, 6), "debit")
        )
    client = Client(
        draft, 1, date(2026, 1, 1), date(2026, 1 + months, 1),
        date(2025, 12, 31), 0, ledger,
    )
    balance = rng.randint(4, 30)
    offer = Offer("Tiny", balance, balance, 1.0, date(2026, 1, 31))
    cap = rng.randint(1, 4)
    rules = CreditorRules(
        max_terms=cap,
        max_payments=cap,
        min_payment_cents=rng.randint(1, 3),
        max_token_pays=rng.randint(0, 3),
        min_payment_tiers=rng.choice([[], [(2, 4)], [(3, 5)]]),
        even_pays=rng.random() < 0.25,
        is_ballooning_allowed=rng.random() < 0.25,
        max_segments=rng.randint(1, 3),
        bank_fee_cents=rng.choice([0, 1]),
        program_fee_pct=rng.choice([0.0, 0.2, 0.4]),
    )
    return client, offer, rules


def test_engine_agrees_with_exhaustive_enumeration():
    rng = random.Random(SEED)
    feasible = 0

    for index in range(CASES):
        client, offer, rules = tiny_case(rng)
        result = evaluate_offer(client, offer, rules)

        total = offer_total_cents(offer)
        cap = min(
            rules.max_payments,
            rules.max_terms,
            len(TimelineBuilder(client, offer).cadence_dates()),
        )
        reference = any(
            shape_allows(payments, rules) and affordable(client, offer, rules, payments)
            for count in range(1, cap + 1)
            for payments in every_vector(total, count, rules)
        )

        assert result.feasible == reference, (
            f"case {index} (seed {SEED}): engine says {result.feasible}, "
            f"exhaustive search says {reference}; total={total} cap={cap} "
            f"even={rules.even_pays} balloon={rules.is_ballooning_allowed} "
            f"segments={rules.max_segments} min={rules.min_payment_cents} "
            f"tokens={rules.max_token_pays} tiers={rules.min_payment_tiers}"
        )
        feasible += result.feasible

    assert 0 < feasible < CASES, "the generator should produce a mix of both verdicts"
