"""stage-2 Reports: a report is allowed only for the route's first stop, and the refusals
come in the order the spec gives, each changing nothing:

1. the courier does not hold the order (an unknown id included): 409 wrong_order;
2. the stop the event reports is not the route's first stop: 409 wrong_state;
3. picked_up before ready_at: 409 not_ready.
"""
import pytest

from conftest import C1, OPS, R1, expect, town_body


def town(capacity=2) -> dict:
    couriers = [{**C1, "capacity": capacity, "location": {"x": 100, "y": 110}},
                {"courier_id": "c2", "capacity": 1, "location": {"x": 390, "y": 390},
                 "token": "tok-c2"}]
    return town_body(couriers=couriers)


def state(svc, *order_ids):
    """Everything a refused report must leave as it was."""
    return (expect(svc.couriers(), 200).json(), svc.summary(),
            [expect(svc.order(o), 200).json() for o in order_ids])


def held_by_c1(svc, n, at=100):
    """Place orders at r1 (ready 600 s later), ticking each minute, until c1 holds n of
    them while none is ready yet; skips when the policy will not."""
    orders = []
    for i in range(12):
        resp = svc.place(at, dropoff={"x": 100 + 4 * i, "y": 130})
        if resp.status_code == 201:
            orders.append(resp.json()["order"])
        if len(expect(svc.courier("c1"), 200).json()["order_ids"]) >= n:
            break
        at += 10
    while len(expect(svc.courier("c1"), 200).json()["order_ids"]) < n:
        if not orders or at + 60 >= min(o["ready_at"] for o in orders):
            pytest.skip(f"the policy never gave c1 {n} orders before one was ready")
        at += 60
        expect(svc.tick(at), 200)
    return expect(svc.courier("c1"), 200).json(), orders, at


def test_unknown_or_unheld_order_is_wrong_order_before_anything_else(svc):
    expect(svc.reset(town()), 204)
    rec, orders, at = held_by_c1(svc, 1)
    held = rec["order_ids"][0]
    loose = [o["order_id"] for o in orders if o["order_id"] not in rec["order_ids"]]
    before = state(svc, held)
    # Unknown id, with an event that would also be early or not first: wrong_order wins.
    expect(svc.report("c1", "picked_up", "no-such-order", at), 409, "wrong_order")
    expect(svc.report("c1", "delivered", "no-such-order", at), 409, "wrong_order")
    # An order another courier holds, or nobody holds yet.
    expect(svc.report("c2", "picked_up", held, at), 409, "wrong_order")
    expect(svc.report("c2", "delivered", held, at), 409, "wrong_order")
    for oid in loose:
        expect(svc.report("c1", "picked_up", oid, at), 409, "wrong_order")
    assert state(svc, held) == before


def test_a_stop_that_is_not_first_is_wrong_state(svc):
    expect(svc.reset(town()), 204)
    rec, _orders, at = held_by_c1(svc, 1)
    first = rec["route"][0]
    assert first["action"] == "pickup"
    before = state(svc, first["order_id"])
    # Its dropoff is a later stop: wrong_state, even though delivered has no ready_at rule.
    expect(svc.report("c1", "delivered", first["order_id"], at), 409, "wrong_state")
    assert state(svc, first["order_id"]) == before


def test_wrong_state_comes_before_not_ready(svc):
    """With two orders held, the pickup that is not first is wrong_state even before its
    ready_at; the first pickup before its ready_at is not_ready."""
    expect(svc.reset(town()), 204)
    rec, orders, at = held_by_c1(svc, 2)
    ready = {o["order_id"]: o["ready_at"] for o in orders}
    route = rec["route"]
    first = route[0]
    later = [s for s in route[1:] if s["action"] == "pickup"]
    assert first["action"] == "pickup" and later, route
    early = at        # before any of them is ready
    assert early < min(ready.values())
    before = state(svc, *rec["order_ids"])
    expect(svc.report("c1", "picked_up", later[0]["order_id"], early), 409, "wrong_state")
    expect(svc.report("c1", "picked_up", first["order_id"], early), 409, "not_ready")
    expect(svc.report("c1", "delivered", first["order_id"], early), 409, "wrong_state")
    assert state(svc, *rec["order_ids"]) == before
    # At ready_at the first stop is allowed and leaves the route.
    ok = expect(svc.report("c1", "picked_up", first["order_id"], ready[first["order_id"]]),
                200).json()
    assert first not in ok["courier"]["route"]
    assert first["order_id"] in ok["courier"]["order_ids"]
    assert ok["courier"]["location"] == R1["location"]


def test_refusals_do_not_raise_the_time(svc):
    """A refused report changes nothing, its `at` included."""
    expect(svc.reset(town()), 204)
    _rec, _orders, at = held_by_c1(svc, 1)
    expect(svc.report("c1", "picked_up", "no-such-order", at + 5000), 409, "wrong_order")
    assert svc.summary()["at"] == at


def test_a_successful_report_shows_the_courier_after_its_answer(svc):
    """200 {courier, dispatches, routes}, the courier as that answer's dispatches and routes
    leave it: the same as reading the record right after."""
    expect(svc.reset(town()), 204)
    rec, orders, at = held_by_c1(svc, 1)
    first = rec["route"][0]
    ready = {o["order_id"]: o["ready_at"] for o in orders}[first["order_id"]]
    for i in range(3):        # more orders waiting, so the answer may dispatch some
        svc.place(at + 1 + i, dropoff={"x": 140, "y": 140 + i})
    answer = expect(svc.report("c1", "picked_up", first["order_id"], ready), 200).json()
    assert set(answer) == {"courier", "dispatches", "routes"}
    assert answer["courier"] == expect(svc.courier("c1"), 200).json()
    assert expect(svc.req("GET", "/couriers/c1", token=C1["token"]), 200).json() == \
        answer["courier"]
    listed = expect(svc.couriers(token=OPS), 200).json()["couriers"]
    assert [c for c in listed if c["courier_id"] == "c1"] == [answer["courier"]]
