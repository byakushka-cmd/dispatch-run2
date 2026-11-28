"""Unit checks of the stage-4 default policy, planner4 (RUN.md, "The stage-4 default
policy"), on hand-built states:

    python -m pytest stage-4/tools/test_planner4.py

Restaurant r1 is at (100, 100) and r2 at (120, 100); a block takes 20 s all day. Each test
of a stage-4 rule plays the same state on a policy that is planner4 without that rule (the
`Without*` classes below), which must answer otherwise.
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import (DISPATCHED, PICKED_UP, PICKUP, Courier, Order,  # noqa: E402
                       Restaurant, State)
from app.policies import DEFAULT, make, planner3, planner4  # noqa: E402
from app.policies.planner4 import HORIZON, Policy  # noqa: E402

P, S, D = "pickup", "second_pickup", "dropoff"


def town(*couriers, at=0) -> State:
    state = State(restaurants={"r1": Restaurant("r1", 100, 100, 600),
                               "r2": Restaurant("r2", 120, 100, 600)},
                  at=at, traffic=[[0, 20]])
    for courier in couriers:
        state.couriers[courier.courier_id] = courier
    return state


def order(oid, dx=110, dy=100, price=8000, ready_at=0, promised_by=2000, second=None,
          second_ready_at=0):
    return Order(order_id=oid, customer_id="u1", restaurant_id="r1", dx=dx, dy=dy,
                 price=price, placed_at=0, ready_at=ready_at, promised_by=promised_by,
                 second_restaurant_id=second,
                 second_ready_at=second_ready_at if second else None)


def held(state, courier, new, *route, status=DISPATCHED):
    """`new` dispatched to `courier`; `route` is added to the courier's route."""
    new.status, new.courier_id, new.dispatched_at = status, courier.courier_id, 0
    if status == PICKED_UP:
        new.picked_up_at = 0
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


# -- planner4 without one rule ----------------------------------------------------------
class OfflineTried(Policy):
    """An offline courier's plan is searched like any other."""

    def _search(self, state, now, order_, skip=None):
        gone = [c for c in state.couriers.values() if c.offline]
        for courier in gone:
            courier.offline = False
        try:
            return super()._search(state, now, order_, skip)
        finally:
            for courier in gone:
                courier.offline = True


class OneWay(Policy):
    """A two-restaurant order's pickups tried in one order only: pickup, second pickup."""

    def admit(self, state, order_):
        real = planner4.new_stops
        planner4.new_stops = lambda s, o: real(s, o)[:1]
        try:
            return super().admit(state, order_)
        finally:
            planner4.new_stops = real


class FirstRestaurant(Policy):
    """Late binding times every first stop as the order's (first) pickup."""

    def decide(self, state):
        real = planner4.stop_place
        planner4.stop_place = lambda s, o, a: real(s, o, PICKUP)
        try:
            return super().decide(state)
        finally:
            planner4.stop_place = real


class NoReplace(Policy):
    """The orders the core gives back are not placed at release: they wait as orphans."""

    def _place(self, state, plans_, order_):
        return False


def test_planner4_is_the_default():
    assert DEFAULT == "planner4"
    assert make().name == "planner4"


# -- three stops ------------------------------------------------------------------------
def two_restaurant_day():
    """c1 waits at r2. o1 is ready at both; its customer is at (90, 100), past r1. Second
    pickup first: r2 at 0, r1 at 400, the customer at 600, on time (promised by 1000);
    pickup first is 400 s late."""
    state = town(Courier("c1", "t1", 120, 100))
    return state, order("o1", dx=90, promised_by=1000, second="r2")


def test_a_two_restaurant_order_is_planned_with_its_three_stops_either_way():
    state, new = two_restaurant_day()
    assert admit(Policy(), state, new)
    assert plans(state)["c1"] == [("o1", S), ("o1", P), ("o1", D)]
    state, new = two_restaurant_day()
    assert admit(OneWay(), state, new)
    assert plans(state)["c1"] == [("o1", P), ("o1", S), ("o1", D)]


