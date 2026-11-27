"""The default dispatch policy of stage 2: the starting policy's plans of stops, kept open
longer and priced by how busy the fleet is.

Like the stage-2 starting policy (`baseline2.py`) this keeps a plan of stops per courier,
values a plan by making its stops in turn, calls a plan impossible on the same three rules
(capacity, leaving for a pickup after `promised_by`, arriving more than 1800 s late), and
puts a new order where a plan's value rises most (lowest `courier_id`, then the earliest
pickup and dropoff positions, on a tie). It differs in five ways:

1. Late binding. A planned order is dispatched only when the courier must leave for its
   pickup now: it is the first stop of the plan of a courier that is not on its way (one
   that is idle, or has just reported a stop and leaves at once), and an idle courier
   leaving at the next tick would reach the restaurant after `ready_at`. A courier on its
   way cannot change its next stop anyway, and it reports that stop before it leaves for
   another, so nothing is lost by waiting; until then the order stays free to move.
2. Re-planning. Once per `EVERY` seconds, up to `BUDGET` planned, undispatched orders of
   plans that deliver some order late (latest first) are moved to the place in another
   plan that raises the day's planned value most, when that gains at least `GAIN`.
3. Admission. An order is accepted if its best place raises a plan's value by at least
   `SHARE` of its price (the starting policy asks three quarters), and the rise also covers
   the courier time it adds, priced by how booked the fleet is: with share `f` of couriers
   whose plans run past the next `HORIZON` seconds, a second costs `PRICE * f**3`. An idle
   courier with an empty plan has no other use for its time, so an order it takes is never
   refused on price.
4. Orphans. A waiting order no plan holds (after an upgrade import, whose plan is empty) is
   placed again, where it fits best, else after the plan that ends first.
5. Pulling. A courier that is idle with an empty plan takes an undispatched order off a
   plan that runs past `HORIZON`, when the planned value does not fall: it frees the busy
   courier's time for the orders still to come, worth `PULL` per second its plan ends
   sooner.

Everything the policy keeps is in `state.plan` (`plans`, as in the starting policy, and
`replanned_at`), so it is journaled, restored after a restart and exported.
"""
from __future__ import annotations

from ..model import DROPOFF, PICKUP, travel
from .baseline2 import LATE, Impossible, Stop, Timeline, start
from .baseline2 import Policy as Starting

SHARE = 0.25           # least value rise, as a share of price, to accept an order
PRICE = 12.0           # value of a second of courier time when every courier is booked
HORIZON = 1800         # a courier is booked if its plan ends later than this from now
TICK = 60              # §8: ticks arrive every 60 seconds
EVERY = 60             # re-plan at most once per this many seconds of the day
BUDGET = 50            # orders tried per re-plan
GAIN = 100             # least gain in planned value (agorot) to move an order
PULL = 1.0             # value of a second saved on a booked plan, when an unused courier pulls


def run(line: Timeline, stops):
    """`(value, end)` of making `stops` in turn from `line`, None if impossible."""
    line = line.copy()
    try:
        for item in stops:
            line.make(item)
    except Impossible:
        return None
    return line.value, line.at


def best_place(line: Timeline, stops, pickup: Stop, dropoff: Stop, first: int):
    """`(value, end, i, j)` of the most valuable possible insertion of `pickup` at i and
    `dropoff` at j > i, earliest positions first on a tie, or None. As in the starting
    policy, a position is skipped only when every later one is impossible too."""
    prefix = []
    try:
        for item in stops:
            prefix.append(line.copy())
            line.make(item)
        prefix.append(line.copy())
    except Impossible:
        return None
    best = None
    for i in range(first, len(prefix)):
        if prefix[i].at > pickup.promised_by:
            break
        after = prefix[i].copy()
        try:
            after.make(pickup)
        except Impossible:
            continue
        middle = after
        for k in range(i, len(stops) + 1):
            trial = middle.copy()
            try:
                trial.make(dropoff)
                for item in stops[k:]:
                    trial.make(item)
                if best is None or trial.value > best[0]:
                    best = (trial.value, trial.at, i, k + 1)
            except Impossible:
                pass
            if k == len(stops):
                break
            try:
                middle.make(stops[k])
            except Impossible:
                break
            if middle.at - dropoff.promised_by > LATE:
                break
    return best


