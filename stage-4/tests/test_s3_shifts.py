"""stage-3.md, "Shifts": the reset's shifts, the courier record's `shift`, dispatches only to
couriers on shift, couriers finishing their routes after their shift, and invariant 4
counting only couriers on shift."""
import pytest

from conftest import C1, C2, R1, R2, expect
from s3_local import courier, local, report, town3

DROP = {"x": 105, "y": 105}


def test_the_courier_record_shows_the_shift_or_null(svc):
    shifted = {**C1, "shift": {"start": 3600, "end": 28800}}
    expect(svc.reset(town3(couriers=[shifted, dict(C2)])), 204)
    assert expect(svc.courier("c1"), 200).json()["shift"] == {"start": 3600, "end": 28800}
    assert expect(svc.courier("c2"), 200).json()["shift"] is None
    listed = {c["courier_id"]: c for c in expect(svc.couriers(), 200).json()["couriers"]}
    assert listed["c1"]["shift"] == {"start": 3600, "end": 28800}
    assert listed["c2"]["shift"] is None


def test_the_shortest_shift_is_accepted(svc):
    expect(svc.reset(town3(couriers=[{**C1, "shift": {"start": 0, "end": 1}}])), 204)


@pytest.mark.parametrize("shift", [
    {"start": 100, "end": 100}, {"start": 200, "end": 100}, {"start": -1, "end": 100},
    {"start": 0.0, "end": 100}, {"start": 0, "end": "100"}, {"start": 0, "end": True},
    {"start": 0}, {"end": 100}, [0, 100], "0-100", 3600,
], ids=["empty", "backwards", "negative start", "float", "string", "bool", "no end",
        "no start", "list", "text", "number"])
def test_a_bad_shift_is_validation_failed(svc, shift):
    expect(svc.reset(town3(couriers=[{**C1, "shift": shift}])), 422, "validation_failed")


def test_dispatches_name_only_couriers_on_shift():
    """The policy names c1 at every tick; the service applies it only while c1 is on shift
    (start <= at < end). c1 keeps its order after the shift ends and finishes its route."""
    couriers = [courier("c1", R1["location"], capacity=2, shift={"start": 600, "end": 1200}),
                courier("c2", R2["location"], shift={"start": 5000, "end": 9000})]
    with local("ignore_shift") as svc:
        expect(svc.reset(town3(couriers=couriers)), 204)
        o1 = expect(svc.place(500, dropoff=DROP), 201).json()["order"]["order_id"]
        assert expect(svc.tick(540), 200).json()["dispatches"] == []          # before start
        assert expect(svc.order(o1), 200).json()["status"] == "placed"
        assert expect(svc.tick(600), 200).json()["dispatches"] == \
            [{"courier_id": "c1", "order_id": o1}]                             # start is in
        o2 = expect(svc.place(1150, dropoff=DROP), 201).json()["order"]["order_id"]
        assert expect(svc.tick(1200), 200).json()["dispatches"] == []         # end is out
        assert expect(svc.order(o2), 200).json()["status"] == "placed"
        rec = expect(svc.courier("c1"), 200).json()
        assert rec["order_ids"] == [o1] and rec["route"][0] == \
            {"order_id": o1, "action": "pickup"}
        expect(report(svc, "c1", "picked_up", o1, 1260), 200)                 # after its end
        expect(report(svc, "c1", "delivered", o1, 1460), 200)
        assert expect(svc.order(o1), 200).json()["status"] == "delivered"
        assert expect(svc.courier("c1"), 200).json()["status"] == "idle"


def test_invariant_4_uses_an_idle_courier_on_shift():
    """Nobody dispatches but the service's own rule. Past the promise, c1 is idle but off
    shift, c2 is idle and on shift: the order goes to c2."""
    couriers = [courier("c1", R1["location"], shift={"start": 0, "end": 600}),
                courier("c2", R2["location"])]
    with local("hold") as svc:
        expect(svc.reset(town3(couriers=couriers)), 204)
        order = expect(svc.place(100, dropoff=DROP), 201).json()["order"]
        assert order["promised_by"] == 700 + 200 + 900
        assert expect(svc.tick(1800), 200).json()["dispatches"] == []    # not yet past it
        assert expect(svc.tick(1860), 200).json()["dispatches"] == \
            [{"courier_id": "c2", "order_id": order["order_id"]}]


def test_invariant_4_does_not_count_couriers_off_shift():
    """Past the promise with every idle courier off shift, no dispatch is owed; once a
    courier's shift starts, the overdue order goes to it."""
    couriers = [courier("c1", R1["location"], shift={"start": 0, "end": 600}),
                courier("c2", R2["location"], shift={"start": 3000, "end": 9000})]
    with local("hold") as svc:
        expect(svc.reset(town3(couriers=couriers)), 204)
        order = expect(svc.place(100, dropoff=DROP), 201).json()["order"]
        assert expect(svc.tick(1860), 200).json()["dispatches"] == []
        assert expect(svc.tick(2940), 200).json()["dispatches"] == []
        assert expect(svc.tick(3000), 200).json()["dispatches"] == \
            [{"courier_id": "c2", "order_id": order["order_id"]}]