def test_the_first_stop_is_bound_when_its_own_restaurant_is_ready():
    """c1 waits at r1, planned o1's second pickup (r2, 20 blocks: 400 s, ready at 2000) then
    its pickup at r1. At 0 a dispatch would only wait at r2: it is held back. At 1600 the
    courier leaving at the next tick (1660) reaches r2 after 2000: it is dispatched."""
    state = town(Courier("c1", "t1", 100, 100))
    state.add_order(order("o1", dx=90, promised_by=4000, second="r2", second_ready_at=2000))
    state.plan["plans"] = {"c1": [["o1", S], ["o1", P], ["o1", D]]}
    assert Policy().decide(copy(state))[0] == []
    assert FirstRestaurant().decide(copy(state))[0] == [("c1", "o1")]
    state.at = 1600
    assert Policy().decide(state)[0] == [("c1", "o1")]


def test_a_two_restaurant_order_counts_once_against_the_capacity():
    """c1 (capacity 1) holds o0, picked up, to be delivered by 2000. o1 is from r1 and r2:
    with o0 on board it cannot be picked up, so it goes after o0's dropoff, not between."""
    c1 = Courier("c1", "t1", 100, 100)
    state = town(c1)
    held(state, c1, order("o0", dx=110, promised_by=2000), D, status=PICKED_UP)
    state.plan["plans"] = {"c1": [["o0", D]]}
    assert admit(Policy(), state, order("o1", dx=130, promised_by=4000, second="r2"))
    plan = plans(state)["c1"]
    assert plan[0] == ("o0", D) and sorted(plan[1:]) == [("o1", D), ("o1", P), ("o1", S)]


# -- offline couriers -------------------------------------------------------------------
def test_an_offline_courier_is_planned_no_new_order():
    """c1, offline, waits at r1; c2 is 40 blocks away."""
    state = town(Courier("c1", "t1", 100, 100, offline=True), Courier("c2", "t2", 100, 140))
    state.plan["plans"] = {"c1": [], "c2": []}
    assert admit(Policy(), state, order("o1", promised_by=4000))
    assert plans(state) == {"c1": [], "c2": [("o1", P), ("o1", D)]}
    state = town(Courier("c1", "t1", 100, 100, offline=True), Courier("c2", "t2", 100, 140))
    state.plan["plans"] = {"c1": [], "c2": []}
    assert admit(OfflineTried(), state, order("o1", promised_by=4000))
    assert plans(state)["c1"] == [("o1", P), ("o1", D)]


def offline_day(policy):
    """c1 (capacity 2) holds o1, picked up, and o3, dispatched, with o2 planned after them;
    it goes offline: the core gives o3 back (waiting again) and release is called with it.
    c2 (capacity 2) waits at r1."""
    c1 = Courier("c1", "t1", 100, 100, capacity=2)
    c2 = Courier("c2", "t2", 100, 100, capacity=2)
    state = town(c1, c2)
    held(state, c1, order("o1", dx=90), D, status=PICKED_UP)
    state.add_order(order("o2", dx=130, promised_by=3000))
    state.add_order(order("o3", dx=130, promised_by=2000))     # given back: waiting
    state.plan["plans"] = {"c1": [["o1", D], ["o3", P], ["o3", D], ["o2", P], ["o2", D]],
                           "c2": []}
    c1.offline = True
    policy.release(state, "c1", ["o3"])
    return state


def test_offline_the_plan_keeps_only_held_orders_and_the_others_are_placed_again():
    state = offline_day(Policy())
    after = plans(state)
    assert after["c1"] == [("o1", D)]
    assert {i for i, _ in after["c2"]} == {"o2", "o3"}
    dispatches, routes = Policy().decide(state)
    assert dispatches == [("c2", after["c2"][0][0])] and "c1" not in routes


def test_given_back_orders_are_placed_at_release_not_only_at_the_next_request():
    assert {i for i, _ in plans(offline_day(Policy()))["c2"]} == {"o2", "o3"}
    assert "o3" not in {i for i, _ in plans(offline_day(NoReplace()))["c2"]}


