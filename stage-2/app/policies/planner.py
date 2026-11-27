"""The default dispatch policy: §12's courier queues, planned with courier time in mind.

Like the starting policy of spec §12 this keeps a queue of waiting orders per courier and
values a queue by carrying its orders in turn from when and where the courier is next free,
each worth what §9 gives for the time it would arrive. A queue is impossible, as in §12, if
an order in it would be dispatched after its `promised_by` or arrive more than 1,800 s late.
It differs from §12 in four ways, each about using courier time well:

1. Placement. An order goes where it raises a queue's value most net of the courier time it
   adds (`TIME_VALUE` per second of queue end), so it goes to a courier who can take it
   with little travel and waiting, not to the lowest-numbered courier who can still make it.
2. Admission. Courier time is priced by how booked the fleet is: with share `f` of couriers
   booked past the next `HORIZON` seconds, a second costs `PRICE * f**3`. An order whose
   value rise does not cover the time it takes is refused, so a busy fleet keeps its time
   for orders worth it. An idle courier with nothing queued has no other use for its time,
   so an order it takes is never refused on price. As in §12, an order is also refused
   unless it raises a queue's value by at least three quarters of its price.
3. Late binding. An idle courier is dispatched only when leaving at the next tick would be
   too late to be at the restaurant by `ready_at`; until then it stays free for an order
   that comes up meanwhile. Ticks arrive every 60 s (§8), so this costs no lateness.
4. Re-planning. When a courier is idle with an empty queue, orders queued behind busy
   couriers move to it if that is worth more, or as much and the order arrives sooner.

Everything the policy keeps is in `state.plan["queues"]` (courier id -> order ids, only
non-empty queues), so it is journaled, restored after a restart and exported.
"""
from __future__ import annotations

from ..model import IDLE, LATE, TO_PICKUP, order_value, travel

SHARE = 3 / 4          # §12: least value rise, as a share of price, to accept an order
TIME_VALUE = 1         # value of one second of courier time, when placing an order
PRICE = 8              # value of a second of courier time when every courier is booked
HORIZON = 900          # a courier is booked if its queue ends later than this from now
TICK = 60              # §8: ticks arrive every 60 seconds


def next_free(state, courier) -> tuple[int, int, int]:
    """When and where `courier` will next be free: `(at, x, y)`, never before now."""
    if courier.status == IDLE or courier.order_id is None:
        return state.at, courier.x, courier.y
    order = state.orders[courier.order_id]
    place = state.restaurants[order.restaurant_id]
    if courier.status == TO_PICKUP:
        reach = order.dispatched_at + travel(courier.x, courier.y, place.x, place.y)
        free = max(reach, order.ready_at) + travel(place.x, place.y, order.dx, order.dy)
    else:
        free = order.picked_up_at + travel(place.x, place.y, order.dx, order.dy)
    return max(free, state.at), order.dx, order.dy


def carry(state, start, orders, strict=True):
    """`(value, end)` of carrying `orders` in turn from `start`; None when `strict` and one
    would be dispatched after its promised_by or arrive more than 1800 s late."""
    at, x, y = start
    total = 0
    for order in orders:
        if strict and at > order.promised_by:
            return None
        place = state.restaurants[order.restaurant_id]
        pickup = max(at + travel(x, y, place.x, place.y), order.ready_at)
        delivered = pickup + travel(place.x, place.y, order.dx, order.dy)
        if strict and delivered - order.promised_by > LATE:
            return None
        total += order_value(order.price, order.promised_by, delivered)
        at, x, y = delivered, order.dx, order.dy
    return total, at


