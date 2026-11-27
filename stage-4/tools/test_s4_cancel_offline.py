"""In-process checks of stage 4's cancellations and couriers going offline (stage-4 spec:
Cancellations; Couriers going offline), with reads of the past across both.

    python -m pytest stage-4/tools/test_s4_cancel_offline.py

The town of test_s3_core: r1 at (100, 100) with 600 s of preparation, c1 (capacity 2) at
(90, 100), c2 at (80, 100), 20 s a block. An order placed at t is ready at t + 600 and
promised by t + 600 + 200 + 900 = t + 1700.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.service import Service  # noqa: E402
from app.transfer import checksum  # noqa: E402
from test_s3_core import OPS, call, make, place, report, shifted, tick  # noqa: E402

O1, O2 = "o000001", "o000002"


def cancel(svc, order_id, at, token="cu1"):
    return call(svc, "POST", f"/orders/{order_id}/cancel", token, {"at": at})


def offline(svc, at, courier="c1", **extra):
    return call(svc, "POST", f"/couriers/{courier}/reports", f"k{courier[1:]}",
                {"event": "offline", "at": at, **extra})


def read(svc, order_id, **query):
    return call(svc, "GET", f"/orders/{order_id}", OPS, query=query)[1]


def summary(svc, **query):
    return call(svc, "GET", "/summary", OPS, query=query)[1]


def two_customers(tmp_path, **extra):
    svc = make(tmp_path, **extra)
    svc.state.customers["u2"] = "cu2"
    svc.state.reindex()
    return svc


# -- Cancellations ---------------------------------------------------------------------------
def test_a_placed_order_is_cancelled(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    status, body = cancel(svc, O1, 100)
    assert status == 200 and set(body) == {"order", "dispatches", "routes"}
    assert body["order"]["status"] == "cancelled" and body["order"]["cancelled_at"] == 100
    assert body["order"]["courier_id"] is None and body["order"]["eta"] is None
    assert read(svc, O1)["status"] == "cancelled"
    assert O1 not in svc.state.waiting
    listed = call(svc, "GET", "/orders", OPS, query={"status": "cancelled"})[1]["orders"]
    assert [o["order_id"] for o in listed] == [O1]
    assert call(svc, "GET", "/orders", OPS, query={"status": "placed"})[1]["orders"] == []
    assert summary(svc)["cancelled"] == 1 and summary(svc)["accepted"] == 1


def test_a_cancelled_order_is_never_dispatched_not_even_when_overdue(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    assert cancel(svc, O1, 100)[0] == 200
    svc.policy.next = [([("c1", O1)], {})]
    body = tick(svc, 5000)                      # far past promised_by 1700, couriers idle
    assert body["dispatches"] == [] and read(svc, O1)["courier_id"] is None


def test_an_order_not_placed_is_too_late_to_cancel_and_nothing_changes(tmp_path):
    svc = make(tmp_path)
    svc.policy.next = [([("c1", O1)], {})]
    place(svc, 0)
    before = read(svc, O1)
    status, body = cancel(svc, O1, 100)
    assert (status, body["error"]["code"]) == (409, "too_late")
    assert read(svc, O1) == before and svc.state.at == 0
    place(svc, 50)                              # a later `at` is still accepted: at stayed 0
    assert cancel(svc, "o000002", 60)[0] == 200
    assert cancel(svc, "o000002", 70)[1]["error"]["code"] == "too_late"   # already cancelled


def test_the_cancel_checks_come_in_the_order_of_section_10(tmp_path):
    svc = two_customers(tmp_path)
    svc.policy.next = [([("c1", O1)], {})]
    place(svc, 0)                               # dispatched at once
    tick(svc, 500)
    # another customer's order, and an unknown one: 404 before the body is even read
    for token, order_id, body in (("cu2", O1, {"at": 600}), ("cu2", O1, {"when": 1}),
                                  ("cu1", "o999999", {"at": 600})):
        status, answer = call(svc, "POST", f"/orders/{order_id}/cancel", token, body)
        assert (status, answer["error"]["code"]) == (404, "not_found")
    assert call(svc, "POST", f"/orders/{O1}/cancel", None, {"at": 600})[0] == 401
    assert call(svc, "POST", f"/orders/{O1}/cancel", OPS, {"at": 600})[0] == 403
    assert call(svc, "POST", f"/orders/{O1}/cancel", "k1", {"at": 600})[0] == 403
    for body in ({}, {"at": -1}, {"at": "600"}, {"at": 600, "reason": "x"}, [600]):
        assert call(svc, "POST", f"/orders/{O1}/cancel", "cu1", body)[0] == 422
    # stale_time comes before too_late
    assert cancel(svc, O1, 400)[1]["error"]["code"] == "stale_time"
    assert cancel(svc, O1, 600)[1]["error"]["code"] == "too_late"


def test_a_stale_cancel_changes_nothing(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    tick(svc, 500)
    status, body = cancel(svc, O1, 400)
    assert (status, body["error"]["code"]) == (409, "stale_time")
    assert read(svc, O1)["status"] == "placed" and summary(svc)["cancelled"] == 0


def test_a_cancel_is_repeated_from_its_key(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    headers_key = {"idempotency-key": "cancel-1"}
    first = svc.handle(_request("POST", f"/orders/{O1}/cancel", "cu1", {"at": 100}, headers_key))
    again = svc.handle(_request("POST", f"/orders/{O1}/cancel", "cu1", {"at": 100}, headers_key))
    assert first[0] == 200 and again == first
    other = svc.handle(_request("POST", f"/orders/{O1}/cancel", "cu1", {"at": 101}, headers_key))
    assert other[1]["error"]["code"] == "idempotency_key_reuse"


def _request(method, path, token, body, headers):
    import json  # pylint: disable=import-outside-toplevel
    from app.service import Request  # pylint: disable=import-outside-toplevel
    return Request(method, [p for p in path.split("/") if p], {},
                   {"authorization": f"Bearer {token}", **headers}, json.dumps(body).encode())


def test_a_cancelled_order_is_worth_nothing_even_once_counted_as_lost(tmp_path):
    # no courier is on shift after 10 s, so nothing can be dispatched
    gone = {"start": 0, "end": 10}
    svc = make(tmp_path, couriers=shifted(c1=gone, c2=gone))
    place(svc, 0)
    tick(svc, 3600)                             # past promised_by + 1800 = 3500: lost
    assert summary(svc)["value"] == -4500
    assert cancel(svc, O1, 3700)[0] == 200
    assert summary(svc)["value"] == 0 and summary(svc)["cancelled"] == 1
    # as of a time before the cancel, it is valued as it stood then
    then = summary(svc, as_of="3600")
    assert (then["value"], then["cancelled"], then["accepted"]) == (-4500, 0, 1)
    assert summary(svc, as_of="3700")["cancelled"] == 1
    assert summary(svc, as_of="3700")["value"] == 0


def test_a_read_of_the_past_shows_a_later_cancellation_as_not_yet_made(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    cancel(svc, O1, 300)
    then = read(svc, O1, as_of="299")
    assert (then["status"], then["cancelled_at"]) == ("placed", None)
    now = read(svc, O1, as_of="300")
    assert (now["status"], now["cancelled_at"]) == ("cancelled", 300)


def test_the_policy_hears_of_a_cancellation(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    seen = []
    svc.policy.release = lambda state, courier_id, ids: seen.append((courier_id, ids))
    cancel(svc, O1, 100)
    assert seen == [(None, [O1])]


# -- Couriers going offline -----------------------------------------------------------------
def holding_two(tmp_path):
    """c1 holds o1, picked up at 700, and o2, not picked up; c2 is idle."""
    svc = make(tmp_path)
    svc.policy.next = [([], {}), ([("c1", O1), ("c1", O2)], {})]
    place(svc, 0)
    place(svc, 10)                              # both dispatched to c1 at 10
    assert svc.state.orders[O2].courier_id == "c1"
    assert report(svc, "picked_up", O1, 700)[0] == 200
    return svc


def test_an_offline_report_with_an_order_id_or_another_field_is_refused(tmp_path):
    svc = make(tmp_path)
    for extra in ({"order_id": O1}, {"order_id": None}, {"reason": "tired"}):
        status, body = offline(svc, 100, **extra)
        assert (status, body["error"]["code"]) == (422, "validation_failed")
    status, body = call(svc, "POST", "/couriers/c1/reports", "k1", {"event": "offline"})
    assert status == 422
    assert not svc.state.couriers["c1"].offline


def test_an_offline_report_is_never_late(tmp_path):
    svc = make(tmp_path)
    place(svc, 0)
    tick(svc, 500)
    status, body = offline(svc, 499)
    assert (status, body["error"]["code"]) == (409, "stale_time")
    assert not svc.state.couriers["c1"].offline


def test_a_second_offline_report_is_wrong_state_after_stale_time(tmp_path):
    svc = make(tmp_path)
    status, body = offline(svc, 100)
    assert status == 200 and body["courier"]["offline"] is True
    assert set(body) == {"courier", "dispatches", "routes"}
    assert offline(svc, 50)[1]["error"]["code"] == "stale_time"
    assert offline(svc, 100)[1]["error"]["code"] == "wrong_state"
    assert call(svc, "GET", "/couriers/c1", OPS)[1]["offline"] is True


def test_no_dispatch_names_an_offline_courier(tmp_path):
    svc = make(tmp_path)
    offline(svc, 0)
    offline(svc, 0, courier="c2")
    svc.policy.next = [([("c1", O1)], {})]
    place(svc, 0)
    assert tick(svc, 5000)["dispatches"] == []     # overdue, but nobody may take it
    assert read(svc, O1)["status"] == "placed"


def test_an_overdue_order_goes_to_a_courier_who_is_not_offline(tmp_path):
    svc = make(tmp_path)
    offline(svc, 0)                             # c1 is nearer the restaurant than c2
    place(svc, 0)
    assert tick(svc, 1701)["dispatches"] == [{"courier_id": "c2", "order_id": O1}]


def test_going_offline_gives_back_what_the_courier_picked_nothing_up_for(tmp_path):
    svc = holding_two(tmp_path)
    status, body = offline(svc, 700)
    assert status == 200
    o2 = read(svc, O2)
    assert (o2["status"], o2["courier_id"], o2["dispatched_at"]) == ("placed", None, None)
    courier = body["courier"]
    assert courier["order_ids"] == [O1] and courier["offline"] is True
    assert courier["route"] == [{"order_id": O1, "action": "dropoff"}]
    assert body["routes"] == [{"courier_id": "c1", "stops": courier["route"]}]
    assert read(svc, O1)["status"] == "picked_up"           # kept, and finished
    assert list(svc.state.waiting) == [O2]
    # it may be dispatched again, to another courier
    svc.policy.next = [([("c2", O2)], {})]
    assert tick(svc, 800)["dispatches"] == [{"courier_id": "c2", "order_id": O2}]
    assert read(svc, O2)["courier_id"] == "c2" and read(svc, O2)["dispatched_at"] == 800
    assert report(svc, "delivered", O1, 900)[0] == 200
    assert call(svc, "GET", "/couriers/c1", OPS)[1]["status"] == "idle"


def test_an_offline_courier_has_not_left_yet_and_sets_out_at_the_report(tmp_path):
    svc = holding_two(tmp_path)
    assert svc.state.couriers["c1"].left_at == 700
    offline(svc, 760)
    courier = svc.state.couriers["c1"]
    assert (courier.on_way, courier.left_at) == (True, 760)
    assert read(svc, O1)["eta"] == 760 + 200        # 10 blocks to the dropoff


def test_reads_of_the_past_follow_an_order_handed_on(tmp_path):
    svc = holding_two(tmp_path)
    offline(svc, 700)
    svc.policy.next = [([("c2", O2)], {})]
    tick(svc, 800)
    assert svc.state.orders[O2].assignments == [[10, "c1"], [700, None], [800, "c2"]]
    for as_of, want in (("5", ("placed", None, None)), ("10", ("dispatched", "c1", 10)),
                        ("699", ("dispatched", "c1", 10)), ("700", ("placed", None, None)),
                        ("799", ("placed", None, None)), ("800", ("dispatched", "c2", 800))):
        then = read(svc, O2, as_of=as_of) if as_of != "5" else None
        if then is None:
            assert call(svc, "GET", f"/orders/{O2}", OPS, query={"as_of": "5"})[0] == 404
            continue
        assert (then["status"], then["courier_id"], then["dispatched_at"]) == want, as_of


def test_the_policy_hears_which_orders_went_back(tmp_path):
    svc = holding_two(tmp_path)
    seen = []
    svc.policy.release = lambda state, courier_id, ids: seen.append(
        (courier_id, ids, state.orders[ids[0]].status))
    offline(svc, 700)
    assert seen == [("c1", [O2], "placed")]


def test_an_offline_courier_and_its_handed_on_orders_survive_a_restart(tmp_path):
    svc = holding_two(tmp_path)
    place(svc, 700)                             # o3, waiting after o2 once o2 is back
    offline(svc, 700)
    assert list(svc.state.waiting) == [O2, "o000003"]
    again = Service(str(tmp_path / "day"), "greedy")      # the journal, replayed
    third = Service(str(tmp_path / "day"), "greedy")      # the snapshot it compacted to
    for other in (again, third):
        assert list(other.state.waiting) == list(svc.state.waiting)
        assert other.state.to_dict() == svc.state.to_dict()


def test_an_export_with_cancellations_and_couriers_offline_moves_whole(tmp_path):
    svc = holding_two(tmp_path)
    place(svc, 700)
    offline(svc, 700)
    cancel(svc, "o000003", 710)
    svc.policy.next = [([("c2", O2)], {})]
    tick(svc, 800)
    exported = call(svc, "GET", "/_test/export")[1]
    assert exported["version"] == 4
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=exported)[0] == 204
    assert call(other, "GET", "/_test/export")[1] == exported
    assert other.state.couriers["c1"].offline and other.state.orders["o000003"].cancelled_at


def edited(doc, order_id, **changes):
    state = dict(doc["state"])
    state["orders"] = [dict(o, **changes) if o["order_id"] == order_id else o
                       for o in state["orders"]]
    return {**doc, "state": state, "checksum": checksum(state, doc["responses"])}


@pytest.mark.parametrize("order_id, changes", [
    ("o000003", {"cancelled_at": None}),                        # cancelled, but when?
    (O1, {"cancelled_at": 710}),                                # not cancelled
    ("o000003", {"courier_id": "c2", "status": "cancelled"}),   # a cancelled order held
    (O2, {"assignments": [[0, "c1"]]}),                         # last dispatch is not c2's
    (O2, {"assignments": [[0, "c1"], [700, None]]}),
    ("o000003", {"assignments": [[650, "c1"]]}),                # placed, but still held
    (O1, {"status": "cancelled"}),
])
def test_an_export_with_an_inconsistent_cancellation_or_history_is_refused(tmp_path, order_id,
                                                                            changes):
    svc = holding_two(tmp_path)
    place(svc, 700)
    offline(svc, 700)
    cancel(svc, "o000003", 710)
    svc.policy.next = [([("c2", O2)], {})]
    tick(svc, 800)
    exported = call(svc, "GET", "/_test/export")[1]
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=edited(exported, order_id, **changes))[0] \
        == 422


# -- with two-restaurant orders (stage 4): "An order with one pickup reported has been picked
# up for the purposes of a cancellation and of a courier going offline: it cannot be
# cancelled, and the courier keeps it."
@pytest.mark.parametrize("first", ["picked_up", "second_picked_up"])
def test_one_of_two_pickups_reported_keeps_the_order_from_a_cancel_and_with_its_courier(
        tmp_path, first):
    from test_s4_two import S, dispatch, place, town  # pylint: disable=import-outside-toplevel
    svc = town(tmp_path)
    oid = place(svc, 0)["order_id"]
    route = [(oid, "pickup"), (oid, S), (oid, "dropoff")] if first == "picked_up" else \
        [(oid, S), (oid, "pickup"), (oid, "dropoff")]
    dispatch(svc, oid, 0, route=route)
    at = 600 if first == "picked_up" else 900          # r1's and r2's ready times
    assert report(svc, first, oid, at)[0] == 200
    status, body = cancel(svc, oid, at)
    assert (status, body["error"]["code"]) == (409, "too_late")
    status, body = offline(svc, at)
    assert status == 200, body
    assert body["courier"]["offline"] is True and body["courier"]["order_ids"] == [oid]
    assert [s["action"] for s in body["courier"]["route"]] == \
        [S if first == "picked_up" else "pickup", "dropoff"]
    after = read(svc, oid)
    assert (after["status"], after["courier_id"], after["cancelled_at"]) == \
        ("dispatched", "c1", None)


def test_a_two_restaurant_order_with_no_pickup_goes_back_with_all_three_stops(tmp_path):
    from test_s4_two import dispatch, place, town  # pylint: disable=import-outside-toplevel
    svc = town(tmp_path)
    oid = place(svc, 0)["order_id"]
    dispatch(svc, oid, 0)
    assert len(svc.state.couriers["c1"].route) == 3
    status, body = offline(svc, 100)
    assert status == 200, body
    assert (body["courier"]["order_ids"], body["courier"]["route"]) == ([], [])
    after = read(svc, oid)
    assert (after["status"], after["courier_id"], after["dispatched_at"]) == ("placed", None, None)
    assert svc.state.orders[oid].assignments == [[0, "c1"], [100, None]]
    assert cancel(svc, oid, 100)[0] == 200          # placed again, so it may be cancelled
