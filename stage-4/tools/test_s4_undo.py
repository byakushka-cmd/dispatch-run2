"""In-process checks of stage 4's undone reports (stage-4 spec: Undoing a report; plan readings
E2, E3, E4 and E7).

    python -m pytest stage-4/tools/test_s4_undo.py

The town of test_s3_core: r1 at (100, 100) with 600 s of preparation, c1 at (90, 100), c2 at
(80, 100), 20 s a block; here c1 has capacity 3. An order placed at t is ready at t + 600 and
promised by t + 1700. Each undo is checked against a twin day in which the mistaken report was
never sent: every record must be the same, apart from what the spec says the undo changes at
its own `at` (the courier sets out again, the orders it releases).
"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.service import Request, Service  # noqa: E402
from app.transfer import checksum  # noqa: E402
from test_s3_core import OPS, call, make, place, report, tick  # noqa: E402
import test_s4_two as two  # noqa: E402

O1, O2, O3 = "o000001", "o000002", "o000003"
COURIERS = [{"courier_id": "c1", "location": {"x": 90, "y": 100}, "token": "k1", "capacity": 3},
            {"courier_id": "c2", "location": {"x": 80, "y": 100}, "token": "k2"}]


def town(tmp_path, name="day"):
    return make(tmp_path, name, couriers=COURIERS)


def undo(svc, order_id, at, courier="c1"):
    return call(svc, "POST", f"/couriers/{courier}/reports", f"k{courier[1:]}",
                {"event": "undo", "order_id": order_id, "at": at})


def offline(svc, at, courier="c1"):
    return call(svc, "POST", f"/couriers/{courier}/reports", f"k{courier[1:]}",
                {"event": "offline", "at": at})


def ok(answer):
    status, body = answer
    assert status == 200, body
    return body


def refused(answer, status, code):
    assert answer[0] == status and answer[1]["error"]["code"] == code, answer


def read(svc, path, **query):
    return ok(call(svc, "GET", path, OPS, query=query))


def dispatched(svc, at, *order_ids, courier="c1"):
    """Place one order per id at `at`, each dispatched to `courier` in its own response."""
    for order_id in order_ids:
        svc.policy.next.append(([(courier, order_id)], {}))
        assert place(svc, at)["order"]["order_id"] == order_id


def pickups_first(svc, at, *order_ids):
    """A tick at `at` whose answer routes c1 to every pickup, then every dropoff."""
    svc.policy.next.append(([], {"c1": [{"order_id": i, "action": a}
                                        for a in ("pickup", "dropoff") for i in order_ids]}))
    tick(svc, at)


def records(svc, released=()):
    """The whole stored state, minus what the spec says an undo changes at its own `at`: the
    courier sets out again (`on_way`, `left_at`), its previous report is now the undo
    (`reported_at`, `last_report`), and the released orders' dispatch history."""
    doc = svc.state.to_dict()
    for courier in doc["couriers"]:
        for name in ("left_at", "reported_at", "last_report", "on_way"):
            courier.pop(name)
    for order in doc["orders"]:
        if order["order_id"] in released:
            order.pop("assignments")
    return doc


def answers(svc):
    """What a caller reads now (the order records without `eta`, which follows `left_at`)."""
    orders = read(svc, "/orders")["orders"]
    for order in orders:
        order.pop("eta")
    return {"orders": orders, "couriers": read(svc, "/couriers")["couriers"],
            "ledger": read(svc, "/ledger")["entries"], "summary": read(svc, "/summary")}


