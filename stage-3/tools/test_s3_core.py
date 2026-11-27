"""In-process checks of the stage-3 core: traffic and shifts in the reset, scheduled orders,
late reports, and dispatches only to couriers on shift (stage-3 spec: Traffic, Shifts,
Scheduled orders, Late reports).

    python -m pytest stage-3/tools/test_s3_core.py
"""
from __future__ import annotations

import itertools
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import order_value  # noqa: E402
from app.service import Request, Service  # noqa: E402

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


def town(**extra):
    """r1 at (100, 100) with 600 s of preparation; c1 (capacity 2) at (90, 100), c2 at
    (80, 100). The dropoff of `place` is 10 blocks from r1."""
    body = {"restaurants": [
        {"restaurant_id": "r1", "location": {"x": 100, "y": 100}, "prep_seconds": 600}],
        "couriers": [{"courier_id": "c1", "location": {"x": 90, "y": 100}, "token": "k1",
                      "capacity": 2},
                     {"courier_id": "c2", "location": {"x": 80, "y": 100}, "token": "k2"}],
        "customers": [{"customer_id": "u1", "token": "cu1"}], "ops_token": OPS}
    body.update(extra)
    return body


def call(svc, method, path, token=None, body=None, query=None):
    headers = {"idempotency-key": f"key-{next(KEYS)}", "content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    raw = json.dumps(body).encode() if body is not None else b""
    return svc.handle(Request(method, [p for p in path.split("/") if p], query or {}, headers,
                              raw))


def order_body(at, **extra):
    return {"at": at, "restaurant_id": "r1", "dropoff": {"x": 110, "y": 100}, "price": 9000,
            **extra}


def place(svc, at, **extra):
    status, body = call(svc, "POST", "/orders", "cu1", order_body(at, **extra))
    assert status == 201, body
    return body


def report(svc, event, order_id, at, courier="c1"):
    return call(svc, "POST", f"/couriers/{courier}/reports", f"k{courier[1:]}",
                {"event": event, "order_id": order_id, "at": at})


def tick(svc, at):
    status, body = call(svc, "POST", "/ticks", OPS, {"at": at})
    assert status == 200, body
    return body


def make(tmp_path, name="day", **extra):
    svc = Service(str(tmp_path / name), "greedy")
    svc.policy = Scripted()
    status, body = call(svc, "POST", "/_test/reset", body=town(**extra))
    assert status == 204, body
    return svc


def reset_status(tmp_path, **extra):
    svc = Service(str(tmp_path / "reset"), "greedy")
    return call(svc, "POST", "/_test/reset", body=town(**extra))


# -- Traffic -------------------------------------------------------------------------------
@pytest.mark.parametrize("traffic", [
    [],                                                                 # no entry
    [{"from": 60, "seconds_per_block": 20}],                            # first from is not 0
    [{"from": 0, "seconds_per_block": 20}, {"from": 0, "seconds_per_block": 30}],
    [{"from": 0, "seconds_per_block": 20}, {"from": 900, "seconds_per_block": 30},
     {"from": 600, "seconds_per_block": 25}],                           # from falls
    [{"from": 0, "seconds_per_block": 4}],
    [{"from": 0, "seconds_per_block": 121}],
    [{"from": 0, "seconds_per_block": 20.5}],
    [{"from": 0, "seconds_per_block": True}],
    [{"from": 0}],
    [{"from": 0, "seconds_per_block": 20, "until": 10}],
    [[0, 20]],
    {"from": 0, "seconds_per_block": 20},
    None])
def test_a_bad_traffic_table_is_refused(tmp_path, traffic):
    status, body = reset_status(tmp_path, traffic=traffic)
    assert status == 422 and body["error"]["code"] == "validation_failed"


def test_the_rate_is_the_last_entry_whose_from_is_at_most_t(tmp_path):
    svc = make(tmp_path, traffic=[{"from": 0, "seconds_per_block": 5},
                                  {"from": 600, "seconds_per_block": 120},
                                  {"from": 700, "seconds_per_block": 30}])
    assert [svc.state.rate(t) for t in (0, 599, 600, 699, 700, 10 ** 6)] == \
        [5, 5, 120, 120, 30, 30]
    assert svc.state.travel(100, 100, 110, 100, 650) == 1200    # 10 blocks at 120 s


def test_without_traffic_a_block_takes_20_seconds(tmp_path):
    svc = make(tmp_path)
    assert svc.state.traffic == [[0, 20]]
    assert place(svc, 0)["order"]["promised_by"] == 600 + 10 * 20 + 900


def test_the_promise_uses_the_rate_at_ready_at(tmp_path):
    """Placed at 0 under 20 s a block; ready at 600, when a block takes 40 s."""
    svc = make(tmp_path, traffic=[{"from": 0, "seconds_per_block": 20},
                                  {"from": 600, "seconds_per_block": 40}])
    order = place(svc, 0)["order"]
    assert order["ready_at"] == 600 and order["promised_by"] == 600 + 10 * 40 + 900
    before = place(svc, 1)["order"]          # ready at 601: still 40 s
    assert before["promised_by"] == 601 + 400 + 900


def test_the_courier_share_still_counts_blocks(tmp_path):
    svc = make(tmp_path, traffic=[{"from": 0, "seconds_per_block": 90}])
    svc.policy.next = [([("c1", "o000001")], {})]
    place(svc, 0)
    assert report(svc, "picked_up", "o000001", 600)[0] == 200
    assert report(svc, "delivered", "o000001", 1500)[0] == 200
    assert svc.state.orders["o000001"].pay == 10 * 10       # 10 blocks, 10 agorot each


# -- Shifts --------------------------------------------------------------------------------
def shifted(c1=None, c2=None):
    couriers = town()["couriers"]
    for courier, shift in zip(couriers, (c1, c2)):
        if shift is not None:
            courier["shift"] = shift
    return couriers


@pytest.mark.parametrize("shift", [
    {"start": 100, "end": 100}, {"start": 200, "end": 100}, {"start": -1, "end": 100},
    {"start": 0}, {"start": 0, "end": 10, "break": 5}, {"start": 0, "end": 10.0},
    {"start": False, "end": 10}, [0, 10], None])
def test_a_bad_shift_is_refused(tmp_path, shift):
    couriers = town()["couriers"]
    couriers[0]["shift"] = shift
    status, body = reset_status(tmp_path, couriers=couriers)
    assert status == 422 and body["error"]["code"] == "validation_failed"


def test_the_courier_record_carries_its_shift(tmp_path):
    svc = make(tmp_path, couriers=shifted(c1={"start": 3600, "end": 28800}))
    assert call(svc, "GET", "/couriers/c1", OPS)[1]["shift"] == {"start": 3600, "end": 28800}
    assert call(svc, "GET", "/couriers/c2", OPS)[1]["shift"] is None
    listed = call(svc, "GET", "/couriers", OPS)[1]["couriers"]
    assert [c["shift"] for c in listed] == [{"start": 3600, "end": 28800}, None]


def test_a_dispatch_to_a_courier_off_shift_is_not_made(tmp_path):
    """c1 works from 1000 to 2000: before 1000 and from 2000 on it gets nothing."""
    svc = make(tmp_path, couriers=shifted(c1={"start": 1000, "end": 2000}))
    svc.policy.next = [([("c1", "o000001")], {})]
    assert place(svc, 999)["dispatches"] == []
    svc.policy.next = [([("c1", "o000001")], {})]
    assert tick(svc, 1000)["dispatches"] == [{"courier_id": "c1", "order_id": "o000001"}]
    place(svc, 1999)
    place(svc, 2000)
    svc.policy.next = [([("c1", "o000002")], {})]
    assert tick(svc, 2000)["dispatches"] == []
    assert svc.state.orders["o000002"].status == "placed"


def test_a_courier_keeps_its_orders_and_route_after_its_shift(tmp_path):
    svc = make(tmp_path, couriers=shifted(c1={"start": 0, "end": 700}))
    svc.policy.next = [([("c1", "o000001")], {})]
    place(svc, 0)
    tick(svc, 5000)
    assert report(svc, "picked_up", "o000001", 5000)[0] == 200
    status, body = report(svc, "delivered", "o000001", 5300)
    assert status == 200 and body["courier"]["delivered_count"] == 1


def test_the_safety_net_skips_couriers_off_shift(tmp_path):
    """o1 is overdue from 1701. c1 starts at 3000; c2 works until 1000: nobody is on shift
    and idle until 3000, when the net gives it to c1."""
    svc = make(tmp_path, couriers=shifted(c1={"start": 3000, "end": 9000},
                                          c2={"start": 0, "end": 1000}))
    place(svc, 0)
    assert tick(svc, 2000)["dispatches"] == []
    assert tick(svc, 3000)["dispatches"] == [{"courier_id": "c1", "order_id": "o000001"}]


def test_the_shift_counts_at_the_highest_accepted_at(tmp_path):
    """c1 works until 2000 and holds o1. Its late reports at 700 and 1500 arrive when the
    highest accepted at is 3000: it was on shift when it made the stops but is not when the
    response's dispatches are made, so neither the policy nor the net gives it the overdue
    o2 (stage 3: dispatches are made at the highest accepted at)."""
    svc = make(tmp_path, couriers=shifted(c1={"start": 0, "end": 2000},
                                          c2={"start": 0, "end": 1}))
    svc.policy.next = [([("c1", "o000001")], {})]
    place(svc, 0)
    place(svc, 600)             # o2: promised by 600 + 600 + 200 + 900 = 2300
    assert tick(svc, 3000)["dispatches"] == []           # c1 holds o1, c2 is off shift
    assert report(svc, "picked_up", "o000001", 700)[0] == 200
    svc.policy.next = [([("c1", "o000002")], {})]
    status, body = report(svc, "delivered", "o000001", 1500)
    assert status == 200 and body["dispatches"] == [] and body["courier"]["status"] == "idle"
    assert svc.state.orders["o000002"].status == "placed"


def test_the_net_takes_a_courier_on_shift_at_the_highest_at_not_the_reports(tmp_path):
    """The converse edge: an idle courier whose shift has started by the highest accepted at
    (3000) but not by the late report's at (700) is on shift for that report's response.
    Requests cannot reach this state (the request that raised the time would have run the
    net already), so the test sets c1's shift directly; it tells `state.at` from the
    request's `at`."""
    svc = make(tmp_path, couriers=shifted(c1={"start": 5000, "end": 9000}))
    svc.policy.next = [([("c2", "o000001")], {})]
    place(svc, 0)
    place(svc, 600)             # o2: promised by 2300
    assert tick(svc, 3000)["dispatches"] == []           # c1 is off shift, c2 holds o1
    svc.state.couriers["c1"].shift = {"start": 2500, "end": 9000}
    status, body = report(svc, "picked_up", "o000001", 700, courier="c2")
    assert status == 200 and body["dispatches"] == [
        {"courier_id": "c1", "order_id": "o000002"}]
    assert svc.state.orders["o000002"].dispatched_at == 3000


# -- Scheduled orders -------------------------------------------------------------------------
def test_a_scheduled_order_is_ready_when_scheduled(tmp_path):
    svc = make(tmp_path, traffic=[{"from": 0, "seconds_per_block": 20},
                                  {"from": 5000, "seconds_per_block": 30}])
    order = place(svc, 100, scheduled_for=5000)["order"]
    assert order["scheduled_for"] == 5000 and order["ready_at"] == 5000
    assert order["promised_by"] == 5000 + 10 * 30 + 900
    plain = place(svc, 100)["order"]
    assert plain["scheduled_for"] is None and plain["ready_at"] == 700
    assert call(svc, "GET", "/orders/o000001", OPS)[1]["scheduled_for"] == 5000


def test_scheduled_for_may_be_exactly_at_plus_prep(tmp_path):
    svc = make(tmp_path)
    assert place(svc, 100, scheduled_for=700)["order"]["ready_at"] == 700


@pytest.mark.parametrize("value", [699, -5, 800.0, "800", True, None])
def test_a_scheduled_for_too_early_or_not_an_integer_is_refused(tmp_path, value):
    svc = make(tmp_path)
    status, body = call(svc, "POST", "/orders", "cu1", order_body(100, scheduled_for=value))
    assert status == 422 and body["error"]["code"] == "validation_failed"
    assert not svc.state.orders and svc.state.at == 0


def test_a_scheduled_order_cannot_be_picked_up_before_it_is_ready(tmp_path):
    svc = make(tmp_path)
    svc.policy.next = [([("c1", "o000001")], {})]
    place(svc, 0, scheduled_for=3000)
    assert report(svc, "picked_up", "o000001", 2999)[1]["error"]["code"] == "not_ready"
    assert report(svc, "picked_up", "o000001", 3000)[0] == 200


# -- Late reports -------------------------------------------------------------------------
def late_day(tmp_path):
    """c1 holds o1 (dispatched at 0, ready at 600); the service's time is then 2000."""
    svc = make(tmp_path)
    svc.policy.next = [([("c1", "o000001")], {})]
    place(svc, 0)
    tick(svc, 2000)
    return svc


def test_a_late_report_takes_effect_at_its_own_at(tmp_path):
    svc = late_day(tmp_path)
    status, body = report(svc, "picked_up", "o000001", 700)
    assert status == 200 and body["courier"]["location"] == {"x": 100, "y": 100}
    assert svc.state.orders["o000001"].picked_up_at == 700
    assert svc.state.at == 2000                       # not lowered
    assert call(svc, "POST", "/ticks", OPS, {"at": 1999})[1]["error"]["code"] == "stale_time"
    assert report(svc, "delivered", "o000001", 900)[0] == 200
    assert svc.state.orders["o000001"].delivered_at == 900
    assert call(svc, "GET", "/orders/o000001", OPS)[1]["delivered_at"] == 900


def test_a_report_before_the_couriers_previous_one_is_stale(tmp_path):
    svc = late_day(tmp_path)
    assert report(svc, "picked_up", "o000001", 700)[0] == 200
    status, body = report(svc, "delivered", "o000001", 699)
    assert status == 409 and body["error"]["code"] == "stale_time"
    assert report(svc, "delivered", "o000001", 700)[0] == 200    # equal is not lower


def test_a_pickup_before_its_dispatch_is_stale(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    svc.policy.next = [([("c1", "o000001")], {})]
    tick(svc, 1000)                                    # dispatched at 1000, ready at 600
    status, body = report(svc, "picked_up", "o000001", 999)
    assert status == 409 and body["error"]["code"] == "stale_time"
    assert report(svc, "picked_up", "o000001", 1000)[0] == 200


def test_stale_time_comes_before_the_state_checks(tmp_path):
    """§4 order: stale_time before wrong_order, wrong_state and not_ready."""
    svc = late_day(tmp_path)
    assert report(svc, "picked_up", "o000001", 700)[0] == 200
    for event, order_id in (("delivered", "o000999"), ("picked_up", "o000001")):
        assert report(svc, event, order_id, 650)[1]["error"]["code"] == "stale_time"
    assert report(svc, "delivered", "o000999", 800)[1]["error"]["code"] == "wrong_order"


def test_not_ready_still_applies_to_a_late_pickup(tmp_path):
    svc = late_day(tmp_path)
    assert report(svc, "picked_up", "o000001", 599)[1]["error"]["code"] == "not_ready"


def test_dispatches_in_a_late_reports_response_are_made_at_the_highest_at(tmp_path):
    svc = late_day(tmp_path)
    place(svc, 2000)
    svc.policy.next = [([("c1", "o000002")], {})]
    status, body = report(svc, "picked_up", "o000001", 700)
    assert status == 200 and body["dispatches"] == [{"courier_id": "c1", "order_id": "o000002"}]
    assert svc.state.orders["o000002"].dispatched_at == 2000
    assert svc.state.couriers["c1"].left_at == 2000            # it leaves its stop then


def test_a_late_delivery_is_valued_at_its_delivered_at(tmp_path):
    """o1 is promised by 1700 and counted as undelivered (§9) from 3501; the late report of
    its delivery at 1800 makes it worth its price less 100 s of lateness."""
    svc = late_day(tmp_path)
    tick(svc, 4000)
    assert call(svc, "GET", "/summary", OPS)[1]["value"] == order_value(9000, 1700, None) < 0
    assert report(svc, "picked_up", "o000001", 700)[0] == 200
    assert report(svc, "delivered", "o000001", 1800)[0] == 200
    summary = call(svc, "GET", "/summary", OPS)[1]
    assert summary["value"] == 9000 * (1800 - 100) // 1800 and summary["at"] == 4000


def test_the_ledger_keeps_the_order_reports_were_accepted_in(tmp_path):
    """c2 delivers o2 at 1500 first; c1's late report of o1's delivery at 900 comes after.
    The ledger lists o2 then o1; a read of the past at 1000 counts o1 only."""
    svc = make(tmp_path)
    svc.policy.next = [([("c1", "o000001"), ("c2", "o000002")], {})]
    place(svc, 0)
    svc.policy.next = [([("c2", "o000002")], {})]
    place(svc, 0)
    assert report(svc, "picked_up", "o000002", 600, courier="c2")[0] == 200
    assert report(svc, "delivered", "o000002", 1500, courier="c2")[0] == 200
    assert report(svc, "picked_up", "o000001", 600)[0] == 200
    assert report(svc, "delivered", "o000001", 900)[0] == 200
    ledger = call(svc, "GET", "/ledger", OPS)[1]
    rows = ledger["entries"] if isinstance(ledger, dict) else ledger
    assert [row["order_id"] for row in rows] == ["o000002", "o000001"]
    past = call(svc, "GET", "/summary", OPS, query={"as_of": "1000"})[1]
    assert past["delivered"] == 1 and past["value"] == 9000


# -- Durability ------------------------------------------------------------------------------
def test_the_stage_3_state_survives_a_restart_and_an_export(tmp_path):
    svc = make(tmp_path, traffic=[{"from": 0, "seconds_per_block": 20},
                                  {"from": 600, "seconds_per_block": 35}],
               couriers=shifted(c1={"start": 0, "end": 9000}))
    svc.policy.next = [([("c1", "o000001")], {})]
    place(svc, 0, scheduled_for=900)
    tick(svc, 2000)
    assert report(svc, "picked_up", "o000001", 950)[0] == 200
    again = Service(str(tmp_path / "day"), "greedy")
    for state in (again.state, svc.state):
        assert state.traffic == [[0, 20], [600, 35]] and state.rate(600) == 35
        assert state.couriers["c1"].shift == {"start": 0, "end": 9000}
        assert state.couriers["c1"].reported_at == 950
        assert state.orders["o000001"].scheduled_for == 900
    exported = call(svc, "GET", "/_test/export")[1]
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=exported)[0] == 204
    assert call(other, "GET", "/_test/export")[1] == exported
    assert other.state.couriers["c1"].reported_at == 950
