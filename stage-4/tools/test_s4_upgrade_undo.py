"""In-process checks of reading E6: after the import of an earlier stage's document, the
courier's last stop report can be undone as on the service that accepted it (stage-4 spec:
Upgrades, Undoing a report).

    python -m pytest stage-4/tools/test_s4_upgrade_undo.py

Each day is played on this service, exported, stripped to what the stage-3 service would have
exported (`strip`) and imported into a second service. The `last_report` the import derives
must be the one the first service kept, or `None` where the document cannot tell it exactly,
and an undo then leaves both services with the same state. The town is that of
test_s4_undo: r1 at (100, 100), c1 (capacity 3) at (90, 100); the dropoff is (110, 100).
"""
from __future__ import annotations

import copy
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# pylint: disable=wrong-import-position
from app.service import Service  # noqa: E402
from test_s3_core import call, place, report, tick  # noqa: E402
from test_s4_scaffold import strip  # noqa: E402
from test_s4_undo import (O1, O2, O3, dispatched, ok, pickups_first, read, refused,  # noqa: E402
                          town, undo)

STAGE_1_DAY = pathlib.Path(__file__).resolve().parents[1] / "tests" / "fixtures" / \
    "stage1-day.json"


def upgraded(tmp_path, svc, name="upgraded"):
    """A second service holding `svc`'s day, imported as a stage-3 document."""
    other = Service(str(tmp_path / name), "greedy")
    other.policy = svc.policy
    status, body = call(other, "POST", "/_test/import", body=strip(read(svc, "/_test/export")))
    assert status == 204, body
    return other


def same_after_undo(svc, other, order_id, at):
    """The derived report is the kept one, and undoing it changes both services alike."""
    kept = svc.state.couriers["c1"].last_report
    assert kept is not None and other.state.couriers["c1"].last_report == kept
    assert ok(undo(other, order_id, at)) == ok(undo(svc, order_id, at))
    assert other.state.to_dict() == svc.state.to_dict()


def test_an_undone_delivery_after_an_import_puts_back_place_pay_ledger_and_dispatches(tmp_path):
    """o1 and o2 are dispatched at the same second, so o2's place among the orders held comes
    from an earlier answer that lists both; o1 and o2 share the leg to o2's dropoff, and o3,
    dispatched since, goes back."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1, O2)
    svc.policy.next.append(([], {"c1": [{"order_id": O1, "action": "pickup"},
                                        {"order_id": O2, "action": "pickup"},
                                        {"order_id": O2, "action": "dropoff"},
                                        {"order_id": O1, "action": "dropoff"}]}))
    tick(svc, 10)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "picked_up", O2, 710))
    place(svc, 900)                                           # o3, waiting
    ok(report(svc, "delivered", O2, 1000))
    svc.policy.next = [([("c1", O3)], {})]
    tick(svc, 1010)                                           # o3 dispatched since
    kept = svc.state.couriers["c1"].last_report
    assert (kept["index"], kept["dispatched"], set(kept["pays"])) == (1, [O3], {O1, O2})
    other = upgraded(tmp_path, svc)
    same_after_undo(svc, other, O2, 1030)
    assert read(other, "/couriers/c1")["order_ids"] == [O1, O2]
    assert read(other, "/ledger")["entries"] == []
    assert read(other, f"/orders/{O3}")["status"] == "placed"


def test_an_order_dispatched_in_the_reports_own_answer_goes_back(tmp_path):
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    place(svc, 800)                                           # o2, waiting
    svc.policy.next = [([("c1", O2)], {})]
    ok(report(svc, "delivered", O1, 1000))                    # o2 dispatched in its answer
    assert svc.state.couriers["c1"].last_report["dispatched"] == [O2]
    other = upgraded(tmp_path, svc)
    same_after_undo(svc, other, O1, 1030)
    assert read(other, f"/orders/{O2}")["status"] == "placed"


def test_an_undone_pickup_after_an_import_takes_its_leg_off_the_orders_on_board(tmp_path):
    """o2 is picked up after o1's dropoff, with o3 on board since r1: the leg from o1's
    dropoff back to r1 is o3's alone."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1, O2, O3)
    svc.policy.next = [([], {"c1": [{"order_id": O1, "action": "pickup"},
                                     {"order_id": O3, "action": "pickup"},
                                     {"order_id": O1, "action": "dropoff"},
                                     {"order_id": O2, "action": "pickup"},
                                     {"order_id": O2, "action": "dropoff"},
                                     {"order_id": O3, "action": "dropoff"}]})]
    tick(svc, 10)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "picked_up", O3, 705))
    ok(report(svc, "delivered", O1, 1000))
    ok(report(svc, "picked_up", O2, 1300))                    # back at r1: 10 blocks, o3 aboard
    kept = svc.state.couriers["c1"].last_report
    assert (kept["x"], kept["y"], kept["pays"]) == (110, 100, {O3: 100})
    other = upgraded(tmp_path, svc)
    same_after_undo(svc, other, O2, 1310)
    assert read(other, "/couriers/c1")["location"] == {"x": 110, "y": 100}