class Policy(Starting):
    """Holds nothing outside `state.plan`; deterministic."""

    name = "planner2"

    # -- helpers ----------------------------------------------------------------------------
    @staticmethod
    def _stops(state, plan):
        return [Stop(state, state.orders[i], a) for i, a in plan]

    @staticmethod
    def _first(courier) -> int:
        return 1 if courier.on_way and courier.route else 0

    def _now(self, state, plans) -> dict:
        """Each plan's stops, value and end as it stands."""
        now = {}
        for courier_id in sorted(plans):
            stops = self._stops(state, plans[courier_id])
            value, end = run(start(state, state.couriers[courier_id], strict=False), stops)
            now[courier_id] = (stops, value, end)
        return now

    def _search(self, state, now, order, skip=None):
        """The best place for `order` over every plan but `skip`'s: `(rise, added,
        courier_id, i, j)` or None."""
        pickup, dropoff = Stop(state, order, PICKUP), Stop(state, order, DROPOFF)
        best = None
        for courier_id, (stops, before_value, before_end) in now.items():
            if courier_id == skip:
                continue
            courier = state.couriers[courier_id]
            found = best_place(start(state, courier, strict=True), stops, pickup, dropoff,
                               self._first(courier))
            if found is None:
                continue
            rise = found[0] - before_value
            if best is None or rise > best[0]:
                best = (rise, found[1] - before_end, courier_id, found[2], found[3])
        return best

    @staticmethod
    def _insert(plans, order_id, courier_id, i, j) -> None:
        plan = plans[courier_id]
        plan.insert(i, [order_id, PICKUP])
        plan.insert(j, [order_id, DROPOFF])

    def _orphans(self, state, plans) -> None:
        """Place every waiting order no plan holds: where it fits best, else after the
        plan that ends first."""
        planned = {i for plan in plans.values() for i, a in plan if a == PICKUP}
        for order_id in state.waiting:
            if order_id in planned or not plans:
                continue
            now = self._now(state, plans)
            best = self._search(state, now, state.orders[order_id])
            if best is None:
                courier_id = min(now, key=lambda c: (now[c][2], c))
                plans[courier_id] += [[order_id, PICKUP], [order_id, DROPOFF]]
            else:
                self._insert(plans, order_id, *best[2:])
            planned.add(order_id)

    def _reconciled(self, state) -> dict:
        plans = self._plans(state)
        self._orphans(state, plans)
        return plans

    # -- placing an order -------------------------------------------------------------------
    def admit(self, state, order) -> bool:
        plans = self._reconciled(state)
        now = self._now(state, plans)
        best = self._search(state, now, order)
        if best is None:
            return False
        rise, added, courier_id, i, j = best
        booked = sum(end > state.at + HORIZON for _, _, end in now.values()) / len(now)
        unused = not plans[courier_id] and not state.couriers[courier_id].order_ids
        if rise < SHARE * order.price:
            return False
        if not unused and rise < PRICE * booked ** 3 * added:
            return False
        self._insert(plans, order.order_id, courier_id, i, j)
        return True

    # -- re-planning ------------------------------------------------------------------------
    def _late(self, state, plans) -> list:
        """`(order_id, courier_id)` of up to BUDGET planned, undispatched orders of plans
        that deliver some order late, the latest plans first."""
        found = []
        for courier_id in sorted(plans):
            line = start(state, state.couriers[courier_id], strict=False)
            late = 0
            for item in self._stops(state, plans[courier_id]):
                line.make(item)
                if not item.pickup:
                    late = max(late, line.at - item.promised_by)
            if late <= 0:
                continue
            held = set(state.couriers[courier_id].order_ids)
            found += [(-late, courier_id, order_id) for order_id, action in plans[courier_id]
                      if action == PICKUP and order_id not in held]
        return [(order_id, courier_id) for _, courier_id, order_id in sorted(found)[:BUDGET]]

    def _replan(self, state, plans) -> None:
        last = state.plan.get("replanned_at")
        if isinstance(last, int) and not isinstance(last, bool) and state.at < last + EVERY:
            return
        state.plan["replanned_at"] = state.at
        now = self._now(state, plans)
        for order_id, donor in self._late(state, plans):
            kept = [s for s in plans[donor] if s[0] != order_id]
            rest = run(start(state, state.couriers[donor], strict=False),
                       self._stops(state, kept))[0]
            best = self._search(state, now, state.orders[order_id], skip=donor)
            if best is None or rest - now[donor][1] + best[0] < GAIN:
                continue
            plans[donor] = kept
            self._insert(plans, order_id, *best[2:])
            for courier_id in (donor, best[2]):
                stops = self._stops(state, plans[courier_id])
                now[courier_id] = (stops, *run(start(state, state.couriers[courier_id],
                                                     strict=False), stops))

    def _pull(self, state, plans) -> None:
        """Each unused courier (idle, empty plan) takes at most one undispatched order off a
        booked plan, when the planned value does not fall and the value plus `PULL` per
        second the booked plan's end comes nearer gains at least `GAIN`."""
        unused = [c for c in sorted(plans) if not plans[c] and not state.couriers[c].order_ids]
        if not unused:
            return
        now = self._now(state, plans)
        for donor in sorted(plans):
            if not unused:
                return
            stops, value, end = now[donor]
            if end <= state.at + HORIZON:
                continue
            held = set(state.couriers[donor].order_ids)
            for order_id in [i for i, a in plans[donor] if a == PICKUP and i not in held]:
                kept = [s for s in plans[donor] if s[0] != order_id]
                got = run(start(state, state.couriers[donor], strict=False),
                          self._stops(state, kept))
                order = state.orders[order_id]
                pickup, dropoff = Stop(state, order, PICKUP), Stop(state, order, DROPOFF)
                best = None
                for courier_id in unused:
                    other = state.couriers[courier_id]
                    found = best_place(start(state, other, strict=True), [], pickup, dropoff, 0)
                    if found is not None and (best is None or found[0] > best[0]):
                        best = (found[0], courier_id)
                if best is None:
                    continue
                gain = got[0] + best[0] - value
                if gain >= 0 and gain + PULL * (end - got[1]) >= GAIN:
                    plans[donor] = kept
                    plans[best[1]] += [[order_id, PICKUP], [order_id, DROPOFF]]
                    unused.remove(best[1])
                    break

    # -- every request ----------------------------------------------------------------------
    def decide(self, state) -> tuple[list, dict]:
        plans = self._reconciled(state)
        self._replan(state, plans)
        self._pull(state, plans)
        dispatches, routes = [], {}
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            plan = plans[courier_id]
            held = set(courier.order_ids)
            free = not (courier.on_way and courier.route)
            if free and plan and plan[0][1] == PICKUP and plan[0][0] not in held \
                    and len(held) < courier.capacity:
                order = state.orders[plan[0][0]]
                place = state.restaurants[order.restaurant_id]
                reach = travel(courier.x, courier.y, place.x, place.y)
                if held or state.at + TICK + reach > order.ready_at:
                    dispatches.append((courier_id, order.order_id))
                    held.add(order.order_id)
            route = [(i, a) for i, a in plan if i in held]
            if route != [(s["order_id"], s["action"]) for s in courier.route]:
                routes[courier_id] = route
        return dispatches, routes
