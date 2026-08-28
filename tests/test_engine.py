"""Engine tests covering the bar set out in ASSIGNMENT.md section 10, plus the
edge cases the spec leaves open.

Cases are built inline rather than as fixture folders so each test states the
exact numbers it depends on.
"""

from __future__ import annotations

from datetime import date

import pytest

from feasibility.engine import NO_FINITE_AMOUNT, SettlementEngine, evaluate_offer
from feasibility.floors import FloorPolicy
from feasibility.models import (
    Client,
    CreditorRules,
    LedgerEntry,
    Offer,
    load_offer,
)
from feasibility.money import offer_total_cents, program_fee_cents, round_half_up
from feasibility.shapes import plans_for
from feasibility.timeline import TimelineBuilder


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def make_client(
    *,
    draft: int = 10000,
    first: str = "2026-01-01",
    last: str = "2026-07-01",
    as_of: str = "2025-12-31",
    balance: int = 0,
    extra: list[tuple[str, int, str]] = (),
) -> Client:
    """A client whose ledger is one credit per month on the first, plus extras."""
    first_date, last_date = date.fromisoformat(first), date.fromisoformat(last)
    ledger: list[LedgerEntry] = []
    months = (last_date.year - first_date.year) * 12 + (last_date.month - first_date.month)
    for i in range(months + 1):
        year, month = divmod(first_date.year * 12 + first_date.month - 1 + i, 12)
        ledger.append(LedgerEntry(date(year, month + 1, first_date.day), draft, "credit"))
    for when, amount, kind in extra:
        ledger.append(LedgerEntry(date.fromisoformat(when), amount, kind))
    return Client(
        draft_amount_cents=draft,
        draft_day=first_date.day,
        first_draft_date=first_date,
        last_draft_date=last_date,
        as_of_date=date.fromisoformat(as_of),
        current_balance_cents=balance,
        ledger=ledger,
    )


def make_offer(
    *, balance: int = 60000, original: int = 60000, pct: float = 0.5, first_payment="2026-01-31"
) -> Offer:
    return Offer(
        creditor="TestCo",
        current_balance_cents=balance,
        original_balance_cents=original,
        settlement_pct=pct,
        first_payment_date=date.fromisoformat(first_payment) if first_payment else None,
    )


def make_rules(**overrides) -> CreditorRules:
    base = dict(
        max_terms=6,
        max_payments=6,
        min_payment_cents=2500,
        max_token_pays=6,
        min_payment_tiers=[],
        even_pays=False,
        is_ballooning_allowed=False,
        max_segments=2,
        bank_fee_cents=0,
        program_fee_pct=0.0,
    )
    base.update(overrides)
    return CreditorRules(**base)


def payments_of(result) -> list[int]:
    return [r.creditor_payment_cents for r in result.schedule if r.creditor_payment_cents]


def cadence_dates(client: Client, offer: Offer):
    return TimelineBuilder(client, offer).cadence_dates()


def schedule_with_lump(client, offer, rules, amount, when):
    """Part 1 re-run against an injected lump sum -- the Part 2 oracle."""
    builder = TimelineBuilder(client, offer).with_lump(amount, when)
    return SettlementEngine(client, offer, rules).best_schedule(builder)


def schedule_with_bump(client, offer, rules, amount):
    builder = TimelineBuilder(client, offer).with_draft_bump(amount)
    return SettlementEngine(client, offer, rules).best_schedule(builder)


def floors_for(rules, count) -> tuple[int, ...]:
    return FloorPolicy(rules).for_count(count)


# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------

def test_round_half_up_does_not_round_half_to_even():
    assert round_half_up(0.5) == 1
    assert round_half_up(1.5) == 2
    assert round_half_up(2.5) == 3      # Python's round() gives 2 here
    assert round_half_up(-0.5) == -1    # ties go away from zero


def test_offer_total_uses_half_up_on_a_half_cent():
    # 0.5 x 12345 = 6172.5 -> 6173, not the 6172 banker's rounding would give.
    assert offer_total_cents(make_offer(balance=12345, pct=0.5)) == 6173


def test_program_fee_rounds_half_up():
    rules = make_rules(program_fee_pct=0.5)
    assert program_fee_cents(make_offer(original=2469), rules) == 1235


