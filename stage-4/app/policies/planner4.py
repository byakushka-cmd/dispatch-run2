"""The default dispatch policy of stage 4: planner3's plans over the stage-4 machinery.

This is `planner3.py`, the stage-3 default, planned with the plans of the stage-4 starting
policy (`baseline4.py`):
- an order from two restaurants is planned with its three stops, its pickups tried next to
  each other in either order, and it counts once against the capacity;
- the plans are reconciled with the state as baseline4 reconciles them: a cancelled order
  leaves its plan, an offline courier's plan keeps only the orders it holds, and after an
  undo the plan starts with the stop taken back;
- no order is planned for an offline courier, and an offline courier is no one's capacity
  when admission prices how booked the fleet is;
- the orders the core gives back (offline, undo) are placed again at once, where they fit
  best, else after the plan that ends first.

As in planner3, it binds late, re-plans plans that deliver late, prices admission by how
booked the fleet is, re-places orphans and lets unused couriers pull. Everything it keeps is
in `state.plan` (`plans` and `replanned_at`, as in planner3), so a stage-3 export's plan
state is planner4's own. Measurements are in RUN.md ("The stage-4 default policy").
"""
from __future__ import annotations

from ..model import DROPOFF, blocks, stop_place
from .baseline2 import LATE, Impossible
from .baseline4 import PICKUPS, Policy as Starting
from .baseline4 import Timeline, needed, new_stops, plan_stops
from .baseline4 import start as starting

SHARE = 0.25           # least value rise, as a share of price, to accept an order
PRICE = 8.0            # value of a second of courier trips when every courier is booked
HORIZON = 1800         # a courier is booked if its plan ends later than this from now
TICK = 60              # §8: ticks arrive every 60 seconds
EVERY = 60             # re-plan at most once per this many seconds of the day
BUDGET = 50            # orders tried per re-plan
GAIN = 100             # least gain in planned value (agorot) to move an order
PULL = 1.0             # value of a second saved on a booked plan, when an unused courier pulls


class Line(Timeline):
    """baseline4's timeline that also keeps `busy`: the start plus every trip (planner3)."""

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
    """baseline4's timeline before a plan's first stop, with `busy` from then."""
    line = starting(state, courier, strict)
    other = Line.__new__(Line)
    other.at, other.x, other.y, other.aboard = line.at, line.x, line.y, line.aboard
    other.value, other.capacity = line.value, line.capacity
    other.fixed, other.strict = line.fixed, line.strict
    other.rate, other.end, other.busy = line.rate, line.end, line.at
    return other


def run(line: Timeline, stops):
    """`(value, end)` of making `stops` in turn from `line`, None if impossible."""
    line = line.copy()
    try:
        for item in stops:
            line.make(item)
    except Impossible:
        return None
    return line.value, line.busy


def best_place(line: Timeline, stops, pickups, dropoff, first: int):  # pylint: disable=too-many-branches
    """`(value, end, i, j)` of the most valuable possible insertion of the `pickups`, one
    after the other at i, and `dropoff` at j after them, earliest positions first on a tie,
    or None (planner3's search, with baseline4's block of pickups)."""
    width = len(pickups)
    prefix = []
    for item in stops:
        prefix.append(line.copy())
        try:
            line.make(item)
        except Impossible:
            break
    else:
        prefix.append(line.copy())
    lead = pickups[0]
    best = None
    for i in range(first, len(prefix)):
        if prefix[i].at > lead.promised_by or (
                prefix[i].end is not None and prefix[i].at >= prefix[i].end):
            break
        after = prefix[i].copy()
        try:
            for item in pickups:
                after.make(item)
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
                    best = (trial.value, trial.busy, i, k + width)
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


def best_way(line: Timeline, stops, order, state, first: int):
    """`(value, end, i, j, actions)`: the best of `best_place` over the ways to try `order`
    (its pickups in either order), the first way on a tie."""
    best = None
    for pickups, dropoff in new_stops(state, order):
        found = best_place(line.copy(), stops, pickups, dropoff, first)
        if found is not None and (best is None or found[0] > best[0]):
            best = (*found, [p.action for p in pickups])
    return best