# -- refusals, in the spec's order ------------------------------------------------------
def test_a_courier_with_no_report_has_nothing_to_undo(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    before = svc.state.to_dict()
    refused(undo(svc, O1, 50), 409, "wrong_state")
    refused(undo(svc, "unknown", 50), 409, "wrong_state")      # wrong_state before wrong_order
    assert svc.state.to_dict() == before


def test_an_undo_is_never_late(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    tick(svc, 800)
    before = svc.state.to_dict()
    refused(undo(svc, O1, 799), 409, "stale_time")
    refused(undo(svc, "unknown", 799), 409, "stale_time")      # stale_time first
    assert svc.state.to_dict() == before
    ok(undo(svc, O1, 800))                                     # at the highest at is fine


def test_the_order_must_be_that_of_the_last_report(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1, O2)
    ok(report(svc, "picked_up", O1, 700))
    before = svc.state.to_dict()
    refused(undo(svc, O2, 710), 409, "wrong_order")
    refused(undo(svc, "unknown", 710), 409, "wrong_order")
    assert svc.state.to_dict() == before


def test_after_an_offline_report_or_an_undo_there_is_nothing_to_undo(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    ok(undo(svc, O1, 710))
    refused(undo(svc, O1, 720), 409, "wrong_state")            # a second undo
    ok(report(svc, "picked_up", O1, 760))
    ok(offline(svc, 770))
    refused(undo(svc, O1, 780), 409, "wrong_state")            # after offline


@pytest.mark.parametrize("body", [{"event": "undo", "at": 10},
                                  {"event": "undo", "order_id": 7, "at": 10},
                                  {"event": "undo", "order_id": O1},
                                  {"event": "undo", "order_id": O1, "at": 10, "x": 1}])
def test_a_malformed_undo_is_refused(tmp_path, body):
    svc = town(tmp_path)
    refused(call(svc, "POST", "/couriers/c1/reports", "k1", body), 422, "validation_failed")


def test_an_undo_is_idempotent(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    body = {"event": "undo", "order_id": O1, "at": 710}
    headers = {"idempotency-key": "same", "content-type": "application/json",
               "authorization": "Bearer k1"}
    first = svc.handle(Request("POST", ["couriers", "c1", "reports"], {}, headers,
                               json.dumps(body).encode()))
    again = svc.handle(Request("POST", ["couriers", "c1", "reports"], {}, headers,
                               json.dumps(body).encode()))
    assert first == again and first[0] == 200


# -- each kind of stop, against a day where the mistake never happened ---------------------
def test_an_undone_pickup_is_as_if_never_reported(tmp_path):
    twin = town(tmp_path, "twin")
    svc = town(tmp_path)
    for day in (svc, twin):
        dispatched(day, 0, O1)
        place(day, 650)                                       # o2 waits
    svc.policy.next = [([("c1", O2)], {})]                    # dispatched in the mistake's answer
    mistaken = ok(report(svc, "picked_up", O1, 700))
    assert mistaken["dispatches"] == [{"courier_id": "c1", "order_id": O2}]
    body = ok(undo(svc, O1, 730))
    tick(twin, 730)
    assert set(body) == {"courier", "dispatches", "routes"}
    c1 = body["courier"]
    assert c1["status"] == "to_pickup" and c1["location"] == {"x": 90, "y": 100}
    assert c1["route"] == [{"order_id": O1, "action": "pickup"},
                           {"order_id": O1, "action": "dropoff"}]
    assert body["routes"] == [{"courier_id": "c1", "stops": c1["route"]}]
    assert records(svc, released=[O2]) == records(twin, released=[O2])
    assert answers(svc) == answers(twin)
    # the released order: back to placed now, dispatched while the mistake stood (E2)
    assert svc.state.orders[O2].assignments == [[700, "c1"], [730, None]]
    assert read(svc, f"/orders/{O2}", as_of="710")["courier_id"] == "c1"
    assert read(svc, f"/orders/{O2}")["status"] == "placed" and O2 in svc.state.waiting
    # the stop was never made, in a read of any time
    assert read(svc, f"/orders/{O1}", as_of="710")["picked_up_at"] is None
    # the courier sets out again at the undo's at, from where it was: 10 blocks to r1
    c = svc.state.couriers["c1"]
    assert (c.on_way, c.left_at, c.reported_at, c.last_report) == (True, 730, 730, None)
    assert read(svc, f"/orders/{O1}")["eta"] == 730 + 200 + 200


def test_an_undone_delivery_is_held_again_unpaid_and_unledgered(tmp_path):
    twin = town(tmp_path, "twin")
    svc = town(tmp_path)
    for day in (svc, twin):
        dispatched(day, 0, O1, O2, O3)
        # o2's dropoff first: that leg is shared by the three orders on board
        day.policy.next.append(([], {"c1": [{"order_id": i, "action": "pickup"}
                                            for i in (O1, O2, O3)] +
                                     [{"order_id": i, "action": "dropoff"}
                                      for i in (O2, O1, O3)]}))
        tick(day, 10)
        ok(report(day, "picked_up", O1, 700))
        ok(report(day, "picked_up", O2, 700))
        ok(report(day, "picked_up", O3, 700))
    assert read(svc, "/couriers/c1")["order_ids"] == [O1, O2, O3]
    ok(report(svc, "delivered", O2, 1000))                    # sent by mistake
    assert set(svc.state.couriers["c1"].last_report["pays"]) == {O1, O2, O3}
    assert read(svc, "/summary")["delivered"] == 1 and len(read(svc, "/ledger")["entries"]) == 1
    tick(svc, 1010)
    body = ok(undo(svc, O2, 1030))
    tick(twin, 1030)
    assert body["courier"]["order_ids"] == [O1, O2, O3]       # in its place again
    assert body["courier"]["route"][0] == {"order_id": O2, "action": "dropoff"}
    assert body["courier"]["delivered_count"] == 0
    assert records(svc) == records(twin)                      # pay, ledger, location included
    assert answers(svc) == answers(twin)
    assert read(svc, "/ledger")["entries"] == [] and read(svc, f"/orders/{O2}")["status"] \
        == "picked_up"
    # in a read of the past the delivery never happened
    assert read(svc, "/summary", as_of="1010")["delivered"] == 0
    assert read(svc, f"/orders/{O2}", as_of="1010")["delivered_at"] is None


def test_an_undone_second_pickup_is_as_if_never_reported(tmp_path):
    twin = two.town(tmp_path, "twin")
    svc = two.town(tmp_path)
    for day in (svc, twin):
        two.place(day, 0)
        two.dispatch(day, O1, 10)
        ok(report(day, "picked_up", O1, 700))
    ok(report(svc, "second_picked_up", O1, 1200))             # r2 is ready at 900
    body = ok(undo(svc, O1, 1230))
    tick(twin, 1230)
    assert body["courier"]["route"][0] == {"order_id": O1, "action": "second_pickup"}
    assert body["courier"]["status"] == "to_pickup"
    assert body["courier"]["location"] == {"x": 100, "y": 100}  # back at r1
    assert records(svc) == records(twin)
    assert answers(svc) == answers(twin)
    assert two.get(svc, O1)["status"] == "dispatched"
    assert two.get(svc, O1)["second_picked_up_at"] is None


def test_an_undone_late_report_puts_the_courier_back_where_it_was(tmp_path):
    """E3: the last accepted report, a late one included."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    tick(svc, 900)
    ok(report(svc, "picked_up", O1, 700))                     # late: below the highest at
    body = ok(undo(svc, O1, 900))
    assert body["courier"]["location"] == {"x": 90, "y": 100}
    assert read(svc, f"/orders/{O1}")["picked_up_at"] is None


def test_every_order_dispatched_since_the_report_goes_back_and_the_policy_hears_of_it(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    place(svc, 650)
    place(svc, 660)
    svc.policy.next = [([("c1", O2)], {})]
    ok(report(svc, "picked_up", O1, 700))                     # o2 in the answer
    svc.policy.next = [([("c1", O3)], {})]
    tick(svc, 710)                                            # o3 since
    seen = []
    svc.policy.release = lambda state, courier_id, ids: seen.append(
        (courier_id, ids, [state.orders[i].status for i in ids]))
    ok(undo(svc, O1, 720))
    assert seen == [("c1", [O2, O3], ["placed", "placed"])]
    assert svc.state.couriers["c1"].order_ids == [O1]
    assert list(svc.state.waiting) == [O2, O3]


def test_nothing_between_the_mistake_and_its_undo_moves_the_place_it_puts_back(tmp_path):
    """Only an `offline` report (which clears `last_report`) or the undo itself takes an order
    from a courier: a held order cannot be cancelled, and orders dispatched since the report
    come after its place in `order_ids`. So the delivered order goes back to its own place,
    and an export in between is still accepted."""
    twin = town(tmp_path, "twin")
    svc = town(tmp_path)
    for day in (svc, twin):
        dispatched(day, 0, O1, O2)
        pickups_first(day, 10, O1, O2)
        ok(report(day, "picked_up", O1, 700))
        ok(report(day, "picked_up", O2, 700))
        place(day, 900)                                       # o3, still waiting
    ok(report(svc, "delivered", O1, 1000))                    # sent by mistake
    svc.policy.next = [([("c1", O3)], {})]
    tick(svc, 1010)                                           # o3 dispatched since
    assert svc.state.couriers["c1"].order_ids == [O2, O3]
    for day in (svc, twin):
        refused(call(day, "POST", f"/orders/{O2}/cancel", "cu1", {"at": 1020}), 409, "too_late")
    refused(call(svc, "POST", f"/orders/{O3}/cancel", "cu1", {"at": 1020}), 409, "too_late")
    exported = read(svc, "/_test/export")
    other = Service(str(tmp_path / "other"), "greedy")
    other.policy = svc.policy
    assert call(other, "POST", "/_test/import", body=exported)[0] == 204
    for day in (svc, other):
        body = ok(undo(day, O1, 1030))
        assert body["courier"]["order_ids"] == [O1, O2]       # o1 in its place, o3 released
    tick(twin, 1030)
    assert other.state.to_dict() == svc.state.to_dict()
    assert records(svc, released=(O3,)) == records(twin, released=(O3,))


def test_a_new_route_must_start_with_the_stop_taken_back(tmp_path):
    """E7: after an undo the route must start with the stop taken back."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1, O2)
    ok(report(svc, "picked_up", O1, 700))
    svc.policy.next = [([], {"c1": [{"order_id": O2, "action": "pickup"},
                                    {"order_id": O1, "action": "pickup"},
                                    {"order_id": O1, "action": "dropoff"},
                                    {"order_id": O2, "action": "dropoff"}]})]
    body = ok(undo(svc, O1, 710))
    assert body["courier"]["route"][0] == {"order_id": O1, "action": "pickup"}
    svc.policy.next = [([], {"c1": [{"order_id": O1, "action": "pickup"},
                                    {"order_id": O2, "action": "pickup"},
                                    {"order_id": O2, "action": "dropoff"},
                                    {"order_id": O1, "action": "dropoff"}]})]
    tick(svc, 720)                                            # one that starts with it is taken
    assert svc.state.couriers["c1"].route[1] == {"order_id": O2, "action": "pickup"}


def test_the_stop_is_reported_again_after_the_undo_never_before_it(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    ok(undo(svc, O1, 730))
    refused(report(svc, "picked_up", O1, 720), 409, "stale_time")
    ok(report(svc, "picked_up", O1, 760))
    assert read(svc, f"/orders/{O1}")["picked_up_at"] == 760


def test_an_undone_delivery_is_valued_as_one_not_delivered(tmp_path):
    """E4: 0 until promised_by + 1800, then -price/2."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "delivered", O1, 1000))
    assert read(svc, "/summary")["value"] == 9000
    ok(undo(svc, O1, 1030))
    assert read(svc, "/summary")["value"] == 0
    tick(svc, 3501)                                           # promised_by 1700 + 1800 passed
    assert read(svc, "/summary")["value"] == -4500


# -- durability ------------------------------------------------------------------------
def mistaken_delivery(tmp_path, name="day"):
    svc = town(tmp_path, name)
    dispatched(svc, 0, O1, O2)
    pickups_first(svc, 10, O1, O2)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "picked_up", O2, 700))
    ok(report(svc, "delivered", O1, 1000))
    return svc


def test_a_restart_between_the_mistake_and_its_undo_changes_nothing(tmp_path):
    svc = mistaken_delivery(tmp_path)
    twin = mistaken_delivery(tmp_path, "twin")
    again = Service(str(tmp_path / "day"), "greedy")          # as after a SIGKILL
    again.policy = svc.policy
    assert again.state.to_dict() == svc.state.to_dict()
    ok(undo(again, O1, 1030))
    ok(undo(twin, O1, 1030))
    assert again.state.to_dict() == twin.state.to_dict()
    for after in (Service(str(tmp_path / "day"), "greedy"),   # the journal, replayed
                  Service(str(tmp_path / "day"), "greedy")):  # the snapshot it compacted to
        assert after.state.to_dict() == twin.state.to_dict()
        assert after.state.ledger == [] and after.state.ledger_index == {}


def test_an_export_between_the_mistake_and_its_undo_moves_the_undo_with_it(tmp_path):
    svc = mistaken_delivery(tmp_path)
    exported = read(svc, "/_test/export")
    other = Service(str(tmp_path / "other"), "greedy")
    other.policy = svc.policy
    assert call(other, "POST", "/_test/import", body=exported)[0] == 204
    ok(undo(other, O1, 1030))
    ok(undo(svc, O1, 1030))
    assert other.state.to_dict() == svc.state.to_dict()


def broken(doc, **change):
    state = dict(doc["state"])
    couriers = [dict(c) for c in state["couriers"]]
    couriers[0]["last_report"] = {**couriers[0]["last_report"], **change}
    state["couriers"] = couriers
    return {**doc, "state": state, "checksum": checksum(state, doc["responses"])}


@pytest.mark.parametrize("change", [
    {"order_id": O2},                       # its stop is not made
    {"order_id": "nowhere"},
    {"event": "offline"},
    {"count": 1},                           # a delivery took the count up by one
    {"index": 5},
    {"dispatched": [O1]},                   # delivered, not held
    {"dispatched": [O2]},                   # held but picked up
    {"pays": {O2: 10 ** 6}},                # more than the order was paid
    {"pays": {"nowhere": 1}},
    {"x": 400},
    {"extra": 1},
])
def test_an_export_with_a_last_report_an_undo_cannot_put_back_is_refused(tmp_path, change):
    svc = mistaken_delivery(tmp_path)
    exported = read(svc, "/_test/export")
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=broken(exported, **change))[0] == 422
    assert call(other, "POST", "/_test/import", body=exported)[0] == 204
