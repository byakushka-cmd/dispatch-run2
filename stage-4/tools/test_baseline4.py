"""Unit checks of the stage-4 starting policy (spec stage-4 "A starting policy") on
hand-built states:

    python -m pytest stage-4/tools/test_baseline4.py

Restaurant r1 is at (100, 100) and r2 at (120, 100); a block takes 20 s all day. Each test
of a change names the sentence it checks and plays the same state on a policy that is
baseline4 without that change (the `Without*` classes below), which must answer otherwise:
each test fails without its change.
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import (CANCELLED, DISPATCHED, PICKED_UP, Courier, Order,  # noqa: E402
                       Restaurant, State)
from app.policies import baseline4  # noqa: E402
from app.policies.baseline4 import Policy, Stop, start  # noqa: E402

P, S, D = "pickup", "second_pickup", "dropoff"


def town(*couriers, at=0) -> State:
    state = State(restaurants={"r1": Restaurant("r1", 100, 100, 600),
                               "r2": Restaurant("r2", 120, 100, 600)},
                  at=at, traffic=[[0, 20]])
    for courier in couriers:
        state.couriers[courier.courier_id] = courier
    return state


def order(oid, dx=110, dy=100, price=8000, ready_at=0, promised_by=2000, second=None,
          **fields):
    return Order(order_id=oid, customer_id="u1", restaurant_id="r1", dx=dx, dy=dy,
                 price=price, placed_at=0, ready_at=ready_at, promised_by=promised_by,
                 second_restaurant_id=second, second_ready_at=0 if second else None, **fields)


def held(state, courier, new, *route, status=DISPATCHED, **fields):
    """`new` dispatched to `courier`; `route` is added to the courier's route."""
    new.status, new.courier_id, new.dispatched_at = status, courier.courier_id, 0
    for key, value in fields.items():
        setattr(new, key, value)
    state.add_order(new)
    courier.order_ids.append(new.order_id)
    courier.route += [{"order_id": new.order_id, "action": a} for a in route]


def copy(state) -> State:
    return State.from_dict(json.loads(json.dumps(state.to_dict())))


def plans(state) -> dict:
    return {c: [tuple(i) for i in p] for c, p in state.plan["plans"].items()}


def admit(policy, state, new) -> bool:
    """admit as the service calls it, then the order joins the state as waiting."""
    accepted = policy.admit(state, new)
    if accepted:
        state.add_order(new)
    return accepted


# -- the policies without one change --------------------------------------------------
class Without1(Policy):
    """Two-restaurant pickups tried in one order only: `pickup` then `second_pickup`."""

    def _place(self, state, plans_, order_):
        real = baseline4.new_stops
        baseline4.new_stops = lambda s, o: real(s, o)[:1]
        try:
            return super()._place(state, plans_, order_)
        finally:
            baseline4.new_stops = real


class Without2(Policy):
    """Plans never reconciled with the state: a cancelled order stays in its plan."""

    @staticmethod
    def _plans(state):
        return state.plan.setdefault("plans", {c: [] for c in state.couriers})


class Without35(Policy):
    """No re-try after an offline report or an undo: the plans are only reconciled."""

    def release(self, state, courier_id, order_ids):
        self._plans(state)


class AcceptanceOrder(Policy):
    """Released orders re-tried in the order they were accepted, not by `promised_by`."""

    @staticmethod
    def _retry_order(state, order_ids):
        return sorted(order_ids, key=state.order_index.__getitem__)


class Rebuilt(Policy):
    """After an undo, the plan rebuilt from the route instead of started with the stop."""

    def release(self, state, courier_id, order_ids):
        self._plans(state)
        super().release(state, courier_id, order_ids)


class Without4(Policy):
    """An offline courier's plan is tried for a new order like any other."""

    def _place(self, state, plans_, order_):
        gone = [c for c in state.couriers.values() if c.offline]
        for courier in gone:
            courier.offline = False
        try:
            return super()._place(state, plans_, order_)
        finally:
            for courier in gone:
                courier.offline = True


