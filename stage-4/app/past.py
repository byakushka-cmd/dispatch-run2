"""Reading the past (stage 2): `GET /orders/{order_id}?as_of=` and `GET /summary?as_of=`.

The day as it stood at `as_of` is worked out from what the service keeps anyway. An order is
placed once; its `placed_at`, `picked_up_at`, `delivered_at` and `cancelled_at` never change
once set, and its ledger entry (the price split) is fixed when it is delivered. Since stage 4
an order may go back to `placed` (its courier went offline) and be dispatched again, to
another courier: its `assignments` keeps every `[at, courier_id]` dispatch and every
`[at, None]` return, in the order they happened, and the last entry at or before `as_of`
gives `courier_id` and `dispatched_at` then. So whatever an order or the summary showed at
any earlier second follows from those fields: no other event log is kept.

Readings of the text (also in RUN.md):
- `as_of` is ASCII decimal digits only (leading zeros allowed, as for `limit`), from 0 to
  the highest accepted `at`, and given once; anything else, including an empty or repeated
  `as_of`, is `422 validation_failed`.
- "At or before `as_of`" includes what happened at the `as_of` second itself; of several
  changes in one second, the last one made counts.
- Stage 4: an order cancelled by `as_of` is `cancelled`, with value 0; one cancelled later
  shows `cancelled_at` null and is valued as it stood then.
"""
from __future__ import annotations

from .errors import invalid, not_found
from .model import CANCELLED, DELIVERED, DISPATCHED, LATE, PICKED_UP, PLACED, order_value

MAX_DIGITS = 20        # far above any `at` the service accepts; bounds int() on hostile input


def parse_as_of(state, values: list) -> int:
    """The `as_of` second the query asks for; 422 unless it is one integer in 0..state.at."""
    if len(values) != 1:
        raise invalid("as_of must be given once")
    raw = values[0]
    if not raw or len(raw) > MAX_DIGITS or any(c not in "0123456789" for c in raw):
        raise invalid("as_of must be an integer from 0 to the highest accepted at")
    as_of = int(raw)
    if as_of > state.at:
        raise invalid("as_of must be an integer from 0 to the highest accepted at")
    return as_of


def _seen(when, as_of: int):
    """A recorded time if it happened by `as_of`, else None."""
    return when if when is not None and when <= as_of else None


def order_at(order, as_of: int) -> dict:
    """The order object of §6 as it stood at `as_of` (the order was placed by then)."""
    then = None
    for entry in order.assignments:      # in the order they happened
        if entry[0] > as_of:
            break
        then = entry
    courier_id = then[1] if then is not None else None
    dispatched = then[0] if courier_id is not None else None
    picked = _seen(order.picked_up_at, as_of)
    second = _seen(order.second_picked_up_at, as_of)
    delivered = _seen(order.delivered_at, as_of)
    cancelled = _seen(order.cancelled_at, as_of)
    # stage 4: an order from two restaurants is picked up once both pickups were made
    both = picked is not None and (order.second_restaurant_id is None or second is not None)
    status = CANCELLED if cancelled is not None else DELIVERED if delivered is not None \
        else PICKED_UP if both else DISPATCHED if courier_id is not None else PLACED
    record = order.public()
    record.update(status=status, courier_id=courier_id, dispatched_at=dispatched,
                  picked_up_at=picked, second_picked_up_at=second, delivered_at=delivered,
                  cancelled_at=cancelled, eta=None)   # stage 3: no estimate in a read of the past
    return record


def order_as_of(state, order, values: list) -> dict:
    """`GET /orders/{id}?as_of=`: called after the caller and the path id are checked."""
    as_of = parse_as_of(state, values)
    if order.placed_at > as_of:
        raise not_found("no such order at that time")
    return order_at(order, as_of)


def summary_at(state, as_of: int) -> dict:
    """The summary of §9 as it stood at `as_of`."""
    accepted = delivered = value = cancelled = 0
    for order in state.orders.values():
        if order.placed_at > as_of:
            continue
        accepted += 1
        if order.cancelled_at is not None and order.cancelled_at <= as_of:
            cancelled += 1      # value 0
        elif order.delivered_at is not None and order.delivered_at <= as_of:
            delivered += 1
            value += order_value(order.price, order.promised_by, order.delivered_at)
        elif as_of > order.promised_by + LATE:
            value += order_value(order.price, order.promised_by, None)
    totals = [0, 0, 0]
    for entry in state.ledger:
        if state.orders[entry["order_id"]].delivered_at <= as_of:
            totals[0] += entry["restaurant"] + entry.get("second_restaurant", 0)
            totals[1] += entry["courier"]
            totals[2] += entry["platform"]
    return {"at": as_of, "accepted": accepted, "delivered": delivered, "value": value,
            "restaurant_total": totals[0], "courier_total": totals[1],
            "platform_total": totals[2], "cancelled": cancelled}


def summary_as_of(state, values: list) -> dict:
    """`GET /summary?as_of=`."""
    return summary_at(state, parse_as_of(state, values))