class Policy(Starting):
    """Holds nothing outside `state.plan`; deterministic."""

    name = "planner4"

    # -- helpers ----------------------------------------------------------------------------
    @staticmethod
    def _stops(state, plan):
        return plan_stops(state, plan)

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
        """The best place for `order` over every plan of a courier not offline but `skip`'s:
        `(rise, added, courier_id, i, j, actions)` or None."""
        best = None
        for courier_id, (stops, before_value, before_end) in now.items():
            courier = state.couriers[courier_id]
            if courier_id == skip or courier.offline:
                continue
            found = best_way(start(state, courier, strict=True), stops, order, state,
                             self._first(courier))
            if found is None:
                continue
            rise = found[0] - before_value
            if best is None or rise > best[0]:
                best = (rise, found[1] - before_end, courier_id, found[2], found[3], found[4])
        return best

    @staticmethod
    def _insert(plans, order_id, courier_id, i, j, actions) -> None:  # pylint: disable=too-many-arguments
        plan = plans[courier_id]
        for offset, action in enumerate(actions):
            plan.insert(i + offset, [order_id, action])
        plan.insert(j, [order_id, DROPOFF])

    def _orphans(self, state, plans) -> None:
        """Place every waiting order no plan holds: where it fits best, else after the plan
        of a courier not offline that ends first."""
        planned = {i for plan in plans.values() for i, _ in plan}
        for order_id in state.waiting:
            if order_id in planned:
                continue
            now = self._now(state, plans)
            order = state.orders[order_id]
            best = self._search(state, now, order)
            if best is not None:
                self._insert(plans, order_id, *best[2:])
            else:
                live = [c for c in now if not state.couriers[c].offline]
                if not live:
                    continue
                courier_id = min(live, key=lambda c: (now[c][2], c))
                plans[courier_id] += [[order_id, a] for a in needed(order)]
            planned.add(order_id)

    def _reconciled(self, state) -> dict:
        plans = self._plans(state)
        self._orphans(state, plans)
        return plans

    def _place(self, state, plans, order) -> bool:
        """An order the core gave back: where it fits best, if anywhere (else it is an
        orphan, placed after the plan that ends first)."""
        best = self._search(state, self._now(state, plans), order)
        if best is None:
            return False
        self._insert(plans, order.order_id, *best[2:])
        return True

    # -- placing an order -------------------------------------------------------------------
    @staticmethod
    def _booked(state, now) -> float:
        """The share of couriers working in the next HORIZON seconds (not offline) whose
        plans run past them."""
        working = [end for courier_id, (_, _, end) in now.items()
                   if not (courier := state.couriers[courier_id]).offline
                   and ((shift := courier.shift) is None
                        or (shift["start"] < state.at + HORIZON and shift["end"] > state.at))]
        if not working:
            return 1.0
        return sum(end > state.at + HORIZON for end in working) / len(working)

    def admit(self, state, order) -> bool:
        plans = self._reconciled(state)
        now = self._now(state, plans)
        best = self._search(state, now, order)
        if best is None:
            return False
        rise, added, courier_id = best[:3]
        booked = self._booked(state, now)
        unused = not plans[courier_id] and not state.couriers[courier_id].order_ids
        if rise < SHARE * order.price:
            return False
        if not unused and rise < PRICE * booked ** 3 * added:
            return False
        self._insert(plans, order.order_id, *best[2:])
        return True

    # -- re-planning ------------------------------------------------------------------------
    def _free(self, state, plans, courier_id) -> list:
        """The planned, undispatched orders of a plan, in plan order."""
        held = set(state.couriers[courier_id].order_ids)
        return list(dict.fromkeys(i for i, a in plans[courier_id]
                                  if a in PICKUPS and i not in held))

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
            found += [(-late, courier_id, order_id)
                      for order_id in self._free(state, plans, courier_id)]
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
        """Each unused courier (idle, empty plan, not offline) takes at most one undispatched
        order off a booked plan, when the planned value does not fall and the value plus
        `PULL` per second the booked plan's end comes nearer gains at least `GAIN`."""
        unused = [c for c in sorted(plans) if not plans[c] and not state.couriers[c].order_ids
                  and not state.couriers[c].offline]
        if not unused:
            return
        now = self._now(state, plans)
        for donor in sorted(plans):
            if not unused:
                return
            _, value, end = now[donor]
            if end <= state.at + HORIZON:
                continue
            for order_id in self._free(state, plans, donor):
                kept = [s for s in plans[donor] if s[0] != order_id]
                got = run(start(state, state.couriers[donor], strict=False),
                          self._stops(state, kept))
                order = state.orders[order_id]
                best = None
                for courier_id in unused:
                    found = best_way(start(state, state.couriers[courier_id], strict=True), [],
                                     order, state, 0)
                    if found is not None and (best is None or found[0] > best[0]):
                        best = (found[0], courier_id, found[4])
                if best is None:
                    continue
                gain = got[0] + best[0] - value
                if gain >= 0 and gain + PULL * (end - got[1]) >= GAIN:
                    plans[donor] = kept
                    plans[best[1]] += [[order_id, a] for a in best[2]] + [[order_id, DROPOFF]]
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
            if free and plan and plan[0][1] in PICKUPS and plan[0][0] not in held \
                    and len(held) < courier.capacity and state.available(courier):
                order = state.orders[plan[0][0]]
                x, y, ready = stop_place(state, order, plan[0][1])
                later = state.at + TICK
                reach = state.rate(later) * blocks(courier.x, courier.y, x, y)
                closing = courier.shift is not None and later >= courier.shift["end"]
                if held or closing or later + reach > ready:
                    dispatches.append((courier_id, order.order_id))
                    held.add(order.order_id)
            route = [(i, a) for i, a in plan if i in held]
            if route != [(s["order_id"], s["action"]) for s in courier.route]:
                routes[courier_id] = route
        return dispatches, routes
