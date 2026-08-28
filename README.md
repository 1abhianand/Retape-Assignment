# Settlement Feasibility & Fee Engine — Take-home

Welcome, and thanks for taking the time. The full problem is in
[`ASSIGNMENT.md`](./ASSIGNMENT.md). This README is just orientation.

## The task in one line

Given a client's escrow account, a settlement offer, and a creditor's rules,
decide whether the offer is affordable (and schedule it, collecting our fee as
early as allowed) or — if not — compute the minimum extra funding needed.

## Setup

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

## Layout

```
hiring_takehome/
├── ASSIGNMENT.md            # full specification — read this
├── feasibility/
│   ├── models.py            # data models, JSON loaders, date/EOM helpers (provided)
│   └── engine.py            # >>> implement evaluate_offer here <<< (+ Result shape)
├── cases/                   # four example cases (client.json / offer.json / creditor_rules.json)
│   ├── case1_feasible_even
│   ├── case2_infeasible_minima
│   ├── case3_balloon
│   └── case4_tiers
├── tests/
│   ├── test_smoke.py        # scaffolding sanity tests (pass out of the box)
│   └── test_cases.py        # example expectations — make these pass, then add your own
├── run.py                   # python run.py cases/<case>
└── requirements.txt
```

## Run

```bash
# evaluate a single case (prints the Result as JSON)
python run.py cases/case1_feasible_even

# tests
pytest -q
```

Out of the box, `tests/test_smoke.py` passes and `tests/test_cases.py` fails —
the latter is your target. Go beyond those four cases with your own tests.

## What to submit

Your implementation, your tests, and a short README section describing:
- your approach and the alternatives you considered,
- **your interpretation of the payment shapes** (even / staircase / balloon — we
  left these loosely defined on purpose),
- assumptions you made, and known edge cases / limitations.

Budget ~5–6 hours. Prefer a correct, well-tested core over breadth. When in
doubt, write down your assumption and keep going.

---

# Implementation notes

Everything below is my submission: the approach, the shape interpretation the
assignment deliberately left open, the assumptions I made, and the edge cases I
know about.

## Running it

```bash
python run.py cases/case1_feasible_even   # evaluate one case
pytest -q                                  # 52 tests
```

Standard library only. `pytest` is the sole dependency.

## Approach

The engine is a pipeline of five small modules, each with one job:

`SettlementEngine` is a facade over six collaborators, each replaceable alone:

| Module | Role | Pattern |
|---|---|---|
| `domain.py` | Immutable value objects: `Day`, `Timeline`, `PaymentPlan`, `Simulation` | Value object |
| `money.py` | Round-half-up arithmetic; offer total and program fee | — |
| `timeline.py` | `TimelineBuilder` — merges ledger and cadence into one ordered view | Builder |
| `floors.py` | `FloorPolicy` — the minimum payment at each position | Policy |
| `shapes/` | `EvenShape`, `BalloonShape`, `StaircaseShape` behind `PaymentShape` | Strategy + Registry |
| `simulate.py` | `LedgerSimulator` — walks a plan, places the fee, returns a schedule | Service |
| `ranking.py` | `SchedulePreference` — picks between valid schedules | Policy |
| `funding.py` | `FundingSearch` — Part 2, reusing Part 1 as an oracle | Service |
| `engine.py` | `SettlementEngine` + `evaluate_offer` | Facade |

The flow is: build the timeline once, enumerate candidate plans for each allowed
payment count `k`, walk each one, and keep the best survivor.

Adding a creditor shape is a new class plus one line in the shape registry.
Nothing in the simulator, the ranker or the engine changes — which is the point of
splitting them.

### Fee timing: why the obvious approach is wrong

The tempting move is to collect the fee **greedily** — take as much as the balance
allows on the earliest date — and call it optimal because the objective says "as
early as possible". **That is incorrect, and I had it wrong at first.** Taking fee
early lowers the balance on every date in between, so a committed debit landing
later can be pushed negative by a fee that a later collection would have left
alone. Greedy reports some offers infeasible when a valid schedule exists.

The correct rule is a **suffix minimum**. Let `net(d)` be the balance on date `d`
with the creditor payments and bank fees applied but no fee taken. A fee schedule
is a non-decreasing cumulative function `F` that only steps on cadence dates, ends
at the full fee, and must satisfy `F(d) <= net(d)` everywhere. Because `F` never
decreases, `F(d)` is bounded by *every* later `net`, not just its own:

```
F(d) = min(total_fee, min(net(x) for x in days from d onward))
```