def test_loader_accepts_the_renamed_creditor_balance_field(tmp_path):
    path = tmp_path / "offer.json"
    path.write_text(
        '{"creditor": "NewCo", "creditor_balance_cents": 80000,'
        ' "original_balance_cents": 80000, "settlement_pct": 0.5}'
    )
    offer = load_offer(path)
    assert offer.creditor_balance_cents == 80000
    assert offer_total_cents(offer) == 40000


# ---------------------------------------------------------------------------
# Floors: token pays and tiers
# ---------------------------------------------------------------------------

def test_token_pay_allowance_then_strictly_greater():
    rules = make_rules(min_payment_cents=2500, max_token_pays=3)
    assert floors_for(rules, 6) == (2500, 2500, 2500, 2501, 2501, 2501)


def test_zero_token_pays_means_every_payment_exceeds_the_minimum():
    rules = make_rules(min_payment_cents=2500, max_token_pays=0)
    assert all(f > 2500 for f in floors_for(rules, 4))


def test_tier_step_up_applies_from_its_position_onward():
    rules = make_rules(min_payment_tiers=[(4, 9000)], max_token_pays=6)
    assert floors_for(rules, 6) == (2500, 2500, 2500, 9000, 9000, 9000)


def test_schedule_respects_tier_floor():
    rules = make_rules(
        max_terms=12, max_payments=12, max_token_pays=6,
        min_payment_tiers=[(7, 5000)], max_segments=2, bank_fee_cents=500,
        program_fee_pct=0.2,
    )
    client = make_client(last="2027-01-01")
    result = evaluate_offer(client, make_offer(balance=150000, original=150000, pct=0.4), rules)
    assert result.feasible
    payments = payments_of(result)
    assert all(p >= 5000 for p in payments[6:])
    assert all(p >= 2500 for p in payments[:6])


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------

def test_even_pays_produces_equal_payments_ignoring_max_segments():
    # 50000 over 6 needs two levels (8333/8334) while max_segments caps at 1.
    rules = make_rules(even_pays=True, max_segments=1, bank_fee_cents=1000, program_fee_pct=0.25)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=100000, original=120000), rules)
    assert result.feasible
    assert result.pay_shape_used == "even"
    payments = payments_of(result)
    assert sum(payments) == 50000
    assert max(payments) - min(payments) <= 1     # as equal as possible
    assert payments == sorted(payments)           # remainder onto the latest


def test_balloon_defers_into_a_large_final_payment():
    rules = make_rules(is_ballooning_allowed=True, max_segments=4)
    client = make_client(extra=[("2026-02-01", 15000, "debit")])
    result = evaluate_offer(client, make_offer(balance=60000), rules)
    assert result.feasible
    assert result.pay_shape_used == "balloon"
    payments = payments_of(result)
    assert payments[-1] > payments[-2]
    assert payments[:-1] == [2500] * 5            # floors early


def test_balloon_case_is_not_solvable_by_equal_payments():
    """The committed debit is what forces the balloon, so the same case with
    even_pays set must be infeasible."""
    client = make_client(extra=[("2026-02-01", 15000, "debit")])
    offer = make_offer(balance=60000)
    assert evaluate_offer(client, offer, make_rules(even_pays=True)).feasible is False
    assert evaluate_offer(client, offer, make_rules(is_ballooning_allowed=True)).feasible is True


def test_staircase_steps_up_when_neither_flag_is_set():
    rules = make_rules(
        max_terms=12, max_payments=12, max_token_pays=6,
        min_payment_tiers=[(7, 5000)], max_segments=2, bank_fee_cents=500,
        program_fee_pct=0.2,
    )
    result = evaluate_offer(
        make_client(last="2027-01-01"),
        make_offer(balance=150000, original=150000, pct=0.4),
        rules,
    )
    assert result.pay_shape_used == "staircase"
    payments = payments_of(result)
    assert payments == sorted(payments)
    assert len(set(payments)) > 1                 # it actually steps


def test_no_balloon_when_ballooning_is_disallowed():
    """Without the flag, no single trailing payment may absorb the remainder."""
    rules = make_rules(is_ballooning_allowed=False, max_segments=4)
    floor_list = floors_for(rules, 6)
    for plan in plans_for(60000, 6, rules):
        payments = plan.payments
        if len(payments) >= 2 and payments[-1] > payments[-2]:
            # Either a remainder cent, or a step the floors themselves forced.
            assert payments[-1] - payments[-2] <= 1 or payments[-1] == floor_list[-1]