def test_what_the_document_cannot_tell_is_not_undone(tmp_path):
    """E6: the courier's first stop (where it started is not exported) and two stops made at
    the same second (which came last is not exported) leave no report to undo, so the undo
    is `409 wrong_state` and changes nothing; on the first service it is taken back."""
    first = town(tmp_path, "first")
    dispatched(first, 0, O1)
    ok(report(first, "picked_up", O1, 700))
    tied = town(tmp_path, "tied")
    dispatched(tied, 0, O1, O2)
    pickups_first(tied, 10, O1, O2)
    ok(report(tied, "picked_up", O1, 700))
    ok(report(tied, "picked_up", O2, 700))
    for svc, order_id in ((first, O1), (tied, O2)):
        other = upgraded(tmp_path, svc, f"{order_id}-upgraded")
        assert other.state.couriers["c1"].last_report is None
        before = other.state.to_dict()
        refused(undo(other, order_id, 720), 409, "wrong_state")
        assert other.state.to_dict() == before
        ok(undo(svc, order_id, 720))


def test_a_stage_1_document_derives_its_reports_and_an_undo_puts_a_delivery_back(tmp_path):
    """The recorded stage-1 day: a derived `delivered` is undone, and the courier holds the
    order again at its restaurant, where it picked it up, with one delivery and one ledger
    entry fewer."""
    doc = json.loads(STAGE_1_DAY.read_text(encoding="utf-8"))["export"]
    svc = Service(str(tmp_path / "stage1"), "greedy")
    assert call(svc, "POST", "/_test/import", body=doc)[0] == 204
    derived = {cid: c.last_report for cid, c in svc.state.couriers.items() if c.last_report}
    taken = next(((cid, r) for cid, r in sorted(derived.items()) if r["event"] == "delivered"),
                 None)
    assert taken is not None, derived
    cid, kept = taken
    courier = svc.state.couriers[cid]
    ops = doc["state"]["ops_token"]

    def get(path):
        status, answer = call(svc, "GET", path, ops)
        assert status == 200, answer
        return answer

    summary, entries = get("/summary"), len(get("/ledger")["entries"])
    status, body = call(svc, "POST", f"/couriers/{cid}/reports", courier.token,
                        {"event": "undo", "order_id": kept["order_id"],
                         "at": svc.state.at})
    assert status == 200, body
    order = get(f"/orders/{kept['order_id']}")
    restaurant = next(r for r in doc["state"]["restaurants"]
                      if r["restaurant_id"] == order["restaurant_id"])
    assert (order["status"], order["delivered_at"]) == ("picked_up", None)
    assert body["courier"]["location"] == {"x": restaurant["x"], "y": restaurant["y"]}
    assert body["courier"]["route"][0] == {"order_id": kept["order_id"], "action": "dropoff"}
    assert get("/summary")["delivered"] == summary["delivered"] - 1
    assert len(get("/ledger")["entries"]) == entries - 1


def refused_after_import(tmp_path, svc, order_id, edit=None, name="refused"):
    """`svc`'s day imported as a stage-3 document (`edit`ed first, if given): c1 keeps no
    report to undo, so the undo is `409 wrong_state` and changes nothing."""
    doc = copy.deepcopy(read(svc, "/_test/export"))     # the edit must not reach `svc`
    if edit:
        edit(doc)
    other = Service(str(tmp_path / name), "greedy")
    other.policy = svc.policy
    status, body = call(other, "POST", "/_test/import", body=strip(doc))
    assert status == 204, body
    assert svc.state.couriers["c1"].last_report is not None
    assert other.state.couriers["c1"].last_report is None
    before = other.state.to_dict()
    refused(undo(other, order_id, other.state.at + 10), 409, "wrong_state")
    assert other.state.to_dict() == before