class Without6(Policy):
    """No overdue rule in the policy (the core's own net would dispatch to the nearest)."""

    @staticmethod
    def _overdue(state, plans_, dispatches, holding):
        return None


# -- change 1: "An order from two restaurants is tried with its two pickups next to each
# other, in either order."
def two_restaurant_day():
    """c1 waits at r2. o1 is ready at both; its customer is at (90, 100), past r1. Second
    pickup first: r2 at 0, r1 at 400, the customer at 600, on time (promised by 1000).
    Pickup first: r1 at 400, r2 at 800, the customer at 1400, 400 s late (6222)."""
    state = town(Courier("c1", "t1", 120, 100))
    return state, order("o1", dx=90, promised_by=1000, second="r2")


def test_the_second_pickup_may_come_first():
    state, new = two_restaurant_day()
    assert admit(Policy(), state, new)
    assert plans(state)["c1"] == [("o1", S), ("o1", P), ("o1", D)]


def test_without_change_1_the_pickups_come_in_one_order_only():
    state, new = two_restaurant_day()
    assert admit(Without1(), state, new)
    assert plans(state)["c1"] == [("o1", P), ("o1", S), ("o1", D)]


def test_the_two_pickups_are_next_to_each_other():
    """c1 (capacity 2) waits at r1 with o0 planned: from r1 to (110, 100), promised by
    200. o1 is from r1 and r2 to (140, 100), promised by 800. Split around o0's dropoff
    (r1, r1, o0's customer at 200, r2 at 400, o1's customer at 800) both are on time,
    16000; with o1's pickups next to each other the best is o0 first, then r1 at 400, r2
    at 800 and o1's customer at 1200, 400 s late: 8000 + 6222."""
    state = town(Courier("c1", "t1", 100, 100, capacity=2))
    policy = Policy()
    assert admit(policy, state, order("o0", promised_by=200))
    assert admit(policy, state, order("o1", dx=140, promised_by=800, second="r2"))
    assert plans(state)["c1"] == [("o0", P), ("o0", D), ("o1", P), ("o1", S), ("o1", D)]


def test_a_two_restaurant_order_counts_once_against_the_capacity():
    """A courier of capacity 1 carries one two-restaurant order: it is on board from its
    first pickup until its dropoff, one order."""
    state, new = two_restaurant_day()
    line = start(state, state.couriers["c1"], strict=True)
    for action in (S, P, D):
        line.make(Stop(state, new, action, boards=action == S))
    assert line.aboard == 0 and line.at == 600 and line.value == 8000


def test_a_plan_rebuilt_from_the_state_keeps_all_three_stops():
    """c1 holds o1 with its first pickup made (r1) and is planned two stops of it; the plan
    stored has lost its route stops: it is rebuilt from the route."""
    courier = Courier("c1", "t1", 100, 100)
    state = town(courier)
    held(state, courier, order("o1", second="r2"), S, D, status=DISPATCHED, picked_up_at=0)
    state.plan["plans"] = {"c1": [["o1", D]]}
    dispatches, routes = Policy().decide(state)
    assert dispatches == [] and routes == {}
    assert plans(state)["c1"] == [("o1", S), ("o1", D)]
    line = start(state, courier, strict=True)
    assert line.aboard == 1     # one of its two pickups made: on board


# -- change 2: "A cancelled order leaves the plan it was in."
def cancelled_day(policy):
    state = town(Courier("c1", "t1", 100, 100))
    assert admit(policy, state, order("o1", ready_at=3000, promised_by=4000))
    assert plans(state)["c1"] == [("o1", P), ("o1", D)]
    state.at = 1300                     # within 1,800 s of ready_at: dispatchable
    cancelled = state.orders["o1"]
    cancelled.status, cancelled.cancelled_at = CANCELLED, 1300
    del state.waiting["o1"]
    policy.release(state, None, ["o1"])
    return state, policy.decide(state)