# ---------------------------------------------------------------------------
# Structural constraints on every candidate
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("k", range(1, 7))
def test_every_candidate_is_exact_sum_and_non_decreasing(k):
    rules = make_rules(max_token_pays=2, min_payment_tiers=[(4, 6000)], max_segments=3)
    policy = FloorPolicy(rules)
    for plan in plans_for(60000, k, rules):
        assert policy.accepts(plan.payments, 60000)
        assert plan.count == k


def test_max_segments_cap_is_respected():
    rules = make_rules(max_terms=8, max_payments=8, max_segments=2)
    for k in range(1, 9):
        for plan in plans_for(60000, k, rules):
            assert plan.levels <= 2


def test_candidates_are_empty_when_floors_exceed_the_offer():
    rules = make_rules(min_payment_cents=100000)
    assert plans_for(5000, 3, rules) == ()


# ---------------------------------------------------------------------------
# The date-by-date simulation
# ---------------------------------------------------------------------------

def test_credits_apply_before_debits_on_the_same_date():
    """The single 10000 payment empties the account on Jan 31. February then
    carries a 10000 credit and a 10000 debit on the same date: survivable only if
    the credit lands first. One cent more of debit must fail."""
    rules = make_rules(max_terms=1, max_payments=1, max_token_pays=1)
    offer = make_offer(balance=20000, original=20000)

    exact = make_client(draft=10000, extra=[("2026-02-01", 10000, "debit")])
    assert evaluate_offer(exact, offer, rules).feasible is True

    over = make_client(draft=10000, extra=[("2026-02-01", 10001, "debit")])
    assert evaluate_offer(over, offer, rules).feasible is False


def test_balance_may_land_on_exactly_zero():
    """Five cadence dates, five 10000 drafts, a 50000 settlement: each payment
    consumes a whole draft and the balance touches exactly zero every time.
    Exactly zero must count as feasible, not as a shortfall."""
    rules = make_rules(even_pays=True)
    client = make_client(draft=10000, last="2026-06-01")
    result = evaluate_offer(client, make_offer(balance=100000, pct=0.5), rules)
    assert result.feasible
    assert result.schedule[-1].balance_cents == 0
    assert all(row.balance_cents >= 0 for row in result.schedule)


def test_nothing_is_scheduled_past_the_horizon():
    client = make_client(last="2026-07-01")
    result = evaluate_offer(client, make_offer(balance=60000), make_rules())
    assert result.feasible
    assert all(row.date <= client.last_draft_date for row in result.schedule)


def test_cadence_dates_stop_at_the_horizon():
    client = make_client(last="2026-07-01")
    assert cadence_dates(client, make_offer()) == [
        date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31),
        date(2026, 4, 30), date(2026, 5, 31), date(2026, 6, 30),
    ]


def test_mid_month_cadence_preserves_the_day():
    client = make_client(last="2026-05-01")
    dates = cadence_dates(client, make_offer(first_payment="2026-01-15"))
    assert dates == [date(2026, 1, 15), date(2026, 2, 15), date(2026, 3, 15), date(2026, 4, 15)]


def test_omitted_first_payment_date_defaults_to_end_of_month():
    client = make_client()
    assert cadence_dates(client, make_offer(first_payment=None))[0] == date(2026, 1, 31)


def test_entries_on_or_before_as_of_date_are_not_double_counted():
    """The January credit is already inside current_balance_cents, so applying it
    again would show 20000 on the timeline instead of 10000."""
    client = make_client(as_of="2026-01-15", balance=10000)
    timeline = TimelineBuilder(client, make_offer()).build()
    assert all(day.date > client.as_of_date for day in timeline.days)
    assert sum(day.credits for day in timeline.days) == 60000   # Feb..Jul, not Jan


# ---------------------------------------------------------------------------
# Fee rules
# ---------------------------------------------------------------------------

def test_no_program_fee_before_the_first_creditor_payment():
    rules = make_rules(program_fee_pct=0.2, bank_fee_cents=500)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=60000, original=60000), rules)
    assert result.feasible
    first_payment = min(r.date for r in result.schedule if r.creditor_payment_cents)
    assert all(r.date >= first_payment for r in result.schedule if r.program_fee_cents)


