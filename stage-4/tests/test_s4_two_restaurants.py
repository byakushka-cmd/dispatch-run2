"""stage-4.md, "Two-restaurant orders": `second_restaurant_id` and its validation, the three new
order fields, `second_ready_at` (also scheduled), `promised_by` with `ready`, the three stops,
`picked_up` and `second_picked_up` with their refusals and late rules, the status of the order
and of the courier, one pickup counting as picked up for a cancel and for going offline, the
money (on board from the first pickup, the split, the ledger entry, `restaurant_total`), the
eta waiting at either pickup, and the reading of the past.

The near town: r1 (100,100) prep 600 and r3 (100,140) prep 300; c1 at (100,105); drop-off
(105,105). An order X placed at 10 from r1 and r3 is ready at 610 (r1) and 310 (r3)."""
import pytest

from conftest import R1, R2, expect
from s4_local import (DROP, HOME, NEAR, R3, blocks, c1_at, cancel, courier, entries,
                      get_courier, get_order, local, offline, place, placed, route, split1,
                      split2, stop_report, town3, travel)

R1_AT, R3_AT = R1["location"], R3["location"]


def near(svc, **extra):
    expect(svc.reset(town3(couriers=[c1_at(HOME, **extra)], restaurants=NEAR)), 204)


@pytest.mark.parametrize("second", ["r1", "r9", "", 3, ["r3"], {"restaurant_id": "r3"}])
def test_the_second_restaurant_must_be_another_known_one(second):
    with local("hold") as svc:
        near(svc)
        expect(place(svc, 10, second=second), 422, "validation_failed")
        assert expect(svc.orders(), 200).json()["orders"] == []


def test_the_order_object_and_its_promise():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        one = placed(svc, 10)
        assert (one["second_restaurant_id"], one["second_ready_at"],
                one["second_picked_up_at"]) == (None, None, None), one
        two = placed(svc, 10, second="r2")
        assert (two["second_restaurant_id"], two["ready_at"], two["second_ready_at"],
                two["second_picked_up_at"]) == ("r2", 610, 310, None), two
        r1, r2 = R1["location"], R2["location"]
        assert two["promised_by"] == 610 + travel(r1, r2, 610) + travel(r2, DROP, 610) + 900
        back = placed(svc, 10, restaurant_id="r2", second="r1")
        assert (back["ready_at"], back["second_ready_at"]) == (310, 610), back
        assert back["promised_by"] == 610 + travel(r2, r1, 610) + travel(r1, DROP, 610) + 900
        assert get_order(svc, two["order_id"]) == two


def test_the_promise_takes_the_travel_times_at_ready():
    traffic = [{"from": 0, "seconds_per_block": 20}, {"from": 600, "seconds_per_block": 30}]
    with local("hold") as svc:
        expect(svc.reset(town3(traffic=traffic)), 204)
        two = placed(svc, 10, second="r2")
        r1, r2 = R1["location"], R2["location"]
        assert two["promised_by"] == 610 + 30 * blocks(r1, r2) + 30 * blocks(r2, DROP) + 900


def test_a_scheduled_order_from_two_restaurants():
    """The earliest scheduled_for follows from the first restaurant alone: r3 (prep 300) first
    and r1 (prep 600) second may be scheduled for at + 300; both ready times are scheduled_for."""
    with local("hold") as svc:
        near(svc)
        expect(place(svc, 10, restaurant_id="r3", second="r1", scheduled_for=309), 422,
               "validation_failed")
        got = placed(svc, 10, restaurant_id="r3", second="r1", scheduled_for=310)
        assert (got["scheduled_for"], got["ready_at"], got["second_ready_at"]) == (310, 310,
                                                                                   310), got
        assert got["promised_by"] == 310 + travel(R3_AT, R1_AT, 310) + travel(R1_AT, DROP, 310) \
            + 900


