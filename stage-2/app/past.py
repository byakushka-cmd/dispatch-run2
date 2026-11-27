"""Reading the past: `GET /orders/{order_id}?as_of=` and `GET /summary?as_of=`.

Placeholder wired by S2-T0; S2-T5 implements the stage-2 "Reading the past" section here.
Until then both answer the day as it stands now, as stage 1 did.
"""
from __future__ import annotations

from .model import order_value


def order_as_of(state, order, values: list) -> dict:  # pylint: disable=unused-argument
    """The order as it stood at `as_of` (every value the query gave, in order)."""
    return order.public()


def summary_as_of(state, values: list) -> dict:  # pylint: disable=unused-argument
    """The summary as it stood at `as_of` (every value the query gave, in order)."""
    value = 0
    for order in state.orders.values():
        if order.delivered_at is not None:
            value += order_value(order.price, order.promised_by, order.delivered_at)
        elif state.at > order.promised_by + 1800:
            value += order_value(order.price, order.promised_by, None)
    totals = [0, 0, 0]
    for entry in state.ledger:
        totals[0] += entry["restaurant"]
        totals[1] += entry["courier"]
        totals[2] += entry["platform"]
    return {"at": state.at, "accepted": len(state.orders), "delivered": len(state.ledger),
            "value": value, "restaurant_total": totals[0], "courier_total": totals[1],
            "platform_total": totals[2]}
