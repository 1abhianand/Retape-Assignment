"""Randomised property tests.

Every schedule the engine emits is re-checked against an *independent*
re-implementation of the ten binding constraints in ASSIGNMENT.md section 5 --
including a from-scratch re-simulation of the ledger, so a bug in
feasibility.simulate cannot hide a bug in itself.

The seed is fixed so failures are reproducible.
"""

from __future__ import annotations

import random
from datetime import date

import pytest

from feasibility.engine import NO_FINITE_AMOUNT, SettlementEngine, evaluate_offer
from feasibility.floors import FloorPolicy
from feasibility.models import Client, CreditorRules, LedgerEntry, Offer
from feasibility.money import offer_total_cents, program_fee_cents
from feasibility.timeline import TimelineBuilder

CASES = 400
SEED = 7


def violations(client: Client, offer: Offer, rules: CreditorRules, result) -> list[str]:
    """Re-derive every constraint from the inputs. Empty list means valid."""
    if not result.feasible:
        return []

    bad: list[str] = []
    total = offer_total_cents(offer)
    fee = program_fee_cents(offer, rules)
    rows = result.schedule
    cadence = TimelineBuilder(client, offer).cadence_dates()
    payments = [r.creditor_payment_cents for r in rows if r.creditor_payment_cents]
    k = len(payments)

    # 1. consecutive cadence dates from the first payment date, within the cap
    payment_dates = [r.date for r in rows if r.creditor_payment_cents]
    if payment_dates != cadence[:k]:
        bad.append("payments are not consecutive from the first cadence date")
    if not 1 <= k <= min(rules.max_payments, rules.max_terms):
        bad.append(f"payment count {k} outside the allowed range")

    # 2. exact sum
    if sum(payments) != total:
        bad.append(f"payments sum to {sum(payments)}, not {total}")

    # 3. non-decreasing
    if payments != sorted(payments):
        bad.append("payments decrease")

    # 4. floors, including the token-pay allowance
    if any(p < f for p, f in zip(payments, FloorPolicy(rules).for_count(k))):
        bad.append("a payment sits below its floor")
    if sum(1 for p in payments if p == rules.min_payment_cents) > rules.max_token_pays:
        bad.append("more token pays than allowed")

    # 5. bank fee on payment dates only
    for row in rows:
        expected = rules.bank_fee_cents if row.creditor_payment_cents else 0
        if row.bank_fee_cents != expected:
            bad.append(f"wrong bank fee on {row.date}")

    # 6. fee fully collected, never before the first payment
    if sum(r.program_fee_cents for r in rows) != fee:
        bad.append("program fee not collected in full")
    if payment_dates and any(
        r.program_fee_cents and r.date < payment_dates[0] for r in rows
    ):
        bad.append("program fee collected before the first creditor payment")

    # 7. even pays
    if rules.even_pays and max(payments) - min(payments) > 1:
        bad.append("even_pays violated")

    # 8. no balloon without permission
    if not rules.is_ballooning_allowed and not rules.even_pays:
        if k >= 2 and payments[-1] > payments[-2] + 1 and payments.count(payments[-1]) == 1:
            bad.append("a lone trailing payment absorbed the remainder")

    # 9. segment cap
    if not rules.even_pays and not rules.is_ballooning_allowed:
        if len(set(payments)) > max(rules.max_segments, 1):
            bad.append("more distinct levels than max_segments")

    # 10. horizon, and a non-negative balance re-simulated from the raw ledger
    if any(r.date > client.last_draft_date for r in rows):
        bad.append("something scheduled past the horizon")

    credits: dict[date, int] = {}
    debits: dict[date, int] = {}
    for entry in client.ledger:
        if entry.date > client.as_of_date:
            target = credits if entry.type == "credit" else debits
            target[entry.date] = target.get(entry.date, 0) + entry.amount_cents

    by_date = {r.date: r for r in rows}
    balance = client.current_balance_cents
    for when in sorted(set(credits) | set(debits) | set(by_date)):
        balance += credits.get(when, 0)     # credits before debits
        balance -= debits.get(when, 0)
        row = by_date.get(when)
        if row is not None:
            balance -= (
                row.creditor_payment_cents + row.program_fee_cents + row.bank_fee_cents
            )
            if balance != row.balance_cents:
                bad.append(f"reported balance disagrees on {when}")
        if balance < 0:
            bad.append(f"balance went negative on {when}")

    return bad