def test_a_day_of_one_two_restaurant_order():
    with local("batch") as svc:
        near(svc)
        x = placed(svc, 10, second="r3")["order_id"]
        body = expect(svc.tick(60), 200).json()
        stops = route(("pickup", x), ("second_pickup", x), ("dropoff", x))
        assert body["dispatches"] == [{"courier_id": "c1", "order_id": x}], body
        assert body["routes"] == [{"courier_id": "c1", "stops": stops}], body
        rec = get_courier(svc, "c1")
        assert (rec["status"], rec["order_id"], rec["route"]) == ("to_pickup", x, stops), rec

        expect(stop_report(svc, "c1", "second_picked_up", x, 620), 409, "wrong_state")
        expect(stop_report(svc, "c1", "delivered", x, 620), 409, "wrong_state")
        expect(stop_report(svc, "c1", "picked_up", x, 609), 409, "not_ready")
        expect(stop_report(svc, "c1", "picked_up", x, 610), 200)
        got = get_order(svc, x)
        assert (got["status"], got["picked_up_at"], got["second_picked_up_at"]) == (
            "dispatched", 610, None), got
        rec = get_courier(svc, "c1")
        assert (rec["status"], rec["order_id"], rec["location"], rec["route"]) == (
            "to_pickup", x, R1_AT, stops[1:]), rec
        expect(stop_report(svc, "c1", "picked_up", x, 620), 409, "wrong_state")

        expect(stop_report(svc, "c1", "second_picked_up", x, 1410), 200)
        got = get_order(svc, x)
        assert (got["status"], got["second_picked_up_at"]) == ("picked_up", 1410), got
        rec = get_courier(svc, "c1")
        assert (rec["status"], rec["location"]) == ("to_dropoff", R3_AT), rec

        expect(stop_report(svc, "c1", "delivered", x, 2210), 200)
        [entry] = entries(svc)
        want = split2(8400, 10 * blocks(R1_AT, R3_AT) + 10 * blocks(R3_AT, DROP))
        assert {k: entry[k] for k in want} == want, entry
        assert want == {"restaurant": 2940, "second_restaurant": 2940, "courier": 1400,
                        "platform": 1120}
        assert (entry["restaurant_id"], entry["second_restaurant_id"]) == ("r1", "r3"), entry
        summ = svc.summary()
        assert summ["restaurant_total"] == 5880 and summ["courier_total"] == 1400, summ
        # the past
        mid = get_order(svc, x, as_of=1000)
        assert (mid["status"], mid["picked_up_at"], mid["second_picked_up_at"]) == (
            "dispatched", 610, None), mid
        assert get_order(svc, x, as_of=1410)["status"] == "picked_up"


def test_a_second_pickup_report_for_an_order_from_one_restaurant_is_wrong_state():
    with local("batch") as svc:
        near(svc)
        a = placed(svc, 10)["order_id"]
        expect(svc.tick(60), 200)
        expect(stop_report(svc, "c1", "second_picked_up", a, 610), 409, "wrong_state")
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        expect(stop_report(svc, "c1", "second_picked_up", a, 620), 409, "wrong_state")
        expect(stop_report(svc, "c1", "delivered", a, 810), 200)
        [entry] = entries(svc)
        assert (entry["second_restaurant_id"], entry["second_restaurant"]) == (None, 0), entry
        assert {k: entry[k] for k in ("restaurant", "courier", "platform")} == {
            k: v for k, v in split1(8400, 10 * blocks(R1_AT, DROP)).items()
            if k != "second_restaurant"}


def test_the_second_restaurant_may_come_first():
    """`flip_two` swaps the pickups at the dispatch: r3 first (ready 310), then r1. The order is
    on board from r3, so its pay is r3 -> r1 (40 blocks) and r1 -> (105,105) (10 blocks)."""
    with local("batch+flip_two") as svc:
        near(svc)
        x = placed(svc, 10, second="r3")["order_id"]
        expect(svc.tick(60), 200)
        assert get_courier(svc, "c1")["route"] == route(("second_pickup", x), ("pickup", x),
                                                        ("dropoff", x))
        expect(stop_report(svc, "c1", "second_picked_up", x, 309), 409, "not_ready")
        expect(stop_report(svc, "c1", "second_picked_up", x, 310), 200)
        got = get_order(svc, x)
        assert (got["status"], got["picked_up_at"], got["second_picked_up_at"]) == (
            "dispatched", None, 310), got
        rec = get_courier(svc, "c1")
        assert (rec["status"], rec["location"]) == ("to_pickup", R3_AT), rec
        expect(stop_report(svc, "c1", "picked_up", x, 1110), 200)
        assert get_order(svc, x)["status"] == "picked_up"
        expect(stop_report(svc, "c1", "delivered", x, 1310), 200)
        [entry] = entries(svc)
        want = split2(8400, 10 * blocks(R3_AT, R1_AT) + 10 * blocks(R1_AT, DROP))
        assert {k: entry[k] for k in want} == want, entry


