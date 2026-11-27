"""The starting policy of stage 2, built as written: the zero mark of the day's value.

> The policy of §12, with a courier's queue replaced by a plan of stops:
>
> > Keep a plan for each courier: the stops of its route, followed by a pickup and a dropoff
> > for every order planned for it and not yet dispatched. A plan's value is the sum of what
> > its orders are worth when the courier makes the stops in turn. A plan is impossible if the
> > courier would have more orders on board than its capacity at any point, if it would leave
> > for an order's pickup after the order's `promised_by`, or if an order would arrive more
> > than 1,800 seconds late.
> >
> > When an order is placed, try its pickup and its dropoff at every pair of positions in every
> > courier's plan, leaving the next stop of a courier on its way where it is. Put the order
> > where a plan's value rises most; on a tie, the lowest `courier_id`, then the earliest
> > pickup position, then the earliest dropoff position. If no place raises a plan's value
> > by at least three quarters of the order's `price`, refuse the order.
> >
> > Whenever a request is handled, each courier with room is dispatched the planned orders
> > whose pickups come first in its plan, and its route becomes the plan's stops for the orders
> > it holds.

The plans live in `state.plan["plans"]` ({courier_id: [[order_id, action], ...]}), so they
are journaled and exported with the rest of the state. Readings of what the text leaves
open are listed in RUN.md ("The stage-2 starting policy").

The search is exact, only faster than trying every pair from scratch: the timeline before
the pickup's position is computed once per plan, and a position is skipped only when every
later one is impossible too (time never runs backwards along a plan).
"""
from __future__ import annotations

from ..model import DROPOFF, PICKUP, travel

LATE = 1800          # §9: lateness past which a delivery is worth -price/2


