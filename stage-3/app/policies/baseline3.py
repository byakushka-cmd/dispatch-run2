"""The starting policy of stage 3, built as written: the zero mark of the day's value.

> The stage-2 policy, with three changes:
>
> > Travel times in a plan use the rate in force when the courier would leave. A courier whose
> > last report was late leaves its stop no earlier than the highest accepted `at` then.
> >
> > A courier's plan starts no earlier than its shift does, and a plan is impossible if the
> > courier would leave for an order's pickup at or after the end of its shift.
> >
> > An order is not dispatched earlier than 1,800 seconds before its `ready_at`. A courier with
> > room is dispatched the planned orders that are within that time, in plan order, passing over
> > those that are not.

It is `baseline2.py` (the stage-2 policy) with exactly these changes; the plans, their
reconciliation with the state and the value of an order are baseline2's own:

1. `Timeline.make` takes each trip at `state.travel(..., t)`, `t` being when the courier
   leaves (after any wait at a pickup). The late-report sentence is the core's: after a late
   report a courier with stops left sets out at the highest accepted `at` (its `left_at`),
   and a plan of a courier on its way starts from `left_at`.
2. `start` begins a plan no earlier than the courier's shift starts, and `Timeline.make`
   makes a plan impossible if the courier would leave for a pickup at or after its shift's
   end.
3. `decide` passes over planned orders whose `ready_at` is more than 1,800 seconds away.

Because a trip's time depends on when it starts, arriving later no longer always follows
from leaving later (a slow rate may give way to a fast one). The search therefore no longer
gives up on a plan that is impossible as it stands: an insertion before the stop that
fails may move that stop's trip into a faster rate. Every other shortcut of baseline2's
search only uses that time never runs backwards along one plan, which still holds.
Readings of what the text leaves open are listed in RUN.md ("The stage-3 starting policy").
"""
from __future__ import annotations

from ..model import DROPOFF, PICKUP, blocks
from . import baseline2
from .baseline2 import LATE, Impossible, Stop

HOLD = 1800          # change 3: no dispatch earlier than this before `ready_at`


class Timeline(baseline2.Timeline):
    """baseline2's timeline, with each trip at the rate in force when it starts (change 1)
    and the shift's end closing pickups (change 2). `rate` is `state.rate`; `end` is the
    end of the courier's shift, None for a courier without one."""

    __slots__ = ("rate", "end")

    def __init__(self, at, x, y, aboard, capacity, fixed, strict, rate, end):
        super().__init__(at, x, y, aboard, capacity, fixed, strict)
        self.rate, self.end = rate, end

    def copy(self) -> "Timeline":
        other = Timeline.__new__(Timeline)
        other.at, other.x, other.y, other.aboard = self.at, self.x, self.y, self.aboard
        other.value, other.capacity = self.value, self.capacity
        other.fixed, other.strict = self.fixed, self.strict
        other.rate, other.end = self.rate, self.end
        return other

    def make(self, stop) -> None:
        """Travel to `stop`, leaving now at the rate now, and make it."""
        trip = self.rate(self.at) * blocks(self.x, self.y, stop.x, stop.y)
        if stop.pickup:
            if self.strict and not self.fixed and (
                    self.at > stop.promised_by or (self.end is not None and self.at >= self.end)):
                raise Impossible        # it would leave for the pickup too late
            self.at = max(self.at + trip, stop.ready_at)
            self.aboard += 1
            if self.strict and self.aboard > self.capacity:
                raise Impossible
        else:
            self.at += trip
            self.aboard -= 1
            if self.strict and self.at - stop.promised_by > LATE:
                raise Impossible
            self.value += baseline2.order_value(stop.price, stop.promised_by, self.at)
        self.x, self.y, self.fixed = stop.x, stop.y, False


def start(state, courier, strict: bool) -> Timeline:
    """The timeline before the plan's first stop. A courier on its way left `left_at` from
    where it is for its route's first stop; any other courier starts where it is, now or
    when its shift starts, whichever is later."""
    aboard = sum(1 for i in courier.order_ids if state.orders[i].status == "picked_up")
    on_way = bool(courier.on_way and courier.route)
    at = courier.left_at if on_way else state.at
    if not on_way and courier.shift is not None:
        at = max(at, courier.shift["start"])
    end = courier.shift["end"] if courier.shift is not None else None
    return Timeline(at, courier.x, courier.y, aboard, courier.capacity, on_way, strict,
                    state.rate, end)