def test_fee_only_dates_carry_no_bank_fee():
    """One payment, a large fee: the fee spills onto later cadence dates, which
    must not be charged a bank fee."""
    rules = make_rules(
        max_terms=1, max_payments=1, max_token_pays=1,
        bank_fee_cents=500, program_fee_pct=0.3,
    )
    client = make_client(draft=10000, last="2026-06-01")
    result = evaluate_offer(client, make_offer(balance=10000, original=100000), rules)
    assert result.feasible
    fee_only = [r for r in result.schedule if r.creditor_payment_cents == 0]
    assert fee_only, "expected the fee to spill past the single payment date"
    assert all(r.bank_fee_cents == 0 and r.program_fee_cents > 0 for r in fee_only)
    assert sum(r.bank_fee_cents for r in result.schedule) == 500   # one payment only


def test_program_fee_is_collected_in_full():
    rules = make_rules(program_fee_pct=0.25, bank_fee_cents=1000, even_pays=True)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=100000, original=120000), rules)
    assert sum(r.program_fee_cents for r in result.schedule) == 30000


def test_fee_is_front_loaded_not_spread():
    """The objective: take the fee at the earliest date it fits, not evenly.

    With no committed debits ahead, nothing constrains the first date, so it must
    take every cent it can -- leaving the balance at zero unless the whole fee is
    already collected. (The fee amounts are deliberately *not* asserted to be
    descending: once a later debit constrains a date, the correct profile can dip
    and rise again. See the deferral regression below.)
    """
    rules = make_rules(program_fee_pct=0.25, bank_fee_cents=1000, even_pays=True)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=100000, original=120000), rules)
    first = result.schedule[0]
    fee_total = program_fee_cents(make_offer(balance=100000, original=120000), rules)
    assert first.program_fee_cents > 0
    assert first.balance_cents == 0 or first.program_fee_cents == fee_total


# ---------------------------------------------------------------------------
# Part 2 — minimum additional funds
# ---------------------------------------------------------------------------

def _tight_case():
    """Five 10000 drafts, but the May draft lands after the last usable payment
    date, so only 40000 of the 50000 needed can ever be spent."""
    rules = make_rules(
        max_terms=4, max_payments=4, max_token_pays=4,
        max_segments=3, program_fee_pct=0.125,
    )
    return make_client(draft=10000, last="2026-05-01"), make_offer(balance=80000, original=80000), rules


def test_minimum_lump_sum_and_that_one_cent_less_fails():
    client, offer, rules = _tight_case()
    result = evaluate_offer(client, offer, rules)
    assert result.feasible is False
    assert result.schedule is None
    assert result.pay_shape_used is None

    lump = result.additional_funds.lump_sum
    assert lump.amount_cents == 10000
    assert lump.date == date(2026, 1, 1)
    assert lump.within_guardrail is True

    assert schedule_with_lump(client, offer, rules, lump.amount_cents, lump.date) is not None
    assert schedule_with_lump(client, offer, rules, lump.amount_cents - 1, lump.date) is None


def test_minimum_monthly_increment_and_that_one_cent_less_fails():
    client, offer, rules = _tight_case()
    increment = evaluate_offer(client, offer, rules).additional_funds.monthly_increment
    assert increment.amount_cents == 2500
    assert increment.num_drafts == 5      # every draft after as_of_date
    assert increment.within_guardrail is True

    assert schedule_with_bump(client, offer, rules, 2500) is not None
    assert schedule_with_bump(client, offer, rules, 2499) is None


def test_lump_and_increment_can_imply_different_totals():
    """The May draft is topped up but arrives too late to be spent, so the
    increment moves more money than the lump does."""
    client, offer, rules = _tight_case()
    funds = evaluate_offer(client, offer, rules).additional_funds
    assert funds.lump_sum.amount_cents == 10000
    assert funds.monthly_increment.amount_cents * funds.monthly_increment.num_drafts == 12500