def test_a_late_second_pickup_follows_the_late_pickup_rules():
    with local("batch") as svc:
        near(svc)
        x = placed(svc, 10, second="r3")["order_id"]
        expect(svc.tick(60), 200)
        expect(stop_report(svc, "c1", "picked_up", x, 700), 200)
        expect(svc.tick(5000), 200)
        expect(stop_report(svc, "c1", "second_picked_up", x, 699), 409, "stale_time")
        expect(stop_report(svc, "c1", "second_picked_up", x, 1500), 200)
        got = get_order(svc, x)
        assert (got["status"], got["second_picked_up_at"]) == ("picked_up", 1500), got
        assert get_courier(svc, "c1")["location"] == R3_AT
        assert svc.summary()["at"] == 5000


def test_a_late_second_pickup_below_its_dispatch_is_stale():
    with local("batch+flip_two") as svc:
        near(svc)
        x = placed(svc, 10, second="r3")["order_id"]
        expect(svc.tick(60), 200)
        expect(svc.tick(5000), 200)
        expect(stop_report(svc, "c1", "second_picked_up", x, 50), 409, "stale_time")
        expect(stop_report(svc, "c1", "second_picked_up", x, 400), 200)


@pytest.mark.parametrize("first", ["picked_up", "second_picked_up"])
def test_one_pickup_made_counts_as_picked_up(first):
    """With either pickup made the order cannot be cancelled, and a courier going offline keeps
    it and finishes it; the order stays dispatched until its other pickup."""
    mode = "batch+flip_two" if first == "second_picked_up" else "batch"
    with local(mode) as svc:
        near(svc)
        x = placed(svc, 10, second="r3")["order_id"]
        expect(svc.tick(60), 200)
        expect(stop_report(svc, "c1", first, x, 610), 200)
        expect(cancel(svc, x, 620), 409, "too_late")
        rec = expect(offline(svc, "c1", 620), 200).json()["courier"]
        other = "second_pickup" if first == "picked_up" else "pickup"
        assert (rec["order_ids"], rec["route"]) == ([x], route((other, x), ("dropoff", x))), rec
        got = get_order(svc, x)
        assert (got["status"], got["courier_id"]) == ("dispatched", "c1"), got
        expect(stop_report(svc, "c1", "second_picked_up" if first == "picked_up" else
                           "picked_up", x, 1420), 200)
        expect(stop_report(svc, "c1", "delivered", x, 2220), 200)
        assert get_order(svc, x)["status"] == "delivered"


def test_the_eta_waits_at_either_pickup():
    """r3 (prep 300) first, r1 (prep 1200 here) second; c1 starts at r3. Dispatched at 60 it
    waits at r3 until 310, is at r1 at 1110, waits until 1210 and delivers at 1410."""
    slow = [{**R1, "prep_seconds": 1200}, dict(R3)]
    with local("batch") as svc:
        expect(svc.reset(town3(couriers=[courier("c1", R3_AT)], restaurants=slow)), 204)
        x = placed(svc, 10, restaurant_id="r3", second="r1")
        assert (x["ready_at"], x["second_ready_at"]) == (310, 1210), x
        assert x["promised_by"] == 1210 + 800 + 200 + 900
        expect(svc.tick(60), 200)
        assert get_order(svc, x["order_id"])["eta"] == 1410
        expect(stop_report(svc, "c1", "picked_up", x["order_id"], 310), 200)
        assert get_order(svc, x["order_id"])["eta"] == 1410
        assert get_order(svc, x["order_id"], as_of=310)["eta"] is None


def test_a_dispatch_adds_the_three_stops_to_the_end_of_the_route():
    with local("batch") as svc:
        near(svc, capacity=2)
        a = placed(svc, 10)["order_id"]
        expect(svc.tick(60), 200)
        x = placed(svc, 70, second="r3")["order_id"]
        expect(svc.tick(120), 200)
        assert get_courier(svc, "c1")["route"] == route(
            ("pickup", a), ("dropoff", a), ("pickup", x), ("second_pickup", x), ("dropoff", x))


def test_a_route_with_the_dropoff_before_a_pickup_is_refused():
    """`dropoff_first` proposes the dropoff ahead of both pickups at the dispatch, and then
    ahead of the second pickup once the first is made: the dropoff comes after both, so the
    service keeps the route it has each time."""
    with local("batch+dropoff_first") as svc:
        near(svc)
        x = placed(svc, 10, second="r3")["order_id"]
        body = expect(svc.tick(60), 200).json()
        stops = route(("pickup", x), ("second_pickup", x), ("dropoff", x))
        assert body["routes"] == [{"courier_id": "c1", "stops": stops}], body
        body = expect(stop_report(svc, "c1", "picked_up", x, 610), 200).json()
        assert body["courier"]["route"] == stops[1:], body
