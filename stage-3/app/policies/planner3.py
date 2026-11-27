"""The default dispatch policy of stage 3: planner2's plans over the stage-3 timeline.

This is `planner2.py`, the stage-2 default, planned with the timeline of the stage-3
starting policy (`baseline3.py`):
- each trip takes the rate in force when it starts;
- a courier's plan starts no earlier than its shift does;
- a courier does not leave for a pickup at or after its shift ends;
- the insertion search is exact when, with traffic, leaving later can arrive earlier.

As in planner2, it binds late, re-plans plans that deliver late, prices admission by how
booked the fleet is, re-places orphans and lets unused couriers pull. Stage 3 changes
four of these:

1. Binding late. A pickup is dispatched when an idle courier leaving at the next tick, at
   the rate then, would reach the restaurant after `ready_at`, or when the next tick is at
   or after the end of the courier's shift (after it the courier could not leave for
   it). Nothing is dispatched to a courier off shift.
2. How booked the fleet is counts only couriers who work in the next `HORIZON` seconds. A
   courier whose shift is over, or starts later, is no one's capacity now.
3. A plan's end, for admission's price, for how booked a courier is and for what pulling
   saves, is its start plus its trips: when the courier would be done if it never waited
   for food. Waiting hours for a scheduled order's food is not work, and pricing it as
   work refused most scheduled orders.
4. `PRICE` is 8 (planner2: 12). Courier time is now measured in trips, without the waits.

Everything the policy keeps is in `state.plan` (`plans` and `replanned_at`, as in
planner2), so a stage-2 export's plan state is planner3's own. It is journaled, restored
after a restart and exported. Measurements are in RUN.md ("The stage-3 default policy").
"""
from __future__ import annotations

from ..model import DROPOFF, PICKUP, blocks
from .baseline2 import LATE, Impossible, Stop
from .baseline3 import Policy as Starting
from .baseline3 import Timeline
from .baseline3 import start as starting

SHARE = 0.25           # least value rise, as a share of price, to accept an order
PRICE = 8.0            # value of a second of courier trips when every courier is booked
HORIZON = 1800         # a courier is booked if its plan ends later than this from now
TICK = 60              # §8: ticks arrive every 60 seconds
EVERY = 60             # re-plan at most once per this many seconds of the day
BUDGET = 50            # orders tried per re-plan
GAIN = 100             # least gain in planned value (agorot) to move an order
PULL = 1.0             # value of a second saved on a booked plan, when an unused courier pulls


class Line(Timeline):
    """The starting policy's timeline that also keeps `busy`: when the courier would be
    done if it never waited for food, the start plus every trip. A plan's `end` below is
    its `busy`, so that waiting hours for a scheduled order's food is not counted as work
    (admission's price, how booked the fleet is, and what pulling saves)."""

    __slots__ = ("busy",)

    def copy(self) -> "Line":
        other = Line.__new__(Line)
        other.at, other.x, other.y, other.aboard = self.at, self.x, self.y, self.aboard
        other.value, other.capacity = self.value, self.capacity
        other.fixed, other.strict = self.fixed, self.strict
        other.rate, other.end, other.busy = self.rate, self.end, self.busy
        return other

    def make(self, stop) -> None:
        trip = self.rate(self.at) * blocks(self.x, self.y, stop.x, stop.y)
        super().make(stop)
        self.busy += trip


def start(state, courier, strict: bool) -> Line:
    """The starting policy's timeline before a plan's first stop, with `busy` from then."""
    line = starting(state, courier, strict)
    other = Line.__new__(Line)
    other.at, other.x, other.y, other.aboard = line.at, line.x, line.y, line.aboard
    other.value, other.capacity = line.value, line.capacity
    other.fixed, other.strict = line.fixed, line.strict
    other.rate, other.end, other.busy = line.rate, line.end, line.at
    return other


def run(line: Timeline, stops):
    """`(value, end)` of making `stops` in turn from `line`, None if impossible; `end` is
    the plan's `busy` (its start plus its trips, see `Line`)."""
    line = line.copy()
    try:
        for item in stops:
            line.make(item)
    except Impossible:
        return None
    return line.value, line.busy


def best_place(line: Timeline, stops, pickup: Stop, dropoff: Stop, first: int):
    """`(value, end, i, j)` of the most valuable possible insertion of `pickup` at i and
    `dropoff` at j > i, earliest positions first on a tie, or None. As in the starting
    policy, a plan impossible as it stands may still be saved by an insertion before the
    stop that fails, and a position is skipped only when every later one fails too."""
    prefix = []
    for item in stops:
        prefix.append(line.copy())
        try:
            line.make(item)
        except Impossible:
            break
    else:
        prefix.append(line.copy())
    best = None
    for i in range(first, len(prefix)):
        if prefix[i].at > pickup.promised_by or (
                prefix[i].end is not None and prefix[i].at >= prefix[i].end):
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
                    best = (trial.value, trial.busy, i, k + 1)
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

    name = "planner3"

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
    @staticmethod
    def _booked(state, now) -> float:
        """The share of couriers working in the next HORIZON seconds whose plans run past
        them. A courier off shift for all of that time is no one's capacity."""
        working = [end for courier_id, (_, _, end) in now.items()
                   if (shift := state.couriers[courier_id].shift) is None
                   or (shift["start"] < state.at + HORIZON and shift["end"] > state.at)]
        if not working:
            return 1.0
        return sum(end > state.at + HORIZON for end in working) / len(working)

    def admit(self, state, order) -> bool:
        plans = self._reconciled(state)
        now = self._now(state, plans)
        best = self._search(state, now, order)
        if best is None:
            return False
        rise, added, courier_id, i, j = best
        booked = self._booked(state, now)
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
                    and len(held) < courier.capacity and courier.on_shift(state.at):
                order = state.orders[plan[0][0]]
                place = state.restaurants[order.restaurant_id]
                later = state.at + TICK
                reach = state.rate(later) * blocks(courier.x, courier.y, place.x, place.y)
                closing = courier.shift is not None and later >= courier.shift["end"]
                if held or closing or later + reach > order.ready_at:
                    dispatches.append((courier_id, order.order_id))
                    held.add(order.order_id)
            route = [(i, a) for i, a in plan if i in held]
            if route != [(s["order_id"], s["action"]) for s in courier.route]:
                routes[courier_id] = route
        return dispatches, routes