def test_lump_sum_guardrail_rejects_an_oversized_ask():
    rules = make_rules(max_token_pays=6)
    client = make_client(draft=1000)          # nowhere near enough
    funds = evaluate_offer(client, make_offer(balance=100000, pct=0.5), rules).additional_funds
    assert funds.lump_sum.within_guardrail is False
    assert "exceeds the cap" in funds.lump_sum.reason


def test_monthly_increment_guardrail_uses_the_larger_of_the_two_bounds():
    """Cap is max(10000, 0.40 x draft) = 10000 here. Two usable cadence dates and
    a 100000 settlement need 40000 per draft, which is over the cap."""
    rules = make_rules(max_token_pays=6)
    client = make_client(draft=10000, last="2026-03-01")
    funds = evaluate_offer(client, make_offer(balance=200000, pct=0.5), rules).additional_funds
    increment = funds.monthly_increment
    assert increment.amount_cents == 40000
    assert increment.within_guardrail is False
    assert "exceeds the cap of 10000" in increment.reason


def test_structurally_impossible_offer_reports_no_finite_amount():
    """The minimum payment alone exceeds the whole settlement, so no amount of
    client money can produce a valid schedule."""
    rules = make_rules(min_payment_cents=100000)
    result = evaluate_offer(make_client(), make_offer(balance=10000, pct=0.5), rules)
    assert result.feasible is False
    funds = result.additional_funds
    assert funds.lump_sum.amount_cents == NO_FINITE_AMOUNT
    assert funds.lump_sum.within_guardrail is False
    assert "no valid" in funds.lump_sum.reason or "admit no valid" in funds.lump_sum.reason


def test_offer_with_no_cadence_date_before_the_horizon():
    client = make_client(first="2026-01-01", last="2026-01-01")
    result = evaluate_offer(client, make_offer(balance=60000, first_payment="2026-02-28"), rules=make_rules())
    assert result.feasible is False
    assert result.additional_funds.lump_sum.amount_cents == NO_FINITE_AMOUNT
    assert "horizon" in result.additional_funds.lump_sum.reason


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def test_feasible_result_serializes_with_a_schedule():
    result = evaluate_offer(make_client(), make_offer(balance=60000), make_rules())
    payload = result.to_dict()
    assert payload["feasible"] is True
    assert payload["additional_funds"] is None
    assert payload["pay_shape_used"] in {"even", "staircase", "balloon"}
    row = payload["schedule"][0]
    assert set(row) == {
        "date", "creditor_payment_cents", "program_fee_cents",
        "bank_fee_cents", "balance_cents",
    }


def test_infeasible_result_serializes_with_both_minima():
    client, offer, rules = _tight_case()
    payload = evaluate_offer(client, offer, rules).to_dict()
    assert payload["schedule"] is None
    assert payload["additional_funds"]["lump_sum"]["date"] == "2026-01-01"
    assert payload["additional_funds"]["monthly_increment"]["num_drafts"] == 5


def test_each_row_reconciles_against_the_running_balance():
    """Row arithmetic must be self-consistent: what came in, less what went out,
    equals the reported balance."""
    rules = make_rules(program_fee_pct=0.2, bank_fee_cents=500)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=60000, original=60000), rules)
    credits = {}
    for entry in client.ledger:
        if entry.date > client.as_of_date and entry.type == "credit":
            credits[entry.date] = credits.get(entry.date, 0) + entry.amount_cents

    balance = 0
    seen = set()
    for row in result.schedule:
        for when, amount in sorted(credits.items()):
            if when <= row.date and when not in seen:
                balance += amount
                seen.add(when)
        balance -= row.creditor_payment_cents + row.program_fee_cents + row.bank_fee_cents
        assert balance == row.balance_cents


# ---------------------------------------------------------------------------
# Regressions
# ---------------------------------------------------------------------------

