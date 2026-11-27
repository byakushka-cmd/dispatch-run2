"""stage-3.md, "Delivery estimates": an order's `eta`, worked out from the routes at the
highest accepted `at`. Every expected value below is computed by hand from the spec's rules:
the courier sets out when and where the dispatches that sent it were made; each trip takes
travel_seconds at the rate when it starts; it waits at a pickup until `ready_at`; an
unreported stop is made no earlier than the highest accepted `at`."""
from conftest import expect
from s3_local import courier, local, report, town3

AWAY = {"x": 100, "y": 120}        # 20 blocks from r1 (100, 100)
DROP = {"x": 105, "y": 105}        # 10 blocks from r1
DROP_B = {"x": 110, "y": 100}      # 10 blocks from r1, 10 from DROP


def eta_everywhere(svc, order_id):
    """The order's eta as GET /orders/{id} and GET /orders give it; both must agree."""
    one = expect(svc.order(order_id), 200).json()
    listed = next(o for o in expect(svc.orders(), 200).json()["orders"]
                  if o["order_id"] == order_id)
    assert listed == one
    return one["eta"]


def start(svc, traffic=None, capacity=1):
    """c1 at AWAY; o1 placed at 10 (ready 610), dispatched at the tick at 60."""
    expect(svc.reset(town3(couriers=[courier("c1", AWAY, capacity=capacity)],
                           traffic=traffic)), 204)
    body = expect(svc.place(10, dropoff=DROP), 201).json()
    assert "eta" in body["order"] and body["order"]["eta"] is None
    o1 = body["order"]["order_id"]
    assert eta_everywhere(svc, o1) is None                      # placed: null
    return o1


def test_a_dispatched_order_waits_for_its_food():
    """Leaves AWAY at 60, at r1 at 60 + 20x20 = 460, waits for 610, at DROP 610 + 10x20."""
    with local() as svc:
        o1 = start(svc)
        expect(svc.tick(60), 200)
        assert eta_everywhere(svc, o1) == 810


def test_each_trip_takes_the_rate_when_it_starts():
    """The rate turns to 60 s at 500. The first trip starts at 60 at 20 s and takes 400 s
    though it ends after 500; the second starts at 610 at 60 s."""
    traffic = [{"from": 0, "seconds_per_block": 20}, {"from": 500, "seconds_per_block": 60}]
    with local() as svc:
        o1 = start(svc, traffic)
        expect(svc.tick(60), 200)
        assert eta_everywhere(svc, o1) == 610 + 60 * 10


def test_an_unreported_stop_is_made_no_earlier_than_the_highest_at():
    """No report by 1500: the pickup is made at 1500, the dropoff 200 s later."""
    with local() as svc:
        o1 = start(svc)
        expect(svc.tick(60), 200)
        expect(svc.tick(1500), 200)
        assert eta_everywhere(svc, o1) == 1700


def test_after_a_pickup_the_courier_leaves_from_the_restaurant():
    with local() as svc:
        o1 = start(svc)
        expect(svc.tick(60), 200)
        expect(report(svc, "c1", "picked_up", o1, 620), 200)
        assert eta_everywhere(svc, o1) == 620 + 200


def test_after_a_late_pickup_the_courier_leaves_at_the_highest_at():
    with local() as svc:
        o1 = start(svc)
        expect(svc.tick(60), 200)
        expect(svc.tick(900), 200)
        expect(report(svc, "c1", "picked_up", o1, 700), 200)
        assert eta_everywhere(svc, o1) == 900 + 200


def test_a_route_of_several_stops():
    """c1 (capacity 2) gets o1 and o2 at 60, route p1 d1 p2 d2: r1 at 460, waits for 610;
    DROP at 810; back at r1 at 1010 (o2 ready at 620); DROP_B at 1210."""
    with local() as svc:
        o1 = start(svc, capacity=2)
        o2 = expect(svc.place(20, dropoff=DROP_B), 201).json()["order"]["order_id"]
        assert expect(svc.tick(60), 200).json()["dispatches"] == \
            [{"courier_id": "c1", "order_id": o1}, {"courier_id": "c1", "order_id": o2}]
        assert [(s["order_id"], s["action"])
                for s in expect(svc.courier("c1"), 200).json()["route"]] == \
            [(o1, "pickup"), (o1, "dropoff"), (o2, "pickup"), (o2, "dropoff")]
        assert eta_everywhere(svc, o1) == 810
        assert eta_everywhere(svc, o2) == 1210
        expect(report(svc, "c1", "picked_up", o1, 610), 200)
        expect(report(svc, "c1", "delivered", o1, 830), 200)    # 20 s behind the estimate
        assert eta_everywhere(svc, o1) is None                   # delivered: null
        assert eta_everywhere(svc, o2) == 830 + 200 + 200


def test_the_estimate_is_null_in_a_read_of_the_past():
    with local() as svc:
        o1 = start(svc)
        expect(svc.tick(60), 200)
        expect(svc.tick(120), 200)
        assert eta_everywhere(svc, o1) == 810
        assert expect(svc.order_as_of(o1, 100), 200).json()["eta"] is None
        assert expect(svc.order_as_of(o1, 30), 200).json()["eta"] is None


def test_a_courier_past_its_shift_still_has_estimates():
    """c1's shift ends at 300, while it holds o1; it finishes its route."""
    with local() as svc:
        expect(svc.reset(town3(couriers=[courier("c1", AWAY,
                                                 shift={"start": 0, "end": 300})])), 204)
        o1 = expect(svc.place(10, dropoff=DROP), 201).json()["order"]["order_id"]
        expect(svc.tick(60), 200)
        expect(svc.tick(600), 200)
        assert eta_everywhere(svc, o1) == 810
        assert expect(svc.courier("c1"), 200).json()["order_ids"] == [o1]
