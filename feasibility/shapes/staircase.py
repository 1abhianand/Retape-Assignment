"""Payments that step up over time, bounded by ``max_segments`` distinct levels."""

from __future__ import annotations

from typing import Iterable, Iterator

from feasibility.models import CreditorRules
from feasibility.shapes.base import PaymentShape, ShapeContext, even_vector

# Guards against a pathological search. Reached only when no cut admits an
# exact-sum completion anywhere near the floors; the four provided cases together
# use under a thousand probes.
_SEARCH_BUDGET = 200_000


class StaircaseShape(PaymentShape):
    """Consecutive runs of equal payments, at most ``max_segments`` levels.

    For every way of cutting the positions into runs, each run is given the
    smallest level value that still admits an exact-sum completion -- levels are
    tried in ascending order and the first completion wins, so the vector is the
    lexicographically smallest available for that cut. That is the spec's own
    stated principle, "keep creditor payments as low as the rules allow early on".

    Every cut is offered and the engine picks the winner, so where the steps land
    is an outcome of the objective rather than a hard-coded rule.

    **Where the balloon line sits.** A balloon is a final payment that absorbs the
    remaining balance, and it needs the creditor's permission. So a lone trailing
    payment is rejected when it sits *above* its floor -- that is absorption. A
    lone trailing payment sitting exactly *on* its floor is kept: the rules forced
    that step, the remainder went to earlier positions, and nothing was absorbed.
    """

    name = "staircase"

    def applies_to(self, rules: CreditorRules) -> bool:
        return not rules.even_pays

    def build(self, context: ShapeContext) -> Iterable[tuple[int, ...]]:
        count = context.count
        floors = context.floor_list
        total = context.total_cents

        # Always legal: the trailing cent of a near-even split is remainder
        # distribution, not a balloon.
        near_even = even_vector(total, count)
        if len(set(near_even)) <= context.max_levels:
            yield near_even

        budget = [_SEARCH_BUDGET]
        allows_balloon = context.rules.is_ballooning_allowed

        for segments in range(1, min(context.max_levels, count) + 1):
            for cut in _cuts(count, segments):
                lows = _run_floors(cut, floors)
                # A lone trailing payment may not absorb the remainder without the
                # creditor's permission, so pin it to its floor. This is a
                # *constraint on the search*, not a filter on its result: rejecting
                # afterwards would discard the whole cut whenever its cheapest
                # completion happened to balloon, losing legal vectors that sit
                # slightly higher.
                if not allows_balloon and count >= 2 and cut[-1] == 1:
                    # The lone trailing payment is pinned to its floor, so solve
                    # for it directly rather than searching for the one value that
                    # lands there. Every earlier level is capped by it, which keeps
                    # the sequence non-decreasing.
                    tail = lows[-1]
                    head = _solve_levels(
                        cut[:-1], lows[:-1], total - tail, 0, 0, budget, ceiling=tail
                    )
                    levels = None if head is None else head + [tail]
                else:
                    levels = _solve_levels(cut, lows, total, 0, 0, budget)
                if levels is not None:
                    yield _expand(cut, levels)


def _cuts(count: int, segments: int) -> Iterator[tuple[int, ...]]:
    """Every way to cut ``count`` consecutive positions into ``segments`` runs."""
    if segments == 1:
        yield (count,)
        return
    for first in range(1, count - segments + 2):
        for rest in _cuts(count - first, segments - 1):
            yield (first,) + rest


def _run_floors(cut: tuple[int, ...], floors: tuple[int, ...]) -> list[int]:
    """The binding floor for each run, kept non-decreasing across runs."""
    lows: list[int] = []
    start = 0
    for size in cut:
        lows.append(max(floors[start:start + size]))
        start += size
    for i in range(1, len(lows)):
        lows[i] = max(lows[i], lows[i - 1])
    return lows


def _solve_levels(
    cut: tuple[int, ...],
    lows: list[int],
    target: int,
    lower: int,
    index: int,
    budget: list[int],
    ceiling: int | None = None,
) -> list[int] | None:
    """Smallest non-decreasing level values whose weighted sum is exactly target.

    ``ceiling`` caps every level, which the caller uses when a pinned final
    payment sits above the levels being solved for.
    """
    if not cut:
        return [] if target == 0 else None

    size = cut[index]
    low = max(lows[index], lower)

    if index == len(cut) - 1:
        if target < size * low or target % size:
            return None
        value = target // size
        if ceiling is not None and value > ceiling:
            return None
        return [value]

    remaining = sum(cut[index + 1:])
    # Every later level is at least this one, so value * (size + remaining) <= target.
    high = target // (size + remaining)
    if ceiling is not None:
        high = min(high, ceiling)
    for value in range(low, high + 1):
        budget[0] -= 1
        if budget[0] < 0:
            return None
        tail = _solve_levels(
            cut, lows, target - size * value, value, index + 1, budget, ceiling
        )
        if tail is not None:
            return [value] + tail
    return None


def _expand(cut: tuple[int, ...], levels: list[int]) -> tuple[int, ...]:
    payments: list[int] = []
    for size, level in zip(cut, levels):
        payments.extend([level] * size)
    return tuple(payments)
