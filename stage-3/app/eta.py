"""Delivery estimates (stage 3): an order's `eta`.

`order_eta(state, order)` is when the order will be delivered if every courier makes the
stops of its route in turn and every trip takes exactly its travel time, worked out from
the routes as they stand at the highest accepted `at` (`state.at`):

- the courier leaves for its first stop at `left_at`, from (`x`, `y`): when and where it set
  out for it (the service sets `left_at` at the end of the response that sent it there);
- it reaches a stop `state.travel(from, stop, t)` after leaving at `t`, at the rate in force
  at `t`; at a pickup it waits until the order's `ready_at`;
- every stop of the route is one it has not reported, so it is made no earlier than
  `state.at`; it leaves for the next stop as soon as it has made one.

It is None for an order that is not dispatched or picked up. Reads of the past (`as_of`)
do not call it: their `eta` is null.
"""
from __future__ import annotations

from .model import DISPATCHED, PICKED_UP, PICKUP


def courier_etas(state, courier) -> dict:
    """{order_id: the time `courier` makes that order's dropoff} along its whole route."""
    when = courier.left_at if courier.left_at is not None else state.at
    here = (courier.x, courier.y)
    made = {}
    for item in courier.route:
        order = state.orders[item["order_id"]]
        if item["action"] == PICKUP:
            place = state.restaurants[order.restaurant_id]
            where, ready = (place.x, place.y), order.ready_at
        else:
            where, ready = (order.dx, order.dy), 0
        when = max(when + state.travel(here[0], here[1], where[0], where[1], when),
                   ready, state.at)
        here = where
        if item["action"] != PICKUP:
            made[item["order_id"]] = when
    return made


def order_eta(state, order) -> int | None:
    """The order's `eta`, or None."""
    if order.status not in (DISPATCHED, PICKED_UP) or order.courier_id is None:
        return None
    courier = state.couriers.get(order.courier_id)
    if courier is None:
        return None
    return courier_etas(state, courier).get(order.order_id)


def live_order(state, order) -> dict:
    """The order object of a live read (not `as_of`): its record with its `eta`."""
    return {**order.public(), "eta": order_eta(state, order)}