class Policy(baseline2.Policy):
    """The stage-3 starting policy as written. Holds nothing outside `state.plan`."""

    name = "baseline3"

    def admit(self, state, order) -> bool:
        """Try the order's pickup and dropoff at every pair of positions in every plan;
        keep it where a plan's value rises most, if by at least 3/4 of its price."""
        plans = self._plans(state)
        new_pickup, new_dropoff = Stop(state, order, PICKUP), Stop(state, order, DROPOFF)
        best = None     # (rise, courier_id, pickup position, dropoff position)
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            stops = [Stop(state, state.orders[i], a) for i, a in plans[courier_id]]
            before = baseline2.plan_value(start(state, courier, strict=False), stops)
            found = self._best_place(start(state, courier, strict=True), stops,
                                     new_pickup, new_dropoff,
                                     1 if courier.on_way and courier.route else 0)
            if found is None:
                continue
            rise = found[0] - before
            if best is None or rise > best[0]:
                best = (rise, courier_id, found[1], found[2])
        if best is None or 4 * best[0] < 3 * order.price:
            return False
        plan = plans[best[1]]
        plan.insert(best[2], [order.order_id, PICKUP])
        plan.insert(best[3], [order.order_id, DROPOFF])
        return True

    @staticmethod
    def _best_place(line: Timeline, stops, pickup: Stop, dropoff: Stop, first: int):
        """(value, pickup position, dropoff position) of the most valuable possible
        insertion, earliest positions first on a tie, or None. Positions are indexes in
        the new plan: pickup at i, dropoff at j > i."""
        prefix = []                     # prefix[i]: the timeline before old stop i
        for item in stops:
            prefix.append(line.copy())
            try:
                line.make(item)
            except Impossible:
                break                   # only an insertion before this stop may save it
        else:
            prefix.append(line.copy())
        best = None
        for i in range(first, len(prefix)):
            if prefix[i].at > pickup.promised_by or (
                    prefix[i].end is not None and prefix[i].at >= prefix[i].end):
                break                   # leaving for the pickup later still is impossible
            after = prefix[i].copy()
            try:
                after.make(pickup)
            except Impossible:
                continue
            middle = after              # the new order on board; old stops i.. follow
            for k in range(i, len(stops) + 1):
                trial = middle.copy()
                try:
                    trial.make(dropoff)
                    for item in stops[k:]:
                        trial.make(item)
                    if best is None or trial.value > best[0]:
                        best = (trial.value, i, k + 1)
                except Impossible:
                    pass
                if k == len(stops):
                    break
                try:
                    middle.make(stops[k])
                except Impossible:
                    break               # every later dropoff carries this stop too
                if middle.at - dropoff.promised_by > LATE:
                    break               # the new order would arrive too late from here on
        return best

    def decide(self, state) -> tuple[list, dict]:
        """Each courier with room, on shift, is dispatched the planned orders whose pickups
        come first in its plan and whose `ready_at` is at most 1,800 seconds away, passing
        over the others; its route becomes the plan's stops for the orders it holds."""
        plans = self._plans(state)
        dispatches, routes = [], {}
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            room = courier.capacity - len(courier.order_ids)
            held = set(courier.order_ids)
            for order_id, action in plans[courier_id]:
                if room <= 0 or not courier.on_shift(state.at):
                    break
                if action == PICKUP and order_id not in held:
                    if state.orders[order_id].ready_at - HOLD > state.at:
                        continue        # not within 1,800 s of its ready_at: passed over
                    dispatches.append((courier_id, order_id))
                    held.add(order_id)
                    room -= 1
            route = [(i, a) for i, a in plans[courier_id] if i in held]
            if route != [(s["order_id"], s["action"]) for s in courier.route]:
                routes[courier_id] = route
        return dispatches, routes
