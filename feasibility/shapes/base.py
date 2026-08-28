"""The payment-shape strategy interface.

Each creditor's flags select which shapes are legal; each shape knows how to turn
a payment count into candidate vectors and nothing else. Adding a new shape means
adding a class and registering it -- no change to the simulator, the ranker or the
engine.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Iterable

from feasibility.floors import FloorPolicy
from feasibility.models import CreditorRules


@dataclass(frozen=True)
class ShapeContext:
    """Everything a shape needs to propose vectors for one payment count."""

    total_cents: int
    count: int
    rules: CreditorRules
    floors: FloorPolicy

    @property
    def floor_list(self) -> tuple[int, ...]:
        return self.floors.for_count(self.count)

    @property
    def max_levels(self) -> int:
        return max(self.rules.max_segments, 1)


class PaymentShape(ABC):
    """Strategy: one way of splitting the offer total across ``count`` payments."""

    #: Reported back to the caller as ``pay_shape_used``.
    name: str = ""

    @abstractmethod
    def applies_to(self, rules: CreditorRules) -> bool:
        """Whether this creditor's flags permit this shape at all."""

    @abstractmethod
    def build(self, context: ShapeContext) -> Iterable[tuple[int, ...]]:
        """Candidate vectors. May yield nothing when the shape cannot fit."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} {self.name}>"


def even_vector(total: int, count: int) -> tuple[int, ...]:
    """As equal as possible, remainder cents onto the latest payments.

    Shared by the even shape and offered as a always-legal fallback by the
    staircase, so it lives here rather than in either one.
    """
    base, remainder = divmod(total, count)
    return (base,) * (count - remainder) + (base + 1,) * remainder