That is non-decreasing by construction (a minimum over a shrinking suffix only
grows), it is achievable, and it dominates every other valid schedule at every
date at once. So it is simultaneously the earliest possible collection **and**
feasible whenever any collection is — no search, still one pass, and correct.

`tests/test_engine.py::test_fee_is_deferred_when_taking_it_early_would_break_a_later_debit`
pins the case that exposed this: greedy says infeasible, the correct rule splits
the fee 10000 / 0 / 5000 around a debit and survives.

**Part 2 reuses Part 1 unchanged.** `build_timeline` takes `extra_credit` and
`draft_bump` keywords, so "what if there were more money?" is the same code path
with a different timeline. Feasibility is monotone in money — extra funds only
ever raise the running balance, and can never turn an affordable plan
unaffordable — so binary search over the amount is valid. Both minima are found
this way in about 25 probes each.

### Alternatives considered

- **A MILP / CP-SAT model.** The constraints are linear and this would express
  them directly. Rejected: it pulls in a solver dependency for a search space
  small enough to enumerate exactly (`k ≤ 12`, at most a few hundred vectors per
  `k`), and it would make the shape reasoning harder to read and defend, which is
  what the assignment says it is grading.
- **Searching fee placement jointly with payments.** Unnecessary given the
  exchange argument above.
- **Solving Part 2 in closed form.** For a *fixed* payment vector, the minimum
  lump is exactly the worst cumulative shortfall, so no search is needed. But the
  optimal vector itself changes as money is added, so the closed form would have
  to be taken over all vectors anyway. Binary search over the existing oracle is
  shorter and obviously correct; the closed form is the optimisation to reach for
  if this ever needed to scale.
- **Caching.** Candidate plans depend only on the total, `k` and the creditor's
  rules — never on the client's money — so they are memoised in the shape
  registry. This is what makes the repeated binary-search probes cheap.

## Shape interpretation

This is the part the spec left open on purpose, so here is exactly what I chose.

**Even** (`even_pays`). Equal payments, remainder cents pushed onto the latest
payments. `max_segments` is ignored here, as §4 says: case1 caps segments at 1 but
50000 over six payments needs two levels (8333 and 8334), so honouring the cap
would make a required shape impossible.

**Balloon** (`is_ballooning_allowed`). Every payment sits on its floor and the
final payment absorbs everything left. This falls directly out of the objective:
floors early is the cheapest possible start, which leaves the most room for the
fee. Token pays and tiers are honoured *before* the balloon is sized — the floor
vector is computed first, then the remainder is added to the last payment. So a
balloon never spends its token-pay allowance early to buy a bigger tail; the
allowance is already reflected in the floors, and the balloon simply absorbs
what is left over after every floor is satisfied.

**Staircase** (neither flag). Positions are cut into at most `max_segments`
consecutive runs. For each cut, each run is given the smallest level value that
still admits an exact-sum completion, searching levels in ascending order so the
first solution found is the lexicographically smallest — payments as low as
possible, as early as possible, which is the spec's own stated principle. All
cuts are generated and the winner is chosen by the ranking below, so step
placement is an outcome of the objective rather than a hard-coded rule. Case4
lands on six token pays at 2500 then six at 7500 without anything tier-specific
in the code.

**Where the balloon line sits when ballooning is not allowed.** A balloon is a
final payment that *absorbs the remaining balance*, so a lone trailing payment is
rejected only when it sits **above** its floor — that is absorption. A lone
trailing payment sitting exactly **on** its floor is kept: the creditor's own tier
forced that step, the remainder went to earlier positions, and nothing was
absorbed. The near-even split is always offered too, since its last payment
exceeds the previous one by at most a cent.

**`even_pays` outranks `is_ballooning_allowed`.** When both flags are set, §5 says
ballooning is irrelevant, so the balloon strategy declines to apply.

**Reporting.** Each generator tags its own output, so `pay_shape_used` reflects
what was actually built rather than a shape inferred after the fact.

## Choosing between valid schedules

The stated objective is a *partial* order, not a total one: several schedules
collect the entire fee on the very first payment date and tie. The assignment's
own worked micro-example shows this — it pays `[$50, $100, $100]` where
`[$25, $112.50, $112.50]` is equally valid, uses the same number of levels, keeps
early payments lower, and also clears the full $50 on date one.

So a tie-break is required. Mine, in order:

1. **Most fee collected earliest**, compared cadence date by cadence date.
2. **Then the lexicographically smallest payment vector** — the spec's own words,
   "keep creditor payments as low as the rules allow early on".
3. **Then the fewest payments**, since each extra payment date costs a bank fee.

Rule 2 is where I differ from the worked example, and I chose the spec's stated
principle over its illustration.

## Assumptions