def random_case(rng: random.Random) -> tuple[Client, Offer, CreditorRules]:
    def month_start(offset: int) -> date:
        year, month = divmod(2026 * 12 + offset, 12)
        return date(year, month + 1, 1)

    draft = rng.choice([5000, 10000, 15000, 20000])
    months = rng.randint(2, 12)

    ledger = [LedgerEntry(month_start(i), draft, "credit") for i in range(months + 1)]
    for _ in range(rng.randint(0, 2)):
        ledger.append(
            LedgerEntry(
                month_start(rng.randint(0, months)),
                rng.choice([0, 5000, 15000]),
                "debit",
            )
        )

    client = Client(
        draft_amount_cents=draft,
        draft_day=1,
        first_draft_date=date(2026, 1, 1),
        last_draft_date=month_start(months),
        as_of_date=date(2025, 12, 31),
        current_balance_cents=0,
        ledger=ledger,
    )
    balance = rng.choice([20000, 60000, 100000, 150000, 300000])
    offer = Offer(
        creditor="Fuzz",
        current_balance_cents=balance,
        original_balance_cents=balance + rng.choice([0, 20000]),
        settlement_pct=rng.choice([0.3, 0.4, 0.5, 0.6]),
        first_payment_date=rng.choice([date(2026, 1, 31), date(2026, 1, 15), None]),
    )
    cap = rng.randint(1, 12)
    rules = CreditorRules(
        max_terms=cap,
        max_payments=cap,
        min_payment_cents=rng.choice([2500, 5000]),
        max_token_pays=rng.randint(0, 6),
        min_payment_tiers=rng.choice([[], [(4, 5000)], [(7, 5000)]]),
        even_pays=rng.random() < 0.25,
        is_ballooning_allowed=rng.random() < 0.25,
        max_segments=rng.randint(1, 4),
        bank_fee_cents=rng.choice([0, 500, 1000]),
        program_fee_pct=rng.choice([0.0, 0.1, 0.2, 0.25]),
    )
    return client, offer, rules


def test_random_cases_never_produce_an_invalid_schedule():
    rng = random.Random(SEED)
    feasible = 0
    for index in range(CASES):
        client, offer, rules = random_case(rng)
        result = evaluate_offer(client, offer, rules)
        problems = violations(client, offer, rules, result)
        assert not problems, f"case {index} (seed {SEED}): {'; '.join(problems)}"
        feasible += result.feasible
    assert 0 < feasible < CASES, "the generator should produce a mix of both verdicts"


def test_random_reported_lump_sums_are_exactly_minimal():
    """For every infeasible case: the reported lump works, and one cent less does
    not. This is the property binary search is supposed to guarantee."""
    rng = random.Random(SEED)
    checked = 0
    for index in range(CASES):
        client, offer, rules = random_case(rng)
        result = evaluate_offer(client, offer, rules)
        if result.feasible:
            continue
        lump = result.additional_funds.lump_sum
        if lump.amount_cents == NO_FINITE_AMOUNT:
            continue

        engine = SettlementEngine(client, offer, rules)
        base = TimelineBuilder(client, offer)
        assert engine.best_schedule(
            base.with_lump(lump.amount_cents, lump.date)
        ) is not None, f"case {index}: reported lump does not make it feasible"

        if lump.amount_cents > 0:
            assert engine.best_schedule(
                base.with_lump(lump.amount_cents - 1, lump.date)
            ) is None, f"case {index}: lump is not minimal"
        checked += 1
    assert checked > 0


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_engine_never_raises(seed):
    rng = random.Random(seed)
    for _ in range(100):
        client, offer, rules = random_case(rng)
        evaluate_offer(client, offer, rules)