def test_fee_is_deferred_when_taking_it_early_would_break_a_later_debit():
    """Regression: greedy fee collection is wrong.

    Net of fee the account never goes negative, and 15000 of fee does fit --
    10000 on Jan 31 and 5000 on Mar 31. But collecting all 15000 on Jan 31 (the
    greedy move) leaves only 2500 to meet the 25000 debit on Feb 15, so a greedy
    engine reports this infeasible. The suffix-minimum rule takes exactly as much
    as every later date can still afford.
    """
    ledger = [LedgerEntry(date(2026, m, 1), 20000, "credit") for m in (1, 2, 3, 4)]
    ledger.append(LedgerEntry(date(2026, 2, 15), 25000, "debit"))
    client = Client(20000, 1, date(2026, 1, 1), date(2026, 4, 1),
                    date(2025, 12, 31), 0, ledger)
    offer = Offer("FeeTiming", 15000, 60000, 0.5, date(2026, 1, 31))
    rules = make_rules(max_terms=3, max_payments=3, max_token_pays=3,
                       program_fee_pct=0.25)

    result = evaluate_offer(client, offer, rules)
    assert result.feasible
    assert sum(r.program_fee_cents for r in result.schedule) == 15000
    fees = [r.program_fee_cents for r in result.schedule]
    assert fees == [10000, 0, 5000], "fee should split around the Feb 15 debit"
    assert all(r.balance_cents >= 0 for r in result.schedule)


def test_fee_is_still_taken_as_early_as_the_account_allows():
    """The deferral above must not become laziness: with nothing in the way, the
    whole fee is still collected on the first payment date."""
    rules = make_rules(program_fee_pct=0.1, max_token_pays=6)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=60000, original=60000), rules)
    assert result.feasible
    assert result.schedule[0].program_fee_cents == 6000   # the entire fee, at once


def test_even_pays_beats_ballooning_when_both_flags_are_set():
    """Section 5: when every payment must be equal, ballooning is irrelevant."""
    rules = make_rules(even_pays=True, is_ballooning_allowed=True)
    result = evaluate_offer(make_client(draft=20000), make_offer(balance=60000), rules)
    assert result.feasible
    assert result.pay_shape_used == "even"
    payments = payments_of(result)
    assert max(payments) - min(payments) <= 1


def test_a_floor_forced_final_step_is_not_treated_as_a_balloon():
    """A lone trailing payment sitting exactly on its floor absorbed nothing --
    the creditor's own tier forced it, so it stays legal without the balloon flag."""
    rules = make_rules(max_terms=2, max_payments=2, max_token_pays=1,
                       min_payment_tiers=[(2, 7500)], max_segments=2)
    plans = plans_for(10000, 2, rules)
    vectors = [plan.payments for plan in plans]
    assert (2500, 7500) in vectors
    for payments in vectors:                      # but nothing may absorb a remainder
        floor_list = floors_for(rules, 2)
        if payments[-1] > payments[-2] + 1:
            assert payments[-1] == floor_list[-1]


# ---------------------------------------------------------------------------
# Gaps: rules the spec states that only the fuzzer was covering
# ---------------------------------------------------------------------------

def test_max_terms_binds_independently_of_max_payments():
    """Section 4 says both cap k. With no fee, the ranker would otherwise prefer
    the largest k, so a low max_terms is the only thing holding it to two."""
    rules = make_rules(max_terms=2, max_payments=6, max_token_pays=6)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=40000, pct=0.5), rules)
    assert result.feasible
    assert len(payments_of(result)) == 2


def test_max_payments_binds_independently_of_max_terms():
    rules = make_rules(max_terms=6, max_payments=2, max_token_pays=6)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=40000, pct=0.5), rules)
    assert result.feasible
    assert len(payments_of(result)) == 2


def test_end_of_month_cadence_handles_a_leap_year():
    """Jan 31 -> Feb 29 in 2028, not Feb 28."""
    client = make_client(first="2028-01-01", last="2028-04-01")
    dates = cadence_dates(client, make_offer(first_payment="2028-01-31"))
    assert dates == [date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 31)]


def test_payments_occupy_consecutive_cadence_dates_with_no_gaps():
    """Section 5.1: payments start at the first cadence date and never skip one."""
    rules = make_rules(max_terms=12, max_payments=12, max_token_pays=6,
                       min_payment_tiers=[(7, 5000)], bank_fee_cents=500,
                       program_fee_pct=0.2)
    client = make_client(last="2027-01-01")
    result = evaluate_offer(client, make_offer(balance=150000, original=150000, pct=0.4), rules)
    assert result.feasible
    paid_on = [r.date for r in result.schedule if r.creditor_payment_cents]
    assert paid_on == cadence_dates(client, make_offer(balance=150000, pct=0.4))[:len(paid_on)]


