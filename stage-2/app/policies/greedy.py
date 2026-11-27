"""A simple wiring policy: accept every order; whenever couriers are idle, give the waiting
orders, most urgent first, to the idle courier nearest their restaurant."""
from __future__ import annotations

from ..model import travel


class Policy:
    """Accept everything; nearest idle courier for the most urgent waiting order."""

    def admit(self, state, order) -> bool:  # pylint: disable=unused-argument
        return True

    def decide(self, state) -> tuple[list, dict]:
        idle = state.idle_couriers()
        made = []
        waiting = sorted((state.orders[i] for i in state.waiting),
                         key=lambda o: (o.promised_by, o.order_id))
        for order in waiting:
            if not idle:
                break
            place = state.restaurants[order.restaurant_id]
            best = min(idle, key=lambda c: (travel(c.x, c.y, place.x, place.y), c.courier_id))
            idle.remove(best)
            made.append((best.courier_id, order.order_id))
        return made, {}
