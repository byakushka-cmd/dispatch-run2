"""stage-2 Shared travel: courier = min(600 + pay, price - restaurant), `pay` being the
order's share of the legs it travelled: floor(10 x blocks / n) of each leg, n the orders on
board when the courier leaves for it. A trip with no order on board pays nothing.

The shadow model works `pay` out from the legs the couriers actually travel, whatever routes
the policy chooses; the exact floors for n = 1..4 under a fixed route are in
test_s2_scripted.py, which drives a scripted policy."""
import pytest

from conftest import OPS, R1, R2, U1, expect, town_body
from shadow import Driver, blocks, busy_orders, mixed_town, split


@pytest.mark.parametrize("capacities", [(2, 2), (1, 2, 3, 4), (4,)])
def test_ledger_pays_each_order_its_share_of_the_legs(svc, capacities):
    body = mixed_town(capacities)
    expect(svc.reset(body), 204)
    shadow = Driver(svc, body, busy_orders(30)).play()
    shadow.verify(svc, OPS)          # ledger entries, in delivery order, and the summary
    for entry in shadow.ledger:
        assert entry["restaurant"] + entry["courier"] + entry["platform"] == entry["price"]


def test_capacity_one_pays_exactly_the_stage_1_split(svc):
    """With capacity 1 an order rides only its pickup-to-dropoff leg, alone."""
    body = mixed_town((1, 1, 1))
    expect(svc.reset(body), 204)
    orders = busy_orders(20)
    shadow = Driver(svc, body, orders).play()
    shadow.verify(svc, OPS)
    places = {"r1": R1["location"], "r2": R2["location"]}
    for entry in expect(svc.ledger(), 200).json()["entries"]:
        order = shadow.orders[entry["order_id"]]
        pay = 10 * blocks(places[order["restaurant_id"]], order["dropoff"])
        assert entry == {**entry, **split(order["price"], pay)}
    assert shadow.loads_seen <= {1}


def test_the_trip_to_the_restaurant_pays_nothing(svc):
    """The courier starts 40 blocks from r1: nothing is on board on its way there."""
    far = {"courier_id": "c1", "capacity": 3, "location": {"x": 100, "y": 140},
           "token": "tok-c1"}
    body = town_body(couriers=[far])
    expect(svc.reset(body), 204)
    drop = {"x": 112, "y": 100}           # 12 blocks from r1
    shadow = Driver(svc, body, [(100, "r1", drop, 9000, U1["token"])]).play()
    shadow.verify(svc, OPS)
    entries = expect(svc.ledger(), 200).json()["entries"]
    assert len(entries) == 1 and entries[0]["courier"] == 600 + 120


def test_the_courier_part_is_still_capped(svc):
    body = mixed_town((2,))
    expect(svc.reset(body), 204)
    drop = {"x": 190, "y": 190}           # 180 blocks: 600 + 1800 > price - restaurant
    shadow = Driver(svc, body, [(100, "r1", drop, 1000, U1["token"])]).play()
    shadow.verify(svc, OPS)
    entry = expect(svc.ledger(), 200).json()["entries"][0]
    assert entry["restaurant"] == 700 and entry["courier"] == 300 and entry["platform"] == 0