- **Both balance field names are accepted.** §3 renames the offer's field to
  `creditor_balance_cents`, but the provided loader and all four case files still
  write `current_balance_cents`. `load_offer` reads either.
- **`round()` is never used.** Python's built-in is round-half-to-even, which §3
  explicitly forbids. Percentages go through `Decimal(str(pct))` so the
  multiplication matches the number as written in the JSON rather than its binary
  float approximation.
- **Ledger entries on or before `as_of_date` are skipped**, since §3 says they are
  already inside `current_balance_cents`. Applying them again would double-count.
  No provided case exercises this — all four have `as_of_date` before every entry
  — but a mid-programme `as_of_date` would break a naive reading.
- **Cadence dates on or before `as_of_date` are dropped.** The settled past cannot
  carry a new payment. Not exercised by the provided cases.
- **The Part 2 lump sum is placed on the earliest date after `as_of_date`.**
  Earlier money is weakly more useful, so the minimum is always achieved there.
- **Every ledger credit after `as_of_date` is a draft**, per §3 ("the credits in
  the ledger *are* the drafts"), so all of them are topped up by the monthly
  increment and all of them count toward `num_drafts`.
- **A fee-only date carries no bank fee** and may only follow the last creditor
  payment. Since payments are consecutive from the first cadence date and no fee
  may precede them, fee-only dates are structurally a suffix, never interleaved.

## Known edge cases and limitations

- **Structural infeasibility.** Some offers cannot be scheduled at *any* funding
  level — the minimum payment exceeding the whole settlement, or no cadence date
  falling before the horizon. §8 assumes a finite answer always exists. These
  report `amount_cents: -1` with `within_guardrail: false` and a reason naming the
  cause, rather than inventing a number. The sentinel is exported as
  `engine.NO_FINITE_AMOUNT`.
- **The token-pay floor is a literal one cent.** "Any further payment must
  strictly exceed" the base minimum, so payment `max_token_pays + 1` has a floor of
  `min_payment_cents + 1`. Because payments never decrease, every payment sitting
  *at* the base minimum is necessarily a prefix, which is what makes this
  simplification exact.
- **`max_terms` and `max_payments` are treated as redundant**, as §4 states. Both
  are applied; either alone would give the same answer.
- **The staircase search has an iteration budget** (200k level probes). It is
  reached only on adversarial inputs where no cut admits an exact-sum completion
  anywhere near the floors; on such an input the engine may report infeasible
  where an exotic vector exists. No realistic input comes close — the four cases
  together use under a thousand probes.
- **Ledger entries dated after the horizon still constrain the balance.** We may
  not *schedule* past the horizon, but a committed debit landing later is a real
  obligation, so the account must be left able to meet it. The spec does not say;
  this is the conservative reading and it is pinned by a test.
- **Candidate enumeration is exhaustive, not clever.** Fine at `k ≤ 12`. A much
  larger `k` with `max_segments = 4` would want the closed-form Part 2 and a
  pruned search instead.
- **Verified by fuzzing.** 3000 randomised cases are checked against an
  independent re-implementation of all ten constraints from §5, including a
  from-scratch re-simulation of the ledger and a one-cent-either-side check on
  every reported lump sum. This is what caught the `even_pays` + ballooning
  interaction above; the brute-force reference caught the staircase search
  discarding a cut whenever its cheapest completion happened to balloon.

## Test coverage

`pytest -q` runs 72 tests: 6 provided smoke tests, the 4 provided case
expectations, 56 in `tests/test_engine.py`, 5 randomised property tests, and an
exhaustive cross-check in `tests/test_reference.py`.

`test_reference.py` is the one worth reading. Clever enumeration can silently
*miss* valid vectors, and validating the schedules the engine does emit would
never catch that -- every answer stays correct while some feasible offers get
reported infeasible. So it compares the engine against brute-force enumeration on
small inputs. The engine is magnitude-agnostic, so single-digit "cents" make
complete enumeration tractable through exactly the same code paths.

Every item on the §10 list is covered by a named test. Beyond that bar: round-half-up
on a genuine `.5`; the renamed balance field; zero token pays; `max_terms` and
`max_payments` binding independently; leap-year end-of-month cadence (Jan 31 →
Feb 29); mid-month versus end-of-month cadence; the omitted `first_payment_date`
default; the `max_segments` loader default; `as_of_date` double-counting; the
opening balance being spendable; payments occupying consecutive cadence dates
with no gaps; the bank fee on every payment date and none on fee-only dates;
guardrail rejection on both minima with exact thresholds; structural
infeasibility; the fee-deferral regression; and a row-by-row reconciliation that
each schedule's reported balance matches the arithmetic.
