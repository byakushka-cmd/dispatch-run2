"""In-process checks of the stage-2 core that a black-box suite cannot make: the service
must enforce capacity, the route rules and the on-way rule against a policy that breaks
them on purpose, refuse reports in the spec's order, and share travel pay.

    python -m pytest stage-2/tools/test_core.py
"""
from __future__ import annotations

import itertools
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.service import Request, Service  # noqa: E402  pylint: disable=wrong-import-position

OPS = "ops-token"
P, D = "pickup", "dropoff"
KEYS = itertools.count(1)


class Scripted:
    """Answers decide() with what the test queued, then with nothing."""

    def __init__(self):
        self.next = []

    def admit(self, state, order):  # pylint: disable=unused-argument
        return True

    def decide(self, state):  # pylint: disable=unused-argument
        return self.next.pop(0) if self.next else ([], {})


def town(capacity=2):
    return {"restaurants": [
        {"restaurant_id": "r1", "location": {"x": 100, "y": 100}, "prep_seconds": 600},
        {"restaurant_id": "r2", "location": {"x": 130, "y": 100}, "prep_seconds": 600}],
        "couriers": [{"courier_id": "c1", "location": {"x": 90, "y": 100}, "token": "k1",
                      "capacity": capacity},
                     {"courier_id": "c2", "location": {"x": 80, "y": 100}, "token": "k2"}],
        "customers": [{"customer_id": "u1", "token": "cu1"}], "ops_token": OPS}


