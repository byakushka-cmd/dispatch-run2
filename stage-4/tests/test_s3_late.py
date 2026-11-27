"""stage-3.md, "Late reports": a report whose `at` is below the highest accepted `at` takes
effect at its own `at`; when it is `stale_time`; the value recount; the highest accepted `at`
and the ledger order; and the time of the dispatches in its response. Also the stage-2
reading of the past with late reports (stage-2.md, "Reading the past": "everything that
happened at or before `as_of`")."""
from conftest import R1, R2, expect
from s3_local import courier, local, report, town3

DROP = {"x": 105, "y": 105}
DROP2 = {"x": 300, "y": 305}
AWAY = {"x": 100, "y": 120}


def one_order(svc, capacity=1, more=(), meanwhile=None):
    """c1 (away from r1) holds o1, placed at 10 (ready 610, promised 1710) and dispatched at
    the tick at 60; `meanwhile(svc)` runs next; then a tick at 900 makes 900 the highest
    accepted `at`."""
    couriers = [courier("c1", AWAY, capacity=capacity), *more]
    expect(svc.reset(town3(couriers=couriers)), 204)
    order = expect(svc.place(10, dropoff=DROP), 201).json()["order"]
    assert order["ready_at"] == 610 and order["promised_by"] == 1710
    assert expect(svc.tick(60), 200).json()["dispatches"] == \
        [{"courier_id": "c1", "order_id": order["order_id"]}]
    if meanwhile:
        meanwhile(svc)
    expect(svc.tick(900), 200)
    return order["order_id"]


def test_a_late_report_takes_effect_at_its_own_at():
    with local() as svc:
        o1 = one_order(svc)
        expect(report(svc, "c1", "picked_up", o1, 700), 200)
        got = expect(svc.order(o1), 200).json()
        assert got["status"] == "picked_up" and got["picked_up_at"] == 700
        assert expect(svc.courier("c1"), 200).json()["location"] == R1["location"]
        assert svc.summary()["at"] == 900                 # the highest at is not lowered
        expect(report(svc, "c1", "delivered", o1, 850), 200)
        got = expect(svc.order(o1), 200).json()
        assert got["status"] == "delivered" and got["delivered_at"] == 850
        assert expect(svc.courier("c1"), 200).json()["location"] == DROP
        assert svc.summary()["at"] == 900
        expect(svc.tick(899), 409, "stale_time")          # still below the highest at
        expect(svc.tick(900), 200)


def test_a_late_report_below_the_couriers_previous_report_is_stale():
    with local() as svc:
        o1 = one_order(svc)
        expect(report(svc, "c1", "picked_up", o1, 700), 200)
        expect(report(svc, "c1", "delivered", o1, 699), 409, "stale_time")
        expect(report(svc, "c1", "delivered", o1, 700), 200)   # equal is not lower


def test_a_pickup_below_its_dispatch_is_stale_before_it_is_not_ready():
    """At 30 the order was neither dispatched (60) nor ready (610): stale_time comes first in
    §4's order. At 500 it was dispatched but not ready: not_ready."""
    with local() as svc:
        o1 = one_order(svc)
        expect(report(svc, "c1", "picked_up", o1, 30), 409, "stale_time")
        expect(report(svc, "c1", "picked_up", o1, 59), 409, "stale_time")
        expect(report(svc, "c1", "picked_up", o1, 500), 409, "not_ready")
        expect(report(svc, "c1", "picked_up", o1, 609), 409, "not_ready")
        assert expect(svc.order(o1), 200).json()["status"] == "dispatched"
        expect(report(svc, "c1", "picked_up", o1, 610), 200)


def test_the_value_follows_a_late_delivery_already_counted_undelivered():
    """o1 is promised by 1710; past 1710 + 1800 it counts as undelivered (-price/2). A late
    report then delivers it at 1700: it is worth its whole price."""
    with local() as svc:
        o1 = one_order(svc)
        expect(report(svc, "c1", "picked_up", o1, 700), 200)
        expect(svc.tick(3600), 200)
        assert svc.summary()["value"] == -8400 // 2
        expect(report(svc, "c1", "delivered", o1, 1700), 200)
        summary = svc.summary()
        assert summary["value"] == 8400 and summary["delivered"] == 1 and summary["at"] == 3600
        assert expect(svc.order(o1), 200).json()["delivered_at"] == 1700


def test_the_ledger_keeps_the_order_reports_were_accepted_and_the_past_its_own_times():
    """o2's delivery (at 1100) is accepted before o1's late one (at 800): the ledger lists o2
    first. Read as of 900, o1 was delivered (800 <= 900) and o2 was not."""
    with local() as svc:
        o1 = one_order(svc, more=[courier("c2", R2["location"])])
        o2 = expect(svc.place(910, restaurant_id="r2", dropoff=DROP2), 201).json()["order"]
        assert expect(svc.tick(960), 200).json()["dispatches"] == \
            [{"courier_id": "c2", "order_id": o2["order_id"]}]
        expect(report(svc, "c2", "picked_up", o2["order_id"], 1210), 200)
        expect(report(svc, "c2", "delivered", o2["order_id"], 1310), 200)
        expect(report(svc, "c1", "picked_up", o1, 700), 200)
        expect(report(svc, "c1", "delivered", o1, 800), 200)
        ledger = expect(svc.ledger(), 200).json()["entries"]
        assert [e["order_id"] for e in ledger] == [o2["order_id"], o1]
        past = expect(svc.summary_as_of(900), 200).json()
        assert past["at"] == 900 and past["delivered"] == 1
        then = expect(svc.order_as_of(o1, 850), 200).json()
        assert then["status"] == "delivered" and then["delivered_at"] == 800
        assert expect(svc.order_as_of(o1, 750), 200).json()["status"] == "picked_up"


def test_dispatches_in_a_late_reports_answer_are_made_at_the_highest_at():
    """c1 is full with o1 when o2 arrives. Its late delivery of o1 (at 800, the highest at
    being 900) frees it, and o2 is dispatched in that answer at 900."""
    with local() as svc:
        placed = []
        o1 = one_order(svc, meanwhile=lambda s: placed.append(
            expect(s.place(870, dropoff=DROP), 201).json()["order"]["order_id"]))
        o2 = placed[0]
        assert expect(svc.order(o2), 200).json()["status"] == "placed"
        expect(report(svc, "c1", "picked_up", o1, 700), 200)
        answer = expect(report(svc, "c1", "delivered", o1, 800), 200).json()
        assert answer["dispatches"] == [{"courier_id": "c1", "order_id": o2}]
        got = expect(svc.order(o2), 200).json()
        assert got["dispatched_at"] == 900 and got["courier_id"] == "c1"
