"""Unit checks of the stage-2 default policy (`app/policies/planner2.py`) on hand-built
states, no service needed:

    python -m pytest stage-2/tools/test_planner2.py

Travel is 20 seconds per block (§3). Every restaurant here is r1 at (100, 100).
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import Courier, State  # noqa: E402
from app.policies import DEFAULT, make  # noqa: E402
from app.policies import planner2  # noqa: E402
from app.policies.planner2 import Policy  # noqa: E402
from test_baseline2 import D, P, hold, order, place, town  # noqa: E402


def decide(policy, state):
    dispatches, routes = policy.decide(state)
    return dispatches, {c: list(map(tuple, r)) for c, r in routes.items()}


def test_it_is_the_default():
    assert DEFAULT == "planner2"
    assert make().name == "planner2"


def test_an_idle_courier_waits_while_it_can_still_be_there_by_ready_at():
    # c1 is 10 blocks (200 s) from r1; o1 is ready at 600.
    state = town(Courier("c1", "t", 90, 100))
    policy = Policy()
    assert place(policy, state, order("o1", ready_at=600, promised_by=2000))
    assert state.plan["plans"]["c1"] == [["o1", P], ["o1", D]]
    assert decide(policy, state) == ([], {})        # leaving at 60 still arrives by 600
    state.at = 340                                  # 340 + 60 + 200 = 600: still in time
    assert decide(policy, state) == ([], {})
    state.at = 341                                  # 341 + 60 + 200 > 600: it must go now
    assert decide(policy, state) == ([("c1", "o1")], {"c1": [("o1", P), ("o1", D)]})


def test_a_courier_that_must_leave_now_is_dispatched_at_once():
    state = town(Courier("c1", "t", 90, 100))
    policy = Policy()
    assert place(policy, state, order("o1", ready_at=100, promised_by=2000))
    assert decide(policy, state)[0] == [("c1", "o1")]


def test_a_courier_on_its_way_gets_new_orders_when_it_reports():
    # c1 is on its way to pick up o1; o2 from the same restaurant is planned behind it.
    state = town(Courier("c1", "t", 90, 100, capacity=2))
    policy = Policy()
    held = order("o1", ready_at=300, promised_by=2000)
    hold(state, state.couriers["c1"], held)
    assert place(policy, state, order("o2", dx=105, ready_at=300, promised_by=2000))
    plan = state.plan["plans"]["c1"]
    assert plan[0] == ["o1", P] and ["o2", P] in plan
    dispatches, routes = decide(policy, state)
    assert dispatches == [] and routes == {}        # its next stop and route are unchanged
    # it reports the pickup of o1 at 300: it leaves again at once, so o2 is dispatched now
    courier = state.couriers["c1"]
    state.at, courier.x, courier.y = 300, 100, 100
    state.orders["o1"].status, state.orders["o1"].picked_up_at = "picked_up", 300
    courier.route = courier.route[1:]
    courier.on_way = False
    dispatches, routes = decide(policy, state)
    assert dispatches == [("c1", "o2")]
    assert routes["c1"][0] == ("o2", P) and sorted(routes["c1"]) == \
        sorted([("o2", P), ("o2", D), ("o1", D)])


def test_a_waiting_order_no_plan_holds_is_planned_again():
    # After an upgrade import the plan is empty while an order waits.
    state = town(Courier("c1", "t", 90, 100), Courier("c2", "t", 150, 150))
    new = order("o1", ready_at=100, promised_by=2000)
    state.add_order(new)
    policy = Policy()
    dispatches, _ = decide(policy, state)
    assert dispatches == [("c1", "o1")]


def test_an_order_no_plan_can_take_in_time_is_refused():
    # c1 is far: o1 would arrive more than 1800 s late, so every plan with it is impossible.
    state = town(Courier("c1", "t", 100, 300))
    policy = Policy()
    # 200 blocks = 4000 s to reach r1, then 10 blocks: delivered at 4200, 2200 s late
    assert not place(policy, state, order("o1", ready_at=600, promised_by=2000))
    assert state.plan["plans"]["c1"] == []


def test_placement_takes_the_highest_value_rise_then_the_lowest_courier_id():
    state = town(Courier("c2", "t", 90, 100), Courier("c1", "t", 110, 100))
    policy = Policy()
    assert place(policy, state, order("o1"))
    assert state.plan["plans"]["c1"] == [["o1", P], ["o1", D]]
    assert state.plan["plans"]["c2"] == []


def test_admission_prices_courier_time_by_how_booked_the_fleet_is():
    # One courier with a long plan; an order that adds much time for a small rise is refused
    # when every courier is booked, and the same order is taken when the courier is unused.
    def busy_state():
        state = town(Courier("c1", "t", 100, 100, capacity=1))
        for k, at in enumerate((0, 1)):
            prior = order(f"p{k}", dx=100, dy=100 + 30 * (k + 1), ready_at=0,
                          promised_by=100_000, price=18000)
            place(Policy(), state, prior)
        return state
    state = busy_state()
    cheap = order("o9", dx=100, dy=140, ready_at=0, promised_by=100_000, price=3200)
    assert not Policy().admit(state, cheap)     # fleet fully booked: 8 per second added
    alone = town(Courier("c1", "t", 100, 100, capacity=1))
    assert Policy().admit(alone, order("o9", dx=100, dy=140, ready_at=0, promised_by=100_000,
                                       price=3200))


def test_the_plan_is_json_and_decisions_repeat():
    state = town(Courier("c1", "t", 90, 100, capacity=2), Courier("c2", "t", 120, 100))
    policy = Policy()
    for k in range(4):
        place(policy, state, order(f"o{k}", dx=100 + 5 * k, ready_at=300 + 60 * k,
                                   promised_by=2500))
    snapshot = json.dumps(state.plan, sort_keys=True)
    first = decide(policy, state)
    state.plan = json.loads(snapshot)
    assert decide(Policy(), state) == first


def test_routes_hold_only_the_held_orders_pickup_before_dropoff():
    state = town(Courier("c1", "t", 100, 100, capacity=3))
    policy = Policy()
    for k in range(3):
        place(policy, state, order(f"o{k}", dx=100, dy=104 + 3 * k, ready_at=0,
                                   promised_by=3000))
    dispatches, routes = decide(policy, state)
    held = {o for _, o in dispatches}
    for stops in routes.values():
        assert {o for o, _ in stops} == held
        for oid in held:
            assert stops.index((oid, P)) < stops.index((oid, D))
    assert planner2.TICK == 60
