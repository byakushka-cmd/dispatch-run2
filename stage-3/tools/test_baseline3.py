"""Unit checks of the stage-3 starting policy (spec stage-3 "A starting policy") on
hand-built states, and one in-process day for the late-report sentence:

    python -m pytest stage-3/tools/test_baseline3.py

Every restaurant here is r1 at (100, 100). Each test of a change names the sentence it
checks; each would fail on baseline2, the policy without the change, except the
late-report one, which the core makes true (see its docstring).
"""
from __future__ import annotations

import itertools
import json
import pathlib
import random
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import DISPATCHED, PICKED_UP, Courier, Order, Restaurant, State  # noqa: E402
from app.policies import baseline2  # noqa: E402
from app.policies.baseline3 import Policy, Stop, start  # noqa: E402
from app.service import Request, Service  # noqa: E402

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


def both(state, new):
    """(baseline2's answer, baseline3's answer) to `new` on copies of `state`."""
    answers = []
    for policy in (baseline2.Policy(), Policy()):
        copy = State.from_dict(json.loads(json.dumps(state.to_dict())))
        answers.append(place(policy, copy, order(**new)))
    return tuple(answers)


# -- change 1: "Travel times in a plan use the rate in force when the courier would leave."
SLOWDOWN = [[0, 20], [900, 120]]


def test_a_trip_takes_the_rate_when_the_courier_leaves():
    """c1 is 50 blocks from r1: it leaves at 0 at 20 s a block and is there at 1000, after
    the food is ready (600). It leaves at 1000, when a block takes 120 s: 10 blocks, 1200 s,
    so the dropoff is made at 2200, not at 1200 (the rate at 0) or 1200 (the rate at 600)."""
    courier = Courier("c1", "t", 50, 100)
    state = town(courier, traffic=SLOWDOWN)
    line = start(state, courier, strict=False)
    line.make(Stop(state, order("o1", promised_by=1700), P))
    assert line.at == 1000
    line.make(Stop(state, order("o1", promised_by=1700), D))
    assert line.at == 2200


def test_the_leave_rate_decides_admission():
    """Promised by 1700, the order arrives 500 s late at 120 s a block: worth
    8000 x 1300 / 1800 = 5777, under three quarters of 8000, so it is refused. At 20 s a
    block (baseline2) it is on time and accepted."""
    state = town(Courier("c1", "t", 50, 100), traffic=SLOWDOWN)
    assert both(state, {"oid": "o1", "promised_by": 1700}) == (True, False)


def test_a_trip_started_before_a_rate_change_keeps_its_rate():
    """Leaving at 899, a whole 10-block trip takes 20 s a block, though it ends after 900."""
    courier = Courier("c1", "t", 100, 100)
    state = town(courier, at=899, traffic=SLOWDOWN)
    line = start(state, courier, strict=False)
    line.make(Stop(state, order("o1", ready_at=0), P))
    line.make(Stop(state, order("o1", ready_at=0), D))
    assert line.at == 899 + 200


# -- change 1: "A courier whose last report was late leaves its stop no earlier than the
#    highest accepted `at` then."
KEYS = itertools.count(1)


