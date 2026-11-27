"""Unit checks of the stage-2 starting policy (spec stage-2 "A starting policy") on
hand-built states, no service needed:

    python -m pytest stage-2/tools/test_baseline2.py

Travel is 20 seconds per block (§3). Every restaurant here is r1 at (100, 100).
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import DISPATCHED, PICKED_UP, Courier, Order, Restaurant, State  # noqa: E402
from app.policies.baseline2 import Policy, order_value  # noqa: E402

P, D = "pickup", "dropoff"


def town(*couriers, at=0) -> State:
    state = State(restaurants={"r1": Restaurant("r1", 100, 100, 600)}, at=at)
    for courier in couriers:
        state.couriers[courier.courier_id] = courier
    return state


def order(oid, dx=110, dy=100, price=8000, ready_at=600, promised_by=2000, placed_at=0):
    return Order(order_id=oid, customer_id="u1", restaurant_id="r1", dx=dx, dy=dy,
                 price=price, placed_at=placed_at, ready_at=ready_at, promised_by=promised_by)


def hold(state, courier, held, picked=False, left_at=0):
    """`courier` holds `held`, on its way since `left_at`; route [P, D] or [D]."""
    held.status, held.courier_id, held.dispatched_at = DISPATCHED, courier.courier_id, left_at
    if picked:
        held.status, held.picked_up_at = PICKED_UP, left_at
    state.orders[held.order_id] = held
    courier.order_ids.append(held.order_id)
    stops = [D] if picked else [P, D]
    courier.route += [{"order_id": held.order_id, "action": a} for a in stops]
    courier.on_way, courier.left_at = True, left_at
    state.plan.setdefault("plans", {})[courier.courier_id] = \
        [[s["order_id"], s["action"]] for s in courier.route]


def place(policy, state, new) -> bool:
    """admit as the service calls it, then the order joins the state as waiting."""
    accepted = policy.admit(state, new)
    if accepted:
        state.add_order(new)
    return accepted


def test_value_follows_section_9():
    assert order_value(8000, 1000, 1000) == 8000
    assert order_value(8000, 1000, 1900) == 4000
    assert order_value(8000, 1000, 2800) == 0
    assert order_value(8000, 1000, 2801) == -4000


def test_a_tie_goes_to_the_lowest_courier_id():
    state = town(Courier("c2", "t", 90, 100), Courier("c1", "t", 110, 100))
    policy = Policy()
    assert place(policy, state, order("o1"))
    assert state.plan["plans"]["c1"] == [["o1", P], ["o1", D]]
    assert state.plan["plans"]["c2"] == []


def test_a_tie_takes_the_earliest_positions_and_keeps_the_next_stop_of_a_courier_on_its_way():
    courier = Courier("c1", "t", 100, 100, capacity=2)
    state = town(courier, at=10)
    hold(state, courier, order("o1", promised_by=5000), left_at=10)
    policy = Policy()
    # with this much slack every pair of positions is worth the full price of both orders
    assert place(policy, state, order("o2", promised_by=5000, placed_at=10))
    assert state.plan["plans"]["c1"] == [["o1", P], ["o2", P], ["o2", D], ["o1", D]]


def test_a_courier_not_on_its_way_may_take_a_stop_before_its_route():
    courier = Courier("c1", "t", 100, 100, capacity=2)
    state = town(courier, at=10)
    hold(state, courier, order("o1", promised_by=5000), left_at=10)
    courier.on_way, courier.left_at = False, None      # as in its own report's response
    assert place(Policy(), state, order("o2", promised_by=5000, placed_at=10))
    assert state.plan["plans"]["c1"] == [["o2", P], ["o2", D], ["o1", P], ["o1", D]]


def test_capacity_counts_the_orders_on_board():
    courier = Courier("c1", "t", 100, 100, capacity=1)
    state = town(courier, at=600)
    hold(state, courier, order("o1", dx=105, promised_by=5000), picked=True, left_at=600)
    assert place(Policy(), state, order("o2", promised_by=5000, placed_at=600))
    # o2 cannot be on board with o1: its pickup goes after o1's dropoff
    assert state.plan["plans"]["c1"] == [["o1", D], ["o2", P], ["o2", D]]


def test_leaving_for_a_pickup_after_promised_by_is_impossible():
    def busy():
        courier = Courier("c1", "t", 100, 100, capacity=2)
        state = town(courier, at=600)
        # on its way since 600 with o1 on board; o1's dropoff (110, 100) is reached at 800,
        # and the next stop of a courier on its way stays first: c1 leaves for r1 at 800
        hold(state, courier, order("o1", promised_by=5000), picked=True, left_at=600)
        return state
    # leaves at 800, picks up at 1000, delivers at 1020: 220 s late, worth 7022 >= 6000
    state = busy()
    assert place(Policy(), state, order("o2", dx=101, promised_by=800, placed_at=600))
    assert state.plan["plans"]["c1"] == [["o1", D], ["o2", P], ["o2", D]]
    # the same order promised by 799: c1 would leave for its pickup after promised_by
    state = busy()
    assert not place(Policy(), state, order("o3", dx=101, promised_by=799, placed_at=600))


def test_arriving_more_than_1800_seconds_late_is_impossible_so_the_order_is_refused():
    courier = Courier("c1", "t", 100, 100)
    state = town(courier)
    # ready at 600, then 100 blocks = 2000 s: arrives 2600, promised 700 -> 1900 s late
    assert not place(Policy(), state, order("o1", dx=200, promised_by=700))
    assert state.plan["plans"]["c1"] == []


def test_a_rise_under_three_quarters_of_the_price_is_refused():
    courier = Courier("c1", "t", 100, 100)
    state = town(courier)
    # arrives 600 + 200 = 800; promised 300 -> 500 s late: worth 8000*1300/1800 = 5777
    assert not place(Policy(), state, order("o1", promised_by=300))
    # promised 500 -> 300 s late: worth 6666 >= 6000
    assert place(Policy(), state, order("o2", promised_by=500))


def test_decide_dispatches_the_first_planned_pickups_while_there_is_room():
    courier = Courier("c1", "t", 100, 100, capacity=2)
    state = town(courier)
    for oid in ("o1", "o2", "o3"):
        state.add_order(order(oid, promised_by=9000))
    state.plan["plans"] = {"c1": [["o2", P], ["o1", P], ["o3", P], ["o3", D], ["o1", D],
                                  ["o2", D]]}
    dispatches, routes = Policy().decide(state)
    assert dispatches == [("c1", "o2"), ("c1", "o1")]
    assert routes == {"c1": [("o2", P), ("o1", P), ("o1", D), ("o2", D)]}
    # o3 stays planned where it was
    assert state.plan["plans"]["c1"][2] == ["o3", P]


def test_a_plan_the_core_changed_is_rebuilt_around_the_route():
    c1, c2 = Courier("c1", "t", 100, 100, capacity=1), Courier("c2", "t", 100, 100)
    state = town(c1, c2)
    state.add_order(order("o2", promised_by=9000))
    hold(state, c1, order("o1"), left_at=0)
    hold(state, c2, order("o3"), left_at=0)
    # c1 planned o3 before o2, then the core gave o3 to c2 itself
    state.plan["plans"] = {"c1": [["o1", P], ["o3", P], ["o3", D], ["o2", P], ["o1", D],
                                  ["o2", D]], "c2": []}
    plans = Policy()._plans(state)  # pylint: disable=protected-access
    assert plans["c1"] == [["o1", P], ["o2", P], ["o1", D], ["o2", D]]
    assert plans["c2"] == [["o3", P], ["o3", D]]
    # a plan putting a stop before the next stop of a courier on its way is rebuilt
    state.plan["plans"]["c1"] = [["o2", P], ["o2", D], ["o1", P], ["o1", D]]
    plans = Policy()._plans(state)  # pylint: disable=protected-access
    assert plans["c1"] == [["o1", P], ["o1", D], ["o2", P], ["o2", D]]
    assert plans["c2"] == [["o3", P], ["o3", D]]
