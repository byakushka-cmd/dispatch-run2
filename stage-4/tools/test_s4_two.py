"""In-process checks of stage 4's two-restaurant orders (stage-4 spec, "Two-restaurant orders":
validation, the promise, stops, reports, status, money), and of the readings in RUN.md:
such an order is one order toward a courier's capacity, from its dispatch to its dropoff.

Every expected number below is worked out by hand in the comment beside it.

    python -m pytest stage-4/tools/test_s4_two.py
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

# pylint: disable=wrong-import-position
from app.model import split_two  # noqa: E402
from app.service import Service  # noqa: E402
from test_s3_core import OPS, call, make, report, tick  # noqa: E402

S = "second_pickup"
# r1 at (100, 100), 600 s of preparation (from test_s3_core.town); r2 10 blocks north of it
# with 900 s; r3 far away. c1 (capacity 2) waits at (90, 100), 10 blocks west of r1.
R2 = {"restaurant_id": "r2", "location": {"x": 100, "y": 110}, "prep_seconds": 900}
R3 = {"restaurant_id": "r3", "location": {"x": 300, "y": 300}, "prep_seconds": 60}


def town(tmp_path, name="day", **extra):
    restaurants = [{"restaurant_id": "r1", "location": {"x": 100, "y": 100},
                    "prep_seconds": 600}, R2, R3]
    return make(tmp_path, name, restaurants=restaurants, **extra)


def order(at=0, **extra):
    """A two-restaurant order from r1 and r2 to (110, 100): 20 blocks from r2."""
    return {"at": at, "restaurant_id": "r1", "second_restaurant_id": "r2",
            "dropoff": {"x": 110, "y": 100}, "price": 9001, **extra}


def place(svc, at=0, **extra):
    status, body = call(svc, "POST", "/orders", "cu1", order(at, **extra))
    assert status == 201, body
    return body["order"]


def dispatch(svc, order_id, at, courier="c1", route=None):
    """The next request dispatches `order_id` to `courier`, then proposes `route` for it."""
    svc.policy.next.append(([(courier, order_id)], {courier: route} if route else {}))
    return tick(svc, at)


def get(svc, order_id, **query):
    status, body = call(svc, "GET", f"/orders/{order_id}", OPS, query=query)
    assert status == 200, body
    return body


def courier(svc, courier_id="c1"):
    return call(svc, "GET", f"/couriers/{courier_id}", OPS)[1]


def ok(answer):
    assert answer[0] == 200, answer
    return answer[1]


def refused(answer, status, code):
    assert answer[0] == status and answer[1]["error"]["code"] == code, answer


# -- validation ----------------------------------------------------------------------------
@pytest.mark.parametrize("second", ["r1", "r9", "", 2, None, True, ["r2"], {"id": "r2"}])
def test_second_restaurant_must_be_a_known_other_restaurant(tmp_path, second):
    svc = town(tmp_path)
    refused(call(svc, "POST", "/orders", "cu1", order(second_restaurant_id=second)), 422,
            "validation_failed")
    assert svc.state.orders == {}


def test_an_order_from_one_restaurant_has_the_three_fields_null(tmp_path):
    svc = town(tmp_path)
    body = {"at": 0, "restaurant_id": "r1", "dropoff": {"x": 110, "y": 100}, "price": 9000}
    status, answer = call(svc, "POST", "/orders", "cu1", body)
    assert status == 201
    got = answer["order"]
    assert (got["second_restaurant_id"], got["second_ready_at"], got["second_picked_up_at"]) \
        == (None, None, None)
    assert got["promised_by"] == 600 + 10 * 20 + 900           # stage 1's formula, unchanged


# -- the promise ---------------------------------------------------------------------------
def test_promise_waits_for_the_later_restaurant(tmp_path):
    svc = town(tmp_path)
    got = place(svc, 0)
    # ready_at 0+600, second_ready_at 0+900, ready 900; r1->r2 10 blocks, r2->dropoff 20
    # blocks, at 20 s: 900 + 200 + 400 + 900
    assert (got["ready_at"], got["second_ready_at"], got["promised_by"]) == (600, 900, 2400)
    assert got["second_restaurant_id"] == "r2" and got["second_picked_up_at"] is None


def test_promise_takes_both_legs_at_the_rate_in_force_at_ready(tmp_path):
    svc = town(tmp_path, traffic=[{"from": 0, "seconds_per_block": 20},
                                  {"from": 700, "seconds_per_block": 40}])
    got = place(svc, 0)
    # ready = 900, where a block takes 40 s: 900 + 10*40 + 20*40 + 900
    assert got["promised_by"] == 3000


def test_promise_when_the_first_restaurant_is_the_later_one(tmp_path):
    svc = town(tmp_path, traffic=[{"from": 0, "seconds_per_block": 20},
                                  {"from": 1000, "seconds_per_block": 30}])
    got = place(svc, 500, restaurant_id="r2", second_restaurant_id="r1",
                dropoff={"x": 100, "y": 130})
    # ready_at 500+900 = 1400, second_ready_at 500+600 = 1100; ready 1400 at 30 s a block;
    # r2 (100,110) -> r1 (100,100) 10 blocks, r1 -> (100,130) 30 blocks: 1400+300+900+900
    assert (got["ready_at"], got["second_ready_at"], got["promised_by"]) == (1400, 1100, 3500)


def test_scheduled_order_minimum_follows_the_first_restaurant_alone(tmp_path):
    svc = town(tmp_path)
    # earliest scheduled_for is at + 600 (r1), although r2 needs 900
    got = place(svc, 0, scheduled_for=650)
    # both ready at 650: 650 + 200 + 400 + 900
    assert (got["ready_at"], got["second_ready_at"], got["promised_by"]) == (650, 650, 2150)
    refused(call(svc, "POST", "/orders", "cu1", order(0, scheduled_for=599)), 422,
            "validation_failed")


# -- stops, status, eta -------------------------------------------------------------------
def test_a_dispatch_adds_pickup_second_pickup_dropoff(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    answer = dispatch(svc, oid, 0)
    stops = [{"order_id": oid, "action": a} for a in ("pickup", S, "dropoff")]
    assert answer["routes"] == [{"courier_id": "c1", "stops": stops}]
    assert courier(svc)["status"] == "to_pickup"
    # eta: leaves (90,100) at 0; r1 at 200, waits for 600; r2 at 800, waits for 900;
    # dropoff 20 blocks later at 1300 (without the wait at r2 it would be 1200)
    assert get(svc, oid)["eta"] == 1300


def test_first_pickup_keeps_the_order_dispatched_and_the_second_makes_it_picked_up(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 0)
    got = ok(report(svc, "picked_up", oid, 600))
    assert got["courier"]["status"] == "to_pickup"               # next stop: second pickup
    assert got["courier"]["location"] == {"x": 100, "y": 100}
    one = get(svc, oid)
    assert (one["status"], one["picked_up_at"], one["second_picked_up_at"]) == \
        ("dispatched", 600, None)
    got = ok(report(svc, "second_picked_up", oid, 900))
    assert got["courier"]["location"] == {"x": 100, "y": 110}    # at the second restaurant
    assert got["courier"]["status"] == "to_dropoff"
    both = get(svc, oid)
    assert (both["status"], both["picked_up_at"], both["second_picked_up_at"]) == \
        ("picked_up", 600, 900)
    assert both["eta"] == 900 + 400


def test_pickups_in_either_order(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    route = [(oid, S), (oid, "pickup"), (oid, "dropoff")]
    answer = dispatch(svc, oid, 0, route=route)
    assert answer["routes"][0]["stops"] == [{"order_id": oid, "action": a}
                                            for a in (S, "pickup", "dropoff")]
    assert courier(svc)["status"] == "to_pickup"                  # E8: either kind of pickup
    # eta: (90,100) -> r2 20 blocks, at 400, waits for 900; r1 at 1100; dropoff at 1300
    assert get(svc, oid)["eta"] == 1300
    refused(report(svc, "picked_up", oid, 900), 409, "wrong_state")  # not the first stop
    ok(report(svc, "second_picked_up", oid, 900))
    assert get(svc, oid)["status"] == "dispatched"
    ok(report(svc, "picked_up", oid, 1100))
    assert get(svc, oid)["status"] == "picked_up"


@pytest.mark.parametrize("route", [
    "dropoff-before-second", "dropoff-first", "no-second", "second-twice", "foreign"])
def test_a_route_that_breaks_the_stops_rule_is_not_taken(tmp_path, route):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    stops = {"dropoff-before-second": [(oid, "pickup"), (oid, "dropoff"), (oid, S)],
             "dropoff-first": [(oid, "dropoff"), (oid, S), (oid, "pickup")],
             "no-second": [(oid, "pickup"), (oid, "dropoff")],
             "second-twice": [(oid, "pickup"), (oid, S), (oid, S), (oid, "dropoff")],
             "foreign": [(oid, "pickup"), ("o9", S), (oid, "dropoff")]}[route]
    dispatch(svc, oid, 0, route=stops)
    assert [s["action"] for s in courier(svc)["route"]] == ["pickup", S, "dropoff"]


def test_after_one_pickup_the_route_may_reorder_the_rest(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 0)
    # proposed in the report's own request, before the courier sets out again: the dropoff
    # may not come before the second pickup still to be made
    svc.policy.next.append(([], {"c1": [(oid, "dropoff"), (oid, S)]}))
    ok(report(svc, "picked_up", oid, 600))
    assert [s["action"] for s in courier(svc)["route"]] == [S, "dropoff"]


# -- reports: the stage-2 refusals for both pickups ---------------------------------------
def test_second_pickup_before_second_ready_at_is_not_ready(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 0, route=[(oid, S), (oid, "pickup"), (oid, "dropoff")])
    refused(report(svc, "second_picked_up", oid, 899), 409, "not_ready")   # ready at 900
    ok(report(svc, "second_picked_up", oid, 900))
    assert get(svc, oid)["second_picked_up_at"] == 900


def test_first_pickup_before_ready_at_is_not_ready(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 0)
    refused(report(svc, "picked_up", oid, 599), 409, "not_ready")
    assert get(svc, oid)["picked_up_at"] is None


def test_second_pickup_refusals_in_the_order_of_stage_2(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    plain = call(svc, "POST", "/orders", "cu1",
                 {"at": 0, "restaurant_id": "r1", "dropoff": {"x": 110, "y": 100},
                  "price": 9000})[1]["order"]["order_id"]
    # not held: wrong_order comes before the ready time is looked at
    refused(report(svc, "second_picked_up", oid, 0), 409, "wrong_order")
    refused(report(svc, "second_picked_up", "o999999", 0), 409, "wrong_order")
    svc.policy.next.append(([("c1", oid), ("c1", plain)], {}))
    tick(svc, 10)
    # held, but its first stop is the first restaurant's pickup: wrong_state, even before
    # second_ready_at
    refused(report(svc, "second_picked_up", oid, 50), 409, "wrong_state")
    # an order from one restaurant has no second pickup
    refused(report(svc, "second_picked_up", plain, 900), 409, "wrong_state")
    ok(report(svc, "picked_up", oid, 600))
    ok(report(svc, "second_picked_up", oid, 900))
    refused(report(svc, "second_picked_up", oid, 900), 409, "wrong_state")   # made already
    refused(report(svc, "picked_up", oid, 900), 409, "wrong_state")


def test_a_late_second_pickup_follows_the_stage_3_rules(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 1000, route=[(oid, S), (oid, "pickup"), (oid, "dropoff")])
    tick(svc, 5000)
    # lower than the order's dispatched_at: stale_time
    refused(report(svc, "second_picked_up", oid, 950), 409, "stale_time")
    # lower than the highest accepted at, but not stale: it takes effect at its own at
    got = ok(report(svc, "second_picked_up", oid, 1400))
    assert get(svc, oid)["second_picked_up_at"] == 1400
    assert got["courier"]["location"] == {"x": 100, "y": 110}
    # lower than this courier's previous accepted report: stale_time
    refused(report(svc, "picked_up", oid, 1300), 409, "stale_time")
    ok(report(svc, "picked_up", oid, 1600))
    assert svc.state.at == 5000


def test_an_unknown_event_name_is_refused(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 0)
    refused(report(svc, S, oid, 900), 422, "validation_failed")


# -- capacity (reading in RUN.md) ---------------------------------------------------------
def test_a_two_restaurant_order_is_one_order_toward_capacity(tmp_path):
    svc = town(tmp_path)
    a = place(svc)["order_id"]
    b = place(svc)["order_id"]
    c = place(svc)["order_id"]
    svc.policy.next.append(([("c1", a), ("c1", b), ("c1", c)], {}))
    tick(svc, 0)
    # c1 has capacity 2: two orders, six stops; the third is not dispatched to it
    got = courier(svc)
    assert got["order_ids"] == [a, b] and len(got["route"]) == 6
    assert get(svc, c)["status"] == "placed"


# -- money ---------------------------------------------------------------------------------
def test_split_with_odd_amounts():
    # 9001: restaurants floor(6300.7) = 6300, halves 3150/3150; courier min(600+300, 2701)
    assert split_two(9001, 300) == (3150, 3150, 900, 1801)
    # 9999: restaurants floor(6999.3) = 6999; second floor(6999/2) = 3499, first 3500;
    # courier min(600+0, 3000) = 600, platform 2400
    assert split_two(9999, 0) == (3500, 3499, 600, 2400)
    # 1001: restaurants 700, 350/350; courier min(600+5000, 301) = 301, platform 0
    assert split_two(1001, 5000) == (350, 350, 301, 0)


def deliver(svc, route=None):
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 0, route=route)
    for item in courier(svc)["route"]:
        event = {"pickup": "picked_up", S: "second_picked_up", "dropoff": "delivered"}
        ok(report(svc, event[item["action"]], oid, 1500 if item["action"] == "dropoff"
                  else 900))
    return oid


def test_pay_counts_from_the_first_pickup_made_first_restaurant_first(tmp_path):
    svc = town(tmp_path)
    oid = deliver(svc)
    # (90,100) -> r1 empty; r1 -> r2 10 blocks with it on board: 100; r2 -> dropoff
    # 20 blocks: 200. pay 300; price 9001 splits as test_split_with_odd_amounts
    entry = ok(call(svc, "GET", "/ledger", OPS))["entries"][0]
    assert svc.state.orders[oid].pay == 300
    assert entry == {"order_id": oid, "courier_id": "c1", "restaurant_id": "r1", "price": 9001,
                     "restaurant": 3150, "courier": 900, "platform": 1801,
                     "second_restaurant_id": "r2", "second_restaurant": 3150}
    summary = ok(call(svc, "GET", "/summary", OPS))
    assert (summary["restaurant_total"], summary["courier_total"],
            summary["platform_total"]) == (6300, 900, 1801)


def test_pay_counts_from_the_first_pickup_made_second_restaurant_first(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    dispatch(svc, oid, 0, route=[(oid, S), (oid, "pickup"), (oid, "dropoff")])
    ok(report(svc, "second_picked_up", oid, 900))
    ok(report(svc, "picked_up", oid, 1100))
    ok(report(svc, "delivered", oid, 1300))
    # (90,100) -> r2 empty; r2 -> r1 10 blocks on board: 100; r1 -> (110,100) 10: 100
    assert svc.state.orders[oid].pay == 200
    entry = ok(call(svc, "GET", "/ledger", OPS))["entries"][0]
    assert (entry["restaurant"], entry["second_restaurant"], entry["courier"],
            entry["platform"]) == (3150, 3150, 800, 1901)


def test_a_one_restaurant_entry_has_null_and_zero(tmp_path):
    svc = town(tmp_path)
    body = {"at": 0, "restaurant_id": "r1", "dropoff": {"x": 110, "y": 100}, "price": 9001}
    oid = call(svc, "POST", "/orders", "cu1", body)[1]["order"]["order_id"]
    dispatch(svc, oid, 0)
    ok(report(svc, "picked_up", oid, 600))
    ok(report(svc, "delivered", oid, 800))
    entry = ok(call(svc, "GET", "/ledger", OPS))["entries"][0]
    # stage 1's split: restaurant 6300, courier min(600+100, 2701) = 700, platform 2001
    assert entry == {"order_id": oid, "courier_id": "c1", "restaurant_id": "r1", "price": 9001,
                     "restaurant": 6300, "courier": 700, "platform": 2001,
                     "second_restaurant_id": None, "second_restaurant": 0}


def test_the_legs_are_shared_with_the_other_orders_on_board(tmp_path):
    svc = town(tmp_path)
    a = place(svc)["order_id"]
    body = {"at": 0, "restaurant_id": "r1", "dropoff": {"x": 110, "y": 100}, "price": 9000}
    b = call(svc, "POST", "/orders", "cu1", body)[1]["order"]["order_id"]
    svc.policy.next.append(([("c1", a), ("c1", b)],
                            {"c1": [(a, "pickup"), (b, "pickup"), (a, S), (b, "dropoff"),
                                    (a, "dropoff")]}))
    tick(svc, 0)
    for event, oid, at in (("picked_up", a, 600), ("picked_up", b, 600),
                           ("second_picked_up", a, 900), ("delivered", b, 1300),
                           ("delivered", a, 1300)):
        ok(report(svc, event, oid, at))
    # r1 -> r1 0 blocks; r1 -> r2 10 blocks, a and b on board: 50 each; r2 -> (110,100)
    # 20 blocks, both on board: 100 each; b's dropoff -> a's dropoff 0 blocks
    assert (svc.state.orders[a].pay, svc.state.orders[b].pay) == (150, 150)


# -- reads of the past ---------------------------------------------------------------------
def test_as_of_between_the_two_pickups(tmp_path):
    svc = town(tmp_path)
    oid = deliver(svc)              # picked up at 900 at r1, second pickup at 900, dropoff 1500
    svc2 = town(tmp_path, "two")
    oid2 = place(svc2)["order_id"]
    dispatch(svc2, oid2, 0)
    ok(report(svc2, "picked_up", oid2, 600))
    ok(report(svc2, "second_picked_up", oid2, 900))
    ok(report(svc2, "delivered", oid2, 1300))
    seen = {t: get(svc2, oid2, as_of=str(t)) for t in (599, 600, 899, 900, 1300)}
    assert [(seen[t]["status"], seen[t]["picked_up_at"], seen[t]["second_picked_up_at"])
            for t in sorted(seen)] == [("dispatched", None, None), ("dispatched", 600, None),
                                       ("dispatched", 600, None), ("picked_up", 600, 900),
                                       ("delivered", 600, 900)]
    assert all(seen[t]["second_restaurant_id"] == "r2" and seen[t]["second_ready_at"] == 900
               for t in seen)
    summary = ok(call(svc, "GET", "/summary", OPS, query={"as_of": "1500"}))
    assert summary["restaurant_total"] == 6300 and oid


# -- persistence and export ----------------------------------------------------------------
def test_a_restart_and_an_export_keep_a_half_picked_up_order(tmp_path):
    svc = town(tmp_path)
    oid = place(svc)["order_id"]
    done = deliver(svc)
    dispatch(svc, oid, 1500)
    ok(report(svc, "picked_up", oid, 1600))
    before = (get(svc, oid), courier(svc), ok(call(svc, "GET", "/ledger", OPS)))
    again = Service(str(tmp_path / "day"), "greedy")
    again.policy = svc.policy
    assert (get(again, oid), courier(again), ok(call(again, "GET", "/ledger", OPS))) == before
    exported = ok(call(svc, "GET", "/_test/export"))
    other = Service(str(tmp_path / "other"), "greedy")
    other.policy = svc.policy
    status, body = call(other, "POST", "/_test/import", body=exported)
    assert status == 204, body
    assert ok(call(other, "GET", "/_test/export")) == exported
    assert (get(other, oid), courier(other)) == before[:2] and done


def test_a_stage_3_ledger_entry_is_imported_from_one_restaurant(tmp_path):
    svc = town(tmp_path)
    body = {"at": 0, "restaurant_id": "r1", "dropoff": {"x": 110, "y": 100}, "price": 9001}
    oid = call(svc, "POST", "/orders", "cu1", body)[1]["order"]["order_id"]
    dispatch(svc, oid, 0)
    ok(report(svc, "picked_up", oid, 600))
    ok(report(svc, "delivered", oid, 800))
    doc = ok(call(svc, "GET", "/_test/export"))
    state = dict(doc["state"])
    state["ledger"] = [{k: v for k, v in e.items() if not k.startswith("second_")}
                       for e in state["ledger"]]
    from app.transfer import checksum  # pylint: disable=import-outside-toplevel
    doc = {**doc, "state": state, "checksum": checksum(state, doc["responses"])}
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=doc)[0] == 204
    entry = ok(call(other, "GET", "/ledger", OPS))["entries"][0]
    assert (entry["second_restaurant_id"], entry["second_restaurant"]) == (None, 0)


@pytest.mark.parametrize("damage", ["second-pickup-of-one", "dispatched-both", "picked-one",
                                    "route-missing-second", "ledger-second-id"])
def test_an_inconsistent_document_is_refused(tmp_path, damage):
    svc = town(tmp_path)
    done = deliver(svc)                                     # state.at is now 1500
    oid = place(svc, 1500)["order_id"]
    dispatch(svc, oid, 1500)
    ok(report(svc, "picked_up", oid, 2100))
    doc = ok(call(svc, "GET", "/_test/export"))
    state = {**doc["state"], "orders": [dict(o) for o in doc["state"]["orders"]],
             "couriers": [dict(c) for c in doc["state"]["couriers"]],
             "ledger": [dict(e) for e in doc["state"]["ledger"]]}
    held = next(o for o in state["orders"] if o["order_id"] == oid)
    c1 = next(c for c in state["couriers"] if c["courier_id"] == "c1")
    if damage == "second-pickup-of-one":
        held["second_restaurant_id"] = held["second_ready_at"] = None
    elif damage == "dispatched-both":
        held["second_picked_up_at"] = 2400                     # both made, still dispatched
    elif damage == "picked-one":
        held["status"] = "picked_up"                           # one pickup made
    elif damage == "route-missing-second":
        c1["route"] = [s for s in c1["route"] if s != {"order_id": oid, "action": S}]
    else:
        state["ledger"][0]["second_restaurant_id"] = None
    from app.transfer import checksum  # pylint: disable=import-outside-toplevel
    doc = {**doc, "state": state, "checksum": checksum(state, doc["responses"])}
    other = Service(str(tmp_path / "other"), "greedy")
    refused(call(other, "POST", "/_test/import", body=doc), 422, "validation_failed")
    assert done
