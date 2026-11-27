"""In-process checks of the delivery estimates (stage-3 spec: Delivery estimates), with a
scripted policy so that every dispatch happens at a known time and every expected `eta` is
worked out by hand.

    python -m pytest stage-3/tools/test_eta.py
"""
from __future__ import annotations

import itertools
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.eta import courier_etas, order_eta  # noqa: E402
from app.service import Request, Service  # noqa: E402

OPS = "ops-token"
KEYS = itertools.count(1)


class Scripted:
    """Dispatches what the test queued, in the next response that calls decide()."""

    def __init__(self):
        self.next = []

    def admit(self, state, order):  # pylint: disable=unused-argument
        return True

    def decide(self, state):  # pylint: disable=unused-argument
        return self.next.pop(0) if self.next else ([], {})


def call(svc, method, path, token=None, body=None, query=None):
    headers = {"idempotency-key": f"key-{next(KEYS)}", "content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    raw = json.dumps(body).encode() if body is not None else b""
    return svc.handle(Request(method, [p for p in path.split("/") if p], query or {}, headers,
                              raw))


def make(tmp_path, traffic=None):
    """r1 at (100, 100), 600 s of preparation; c1 (capacity 2) 10 blocks west of it. Every
    dropoff is 10 blocks east of r1 unless given."""
    svc = Service(str(tmp_path / "day"))
    svc.policy = Scripted()
    status, body = call(svc, "POST", "/_test/reset", body={
        "restaurants": [{"restaurant_id": "r1", "location": {"x": 100, "y": 100},
                         "prep_seconds": 600}],
        "couriers": [{"courier_id": "c1", "location": {"x": 90, "y": 100}, "token": "k1",
                      "capacity": 2}],
        "customers": [{"customer_id": "u1", "token": "cu1"}], "ops_token": OPS})
    assert status == 204, body
    if traffic is not None:             # the core's reset reads `traffic` (S3-T1)
        svc.state.traffic = [list(e) for e in traffic]
        svc.state.reindex()
    return svc


def place(svc, at, dispatch=False, dropoff=(110, 100)):
    if dispatch:
        svc.policy.next.append(([("c1", f"o{svc.state.next_order:06}")], {}))
    status, body = call(svc, "POST", "/orders", "cu1", {
        "at": at, "restaurant_id": "r1", "dropoff": {"x": dropoff[0], "y": dropoff[1]},
        "price": 9000})
    assert status == 201, body
    return body


def report(svc, event, order_id, at):
    status, body = call(svc, "POST", "/couriers/c1/reports", "k1",
                        {"event": event, "order_id": order_id, "at": at})
    assert status == 200, body
    return body


def tick(svc, at):
    status, body = call(svc, "POST", "/ticks", OPS, {"at": at})
    assert status == 200, body
    return body


def read(svc, order_id):
    """The order's `eta` from GET /orders/{id}; GET /orders lists the same record."""
    status, one = call(svc, "GET", f"/orders/{order_id}", OPS)
    assert status == 200, one
    status, page = call(svc, "GET", "/orders", OPS, query={"limit": "200"})
    assert status == 200, page
    assert next(o for o in page["orders"] if o["order_id"] == order_id) == one
    return one["eta"]


def test_an_order_dispatched_in_its_own_answer_carries_its_eta(tmp_path):
    """Placed and dispatched at 10: c1 reaches r1 at 210, waits for 610, drops at 810."""
    svc = make(tmp_path)
    body = place(svc, 10, dispatch=True)
    assert body["order"]["status"] == "dispatched" and body["order"]["eta"] == 810
    assert read(svc, body["order"]["order_id"]) == 810


def test_a_placed_order_has_no_eta(tmp_path):
    svc = make(tmp_path)
    body = place(svc, 10)
    assert "eta" in body["order"] and body["order"]["eta"] is None
    assert read(svc, body["order"]["order_id"]) is None


def test_each_trip_takes_the_rate_when_it_starts(tmp_path):
    """The rate turns to 60 s at 100: the trip to r1 leaves at 10 and takes 200 s; the one
    to the dropoff leaves at 610 and takes 600 s."""
    svc = make(tmp_path, traffic=[[0, 20], [100, 60]])
    oid = place(svc, 10, dispatch=True)["order"]["order_id"]
    assert read(svc, oid) == 610 + 600


def test_an_unreported_stop_is_made_no_earlier_than_the_highest_at(tmp_path):
    svc = make(tmp_path)
    oid = place(svc, 10, dispatch=True)["order"]["order_id"]
    tick(svc, 1500)
    assert read(svc, oid) == 1700
    report(svc, "picked_up", oid, 1510)
    assert read(svc, oid) == 1710
    report(svc, "delivered", oid, 1700)
    assert read(svc, oid) is None


def test_after_a_late_report_the_courier_leaves_at_the_highest_at(tmp_path):
    svc = make(tmp_path)
    oid = place(svc, 10, dispatch=True)["order"]["order_id"]
    tick(svc, 900)
    report(svc, "picked_up", oid, 700)          # late: it leaves r1 at 900
    assert read(svc, oid) == 1100


def test_a_route_of_two_orders(tmp_path):
    """o1 and o2 dispatched together at the tick at 60, route p1 p2 d1 d2: r1 at 260, p1
    waits for 610, p2 for 620, d1 at 820, d2 10 blocks further at 1020."""
    svc = make(tmp_path)
    o1 = place(svc, 10)["order"]["order_id"]
    o2 = place(svc, 20, dispatch=False, dropoff=(110, 110))["order"]["order_id"]
    svc.policy.next.append(([("c1", o1), ("c1", o2)],
                            {"c1": [(o1, "pickup"), (o2, "pickup"), (o1, "dropoff"),
                                    (o2, "dropoff")]}))
    tick(svc, 60)
    route = [(s["order_id"], s["action"]) for s in svc.state.couriers["c1"].route]
    assert route == [(o1, "pickup"), (o2, "pickup"), (o1, "dropoff"), (o2, "dropoff")]
    assert read(svc, o1) == 820 and read(svc, o2) == 1020
    assert courier_etas(svc.state, svc.state.couriers["c1"]) == {o1: 820, o2: 1020}


def test_a_read_of_the_past_has_no_eta(tmp_path):
    svc = make(tmp_path)
    oid = place(svc, 10, dispatch=True)["order"]["order_id"]
    tick(svc, 120)
    assert read(svc, oid) == 810
    status, then = call(svc, "GET", f"/orders/{oid}", OPS, query={"as_of": "60"})
    assert status == 200 and then["status"] == "dispatched" and then["eta"] is None
    assert order_eta(svc.state, svc.state.orders[oid]) == 810