def call(svc, method, path, token=None, body=None):
    headers = {"idempotency-key": f"key-{next(KEYS)}", "content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    raw = json.dumps(body).encode() if body is not None else b""
    status, answer = svc.handle(Request(method, [p for p in path.split("/") if p], {},
                                        headers, raw))
    assert status in (200, 201, 204), answer
    return answer


def test_after_a_late_report_the_plan_leaves_at_the_highest_at(tmp_path):
    """c1 is dispatched o1 at 0, a tick makes 900 the highest accepted `at`, then c1 reports
    its pickup late, at 700. Its plan leaves r1 at 900 and makes the dropoff 10 blocks later,
    at 1100. The policy reads this from the courier's `left_at`, which the core sets to the
    highest accepted `at` when the courier sets out again, so the sentence holds through the
    core; this checks the two together, with the policy the service runs."""
    svc = Service(str(tmp_path / "day"), "baseline3")
    call(svc, "POST", "/_test/reset", body={
        "restaurants": [{"restaurant_id": "r1", "location": {"x": 100, "y": 100},
                         "prep_seconds": 600}],
        "couriers": [{"courier_id": "c1", "location": {"x": 90, "y": 100}, "token": "k1"}],
        "customers": [{"customer_id": "u1", "token": "cu1"}], "ops_token": "ops"})
    placed = call(svc, "POST", "/orders", "cu1", {"at": 0, "restaurant_id": "r1",
                                                    "dropoff": {"x": 110, "y": 100},
                                                    "price": 9000})
    assert placed["dispatches"] == [{"courier_id": "c1", "order_id": "o000001"}]
    call(svc, "POST", "/ticks", "ops", {"at": 900})
    call(svc, "POST", "/couriers/c1/reports", "k1",
         {"event": "picked_up", "order_id": "o000001", "at": 700})
    state = svc.state
    courier = state.couriers["c1"]
    assert (courier.x, courier.y, courier.left_at, state.at) == (100, 100, 900, 900)
    line = start(state, courier, strict=False)
    assert line.at == 900
    line.make(Stop(state, state.orders["o000001"], D))
    assert line.at == 1100


# -- change 2: "A courier's plan starts no earlier than its shift does"
def test_a_plan_starts_when_the_shift_starts():
    courier = Courier("c1", "t", 100, 100, shift={"start": 3000, "end": 9000})
    state = town(courier)
    assert start(state, courier, strict=True).at == 3000
    later = town(Courier("c1", "t", 100, 100, shift={"start": 3000, "end": 9000}), at=3500)
    assert start(later, later.couriers["c1"], strict=True).at == 3500


def test_a_courier_whose_shift_starts_too_late_is_not_given_the_order():
    """Promised by 1700, the order cannot wait for a shift that starts at 3000."""
    state = town(Courier("c1", "t", 100, 100, shift={"start": 3000, "end": 9000}))
    assert both(state, {"oid": "o1", "promised_by": 1700}) == (True, False)


# -- change 2: "a plan is impossible if the courier would leave for an order's pickup at or
#    after the end of its shift."
@pytest.mark.parametrize("at,expected", [(999, (True, True)), (1000, (True, False))])
def test_no_pickup_at_or_after_the_shift_ends(at, expected):
    state = town(Courier("c1", "t", 100, 100, shift={"start": 0, "end": 1000}), at=at)
    assert both(state, {"oid": "o1", "ready_at": 0, "promised_by": 5000,
                        "placed_at": at}) == expected


def test_a_pickup_after_the_shift_goes_before_the_end():
    """c1 (capacity 2, shift until 1000) holds o1, picked up, delivered at 1000 at the
    earliest (left r1 at 800, 10 blocks). On its way there, its next stop is kept, so a new
    order's pickup would come after that dropoff, at 1000: impossible (baseline2 takes it).
    Not yet set out, it makes the new pickup first, at 800."""
    courier = Courier("c1", "t", 100, 100, capacity=2, shift={"start": 0, "end": 1000})
    state = town(courier, at=800)
    held = order("o1", ready_at=0, promised_by=5000)
    held.status, held.courier_id, held.dispatched_at, held.picked_up_at = \
        PICKED_UP, "c1", 100, 800
    state.orders["o1"] = held
    courier.order_ids, courier.route = ["o1"], [{"order_id": "o1", "action": D}]
    courier.on_way, courier.left_at = True, 800
    state.plan = {"plans": {"c1": [["o1", D]]}}
    policy = Policy()
    new = {"oid": "o2", "dx": 100, "dy": 110, "ready_at": 0, "promised_by": 5000,
           "placed_at": 800}
    assert both(state, new) == (True, False)    # only after the dropoff, at 1000: too late
    courier.on_way = False          # not yet set out: it may make the pickup first, at 800
    assert place(policy, state, order("o3", dx=100, dy=110, ready_at=0, promised_by=5000,
                                      placed_at=800))
    assert state.plan["plans"]["c1"] == [["o3", P], ["o3", D], ["o1", D]]   # a tie: earliest


# -- change 3: "An order is not dispatched earlier than 1,800 seconds before its `ready_at`.
#    A courier with room is dispatched the planned orders that are within that time, in plan
#    order, passing over those that are not."
def planned(state, *orders_):
    for item in orders_:
        state.add_order(item)
    state.plan = {"plans": {"c1": [[o.order_id, a] for o in orders_ for a in (P, D)]}}


@pytest.mark.parametrize("at,expected", [(3199, []), (3200, [("c1", "o1")])])
def test_no_dispatch_earlier_than_1800_seconds_before_ready_at(at, expected):
    state = town(Courier("c1", "t", 100, 100), at=at)
    planned(state, order("o1", ready_at=5000, promised_by=6000))
    assert Policy().decide(state)[0] == expected
    assert baseline2.Policy().decide(state)[0] == [("c1", "o1")]


def test_orders_not_within_the_time_are_passed_over_in_plan_order():
    """Plan o1 (ready at 5000), o2 (ready at 600), o3 (ready at 600); c1 has room for two:
    o1 is passed over, o2 and o3 go, and the route holds only theirs."""
    state = town(Courier("c1", "t", 100, 100, capacity=2))
    planned(state, order("o1", ready_at=5000, promised_by=6000), order("o2"), order("o3"))
    dispatches, routes = Policy().decide(state)
    assert dispatches == [("c1", "o2"), ("c1", "o3")]
    assert routes == {"c1": [("o2", P), ("o2", D), ("o3", P), ("o3", D)]}
    assert baseline2.Policy().decide(state)[0] == [("c1", "o1"), ("c1", "o2")]


def test_a_courier_off_shift_is_not_dispatched_but_keeps_its_route():
    """A dispatch names a courier on shift (stage-3 "Shifts"): before 3000 c1 gets nothing;
    from 3000 on it gets o1."""
    state = town(Courier("c1", "t", 100, 100, shift={"start": 3000, "end": 9000}), at=2999)
    planned(state, order("o1", ready_at=3000, promised_by=6000))
    assert Policy().decide(state) == ([], {})
    state.at = 3000
    assert Policy().decide(state)[0] == [("c1", "o1")]


# -- the search: exact under any traffic, shifts and plans --------------------------------
def brute_force(line, stops, pickup, dropoff, first):
    """Every (pickup, dropoff) position pair from scratch; the most valuable possible one,
    earliest positions first on a tie."""
    best = None
    for i in range(first, len(stops) + 1):
        for j in range(i + 1, len(stops) + 2):
            trial = list(stops)
            trial.insert(i, pickup)
            trial.insert(j, dropoff)
            value = baseline2.plan_value(line, trial)
            if value is not None and (best is None or value > best[0]):
                best = (value, i, j)
    return best


def random_case(rng):
    """A courier (maybe on its way, maybe on a shift) with up to four orders in its plan,
    under a traffic table of sharp changes, and a new order to place."""
    traffic, t = [[0, rng.choice((5, 20, 60, 120))]], 0
    for _ in range(rng.randrange(0, 5)):
        t += rng.randrange(60, 900)
        traffic.append([t, rng.randint(5, 120)])
    at = rng.randrange(0, 2000)
    shift = None if rng.random() < 0.3 else {"start": rng.randrange(0, 3000),
                                             "end": rng.randrange(3000, 6000)}
    courier = Courier("c1", "t", rng.randrange(90, 111), rng.randrange(90, 111),
                      capacity=rng.randint(1, 4), shift=shift)
    state = town(courier, at=at, traffic=traffic)
    pending = []                                    # each order's stops still to place
    for n in range(rng.randrange(0, 5)):
        item = order(f"o{n}", dx=rng.randrange(90, 111), dy=rng.randrange(90, 111),
                     price=rng.randrange(1000, 9000), ready_at=rng.randrange(0, 3000),
                     promised_by=rng.randrange(1000, 5000))
        state.orders[item.order_id] = item
        courier.order_ids.append(item.order_id)
        if rng.random() < 0.3:                      # picked up, its dropoff to come
            item.status = PICKED_UP
            pending.append([(item, D)])
        else:
            item.status = DISPATCHED
            pending.append([(item, P), (item, D)])
    plan = []                                       # a random interleaving, P before D
    while pending:
        stops_left = rng.choice(pending)
        plan.append(stops_left.pop(0))
        if not stops_left:
            pending.remove(stops_left)
    on_way = bool(plan) and rng.random() < 0.5
    courier.on_way, courier.left_at = on_way, (at - rng.randrange(0, 600)) if on_way else None
    stops = [Stop(state, o, a) for o, a in plan]
    new = order("new", dx=rng.randrange(90, 111), dy=rng.randrange(90, 111),
                price=rng.randrange(1000, 9000), ready_at=at + rng.randrange(0, 1200),
                promised_by=at + rng.randrange(600, 3600), placed_at=at)
    return state, courier, stops, Stop(state, new, P), Stop(state, new, D), 1 if on_way else 0


def test_an_insertion_may_save_a_plan_that_is_impossible_as_it_stands():
    """Leaving later can arrive earlier when a slow rate gives way to a fast one. c1 left r1
    at 900 (20 s a block) for o1's dropoff, 5 blocks away: there at 1000. From there to o2's
    dropoff, 40 blocks at 120 s, it would arrive at 5800, 3800 s past o2's promise: the plan
    is impossible as it stands. Going back to r1 for a new order first (5 blocks at 120 s,
    there at 1600) it leaves r1 at 5 s a block and is at o2's dropoff by 1825, in time."""
    traffic = [[0, 20], [1000, 120], [1500, 5]]
    courier = Courier("c1", "t", 100, 100, capacity=3)
    state = town(courier, at=950, traffic=traffic)
    for oid, dy in (("o1", 105), ("o2", 145)):
        held = order(oid, dx=100, dy=dy, ready_at=0, promised_by=2000)
        held.status, held.courier_id, held.dispatched_at, held.picked_up_at = \
            PICKED_UP, "c1", 800, 900
        state.orders[oid] = held
        courier.order_ids.append(oid)
        courier.route.append({"order_id": oid, "action": D})
    courier.on_way, courier.left_at = True, 900
    stops = [Stop(state, state.orders[i], D) for i in ("o1", "o2")]
    new = order("new", dx=100, dy=140, ready_at=1500, promised_by=3000, placed_at=950)
    pickup, dropoff = Stop(state, new, P), Stop(state, new, D)
    line = start(state, courier, strict=True)
    assert baseline2.plan_value(line, stops) is None
    found = Policy._best_place(line.copy(), stops, pickup, dropoff, 1)  # pylint: disable=protected-access
    assert found == brute_force(line, stops, pickup, dropoff, 1)
    assert found[1:] == (1, 2)          # o1's dropoff, the new pickup and dropoff, o2's dropoff


def test_the_search_finds_what_trying_every_pair_finds():
    rng = random.Random(30401)
    found = 0
    for _ in range(4000):
        state, courier, stops, pickup, dropoff, first = random_case(rng)
        for k in range(len(stops)):         # the plan must be a valid order of stops
            if stops[k].pickup:
                assert any(s.order_id == stops[k].order_id and not s.pickup
                           for s in stops[k + 1:])
        line = start(state, courier, strict=True)
        want = brute_force(line, stops, pickup, dropoff, first)
        assert Policy._best_place(line.copy(), stops, pickup, dropoff, first) == want  # pylint: disable=protected-access
        found += want is not None
    assert found > 1000                     # most cases have somewhere to put the order