def stored_reports(doc, order_id, event):
    """The keys of the stored answers to c1's `event` report of `order_id`."""
    scope = doc["responses"]["courier:c1"]
    return scope, [k for k, stored in scope.items()
                   if stored["path"] == "/couriers/c1/reports"
                   and (json.loads(stored["body"]).get("event"),
                        json.loads(stored["body"]).get("order_id")) == (event, order_id)]


def test_two_stops_at_the_reports_second_leave_no_report_to_undo(tmp_path):
    """o2 and o3 are picked up at 710, after o1 at 700: which came last is not exported."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1, O2, O3)
    pickups_first(svc, 10, O1, O2, O3)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "picked_up", O2, 710))
    ok(report(svc, "picked_up", O3, 710))
    refused_after_import(tmp_path, svc, O3)


def test_two_places_at_the_second_before_leave_no_report_to_undo(tmp_path):
    """o1 is picked up and delivered at the same second, so where c1 set out from for o2's
    pickup (r1 or o1's dropoff) is not exported."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1, O2)
    svc.policy.next.append(([], {"c1": [{"order_id": O1, "action": "pickup"},
                                        {"order_id": O1, "action": "dropoff"},
                                        {"order_id": O2, "action": "pickup"},
                                        {"order_id": O2, "action": "dropoff"}]}))
    tick(svc, 10)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "delivered", O1, 700))
    ok(report(svc, "picked_up", O2, 1000))
    refused_after_import(tmp_path, svc, O2)


def test_a_report_without_exactly_one_stored_answer_leaves_no_report_to_undo(tmp_path):
    """The earlier stages keep every answer and accept a stop once, so only a hand-edited
    document lacks the answer to the last report or holds it twice; either way what the
    report changed is not known exactly."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "delivered", O1, 1000))

    def dropped(doc):
        scope, keys = stored_reports(doc, O1, "delivered")
        assert len(keys) == 1
        del scope[keys[0]]

    def doubled(doc):
        scope, keys = stored_reports(doc, O1, "delivered")
        scope["another-key"] = dict(scope[keys[0]])

    refused_after_import(tmp_path, svc, O1, dropped, "dropped")
    refused_after_import(tmp_path, svc, O1, doubled, "doubled")


def test_a_dispatch_tie_no_stored_answer_settles_leaves_no_report_to_undo(tmp_path):
    """o1 and o2 are dispatched at the same second, o2 second, and o2 is delivered first:
    its place before o1 or after it is in no stored answer but that of its own pickup,
    which this hand-edited document lacks."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1, O2)
    svc.policy.next.append(([], {"c1": [{"order_id": O1, "action": "pickup"},
                                        {"order_id": O2, "action": "pickup"},
                                        {"order_id": O2, "action": "dropoff"},
                                        {"order_id": O1, "action": "dropoff"}]}))
    tick(svc, 10)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "picked_up", O2, 710))
    ok(report(svc, "delivered", O2, 1000))
    assert svc.state.couriers["c1"].last_report["index"] == 1

    def unsettled(doc):
        for order_id in (O1, O2):           # each pickup's answer lists both orders
            scope, keys = stored_reports(doc, order_id, "picked_up")
            del scope[keys[0]]

    refused_after_import(tmp_path, svc, O2, unsettled)


def test_a_courier_not_at_its_last_stop_leaves_no_report_to_undo(tmp_path):
    """The earlier stages leave a courier where its last report put it, so only a hand-edited
    document has it elsewhere; the report it names is then not the one that was made last."""
    svc = town(tmp_path)
    dispatched(svc, 0, O1)
    ok(report(svc, "picked_up", O1, 700))
    ok(report(svc, "delivered", O1, 1000))

    def moved(doc):
        courier = next(c for c in doc["state"]["couriers"] if c["courier_id"] == "c1")
        courier["x"] += 1

    refused_after_import(tmp_path, svc, O1, moved)