def order_value(price: int, promised_by: int, delivered_at: int) -> int:
    """§9: what an order delivered at `delivered_at` is worth."""
    late = delivered_at - promised_by
    if late <= 0:
        return price
    if late <= LATE:
        return price * (LATE - late) // LATE
    return -(price // 2)


class Impossible(Exception):
    """A plan the text calls impossible."""


class Timeline:
    """A courier making stops in turn: when and where it is, what it carries, what its
    delivered orders are worth so far. `strict` raises Impossible on the text's rules."""

    __slots__ = ("at", "x", "y", "aboard", "value", "capacity", "fixed", "strict")

    def __init__(self, at, x, y, aboard, capacity, fixed, strict):
        self.at, self.x, self.y, self.aboard = at, x, y, aboard
        self.value, self.capacity, self.fixed, self.strict = 0, capacity, fixed, strict

    def copy(self) -> "Timeline":
        other = Timeline.__new__(Timeline)
        other.at, other.x, other.y, other.aboard = self.at, self.x, self.y, self.aboard
        other.value, other.capacity = self.value, self.capacity
        other.fixed, other.strict = self.fixed, self.strict
        return other

    def make(self, stop) -> None:
        """Travel to `stop` (a Stop) and make it."""
        if stop.pickup:
            if self.strict and self.at > stop.promised_by and not self.fixed:
                raise Impossible        # it would leave for the pickup after promised_by
            self.at = max(self.at + travel(self.x, self.y, stop.x, stop.y), stop.ready_at)
            self.aboard += 1
            if self.strict and self.aboard > self.capacity:
                raise Impossible
        else:
            self.at += travel(self.x, self.y, stop.x, stop.y)
            self.aboard -= 1
            if self.strict and self.at - stop.promised_by > LATE:
                raise Impossible
            self.value += order_value(stop.price, stop.promised_by, self.at)
        self.x, self.y, self.fixed = stop.x, stop.y, False


class Stop:  # pylint: disable=too-few-public-methods
    """One stop of a plan with what its timeline needs."""

    __slots__ = ("order_id", "action", "pickup", "x", "y", "ready_at", "promised_by", "price")

    def __init__(self, state, order, action):
        self.order_id, self.action, self.pickup = order.order_id, action, action == PICKUP
        if self.pickup:
            place = state.restaurants[order.restaurant_id]
            self.x, self.y = place.x, place.y
        else:
            self.x, self.y = order.dx, order.dy
        self.ready_at, self.promised_by, self.price = order.ready_at, order.promised_by, \
            order.price


def start(state, courier, strict: bool) -> Timeline:
    """The timeline before the plan's first stop. A courier on its way left `left_at` from
    where it is for its route's first stop; any other courier starts now, where it is."""
    aboard = sum(1 for i in courier.order_ids if state.orders[i].status == "picked_up")
    on_way = bool(courier.on_way and courier.route)
    at = courier.left_at if on_way else state.at
    return Timeline(at, courier.x, courier.y, aboard, courier.capacity, on_way, strict)


def plan_value(line: Timeline, stops) -> int | None:
    """The value of making `stops` in turn from `line`, None if impossible."""
    line = line.copy()
    try:
        for item in stops:
            line.make(item)
    except Impossible:
        return None
    return line.value


class Policy:
    """The stage-2 starting policy as written. Holds nothing outside `state.plan`."""

    name = "baseline2"

    # -- the plans, reconciled with the state ------------------------------------------
    @staticmethod
    def _plans(state) -> dict:
        """Every courier's plan as [[order_id, action], ...], reconciled with the state.
        Its stops for held orders must be exactly the route, in route order; its other
        stops are orders still waiting and planned for no other courier, pickup before
        dropoff. Whatever the core did itself (a report, its safety net) is folded in: a
        plan that no longer fits its route is rebuilt as the route followed by its planned
        orders' pickups and dropoffs, in the order they were planned."""
        plans = state.plan.setdefault("plans", {})
        for courier_id in list(plans):
            if courier_id not in state.couriers:
                del plans[courier_id]
        claimed = set()
        for courier_id in sorted(state.couriers):
            route = [[s["order_id"], s["action"]] for s in state.couriers[courier_id].route]
            routed = {tuple(s) for s in route}
            kept, planned = [], []
            for item in plans.get(courier_id) or ():
                if not (isinstance(item, list) and len(item) == 2
                        and isinstance(item[0], str)):
                    continue
                if tuple(item) in routed:
                    kept.append(item)
                elif item[0] in state.waiting and item[0] not in claimed:
                    kept.append(item)
                    planned.append(item)
            pairs = [i for i, a in planned if a == PICKUP]
            fits = [i for i in kept if tuple(i) in routed] == route and \
                len(planned) == 2 * len(pairs) == 2 * len(set(pairs)) and \
                all(planned.index([i, PICKUP]) < planned.index([i, DROPOFF]) if
                    [i, DROPOFF] in planned else False for i in pairs)
            courier = state.couriers[courier_id]
            if courier.on_way and route and kept[:1] != route[:1]:
                fits = False            # a courier on its way keeps its next stop
            if not fits:
                whole = [i for i in dict.fromkeys(i for i, _ in planned)
                         if [i, PICKUP] in planned and [i, DROPOFF] in planned]
                kept = route + [[i, a] for i in whole for a in (PICKUP, DROPOFF)]
            claimed |= {i for i, a in kept if a == PICKUP and tuple([i, a]) not in routed}
            plans[courier_id] = [list(i) for i in kept]
        return plans

    # -- placing an order -----------------------------------------------------------------
    def admit(self, state, order) -> bool:
        """Try the order's pickup and dropoff at every pair of positions in every plan;
        keep it where a plan's value rises most, if by at least 3/4 of its price."""
        plans = self._plans(state)
        new_pickup, new_dropoff = Stop(state, order, PICKUP), Stop(state, order, DROPOFF)
        best = None     # (rise, courier_id, pickup position, dropoff position)
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            stops = [Stop(state, state.orders[i], a) for i, a in plans[courier_id]]
            before = plan_value(start(state, courier, strict=False), stops)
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
        try:
            for item in stops:
                prefix.append(line.copy())
                line.make(item)
            prefix.append(line.copy())
        except Impossible:
            return None     # an insertion only delays later stops and adds to the load
        best = None
        for i in range(first, len(prefix)):
            if prefix[i].at > pickup.promised_by:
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

    # -- every request --------------------------------------------------------------------
    def decide(self, state) -> tuple[list, dict]:
        """Each courier with room is dispatched the planned orders whose pickups come first
        in its plan, while it has room; its route becomes the plan's stops for the orders
        it holds."""
        plans = self._plans(state)
        dispatches, routes = [], {}
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            room = courier.capacity - len(courier.order_ids)
            held = set(courier.order_ids)
            for order_id, action in plans[courier_id]:
                if room <= 0:
                    break
                if action == PICKUP and order_id not in held:
                    dispatches.append((courier_id, order_id))
                    held.add(order_id)
                    room -= 1
            route = [(i, a) for i, a in plans[courier_id] if i in held]
            if route != [(s["order_id"], s["action"]) for s in courier.route]:
                routes[courier_id] = route
        return dispatches, routes