def test_every_payment_date_carries_exactly_the_bank_fee():
    """Section 5.5: the flat fee is charged on each date carrying a payment."""
    rules = make_rules(bank_fee_cents=750, program_fee_pct=0.1, max_token_pays=6)
    client = make_client(draft=20000)
    result = evaluate_offer(client, make_offer(balance=60000, original=60000), rules)
    assert result.feasible
    charged = [r.bank_fee_cents for r in result.schedule if r.creditor_payment_cents]
    assert charged and all(fee == 750 for fee in charged)


def test_emitted_payments_are_non_decreasing():
    """Section 5.3, asserted on the schedule the engine actually emits."""
    for rules in (
        make_rules(even_pays=True),
        make_rules(is_ballooning_allowed=True, max_segments=4),
        make_rules(max_token_pays=6, min_payment_tiers=[(4, 5000)], max_segments=3),
    ):
        result = evaluate_offer(make_client(draft=20000), make_offer(balance=60000), rules)
        assert result.feasible
        payments = payments_of(result)
        assert payments == sorted(payments), f"{rules} produced {payments}"


def test_opening_balance_is_spendable():
    """current_balance_cents is real money as at as_of_date. Here it is the only
    money available before the first payment date, so the offer is feasible at
    50000 and not at one cent less."""
    rules = make_rules(max_terms=1, max_payments=1, max_token_pays=1)
    offer = make_offer(balance=100000, pct=0.5)

    enough = make_client(as_of="2026-01-15", balance=50000)
    result = evaluate_offer(enough, offer, rules)
    assert result.feasible
    assert result.schedule[0].balance_cents == 0

    short = make_client(as_of="2026-01-15", balance=49999)
    assert evaluate_offer(short, offer, rules).feasible is False


def test_max_segments_defaults_to_four_when_absent(tmp_path):
    path = tmp_path / "creditor_rules.json"
    path.write_text(
        '{"max_terms": 6, "max_payments": 6, "min_payment_cents": 2500,'
        ' "max_token_pays": 6, "bank_fee_cents": 0, "program_fee_pct": 0.1}'
    )
    from feasibility.models import load_creditor_rules
    rules = load_creditor_rules(path)
    assert rules.max_segments == 4
    assert rules.even_pays is False
    assert rules.is_ballooning_allowed is False
    assert rules.min_payment_tiers == []


def test_staircase_keeps_searching_past_a_rejected_balloon():
    """Regression: the no-balloon rule is a constraint on the search, not a
    filter on its result.

    With floors [1, 4] and a total of 6, the cheapest completion of the (1, 1)
    cut is [1, 5] -- a lone trailing payment absorbing the remainder, which is
    rejected without the balloon flag. [2, 4] is legal, because 4 sits exactly on
    its floor. Filtering after the solve discarded the whole cut and lost it.
    """
    rules = make_rules(max_terms=2, max_payments=2, min_payment_cents=1,
                       max_token_pays=1, min_payment_tiers=[(2, 4)], max_segments=2)
    vectors = [plan.payments for plan in plans_for(6, 2, rules)]
    assert (2, 4) in vectors, "the legal floor-pinned vector must survive"
    assert (1, 5) not in vectors, "the balloon must still be rejected"


def test_ledger_entries_past_the_horizon_still_constrain_the_balance():
    """A committed debit dated after the horizon is a real obligation, so the
    account must be able to meet it. We may not schedule past the horizon, but we
    must not leave the client short either.

    Assumption, documented in the README: such entries are included in the walk.
    """
    ledger = [LedgerEntry(date(2026, m, 1), 10000, "credit") for m in (1, 2, 3)]
    offer = make_offer(balance=40000, pct=0.5)          # total 20000
    rules = make_rules(max_terms=2, max_payments=2, max_token_pays=2)

    client = Client(10000, 1, date(2026, 1, 1), date(2026, 3, 1),
                    date(2025, 12, 31), 0, list(ledger))
    assert evaluate_offer(client, offer, rules).feasible is True

    # The same case with a debit landing after the horizon must now fail.
    with_debit = list(ledger) + [LedgerEntry(date(2026, 5, 1), 15000, "debit")]
    later = Client(10000, 1, date(2026, 1, 1), date(2026, 3, 1),
                   date(2025, 12, 31), 0, with_debit)
    assert evaluate_offer(later, offer, rules).feasible is False
