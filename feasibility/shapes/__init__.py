"""Shape registry: which strategies a creditor's flags permit, and their output.

Registering a new shape is a one-line change here plus the class itself.
"""

from __future__ import annotations

from feasibility.domain import PaymentPlan
from feasibility.floors import FloorPolicy
from feasibility.models import CreditorRules
from feasibility.shapes.balloon import BalloonShape
from feasibility.shapes.base import PaymentShape, ShapeContext, even_vector
from feasibility.shapes.even import EvenShape
from feasibility.shapes.staircase import StaircaseShape

#: Order matters only for tie-free reporting: the first shape to produce a given
#: vector is the one that names it.
REGISTRY: tuple[PaymentShape, ...] = (
    EvenShape(),
    BalloonShape(),
    StaircaseShape(),
)

__all__ = [
    "REGISTRY",
    "PaymentShape",
    "ShapeContext",
    "BalloonShape",
    "EvenShape",
    "StaircaseShape",
    "even_vector",
    "shapes_for",
    "plans_for",
]


def shapes_for(rules: CreditorRules) -> tuple[PaymentShape, ...]:
    """The shapes this creditor permits."""
    return tuple(shape for shape in REGISTRY if shape.applies_to(rules))


_PLAN_CACHE: dict[tuple, tuple[PaymentPlan, ...]] = {}


def _cache_key(total: int, count: int, rules: CreditorRules) -> tuple:
    return (
        total,
        count,
        rules.min_payment_cents,
        rules.max_token_pays,
        tuple(sorted(tuple(t) for t in rules.min_payment_tiers)),
        rules.even_pays,
        rules.is_ballooning_allowed,
        rules.max_segments,
    )


def plans_for(
    total: int, count: int, rules: CreditorRules, floors: FloorPolicy | None = None
) -> tuple[PaymentPlan, ...]:
    """Every structurally valid plan at this payment count, lowest-early first.

    Cached, because the vectors depend only on the total, the count and the
    creditor's rules -- never on how much money the client has. Part 2's binary
    search asks for exactly the same vectors on every probe.
    """
    if count <= 0 or total <= 0:
        return ()

    key = _cache_key(total, count, rules)
    cached = _PLAN_CACHE.get(key)
    if cached is not None:
        return cached

    policy = floors or FloorPolicy(rules)
    context = ShapeContext(
        total_cents=total, count=count, rules=rules, floors=policy
    )

    plans: list[PaymentPlan] = []
    seen: set[tuple[int, ...]] = set()
    for shape in shapes_for(rules):
        for payments in shape.build(context):
            if payments in seen or not policy.accepts(payments, total):
                continue
            if not _within_level_cap(payments, shape, rules):
                continue
            seen.add(payments)
            plans.append(PaymentPlan(shape.name, payments))

    plans.sort(key=lambda plan: plan.payments)   # lowest payments early, first
    result = tuple(plans)
    _PLAN_CACHE[key] = result
    return result


def _within_level_cap(
    payments: tuple[int, ...], shape: PaymentShape, rules: CreditorRules
) -> bool:
    """``max_segments`` binds only when neither creditor flag is set (spec section 4)."""
    if rules.even_pays or rules.is_ballooning_allowed:
        return True
    return len(set(payments)) <= max(rules.max_segments, 1)