def test_a_cancelled_order_leaves_its_plan():
    state, (dispatches, _) = cancelled_day(Policy())
    assert plans(state)["c1"] == [] and dispatches == []


def test_without_change_2_the_cancelled_order_would_be_dispatched():
    state, (dispatches, _) = cancelled_day(Without2())
    assert plans(state)["c1"] == [("o1", P), ("o1", D)] and dispatches == [("c1", "o1")]


# -- change 3: "When a courier goes offline, its plan keeps only the orders it still
# holds. Each order that left it is tried in the other couriers' plans as a newly placed
# order is, earliest `promised_by` first, and stays unplanned where a newly placed order
# would be refused."
def offline_day(policy):
    """c1 (capacity 2) holds o1, picked up, and holds o3, dispatched, with o2 planned
    after them; it goes offline: the core gives o3 back (it is waiting again) and release
    is called with it. c2 (capacity 1, at r1) can take one of o2 and o3, not both: each is
    to (130, 100), 600 s away; a second trip would end at 1800, 1000 s late (3555, under
    3/4 of 8000). o2 was accepted first, o3 is promised earlier (700 against 800)."""
    c1 = Courier("c1", "t1", 100, 100, capacity=2)
    c2 = Courier("c2", "t2", 100, 100)
    state = town(c1, c2)
    held(state, c1, order("o1", dx=90), D, status=PICKED_UP, picked_up_at=0)
    state.add_order(order("o2", dx=130, promised_by=800))
    state.add_order(order("o3", dx=130, promised_by=700))   # given back: waiting
    state.plan["plans"] = {"c1": [["o1", D], ["o3", P], ["o3", D], ["o2", P], ["o2", D]],
                           "c2": []}
    c1.offline = True
    policy.release(state, "c1", ["o3"])
    return state


def test_offline_the_plan_keeps_only_held_orders_and_the_rest_are_tried_elsewhere():
    state = offline_day(Policy())
    assert plans(state) == {"c1": [("o1", D)], "c2": [("o3", P), ("o3", D)]}
    assert Policy().decide(state) == ([("c2", "o3")], {"c2": [("o3", P), ("o3", D)]})


def test_released_orders_are_tried_earliest_promised_by_first():
    state = offline_day(AcceptanceOrder())
    assert plans(state)["c2"] == [("o2", P), ("o2", D)]        # the other answer


def test_without_change_3_the_released_orders_are_not_tried_again():
    state = offline_day(Without35())
    assert plans(state) == {"c1": [("o1", D)], "c2": []}


def test_a_released_order_no_plan_takes_stays_unplanned():
    """o2 is refused by c2 after o3, and c1 is offline: it is in no plan."""
    state = offline_day(Policy())
    assert all("o2" not in {i for i, _ in plan} for plan in plans(state).values())
    assert "o2" in state.waiting


# -- change 4: "An offline courier's plan takes no new order."
def new_order_day(policy):
    """c1, offline, waits at r1; c2 is 40 blocks away. o1 is from r1 to (110, 100)."""
    c1 = Courier("c1", "t1", 100, 100, offline=True)
    state = town(c1, Courier("c2", "t2", 100, 140))
    state.plan["plans"] = {"c1": [], "c2": []}
    assert admit(policy, state, order("o1", promised_by=2000))
    return plans(state)


def test_an_offline_courier_takes_no_new_order():
    assert new_order_day(Policy()) == {"c1": [], "c2": [("o1", P), ("o1", D)]}


def test_without_change_4_the_offline_courier_would_take_it():
    assert new_order_day(Without4()) == {"c1": [("o1", P), ("o1", D)], "c2": []}


