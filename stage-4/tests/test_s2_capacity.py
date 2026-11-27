"""stage-2 Capacity: the reset body's `capacity`, invariants 2 and 3, and what `idle` means."""
import pytest

from conftest import C1, C2, OPS, R1, expect, town_body
from shadow import Driver


def courier_with(**fields) -> dict:
    return {**C1, **fields}


@pytest.mark.parametrize("capacity", [1, 2, 3, 4])
def test_capacity_one_to_four_is_shown(svc, capacity):
    expect(svc.reset(town_body(couriers=[courier_with(capacity=capacity), dict(C2)])), 204)
    c1 = expect(svc.courier("c1"), 200).json()
    assert c1["capacity"] == capacity
    assert c1["order_ids"] == [] and c1["route"] == [] and c1["status"] == "idle"


def test_a_courier_without_capacity_has_capacity_one(svc):
    listed = expect(svc.couriers(), 200).json()["couriers"]
    assert [c["capacity"] for c in listed] == [1, 1]


@pytest.mark.parametrize("bad", [0, 5, -1, 1.0, 2.5, "2", True, None, [2], {"n": 2}])
def test_capacity_outside_one_to_four_is_refused(svc, bad):
    """'an integer from 1 to 4': anything else in the reset body is 422 and changes
    nothing (stage-1 §4)."""
    expect(svc.tick(500), 200)
    resp = svc.reset(town_body(couriers=[courier_with(capacity=bad), dict(C2)]))
    expect(resp, 422, "validation_failed")
    assert svc.summary()["at"] == 500              # the old day is still there
    assert expect(svc.courier("c1"), 200).json()["capacity"] == 1


def test_unknown_courier_fields_are_still_refused(svc):
    resp = svc.reset(town_body(couriers=[courier_with(capacity=2, speed=3), dict(C2)]))
    expect(resp, 422, "validation_failed")


def _one_restaurant_rush(n, at=100, gap=5):
    """n orders at r1, close together, to dropoffs a few blocks apart."""
    return [(at + gap * i, "r1", {"x": 100 + 3 * i, "y": 110 + 2 * (i % 3)}, 9000, "tok-u1")
            for i in range(n)]


@pytest.mark.parametrize("capacity", [2, 3, 4])
def test_holds_never_exceed_capacity(svc, capacity):
    """Invariants 2 and 3: checked after every answer by the shadow model; the day must also
    add up in the service's own records."""
    body = town_body(couriers=[courier_with(capacity=capacity)])
    expect(svc.reset(body), 204)
    driver = Driver(svc, body, _one_restaurant_rush(3 * capacity))
    shadow = driver.play()
    shadow.verify(svc, OPS)
    assert shadow.orders, "every order refused"
    assert all(o["delivered_at"] is not None for o in shadow.orders.values())


def test_a_courier_holding_less_than_capacity_is_not_idle(svc):
    """'A courier is idle when it holds no order': with 1 of 2 held it is to_pickup or
    to_dropoff, never idle, and order_ids lists what it holds."""
    expect(svc.reset(town_body(couriers=[courier_with(capacity=2)])), 204)
    order, ds = svc.accepted(100)
    cid, _at = svc.until_dispatched(order, ds, 100)
    c = expect(svc.courier(cid), 200).json()
    assert c["order_ids"] == [order["order_id"]]
    assert c["status"] == "to_pickup" and c["order_id"] == order["order_id"]


def test_invariant_4_counts_only_couriers_holding_nothing(svc):
    """Invariant 4 is unchanged: with every courier holding something, an order may wait past
    its promised_by; the shadow model checks after every answer that no courier holding
    nothing is left while one does."""
    couriers = [courier_with(capacity=1, location=R1["location"])]
    body = town_body(couriers=couriers)
    expect(svc.reset(body), 204)
    orders = [(100 + i, "r1", {"x": 150 + 10 * i, "y": 150}, 9000, "tok-u1") for i in range(4)]
    shadow = Driver(svc, body, orders).play()
    shadow.verify(svc, OPS)