def test_an_order_no_plan_takes_goes_after_a_live_plan_not_an_offline_one():
    """At 1000, o9 was promised by 500: no plan makes it in time, so it goes after the plan
    that ends first among couriers not offline. c0 is offline and idle (its plan ends now),
    c1 holds o1, to be delivered."""
    c0 = Courier("c0", "t0", 100, 100, offline=True)
    c1 = Courier("c1", "t1", 100, 100)
    state = town(c0, c1, at=1000)
    held(state, c1, order("o1", dx=130, promised_by=4000), D, status=PICKED_UP)
    state.add_order(order("o9", promised_by=500))
    state.plan["plans"] = {"c0": [], "c1": [["o1", D]]}
    got = Policy()._reconciled(copy(state))  # pylint: disable=protected-access
    assert got == {"c0": [], "c1": [["o1", D], ["o9", P], ["o9", D]]}


def test_nothing_is_dispatched_to_an_offline_courier():
    """c1 went offline holding nothing; its stored plan still names o1."""
    state = town(Courier("c1", "t1", 100, 100, offline=True))
    state.add_order(order("o1", promised_by=4000))
    state.plan["plans"] = {"c1": [["o1", P], ["o1", D]]}
    assert Policy().decide(state) == ([], {})


def test_an_offline_courier_is_no_ones_capacity_when_pricing_how_booked_the_fleet_is():
    """c1 is booked past the horizon; c2 is idle but offline: the fleet is fully booked."""
    state = town(Courier("c1", "t1", 100, 100), Courier("c2", "t2", 100, 100, offline=True))
    now = {"c1": ([], 0, HORIZON + 1), "c2": ([], 0, 0)}
    assert Policy._booked(state, now) == 1.0  # pylint: disable=protected-access
    state.couriers["c2"].offline = False
    assert Policy._booked(state, now) == 0.5  # pylint: disable=protected-access


# -- undo -------------------------------------------------------------------------------
def test_after_an_undo_the_plan_starts_with_the_stop_taken_back():
    """c1 reported o1's pickup by mistake; o2 was dispatched to it since. The undo puts o1's
    pickup back first in its route, sets it out again and gives o2 back: the plan starts
    with o1's pickup, and o2 is placed again."""
    c1 = Courier("c1", "t1", 100, 100, capacity=2, on_way=True, left_at=100)
    state = town(c1, Courier("c2", "t2", 100, 100), at=100)
    held(state, c1, order("o1", dx=130, promised_by=800), P, D)
    state.add_order(order("o2", dx=70, promised_by=800))
    state.plan["plans"] = {"c1": [["o1", D], ["o2", P], ["o2", D]], "c2": []}
    Policy().release(state, "c1", ["o2"])
    after = plans(state)
    assert after["c1"][:2] == [("o1", P), ("o1", D)]
    assert ("o2", P) in after["c1"] + after["c2"]


# -- a stage-3 export -------------------------------------------------------------------
def test_a_stage_3_planner3_plan_state_is_planner4s_own():
    """A day of one-restaurant orders, no one offline, played on planner3 and on planner4
    from the same state: the same answers and the same plan state, request by request, and
    planner4 carries on from planner3's state."""
    couriers = [Courier("c1", "t1", 100, 100, capacity=2), Courier("c2", "t2", 140, 100)]
    three, four = town(*couriers), copy(town(*couriers))
    old, new = planner3.Policy(), Policy()
    for n, (dx, promised_by) in enumerate([(110, 900), (150, 1200), (80, 1500), (130, 2400)]):
        at = 60 * n
        three.at = four.at = at
        made = [order(f"o{n}", dx=dx, promised_by=promised_by) for _ in range(2)]
        assert admit(old, three, made[0]) == admit(new, four, made[1])
        assert old.decide(three) == new.decide(four)
        assert three.plan == four.plan
    carried = copy(three)
    carried.at = 300
    assert new.decide(carried) == old.decide(copy(carried))
