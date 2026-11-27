"""The service's own rules against a scripted policy (scripted_policy.py), so that what no
real policy has to do still gets checked: several orders on board (pay floors for n = 1..4),
several dispatches to one courier in one answer, refusals with more than one held order, and
a policy that asks for what the Routes rules forbid.

These tests start the service from this folder's source (`python -m app.main`) on a free
local port with DISPATCH_POLICY=scripted_policy:Policy, and talk to it over HTTP only.
"""
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

import httpx
import pytest

from conftest import OPS, U1, Service, expect, town_body
from scripted_policy import rogue_route
from shadow import Driver

HERE = pathlib.Path(__file__).resolve().parent
R1 = {"restaurant_id": "r1", "location": {"x": 100, "y": 100}, "prep_seconds": 600}
DROPS = [{"x": 107, "y": 100}, {"x": 107, "y": 105}, {"x": 110, "y": 105},
         {"x": 110, "y": 112}]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def scripted(request):
    """A local service with the scripted policy in the mode the test names."""
    mode = request.param
    port = free_port()
    with tempfile.TemporaryDirectory() as data:
        env = {**os.environ, "PORT": str(port), "DATA_DIR": os.path.join(data, "state"),
               "DISPATCH_POLICY": "scripted_policy:Policy", "DISPATCH_SCRIPT": mode,
               "PYTHONPATH": str(HERE)}
        log = open(os.path.join(data, "service.log"), "w+b")  # pylint: disable=consider-using-with
        proc = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=HERE.parent, env=env,
                                stdout=log, stderr=subprocess.STDOUT)
        svc = Service(f"http://127.0.0.1:{port}")
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    if svc.req("GET", "/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                assert proc.poll() is None and time.monotonic() < deadline, "did not start"
                time.sleep(0.1)
            yield svc
        finally:
            svc.close()
            proc.terminate()
            proc.wait(timeout=10)
            log.seek(0)
            err = log.read()
            log.close()
            assert b"Traceback" not in err, err.decode(errors="replace")[-3000:]


def town(capacity=4, more=()):
    couriers = [{"courier_id": "c1", "capacity": capacity, "location": dict(R1["location"]),
                 "token": "tok-c1"}, *more]
    return town_body(restaurants=[R1], couriers=couriers)


def four_on_board(svc):
    """c1 (capacity 4, at r1) gets o1..o4 in one tick answer, in that order."""
    expect(svc.reset(town()), 204)
    ids = []
    for i, drop in enumerate(DROPS):
        body = expect(svc.place(101 + i, dropoff=drop, price=9000), 201).json()
        assert body["dispatches"] == [] and body["routes"] == []
        ids.append(body["order"]["order_id"])
    tick = expect(svc.tick(120), 200).json()
    return ids, tick


@pytest.mark.parametrize("scripted", ["batch"], indirect=True)
def test_several_dispatches_to_one_courier_in_one_answer(scripted):
    ids, tick = four_on_board(scripted)
    assert tick["dispatches"] == [{"courier_id": "c1", "order_id": i} for i in ids]
    rec = expect(scripted.courier("c1"), 200).json()
    assert rec["order_ids"] == ids                  # in the order of the answer's dispatches
    assert rec["route"] == [{"order_id": i, "action": a} for i in ids
                            for a in ("pickup", "dropoff")]      # each added to the end
    assert rec["status"] == "to_pickup" and rec["order_id"] == ids[0]


@pytest.mark.parametrize("scripted", ["pickups_first"], indirect=True)
def test_refusal_order_with_four_held(scripted):
    ids, _ = four_on_board(scripted)
    rec = expect(scripted.courier("c1"), 200).json()
    assert [s["action"] for s in rec["route"]] == ["pickup"] * 4 + ["dropoff"] * 4
    first, later = rec["route"][0]["order_id"], rec["route"][1]["order_id"]
    before = expect(scripted.couriers(), 200).json(), scripted.summary()
    expect(scripted.report("c1", "picked_up", "nope", 130, token="tok-c1"), 409, "wrong_order")
    expect(scripted.report("c1", "picked_up", later, 130, token="tok-c1"), 409, "wrong_state")
    expect(scripted.report("c1", "delivered", first, 130, token="tok-c1"), 409, "wrong_state")
    expect(scripted.report("c1", "picked_up", first, 130, token="tok-c1"), 409, "not_ready")
    assert (expect(scripted.couriers(), 200).json(), scripted.summary()) == before
    assert first == ids[0] and later == ids[1]


@pytest.mark.parametrize("scripted", ["pickups_first"], indirect=True)
def test_shared_travel_floors_with_four_three_two_and_one_on_board(scripted):
    """c1 picks up o1..o4 at r1, then drops them off in turn. The legs, from the dropoff
    positions in DROPS: r1->d1 7 blocks with 4 on board (17 each), d1->d2 5 blocks with 3
    (16 each), d2->d3 3 blocks with 2 (15 each), d3->d4 7 blocks alone (70). The trips
    between pickups are 0 blocks."""
    body = town()
    expect(scripted.reset(body), 204)
    orders = [(101 + i, "r1", d, 9000, U1["token"]) for i, d in enumerate(DROPS)]
    shadow = Driver(scripted, body, orders).play()
    shadow.verify(scripted, OPS)
    assert shadow.loads_seen == {1, 2, 3, 4}
    entries = expect(scripted.ledger(), 200).json()["entries"]
    assert [e["courier"] for e in entries] == [600 + 17, 600 + 17 + 16, 600 + 17 + 16 + 15,
                                              600 + 17 + 16 + 15 + 70]
    assert all(e["restaurant"] == 6300 and e["platform"] == 2700 - e["courier"]
               for e in entries)


@pytest.mark.parametrize("scripted", ["rogue"], indirect=True)
def test_the_service_refuses_what_the_routes_rules_forbid(scripted):
    """Every answer stays valid (the shadow model checks each one), however the policy
    misbehaves; a day still adds up."""
    more = [{"courier_id": "c2", "capacity": 1, "location": {"x": 104, "y": 100},
             "token": "tok-c2"},
            {"courier_id": "c3", "capacity": 2, "location": {"x": 96, "y": 103},
             "token": "tok-c3"}]
    body = town(capacity=3, more=more)
    expect(scripted.reset(body), 204)
    orders = [(101 + 37 * i, "r1", {"x": 100 + (5 * i) % 17, "y": 96 + (3 * i) % 11},
               8000, U1["token"]) for i in range(14)]
    shadow = Driver(scripted, body, orders).play()
    shadow.verify(scripted, OPS)
    assert shadow.batched_responses > 0
    assert all(o["delivered_at"] is not None for o in shadow.orders.values())


@pytest.mark.parametrize("scripted", ["rogue"], indirect=True)
def test_a_courier_on_its_way_keeps_its_next_stop_but_may_reorder_on_its_report(scripted):
    expect(scripted.reset(town()), 204)
    for i, drop in enumerate(DROPS):
        expect(scripted.place(101 + i, dropoff=drop, price=9000), 201)
    first = expect(scripted.tick(120), 200).json()
    route = expect(scripted.courier("c1"), 200).json()["route"]
    # c1 was idle before this answer, so any valid route may be given here.
    assert route == [r for r in first["routes"] if r["courier_id"] == "c1"][0]["stops"]
    for at in (180, 240, 300):        # on its way: the rogue's new first stops are refused
        expect(scripted.tick(at), 200)
        now = expect(scripted.courier("c1"), 200).json()["route"]
        assert now[0] == route[0], (at, now, route)
    ready = expect(scripted.order(route[0]["order_id"]), 200).json()["ready_at"]
    answer = expect(scripted.report("c1", "picked_up", route[0]["order_id"], ready,
                                    token="tok-c1"), 200).json()
    held = answer["courier"]["order_ids"]
    want = [{"order_id": o, "action": a}
            for o, a in rogue_route(held, {route[0]["order_id"]}, ready)]
    assert answer["courier"]["route"] == want      # its own report: all may be reordered
