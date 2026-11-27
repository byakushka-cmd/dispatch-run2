"""The starting policy of stage 4, built as written: the zero mark of the day's value.

> The stage-3 policy, with these changes:
>
> > An order from two restaurants is tried with its two pickups next to each other, in either
> > order.
> >
> > A cancelled order leaves the plan it was in.
> >
> > When a courier goes offline, its plan keeps only the orders it still holds. Each order
> > that left it is tried in the other couriers' plans as a newly placed order is, earliest
> > `promised_by` first, and stays unplanned where a newly placed order would be refused.
> >
> > An offline courier's plan takes no new order.
> >
> > After an undo, the courier's plan starts with the stop taken back and loses the orders that
> > went back to `placed`. Each of those is tried in every plan as a newly placed order is,
> > earliest `promised_by` first, and stays unplanned where a newly placed order would be
> > refused.
> >
> > An order that is undispatched past its `promised_by` is dispatched to an idle courier who
> > is on shift and not offline, if there is one: the lowest `courier_id`.

It is `baseline3.py` (the stage-3 policy) with exactly these changes. What an order from two
restaurants needs of the machinery the earlier policies share is fitted here, not changed
there: a plan holds its three stops; it is on board from whichever pickup comes first, so it
counts once against the capacity; either pickup is "a pickup" for the rules on leaving for a
pickup and for dispatching; and a plan rebuilt from the state keeps all three stops.

1. `admit` (through `_place`) tries the pickups of a two-restaurant order as an adjacent pair
   at every position, `pickup` then `second_pickup` and the other way round, with the
   dropoff at every later position.
2. A cancelled order is no longer waiting, so the plans' reconciliation with the state drops
   it (`_plans`); `release` reconciles at once.
3. and 5. `release`, which the core calls after an offline report or an undo, takes the orders
   that left a plan out of every plan and tries each again with `_place`, earliest
   `promised_by` first. An order `_place` refuses is in no plan: it stays unplanned. After an
   undo, the stop taken back goes back to the front of the plan, the rest of it in place.
4. `_place` passes over offline couriers, and an offline courier's plan keeps only the stops
   of the orders it holds.
6. `decide` dispatches each order still waiting past its `promised_by` to the idle courier
   on shift and not offline with the lowest `courier_id`, after the plans' dispatches.

Readings of what the text leaves open are listed in RUN.md ("The stage-4 starting policy").
"""
from __future__ import annotations

from ..model import DROPOFF, PICKUP, SECOND_PICKUP, blocks, stop_place
from . import baseline2, baseline3
from .baseline2 import LATE, Impossible
from .baseline3 import HOLD

PICKUPS = (PICKUP, SECOND_PICKUP)


class Stop:  # pylint: disable=too-few-public-methods,too-many-instance-attributes
    """One stop of a plan with what its timeline needs. `pickup` is either kind of pickup;
    `boards` is the pickup that puts the order on board (the first of its pickups still to
    be made, when none has been made yet)."""

    __slots__ = ("order_id", "action", "pickup", "boards", "x", "y", "ready_at",
                 "promised_by", "price")

    def __init__(self, state, order, action, boards=False):
        self.order_id, self.action = order.order_id, action
        self.pickup = action in PICKUPS
        self.boards = self.pickup and boards
        self.x, self.y, self.ready_at = stop_place(state, order, action)
        self.promised_by, self.price = order.promised_by, order.price


def plan_stops(state, items) -> list:
    """The Stops of a plan's `[[order_id, action], ...]`: an order boards at its first
    pickup in the plan, unless one of its pickups has been made already."""
    stops, seen = [], set()
    for order_id, action in items:
        order = state.orders[order_id]
        boards = False
        if action in PICKUPS and order_id not in seen:
            seen.add(order_id)
            boards = order.picked_nothing_up()
        stops.append(Stop(state, order, action, boards))
    return stops


def new_stops(state, order) -> list:
    """The ways to try a newly placed (or released) order: [(pickup stops, dropoff)], its
    pickups next to each other in either order, `pickup` first."""
    dropoff = Stop(state, order, DROPOFF)
    if order.second_restaurant_id is None:
        return [([Stop(state, order, PICKUP, True)], dropoff)]
    return [([Stop(state, order, PICKUP, True), Stop(state, order, SECOND_PICKUP)], dropoff),
            ([Stop(state, order, SECOND_PICKUP, True), Stop(state, order, PICKUP)], dropoff)]


class Timeline(baseline3.Timeline):
    """baseline3's timeline; an order goes on board at the pickup that `boards`."""

    __slots__ = ()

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
            if stop.boards:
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
    """baseline3's start; an order with either pickup made is on board."""
    aboard = sum(1 for i in courier.order_ids if not state.orders[i].picked_nothing_up())
    on_way = bool(courier.on_way and courier.route)
    at = courier.left_at if on_way else state.at
    if not on_way and courier.shift is not None:
        at = max(at, courier.shift["start"])
    end = courier.shift["end"] if courier.shift is not None else None
    return Timeline(at, courier.x, courier.y, aboard, courier.capacity, on_way, strict,
                    state.rate, end)


