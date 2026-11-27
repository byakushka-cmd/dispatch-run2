"""stage-3.md, "Scheduled orders": `scheduled_for` on POST /orders, its lower bound, the
ready time and promise that follow from it, and the order object's `scheduled_for`."""
import pytest

from conftest import R1, R2, error_code, expect
from s3_local import promise, scheduled, town3

DROP = {"x": 105, "y": 105}
SLOW = [{"from": 0, "seconds_per_block": 20}, {"from": 5000, "seconds_per_block": 50}]


def accepted(resp):
    if resp.status_code == 409 and error_code(resp) == "no_capacity":
        pytest.skip("the service refused the order (409 no_capacity)")
    return expect(resp, 201).json()["order"]


@pytest.mark.parametrize("later", [0, 1, 3000])
def test_a_scheduled_order_is_ready_when_asked_for(svc, later):
    """r1 prepares in 600 s: an order placed at 100 may be scheduled for 700 or later."""
    expect(svc.reset(town3()), 204)
    order = accepted(scheduled(svc, 100, 700 + later, dropoff=DROP))
    assert order["scheduled_for"] == 700 + later
    assert order["ready_at"] == 700 + later
    assert order["promised_by"] == promise(700 + later, R1["location"], DROP)
    for read in (expect(svc.order(order["order_id"]), 200).json(),
                 next(o for o in expect(svc.orders(), 200).json()["orders"]
                      if o["order_id"] == order["order_id"])):
        assert read["scheduled_for"] == 700 + later and read["ready_at"] == 700 + later


def test_the_promise_of_a_scheduled_order_uses_the_rate_at_its_ready_at(svc):
    expect(svc.reset(town3(traffic=SLOW)), 204)
    order = accepted(scheduled(svc, 100, 6000, dropoff=DROP))
    assert order["promised_by"] == 6000 + 50 * 10 + 900


def test_the_lower_bound_uses_the_restaurants_own_prep(svc):
    """r2 prepares in 300 s, r1 in 600 s."""
    expect(svc.reset(town3()), 204)
    order = accepted(scheduled(svc, 100, 400, restaurant_id="r2",
                               dropoff={"x": 300, "y": 305}))
    assert order["ready_at"] == 400
    assert order["promised_by"] == promise(400, R2["location"], {"x": 300, "y": 305})
    expect(scheduled(svc, 100, 400, dropoff=DROP), 422, "validation_failed")


@pytest.mark.parametrize("value", [699, 100, 0, -5], ids=["one second early", "at placement",
                                                           "zero", "negative"])
def test_a_time_before_the_food_can_be_made_is_validation_failed(svc, value):
    expect(svc.reset(town3()), 204)
    expect(scheduled(svc, 100, value, dropoff=DROP), 422, "validation_failed")
    assert expect(svc.orders(), 200).json()["orders"] == []


@pytest.mark.parametrize("value", [800.0, 800.5, "800", True, [800], {"at": 800}],
                         ids=["float", "fraction", "string", "bool", "list", "object"])
def test_scheduled_for_must_be_an_integer(svc, value):
    expect(svc.reset(town3()), 204)
    expect(scheduled(svc, 100, value, dropoff=DROP), 422, "validation_failed")


def test_an_order_not_scheduled_shows_null(svc):
    expect(svc.reset(town3()), 204)
    resp = svc.place(100, dropoff=DROP)
    if resp.status_code == 409:
        pytest.skip("the service refused the order (409 no_capacity)")
    body = expect(resp, 201).json()
    assert "scheduled_for" in body["order"] and body["order"]["scheduled_for"] is None
    got = expect(svc.order(body["order"]["order_id"]), 200).json()
    assert got["scheduled_for"] is None and got["ready_at"] == 700


def test_a_scheduled_order_is_answered_when_placed(svc):
    """Accepted or refused when it is placed, like any other: the answer is 201 or 409."""
    expect(svc.reset(town3()), 204)
    resp = scheduled(svc, 100, 20_000, dropoff=DROP)
    assert resp.status_code in (201, 409), resp.text
    if resp.status_code == 409:
        assert error_code(resp) == "no_capacity"
    else:
        assert resp.json()["order"]["status"] in ("placed", "dispatched")