def call(svc, method, path, token=None, body=None):
    headers = {"idempotency-key": f"key-{next(KEYS)}", "content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    raw = json.dumps(body).encode() if body is not None else b""
    return svc.handle(Request(method, [p for p in path.split("/") if p], {}, headers, raw))


def place(svc, at, restaurant="r1", x=110, y=100, price=5000):
    status, body = call(svc, "POST", "/orders", "cu1", {
        "at": at, "restaurant_id": restaurant, "dropoff": {"x": x, "y": y}, "price": price})
    assert status == 201, body
    return body


def report(svc, event, order_id, at, courier="c1", token="k1"):
    return call(svc, "POST", f"/couriers/{courier}/reports", token,
                {"event": event, "order_id": order_id, "at": at})


def tick(svc, at):
    status, body = call(svc, "POST", "/ticks", OPS, {"at": at})
    assert status == 200, body
    return body


def stop(order_id, action):
    return {"order_id": order_id, "action": action}


def make(tmp_path, capacity=2, name="day"):
    svc = Service(str(tmp_path / name), "greedy")
    svc.policy = Scripted()
    assert call(svc, "POST", "/_test/reset", body=town(capacity))[0] == 204
    return svc


@pytest.fixture(name="svc")
def fixture_svc(tmp_path):
    return make(tmp_path)


def two_held(svc):
    """c1 (capacity 2) holds o1 and o2, on its way to o1's pickup."""
    svc.policy.next = [([("c1", "o000001")], {})]
    first = place(svc, 100)
    svc.policy.next = [([("c1", "o000002"), ("c1", "o000002"), ("c2", "o000002")], {})]
    second = place(svc, 110)
    return first, second


def test_dispatches_append_and_an_order_is_named_once(svc):
    first, second = two_held(svc)
    o1, o2 = first["order"]["order_id"], second["order"]["order_id"]
    assert first["routes"] == [{"courier_id": "c1", "stops": [stop(o1, P), stop(o1, D)]}]
    assert second["dispatches"] == [{"courier_id": "c1", "order_id": o2}]
    assert second["routes"] == [{"courier_id": "c1", "stops": [
        stop(o1, P), stop(o1, D), stop(o2, P), stop(o2, D)]}]
    svc.policy.next = [([("c1", "o000003")], {})]
    third = place(svc, 120)
    assert third["dispatches"] == [] and third["routes"] == []      # c1 is full
    record = call(svc, "GET", "/couriers/c1", OPS)[1]
    assert record["capacity"] == 2 and record["order_ids"] == [o1, o2]
    assert record["status"] == "to_pickup" and record["order_id"] == o1


def test_a_courier_on_its_way_keeps_its_next_stop(svc):
    two_held(svc)
    o1, o2 = "o000001", "o000002"
    svc.policy.next = [([], {"c1": [(o2, P), (o1, P), (o1, D), (o2, D)]})]
    assert tick(svc, 130)["routes"] == []
    assert svc.state.couriers["c1"].route[0] == stop(o1, P)
    svc.policy.next = [([], {"c1": [(o1, P), (o2, P), (o2, D), (o1, D)]})]
    assert tick(svc, 140)["routes"] == [{"courier_id": "c1", "stops": [
        stop(o1, P), stop(o2, P), stop(o2, D), stop(o1, D)]}]


@pytest.mark.parametrize("bad", [
    [("o000001", P), ("o000002", D), ("o000002", P), ("o000001", D)],      # dropoff first
    [("o000001", P), ("o000002", P), ("o000001", D)],                      # a stop missing
    [("o000001", P), ("o000001", D), ("o000002", P), ("o000002", D),
     ("o000003", P), ("o000003", D)],                                      # an order not held
    [("o000001", P), ("o000001", D), ("o000002", P), ("o000002", D),
     ("o000002", D)],                                                      # a stop twice
    [("o000001", "fly"), ("o000001", D), ("o000002", P), ("o000002", D)],  # no such action
    "junk"])
def test_an_invalid_route_is_ignored(svc, bad):
    two_held(svc)
    place(svc, 120)
    before = list(svc.state.couriers["c1"].route)
    svc.policy.next = [([], {"c1": bad})]
    assert tick(svc, 150)["routes"] == []
    assert svc.state.couriers["c1"].route == before


def test_report_refusals_come_in_the_spec_order(svc):
    two_held(svc)
    third = place(svc, 120)["order"]["order_id"]
    cases = [("picked_up", "o99", 700, "wrong_order"),       # unknown id
             ("picked_up", third, 160, "wrong_order"),       # not held, and early
             ("picked_up", "o000002", 160, "wrong_state"),   # not the first stop, and early
             ("delivered", "o000001", 800, "wrong_state"),   # its dropoff is not first
             ("picked_up", "o000001", 650, "not_ready")]     # first stop, before ready_at
    for event, order_id, at, code in cases:
        status, body = report(svc, event, order_id, at)
        assert (status, body["error"]["code"]) == (409, code), (event, order_id, body)
    assert svc.state.couriers["c1"].route[0] == stop("o000001", P)
    assert svc.state.at == 120


def test_own_report_may_reorder_and_travel_pay_is_shared(svc):
    two_held(svc)
    o1, o2 = "o000001", "o000002"
    svc.policy.next = [([], {"c1": [(o2, P), (o2, D), (o1, D)]})]
    status, body = report(svc, "picked_up", o1, 700)      # (90,100) -> r1: nothing on board
    assert status == 200 and body["courier"]["route"][0] == stop(o2, P)
    assert body["routes"] == [{"courier_id": "c1", "stops": [stop(o2, P), stop(o2, D),
                                                             stop(o1, D)]}]
    assert svc.state.orders[o1].pay == 0
    assert report(svc, "picked_up", o2, 710)[0] == 200    # 0 blocks with o1 on board
    assert report(svc, "delivered", o2, 900)[0] == 200    # 10 blocks shared by 2
    assert svc.state.orders[o1].pay == 50 and svc.state.orders[o2].pay == 50
    entry = [e for e in call(svc, "GET", "/ledger", OPS)[1]["entries"]
             if e["order_id"] == o2][0]
    assert entry["courier"] == min(600 + 50, entry["price"] - entry["restaurant"])
    status, body = report(svc, "delivered", o1, 905)      # 0 blocks
    assert status == 200 and body["courier"]["status"] == "idle"
    assert body["courier"]["order_ids"] == [] and body["courier"]["route"] == []
    assert svc.state.orders[o1].pay == 50
    status, body = report(svc, "delivered", o1, 906)      # again, under a new key
    assert (status, body["error"]["code"]) == (409, "wrong_order")


def test_on_way_and_pay_survive_a_restart_and_an_export(tmp_path):
    svc = make(tmp_path)
    two_held(svc)
    report(svc, "picked_up", "o000001", 700)
    before = svc.state.to_dict()
    again = Service(str(tmp_path / "day"), "greedy")
    assert again.state.to_dict() == before
    courier = again.state.couriers["c1"]
    assert courier.on_way and courier.left_at == 700
    document = call(again, "GET", "/_test/export")[1]
    other = make(tmp_path, capacity=1, name="other")
    assert call(other, "POST", "/_test/import", body=document)[0] == 204
    assert other.state.to_dict() == before


def test_the_overdue_safety_net_shows_its_route(svc):
    order_id = place(svc, 100)["order"]["order_id"]
    assert tick(svc, 1800)["dispatches"] == []               # at promised_by: not yet late
    body = tick(svc, 1801)
    assert body["dispatches"] == [{"courier_id": "c1", "order_id": order_id}]
    assert body["routes"] == [{"courier_id": "c1", "stops": [stop(order_id, P),
                                                             stop(order_id, D)]}]


def test_a_route_applies_after_the_same_responses_dispatches(tmp_path):
    svc = make(tmp_path, capacity=3)
    first = place(svc, 100)["order"]["order_id"]
    svc.policy.next = [([("c1", "o000001"), ("c1", "o000002")],
                        {"c1": [("o000002", P), ("o000001", P), ("o000001", D),
                                ("o000002", D)]})]
    body = place(svc, 110, restaurant="r2")
    second = body["order"]["order_id"]
    assert body["dispatches"] == [{"courier_id": "c1", "order_id": first},
                                  {"courier_id": "c1", "order_id": second}]
    assert body["routes"] == [{"courier_id": "c1", "stops": [
        stop(second, P), stop(first, P), stop(first, D), stop(second, D)]}]
    courier = svc.state.couriers["c1"]
    assert courier.order_ids == [first, second] and courier.on_way and courier.left_at == 110


def test_only_ops_lists_the_couriers(svc):
    status, body = call(svc, "GET", "/couriers", OPS)
    assert status == 200 and [c["courier_id"] for c in body["couriers"]] == ["c1", "c2"]
    assert call(svc, "GET", "/couriers", "k1")[0] == 403
    assert call(svc, "GET", "/couriers")[0] == 401


@pytest.mark.parametrize("capacity, status", [(0, 422), (5, 422), ("2", 422), (True, 422),
                                              (1.5, 422), (4, 204)])
def test_reset_checks_capacity(tmp_path, capacity, status):
    svc = Service(str(tmp_path / "day"), "greedy")
    assert call(svc, "POST", "/_test/reset", body=town(capacity))[0] == status