def needed(order) -> list:
    """An order's stops as a dispatch adds them: its pickups, then its dropoff."""
    return [*order.pickups(), DROPOFF]


class Policy(baseline3.Policy):
    """The stage-4 starting policy as written. Holds nothing outside `state.plan`."""

    name = "baseline4"

    # -- the plans, reconciled with the state ------------------------------------------
    @staticmethod
    def _plans(state) -> dict:
        """baseline2's reconciliation, for orders of two or three stops: a plan's stops for
        held orders must be exactly the route, in route order; its other stops are orders
        still waiting and planned for no other courier, each with all its stops and its
        dropoff after its pickups. A plan that no longer fits is rebuilt as the route
        followed by the stops of its planned orders, in the order they were planned. An
        offline courier's plan keeps only its route (change 4)."""
        plans = state.plan.setdefault("plans", {})
        for courier_id in list(plans):
            if courier_id not in state.couriers:
                del plans[courier_id]
        claimed = set()
        for courier_id in sorted(state.couriers):
            courier = state.couriers[courier_id]
            route = [[s["order_id"], s["action"]] for s in courier.route]
            routed = {tuple(s) for s in route}
            kept, planned = [], []
            for item in plans.get(courier_id) or ():
                if not (isinstance(item, list) and len(item) == 2 and isinstance(item[0], str)
                        and item[1] in (*PICKUPS, DROPOFF)):
                    continue
                if tuple(item) in routed:
                    kept.append(item)
                elif item[0] in state.waiting and item[0] not in claimed \
                        and not courier.offline:
                    kept.append(item)
                    planned.append(item)
            actions = {}                # order_id -> its planned actions, in plan order
            for order_id, action in planned:
                actions.setdefault(order_id, []).append(action)
            whole = [i for i, a in actions.items()
                     if sorted(a) == sorted(needed(state.orders[i]))]
            fits = [i for i in kept if tuple(i) in routed] == route and \
                len(whole) == len(actions) and all(actions[i][-1] == DROPOFF for i in whole)
            if courier.on_way and route and kept[:1] != route[:1]:
                fits = False            # a courier on its way keeps its next stop
            if not fits:
                rebuilt = []
                for order_id in whole:
                    stops = actions[order_id]
                    if stops[-1] != DROPOFF:
                        stops = needed(state.orders[order_id])
                    rebuilt += [[order_id, a] for a in stops]
                kept = route + rebuilt
            claimed |= {i for i, a in kept if a in PICKUPS and (i, a) not in routed}
            plans[courier_id] = [list(i) for i in kept]
        return plans

    # -- placing an order -----------------------------------------------------------------
    def admit(self, state, order) -> bool:
        """Try the order in every plan; keep it where a plan's value rises most, if by at
        least 3/4 of its price."""
        return self._place(state, self._plans(state), order)

    def _place(self, state, plans, order) -> bool:
        """Put `order` where a plan's value rises most (the lowest courier_id, then the
        earliest pickup position, then the earliest dropoff position, then `pickup` before
        `second_pickup` on a tie), if by at least 3/4 of its price; else leave it in no plan.
        An offline courier's plan is passed over."""
        best = None     # (rise, courier_id, pickups, pickup position, dropoff position)
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            if courier.offline:
                continue                # change 4: an offline courier's plan takes no order
            stops = plan_stops(state, plans[courier_id])
            before = baseline2.plan_value(start(state, courier, strict=False), stops)
            first = 1 if courier.on_way and courier.route else 0
            found = None
            for pickups, dropoff in new_stops(state, order):
                tried = self._best_block(start(state, courier, strict=True), stops,
                                         pickups, dropoff, first)
                if tried is not None and (found is None or tried[0] > found[0] or (
                        tried[0] == found[0] and tried[1:] < found[1:3])):
                    found = (*tried, pickups)
            if found is None:
                continue
            rise = found[0] - before
            if best is None or rise > best[0]:
                best = (rise, courier_id, found[3], found[1], found[2])
        if best is None or 4 * best[0] < 3 * order.price:
            return False
        _, courier_id, pickups, i, j = best
        plan = plans[courier_id]
        for offset, item in enumerate(pickups):
            plan.insert(i + offset, [order.order_id, item.action])
        plan.insert(j, [order.order_id, DROPOFF])
        return True

    @staticmethod
    def _best_block(line: Timeline, stops, pickups, dropoff, first: int):  # pylint: disable=too-many-arguments
        """baseline3's `_best_place` with the pickups made one after the other:
        (value, pickup position, dropoff position) of the most valuable possible insertion,
        earliest positions first on a tie, or None. Positions are indexes in the new plan:
        the pickups at i (and i + 1), the dropoff at j after them."""
        width = len(pickups)
        prefix = []                     # prefix[i]: the timeline before old stop i
        for item in stops:
            prefix.append(line.copy())
            try:
                line.make(item)
            except Impossible:
                break                   # only an insertion before this stop may save it
        else:
            prefix.append(line.copy())
        lead = pickups[0]
        best = None
        for i in range(first, len(prefix)):
            if prefix[i].at > lead.promised_by or (
                    prefix[i].end is not None and prefix[i].at >= prefix[i].end):
                break                   # leaving for the pickup later still is impossible
            after = prefix[i].copy()
            try:
                for item in pickups:
                    after.make(item)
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
                        best = (trial.value, i, k + width)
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

    # -- orders the core sent back or cancelled --------------------------------------------
    def release(self, state, courier_id, order_ids) -> None:
        """Changes 2, 3 and 5. A cancel (no courier): the order leaves its plan. An offline
        courier: its plan keeps only the orders it holds; the orders it gave back and those
        planned for it are tried in the other plans. An undo: the orders that went back to
        `placed` leave the courier's plan (which starts with the stop taken back, as its
        route does) and are tried in every plan. Earliest `promised_by` first (then the
        earliest accepted); an order no plan takes stays unplanned."""
        if courier_id is None or courier_id not in state.couriers:
            self._plans(state)
            return
        courier = state.couriers[courier_id]
        left = list(order_ids)
        raw = state.plan.setdefault("plans", {}).get(courier_id)
        raw = raw if isinstance(raw, list) else []
        if not courier.offline and courier.route:
            # an undo: the plan starts with the stop taken back, the rest of it in place
            taken_back = [courier.route[0]["order_id"], courier.route[0]["action"]]
            if taken_back not in raw:
                state.plan["plans"][courier_id] = [taken_back, *raw]
        if courier.offline:
            held = set(courier.order_ids)
            left += [item[0] for item in raw
                     if isinstance(item, list) and len(item) == 2 and item[0] not in held]
        left = [i for i in dict.fromkeys(left) if i in state.waiting]
        plans = self._plans(state)
        gone = set(left)
        for cid, plan in plans.items():
            plans[cid] = [item for item in plan if item[0] not in gone]
        for order_id in self._retry_order(state, left):
            self._place(state, plans, state.orders[order_id])

    @staticmethod
    def _retry_order(state, order_ids) -> list:
        """Released orders in the order they are tried again: earliest `promised_by` first,
        then the earliest accepted."""
        index = state.order_index
        return sorted(order_ids, key=lambda i: (state.orders[i].promised_by, index[i]))

    # -- every request --------------------------------------------------------------------
    def decide(self, state) -> tuple[list, dict]:
        """Each courier with room, on shift and not offline, is dispatched the planned
        orders whose pickups come first in its plan and whose `ready_at` is at most 1,800
        seconds away, passing over the others. Then each order still waiting past its
        `promised_by`, earliest first, goes to the idle courier on shift and not offline
        with the lowest courier_id (change 6). Each route becomes its plan's stops for the
        orders the courier holds."""
        plans = self._plans(state)
        dispatches, holding = [], {}
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            room = courier.capacity - len(courier.order_ids)
            held = holding[courier_id] = set(courier.order_ids)
            seen = set()
            for order_id, action in plans[courier_id]:
                if room <= 0 or not state.available(courier):
                    break
                if action in PICKUPS and order_id not in held and order_id not in seen:
                    seen.add(order_id)
                    if state.orders[order_id].ready_at - HOLD > state.at:
                        continue        # not within 1,800 s of its ready_at: passed over
                    dispatches.append((courier_id, order_id))
                    held.add(order_id)
                    room -= 1
        self._overdue(state, plans, dispatches, holding)
        routes = {}
        for courier_id in sorted(plans):
            courier = state.couriers[courier_id]
            route = [(i, a) for i, a in plans[courier_id] if i in holding[courier_id]]
            if route != [(s["order_id"], s["action"]) for s in courier.route]:
                routes[courier_id] = route
        return dispatches, routes

    @staticmethod
    def _overdue(state, plans, dispatches, holding) -> None:
        """Change 6: each order undispatched past its `promised_by` (earliest first, then
        by order_id) is dispatched to the idle courier on shift and not offline with the
        lowest courier_id, while there is one. Its stops move to the front of that
        courier's plan, as the dispatch puts them in its route."""
        made = {order_id for _, order_id in dispatches}
        overdue = sorted((state.orders[i] for i in state.waiting
                          if i not in made and state.orders[i].promised_by < state.at),
                         key=lambda o: (o.promised_by, o.order_id))
        idle = [c for c in sorted(state.couriers)
                if not holding[c] and state.available(state.couriers[c])]
        for order, courier_id in zip(overdue, idle):
            dispatches.append((courier_id, order.order_id))
            holding[courier_id].add(order.order_id)
            for cid, plan in plans.items():
                plans[cid] = [item for item in plan if item[0] != order.order_id]
            plans[courier_id][:0] = [[order.order_id, a] for a in needed(order)]
