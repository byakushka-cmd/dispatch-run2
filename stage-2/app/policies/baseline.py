"""The starting policy of spec §12, built as written: the zero mark of the day's value.

> Keep a queue of orders for each courier. A courier's queue has a value: starting from when
> and where the courier will next be free, the courier carries the queued orders in turn,
> and each is worth what §9 gives for the time it would arrive. A queue is impossible if
> any order in it would be dispatched after its `promised_by` or arrive more than 1,800
> seconds late.
>
> When an order is placed, try it at every position of every courier's queue and put it
> where a queue's value rises most; on a tie, the lowest `courier_id`, then the earliest
> position. If no position raises a queue's value by at least three quarters of the
> order's `price`, refuse the order.
>
> Whenever a request is handled, each idle courier with a queue is dispatched the first
> order in it.

The queues live in `state.plan["queues"]` ({courier_id: [order_id, ...]}), so they are
persisted and exported with the rest of the state.
"""
from __future__ import annotations

LATE = 1800          # §9: lateness past which a delivery is worth -price/2
IMPOSSIBLE = None    # the value of a queue that breaks §12's impossibility rule


def travel(ax: int, ay: int, bx: int, by: int) -> int:
    """§3: 20 seconds per block."""
    return 20 * (abs(ax - bx) + abs(ay - by))


def order_value(price: int, promised_by: int, delivered_at: int) -> int:
    """§9: what an order delivered at `delivered_at` is worth."""
    late = delivered_at - promised_by
    if late <= 0:
        return price
    if late <= LATE:
        return price * (LATE - late) // LATE
    return -(price // 2)


def next_free(state, courier) -> tuple[int, int, int]:
    """When and where `courier` will next be free: `(at, x, y)`, never before now."""
    now = state.at
    if courier.status == "idle" or courier.order_id is None:
        return now, courier.x, courier.y
    order = state.orders[courier.order_id]
    place = state.restaurants[order.restaurant_id]
    if courier.status == "to_pickup":
        reach = order.dispatched_at + travel(courier.x, courier.y, place.x, place.y)
        free = max(reach, order.ready_at) + travel(place.x, place.y, order.dx, order.dy)
    else:   # to_dropoff: the courier left the restaurant at pickup
        free = order.picked_up_at + travel(place.x, place.y, order.dx, order.dy)
    return max(free, now), order.dx, order.dy


def queue_value(state, start: tuple[int, int, int], orders: list, strict: bool = True):
    """The value of carrying `orders` in turn from `start`; IMPOSSIBLE (when `strict`) if
    one would be dispatched after its promised_by or arrive more than 1800 s late."""
    at, x, y = start
    total = 0
    for order in orders:
        place = state.restaurants[order.restaurant_id]
        if strict and at > order.promised_by:
            return IMPOSSIBLE
        pickup = max(at + travel(x, y, place.x, place.y), order.ready_at)
        delivered = pickup + travel(place.x, place.y, order.dx, order.dy)
        if strict and delivered - order.promised_by > LATE:
            return IMPOSSIBLE
        total += order_value(order.price, order.promised_by, delivered)
        at, x, y = delivered, order.dx, order.dy
    return total


class Policy:
    """§12 as written. Holds nothing outside `state.plan`."""

    name = "baseline"

    @staticmethod
    def _queues(state) -> dict:
        """The queues, reconciled with the state: only waiting orders stay queued (the core
        may have dispatched one itself), and every courier has a queue."""
        queues = state.plan.setdefault("queues", {})
        for courier_id in state.couriers:
            queues.setdefault(courier_id, [])
        for courier_id in list(queues):
            if courier_id not in state.couriers:
                del queues[courier_id]
                continue
            queues[courier_id] = [o for o in queues[courier_id] if o in state.waiting]
        return queues

    def admit(self, state, order) -> bool:
        """Try `order` at every position of every queue; keep it where the value rises most,
        if that rise is at least three quarters of its price."""
        queues = self._queues(state)
        best = None     # (rise, courier_id, position)
        for courier_id in sorted(queues):
            queued = [state.orders[o] for o in queues[courier_id]]
            start = next_free(state, state.couriers[courier_id])
            before = queue_value(state, start, queued, strict=False)
            for position in range(len(queued) + 1):
                after = queue_value(state, start, queued[:position] + [order] + queued[position:])
                if after is IMPOSSIBLE:
                    continue
                rise = after - before
                if best is None or rise > best[0]:
                    best = (rise, courier_id, position)
        if best is None or 4 * best[0] < 3 * order.price:
            return False
        queues[best[1]].insert(best[2], order.order_id)
        return True

    def decide(self, state) -> list:
        """Each idle courier with a queue is dispatched the first order in it."""
        queues = self._queues(state)
        dispatches = []
        for courier_id in sorted(queues):
            courier = state.couriers[courier_id]
            if courier.status == "idle" and queues[courier_id]:
                dispatches.append((courier_id, queues[courier_id].pop(0)))
        return dispatches