class Policy:
    """Holds nothing outside `state.plan`; deterministic."""

    name = "planner"

    def _queues(self, state) -> dict:
        """Every courier's queue, holding only orders still waiting (the core may have
        dispatched one itself). The plan is read tolerantly: it may come from an import or
        from another policy, so a waiting order no queue holds is placed again."""
        stored = state.plan.get("queues")
        stored = stored if isinstance(stored, dict) else {}
        queues, held = {}, set()
        for courier_id in sorted(state.couriers):
            queue = stored.get(courier_id)
            queues[courier_id] = []
            for order_id in queue if isinstance(queue, list) else ():
                if isinstance(order_id, str) and order_id in state.waiting \
                        and order_id not in held:
                    held.add(order_id)
                    queues[courier_id].append(order_id)
        for order_id in state.waiting:
            if order_id not in held and queues:
                order = state.orders[order_id]
                best = self._place(state, queues, order)[0]
                if best is None:    # no queue can take it in time: whoever is free first
                    courier_id = min(queues, key=lambda c: (carry(
                        state, next_free(state, state.couriers[c]),
                        [state.orders[o] for o in queues[c]] + [order], strict=False)[1], c))
                    queues[courier_id].append(order_id)
                else:
                    queues[best[3]].insert(best[4], order_id)
        return queues

    @staticmethod
    def _store(state, queues) -> None:
        state.plan["queues"] = {c: q for c, q in queues.items() if q}

    @staticmethod
    def _place(state, queues, order):
        """The best place for `order`, `(score, rise, added seconds, courier_id, position)`
        or None, and how many couriers are booked past the horizon."""
        best = None
        booked = 0
        for courier_id, queue in queues.items():
            queued = [state.orders[o] for o in queue]
            start = next_free(state, state.couriers[courier_id])
            before, end = carry(state, start, queued, strict=False)
            booked += end > state.at + HORIZON
            for position in range(len(queued) + 1):
                after = carry(state, start, queued[:position] + [order] + queued[position:])
                if after is None or after[0] - before < SHARE * order.price:
                    continue
                rise, added = after[0] - before, after[1] - end
                score = rise - TIME_VALUE * added
                if best is None or score > best[0]:
                    best = (score, rise, added, courier_id, position)
        return best, booked

    def admit(self, state, order) -> bool:
        queues = self._queues(state)
        best, booked = self._place(state, queues, order)
        if best is None:
            return False
        _, rise, added, courier_id, position = best
        unused = not queues[courier_id] and state.couriers[courier_id].status == IDLE
        if not unused and rise < PRICE * (booked / len(queues)) ** 3 * added:
            return False
        queues[courier_id].insert(position, order.order_id)
        self._store(state, queues)
        return True

    def decide(self, state) -> tuple[list, dict]:
        queues = self._queues(state)
        self._replan(state, queues)
        dispatches = []
        for courier_id, queue in queues.items():
            courier = state.couriers[courier_id]
            if courier.status != IDLE or not queue:
                continue
            order = state.orders[queue[0]]
            place = state.restaurants[order.restaurant_id]
            leave = order.ready_at - travel(courier.x, courier.y, place.x, place.y)
            if state.at + TICK < leave:
                continue        # still free to take something sooner, at no cost
            dispatches.append((courier_id, queue.pop(0)))
        self._store(state, queues)
        return dispatches, {}

    @staticmethod
    def _replan(state, queues) -> None:
        """Move orders queued behind busy couriers to idle couriers with empty queues, when
        that is worth more, or as much and the order arrives sooner."""
        idle = [c for c, q in queues.items() if not q and state.couriers[c].status == IDLE]
        for courier_id, queue in queues.items():
            if not idle:
                return
            if not queue:
                continue
            start = next_free(state, state.couriers[courier_id])
            for order_id in list(queue):
                if not idle:
                    return
                orders = [state.orders[o] for o in queue]
                place = queue.index(order_id)
                kept = carry(state, start, orders, strict=False)[0]
                arrives = carry(state, start, orders[:place + 1], strict=False)[1]
                rest = carry(state, start, orders[:place] + orders[place + 1:], strict=False)[0]
                choice = None   # ((gain, -arrival), courier_id)
                for other in idle:
                    got = carry(state, next_free(state, state.couriers[other]),
                                [orders[place]])
                    if got is not None:
                        key = (rest + got[0] - kept, -got[1])
                        if choice is None or key > choice[0]:
                            choice = (key, other)
                if choice is not None and (choice[0][0] > 0 or
                                           (choice[0][0] == 0 and -choice[0][1] < arrives)):
                    queue.remove(order_id)
                    queues[choice[1]].append(order_id)
                    idle.remove(choice[1])
