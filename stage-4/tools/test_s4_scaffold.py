"""In-process checks of what stage 4 builds on, before any stage-4 behaviour: one place for
every stop, the dispatch history of an order, the new fields in snapshots and exports, and
the policy's `release` hook.

    python -m pytest stage-4/tools/test_s4_scaffold.py
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.model import DROPOFF, PICKUP, SECOND_PICKUP, Order, stop_place  # noqa: E402
from app.service import Service  # noqa: E402
from app.transfer import checksum  # noqa: E402
from test_s3_core import call, make, place, report, tick  # noqa: E402

NEW_ORDER = ("cancelled_at", "second_restaurant_id", "second_ready_at", "second_picked_up_at",
             "assignments")
NEW_COURIER = ("offline", "last_report")
NEW_LEDGER = ("second_restaurant_id", "second_restaurant")


def test_every_stop_has_one_place_and_ready_time(tmp_path):
    svc = make(tmp_path, restaurants=[
        {"restaurant_id": "r1", "location": {"x": 100, "y": 100}, "prep_seconds": 600},
        {"restaurant_id": "r2", "location": {"x": 120, "y": 140}, "prep_seconds": 300}])
    order = Order("o1", "u1", "r1", 7, 9, 5000, 0, 600, 4000,
                  second_restaurant_id="r2", second_ready_at=300)
    assert stop_place(svc.state, order, PICKUP) == (100, 100, 600)
    assert stop_place(svc.state, order, SECOND_PICKUP) == (120, 140, 300)
    assert stop_place(svc.state, order, DROPOFF) == (7, 9, 0)


def dispatched_day(tmp_path):
    svc = make(tmp_path)
    svc.policy.next = [([("c1", "o000001")], {})]
    place(svc, 0)
    tick(svc, 100)
    assert report(svc, "picked_up", "o000001", 700)[0] == 200
    return svc


def test_a_dispatch_is_recorded_in_the_order_history_and_survives_an_export(tmp_path):
    svc = dispatched_day(tmp_path)
    order = svc.state.orders["o000001"]
    assert order.assignments == [[0, "c1"]]
    assert [order.cancelled_at, order.second_restaurant_id, order.second_ready_at,
            order.second_picked_up_at] == [None] * 4
    # stage 4, Undoing a report: what the pickup changed, so an undo can put it back
    assert (svc.state.couriers["c1"].offline, svc.state.couriers["c1"].last_report) \
        == (False, {"order_id": "o000001", "event": "picked_up", "at": 700, "x": 90, "y": 100,
                    "count": 0, "index": 0, "dispatched": [], "pays": {}})
    again = Service(str(tmp_path / "day"), "greedy")
    assert again.state.orders["o000001"].assignments == [[0, "c1"]]
    exported = call(svc, "GET", "/_test/export")[1]
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=exported)[0] == 204
    assert call(other, "GET", "/_test/export")[1] == exported
    # The order object gains `cancelled_at` and the second restaurant's three fields, null
    # for an order from one restaurant, and the courier record `offline` (stage 4); the
    # dispatch history stays internal.
    public = call(svc, "GET", "/orders/o000001", "cu1")[1]
    assert "assignments" not in public
    assert {k: public[k] for k in NEW_ORDER[:4]} == dict.fromkeys(NEW_ORDER[:4])
    assert call(svc, "GET", "/couriers/c1", "k1")[1]["offline"] is False


def strip(doc):
    """`doc` as the stage-3 service would have exported it: version 3, no stage-4 field."""
    state = dict(doc["state"])
    state["orders"] = [{k: v for k, v in o.items() if k not in NEW_ORDER}
                       for o in state["orders"]]
    state["couriers"] = [{k: v for k, v in c.items() if k not in NEW_COURIER}
                         for c in state["couriers"]]
    state["ledger"] = [{k: v for k, v in e.items() if k not in NEW_LEDGER}
                       for e in state["ledger"]]
    return {**doc, "version": 3, "state": state, "checksum": checksum(state, doc["responses"])}


def test_a_stage_3_document_imports_with_the_stage_4_fields_defaulted(tmp_path):
    svc = dispatched_day(tmp_path)
    place(svc, 800)                       # a second order, still placed
    exported = call(svc, "GET", "/_test/export")[1]
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=strip(exported))[0] == 204
    # an earlier stage's document carries no last report to take back (reading E6 is T8's)
    want = {**exported["state"], "couriers": [{**c, "last_report": None}
                                              for c in exported["state"]["couriers"]]}
    assert call(other, "GET", "/_test/export")[1]["state"] == want
    assert other.state.orders["o000001"].assignments == [[0, "c1"]]
    assert other.state.orders["o000002"].assignments == []


def broken(doc, where, name, value):
    state = dict(doc["state"])
    items = [dict(i) for i in state[where]]
    items[0][name] = value
    state[where] = items
    return {**doc, "state": state, "checksum": checksum(state, doc["responses"])}


@pytest.mark.parametrize("where, name, value", [
    ("orders", "assignments", None),
    ("orders", "assignments", [[0]]),
    ("orders", "assignments", [[0, 7]]),
    ("orders", "assignments", [["0", "c1"]]),
    ("orders", "assignments", [[50, "c1"], [10, None]]),       # history runs backwards
    ("orders", "cancelled_at", -1),
    ("orders", "second_ready_at", "600"),
    ("orders", "second_picked_up_at", 1.5),
    ("orders", "second_restaurant_id", "nowhere"),
    ("couriers", "offline", 0),
    ("couriers", "last_report", []),
])
def test_an_export_with_a_broken_stage_4_field_is_refused(tmp_path, where, name, value):
    svc = dispatched_day(tmp_path)
    exported = call(svc, "GET", "/_test/export")[1]
    other = Service(str(tmp_path / "other"), "greedy")
    assert call(other, "POST", "/_test/import", body=broken(exported, where, name, value))[0] \
        == 422
    assert call(other, "POST", "/_test/import", body=exported)[0] == 204


def test_the_release_hook_reaches_a_policy_that_has_one_and_no_other(tmp_path):
    svc = make(tmp_path)
    svc._release("c1", ["o000001"])        # pylint: disable=protected-access
    seen = []
    svc.policy.release = lambda state, courier_id, order_ids: seen.append(
        (state is svc.state, courier_id, order_ids))
    svc._release("c1", ["o000001"])        # pylint: disable=protected-access
    assert seen == [(True, "c1", ["o000001"])]
