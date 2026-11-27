"""Unit checks of the stage-3 default policy (`app/policies/planner3.py`) on hand-built
states:

    python -m pytest stage-3/tools/test_planner3.py

Every restaurant here is r1 at (100, 100). The tests cover what planner3 changes in
planner2 for stage 3: plans at the rate in force, shifts, binding late with traffic and
shifts, and carrying a stage-2 plan state over.
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import Courier, Order, Restaurant, State  # noqa: E402
from app.policies import DEFAULT, make, planner2  # noqa: E402
from app.policies.planner3 import Policy  # noqa: E402

P, D = "pickup", "dropoff"


def town(*couriers, at=0, traffic=None) -> State:
    state = State(restaurants={"r1": Restaurant("r1", 100, 100, 600)}, at=at,
                  traffic=traffic or [[0, 20]])
    for courier in couriers:
        state.couriers[courier.courier_id] = courier
    return state


def order(oid, dx=110, dy=100, price=8000, ready_at=600, promised_by=2000, placed_at=0):
    return Order(order_id=oid, customer_id="u1", restaurant_id="r1", dx=dx, dy=dy,
                 price=price, placed_at=placed_at, ready_at=ready_at, promised_by=promised_by)


def place(policy, state, new) -> bool:
    """admit as the service calls it, then the order joins the state as waiting."""
    accepted = policy.admit(state, new)
    if accepted:
        state.add_order(new)
    return accepted


def test_planner3_stays_selectable():
    """Stage 4's default is planner4 (tools/test_planner4.py); planner3 stays selectable."""
    assert DEFAULT == "planner4"
    assert make("planner3").name == "planner3"


def test_a_plan_takes_the_rate_in_force():
    """c1 is 50 blocks from r1 and reaches it at 1000; from 900 a block takes 120 s, so the
    10-block trip to the customer takes 1200 s: the plan ends at 2200, 500 s late, worth
    5777 of 8000. planner2 plans the same order at 20 s a block: on time at 1200."""
    found = {}
    for policy in (planner2.Policy(), Policy()):
        state = town(Courier("c1", "t", 50, 100), traffic=[[0, 20], [900, 120]])
        assert place(policy, state, order("o1", promised_by=1700))
        found[policy.name] = policy._now(state, policy._plans(state))["c1"][1:]
    assert found == {"planner2": (8000, 1200), "planner3": (5777, 2200)}


def test_nothing_is_dispatched_to_a_courier_off_shift():
    """c1's shift starts at 3000: its plan starts then, and o1 is dispatched only at 3000."""
    courier = Courier("c1", "t", 100, 100, shift={"start": 3000, "end": 9000})
    state = town(courier, at=100)
    policy = Policy()
    assert place(policy, state, order("o1", ready_at=600, promised_by=4000))
    state.at = 2999
    assert policy.decide(state)[0] == []
    state.at = 3000
    assert policy.decide(state)[0] == [("c1", "o1")]


def test_a_pickup_is_bound_before_the_shift_ends():
    """c1 waits at r1 for food ready at 1500, and its shift ends at 1000. It may leave for
    the pickup at 950 (before the end), but at the next tick (1010) it no longer could, so
    planner3 dispatches at 950 although the food is not ready for another 550 s."""
    courier = Courier("c1", "t", 100, 100, shift={"start": 0, "end": 1000})
    state = town(courier, at=900)
    policy = Policy()
    assert place(policy, state, order("o1", ready_at=1500, promised_by=2400))
    assert policy.decide(state)[0] == []          # 960 is before the end: it can wait
    state.at = 950
    assert policy.decide(state)[0] == [("c1", "o1")]


def test_binding_late_uses_the_rate_at_the_next_tick():
    """c1 is 10 blocks from r1, the food is ready at 1500, and a block takes 100 s from
    1000. At 900 the next tick's trip (960, 20 s a block) arrives at 1160, early: no
    dispatch. At 1000 the next tick's trip (1060, 100 s a block) arrives at 2060, after
    ready_at: dispatch. planner2 times it at 20 s a block (1260) and would still wait."""
    state = town(Courier("c1", "t", 90, 100), at=0, traffic=[[0, 20], [1000, 100]])
    policy = Policy()
    assert place(policy, state, order("o1", ready_at=1500, promised_by=5000))
    state.at = 900
    assert policy.decide(state)[0] == []
    state.at = 1000
    assert policy.decide(state)[0] == [("c1", "o1")]


def test_a_stage_2_plan_state_carries_over():
    """planner2's state.plan (`plans`, `replanned_at`), as a stage-2 export carries it, is
    planner3's own: the plan is kept and dispatched from, and nothing is re-placed."""
    state = town(Courier("c1", "t", 100, 100), Courier("c2", "t", 120, 100), at=500)
    state.add_order(order("o1", ready_at=600, promised_by=3000))
    state.plan = {"plans": {"c1": [], "c2": [["o1", P], ["o1", D]]}, "replanned_at": 480}
    dispatches, _ = Policy().decide(state)
    assert dispatches == [("c2", "o1")]
    assert state.plan["plans"]["c2"] == [["o1", P], ["o1", D]]


def test_how_booked_the_fleet_is_counts_only_couriers_who_work_soon():
    """At 1000, c1's shift is over and c3's starts in 3 hours; neither is anyone's capacity
    in the next 1800 s. c2, the only courier working, has 2000 s of trips planned: the
    fleet is wholly booked (1.0), not one third booked."""
    state = town(Courier("c1", "t", 100, 100, shift={"start": 0, "end": 500}),
                 Courier("c2", "t", 100, 100),
                 Courier("c3", "t", 100, 100, shift={"start": 11800, "end": 20000}), at=1000)
    policy = Policy()
    assert place(policy, state, order("o1", dx=100, dy=200, ready_at=1000, promised_by=9000))
    plans = policy._plans(state)
    assert plans["c2"] and not plans["c1"] and not plans["c3"]
    assert policy._booked(state, policy._now(state, plans)) == 1.0


def test_waiting_for_a_scheduled_order_is_not_priced_as_work():
    """c1 is booked: its plan for o1 is 2000 s of trips. o2, scheduled at r2 (where o1 is
    delivered) for 20000, adds only the 200 s trip to its customer; the 17400 s c1 would
    wait for the food is no work. planner3 prices 200 s (1600 < 8000) and accepts it;
    planner2 prices the plan's end moving by 17600 s and refuses it."""
    answers = {}
    for policy in (planner2.Policy(), Policy()):
        state = town(Courier("c1", "t", 100, 100, capacity=2))
        state.restaurants["r2"] = Restaurant("r2", 100, 200, 600)
        assert place(policy, state, order("o1", dx=100, dy=200, promised_by=5000))
        later = Order(order_id="o2", customer_id="u1", restaurant_id="r2", dx=100, dy=210,
                      price=8000, placed_at=0, ready_at=20000, promised_by=21100)
        answers[policy.name] = place(policy, state, later)
    assert answers == {"planner2": False, "planner3": True}