# -- change 5: "After an undo, the courier's plan starts with the stop taken back and loses
# the orders that went back to `placed`. Each of those is tried in every plan as a newly
# placed order is, earliest `promised_by` first, and stays unplanned where a newly placed
# order would be refused."
def undo_day(policy):
    """c1 (capacity 2) reported o1's pickup by mistake; o2 was dispatched to it after that.
    The undo puts the pickup of o1 back first in its route, sets it out again (on its way,
    at 100) and gives o2 back. o1 goes to (130, 100), o2 to (70, 100), both promised by
    800: after o1, o2 would be 1100 s late on c1; c2, idle at r1, makes it on time."""
    c1 = Courier("c1", "t1", 100, 100, capacity=2, on_way=True, left_at=100)
    state = town(c1, Courier("c2", "t2", 100, 100), at=100)
    held(state, c1, order("o1", dx=130, promised_by=800), P, D)
    state.add_order(order("o2", dx=70, promised_by=800))    # back to placed: waiting
    state.plan["plans"] = {"c1": [["o1", D], ["o2", P], ["o2", D]], "c2": []}
    policy.release(state, "c1", ["o2"])
    return plans(state)


def test_after_an_undo_the_plan_starts_with_the_stop_and_the_order_is_tried_again():
    assert undo_day(Policy()) == {"c1": [("o1", P), ("o1", D)], "c2": [("o2", P), ("o2", D)]}


def test_without_change_5_the_order_stays_in_the_couriers_plan():
    assert undo_day(Without35())["c1"] == [("o1", P), ("o1", D), ("o2", P), ("o2", D)]


# -- change 6: "An order that is undispatched past its `promised_by` is dispatched to an
# idle courier who is on shift and not offline, if there is one: the lowest `courier_id`."
def overdue_state():
    """At 1000, o1 (promised by 500) is waiting in no plan. c0 is offline, c1 is 100 blocks
    away and idle, c2 is idle at r1, c3 is off shift: c1 is the lowest courier_id who is
    idle, on shift and not offline, though c2 is nearer."""
    state = town(Courier("c0", "t0", 100, 100, offline=True),
                 Courier("c1", "t1", 0, 100),
                 Courier("c2", "t2", 100, 100),
                 Courier("c3", "t3", 100, 100, shift={"start": 5000, "end": 9000}), at=1000)
    state.add_order(order("o1", promised_by=500))
    state.plan["plans"] = {c: [] for c in state.couriers}
    return state


def test_an_overdue_order_goes_to_the_lowest_idle_courier_id():
    state = overdue_state()
    assert Policy().decide(state) == ([("c1", "o1")], {"c1": [("o1", P), ("o1", D)]})


def test_without_change_6_the_policy_dispatches_nothing():
    assert Without6().decide(overdue_state()) == ([], {})


def test_overdue_orders_go_earliest_promised_by_first():
    """Two overdue orders, one idle courier: the earlier promise is dispatched."""
    state = overdue_state()
    state.couriers["c2"].offline = True
    state.add_order(order("o0", promised_by=600))
    assert Policy().decide(state)[0] == [("c1", "o1")]


def test_after_an_undo_the_rest_of_the_plan_stays_in_place():
    """c1 (capacity 2) holds o1 and o2, with o3 planned between o1's and o2's dropoffs. The
    mistaken pickup of o1 is taken back: its route is o1's pickup again, then o2's pickup and
    both dropoffs; no order went back to `placed`. The plan is the stop taken back followed
    by the plan as it stood: o3 keeps its place."""
    c1 = Courier("c1", "t1", 100, 100, capacity=2, on_way=True, left_at=100)
    state = town(c1, at=100)
    held(state, c1, order("o1", promised_by=5000), P)
    held(state, c1, order("o2", promised_by=5000), P, D)
    c1.route.insert(2, {"order_id": "o1", "action": D})
    state.add_order(order("o3", promised_by=5000))
    expected = [("o1", P), ("o2", P), ("o1", D), ("o3", P), ("o2", D), ("o3", D)]
    for policy, plan in ((Policy(), expected), (Rebuilt(), expected[:3] + [
            ("o2", D), ("o3", P), ("o3", D)])):
        state.plan["plans"] = {"c1": [["o2", P], ["o1", D], ["o3", P], ["o2", D], ["o3", D]]}
        policy.release(state, "c1", [])
        assert plans(state)["c1"] == plan
