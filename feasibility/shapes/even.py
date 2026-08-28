"""Equal payments, required when the creditor sets ``even_pays``."""

from __future__ import annotations

from typing import Iterable

from feasibility.models import CreditorRules
from feasibility.shapes.base import PaymentShape, ShapeContext, even_vector


class EvenShape(PaymentShape):
    """Every payment equal, with the remainder cents on the latest payments.

    ``max_segments`` deliberately does not apply. Section 4 of the spec says the
    cap is ignored when ``even_pays`` is set, and case1 is the proof: it caps
    segments at 1, but 50000 across six payments needs two levels (8333 and 8334),
    so honouring the cap would make the creditor's own required shape impossible.
    """

    name = "even"

    def applies_to(self, rules: CreditorRules) -> bool:
        return rules.even_pays

    def build(self, context: ShapeContext) -> Iterable[tuple[int, ...]]:
        yield even_vector(context.total_cents, context.count)
