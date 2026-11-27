"""§9 money: the three-way split, the ledger, order values and the summary."""
from conftest import R1, expect, travel


def split(price, restaurant_loc, dropoff):
    """The town's couriers have capacity 1, so an order rides its pickup-to-dropoff leg
    alone (n = 1) and stage-2 Shared travel gives exactly the stage-1 `10 x blocks`."""
    blocks = abs(restaurant_loc["x"] - dropoff["x"]) + abs(restaurant_loc["y"] - dropoff["y"])
    restaurant = price * 70 // 100
    courier = min(600 + 10 * blocks, price - restaurant)
    return {"restaurant": restaurant, "courier": courier,
            "platform": price - restaurant - courier}


def test_split_and_ledger_entry(svc):
    drop = {"x": 130, "y": 120}
    oid, cid, *_ = svc.deliver(100, dropoff=drop, price=9900)
    page = expect(svc.ledger(), 200).json()
    assert set(page) == {"entries", "has_more"} and page["has_more"] is False
    want = {"order_id": oid, "courier_id": cid, "restaurant_id": "r1", "price": 9900,
            **split(9900, R1["location"], drop),
            "second_restaurant_id": None, "second_restaurant": 0}     # stage 4: from one restaurant
    assert page["entries"] == [want]
    e = page["entries"][0]
    assert e["restaurant"] + e["courier"] + e["platform"] == 9900


def test_courier_share_is_capped(svc):
    # 50 blocks: 600 + 500 = 1100 > price - restaurant = 1500 - 1050 = 450.
    drop = {"x": 125, "y": 125}
    svc.deliver(100, dropoff=drop, price=1500)
    e = expect(svc.ledger(), 200).json()["entries"][0]
    assert e == {**e, "restaurant": 1050, "courier": 450, "platform": 0}


def test_ledger_in_delivery_order_with_paging(svc):
    ids = []
    at = 100
    for i in range(3):
        oid, _, _, done = svc.deliver(at, restaurant_id="r2" if i % 2 else "r1",
                                      dropoff={"x": 300, "y": 305} if i % 2 else {"x": 105, "y": 100})
        ids.append(oid)
        at = done + 1
    entries = expect(svc.ledger(), 200).json()["entries"]
    assert [e["order_id"] for e in entries] == ids
    p1 = expect(svc.ledger(limit=1), 200).json()
    assert [e["order_id"] for e in p1["entries"]] == ids[:1] and p1["has_more"] is True
    p2 = expect(svc.ledger(limit=2, after=ids[0]), 200).json()
    assert [e["order_id"] for e in p2["entries"]] == ids[1:] and p2["has_more"] is False
    for bad in ({"limit": 0}, {"limit": 201}, {"after": "nope"}, {"limit": "two"}):
        expect(svc.ledger(**bad), 422, "validation_failed")


def test_summary_matches_ledger(svc):
    s0 = svc.summary()
    assert set(s0) == {"at", "accepted", "delivered", "value", "restaurant_total",
                       "courier_total", "platform_total", "cancelled"}    # stage 4 cancelled
    assert s0["cancelled"] == 0
    svc.deliver(100, price=8400, dropoff={"x": 110, "y": 110})
    svc.deliver(svc.summary()["at"], restaurant_id="r2", price=5800,
                dropoff={"x": 300, "y": 320})
    entries = expect(svc.ledger(), 200).json()["entries"]
    s = svc.summary()
    assert s["delivered"] == 2 and s["accepted"] == 2
    assert s["restaurant_total"] == sum(e["restaurant"] for e in entries)
    assert s["courier_total"] == sum(e["courier"] for e in entries)
    assert s["platform_total"] == sum(e["platform"] for e in entries)
    assert s["value"] == 8400 + 5800          # both on time


def _late_delivery(svc, price, late):
    """Deliver one order `late` seconds after its promised_by."""
    order, ds = svc.accepted(100, price=price)
    cid, d_at = svc.until_dispatched(order, ds, 100)
    here = expect(svc.courier(cid), 200).json()["location"]
    pick = max(d_at + travel(here, R1["location"]), order["ready_at"])
    expect(svc.report(cid, "picked_up", order["order_id"], pick), 200)
    done = order["promised_by"] + late
    assert done >= pick
    expect(svc.report(cid, "delivered", order["order_id"], done), 200)
    return order


def test_value_of_a_late_delivery(svc):
    _late_delivery(svc, 9000, 600)
    assert svc.summary()["value"] == 9000 * (1800 - 600) // 1800


def test_value_on_the_boundaries(svc):
    _late_delivery(svc, 7000, 0)
    assert svc.summary()["value"] == 7000


def test_value_at_1800_late_is_zero(svc):
    _late_delivery(svc, 7000, 1800)
    assert svc.summary()["value"] == 0


def test_value_beyond_1800_late_is_minus_half(svc):
    _late_delivery(svc, 7001, 1801)
    assert svc.summary()["value"] == -(7001 // 2)


def test_undelivered_order_loses_half_after_deadline(svc):
    order, ds = svc.accepted(100, price=8401)
    cid, d_at = svc.until_dispatched(order, ds, 100)
    deadline = order["promised_by"] + 1800
    expect(svc.tick(deadline), 200)
    assert svc.summary()["value"] == 0                 # not yet past
    expect(svc.tick(deadline + 1), 200)
    assert svc.summary()["value"] == -(8401 // 2)
    # Delivering it afterwards does not change its value; the ledger still splits it.
    pick = max(d_at, order["ready_at"], deadline + 1)
    expect(svc.report(cid, "picked_up", order["order_id"], pick), 200)
    expect(svc.report(cid, "delivered", order["order_id"], pick + 10), 200)
    s = svc.summary()
    assert s["value"] == -(8401 // 2) and s["delivered"] == 1
    assert s["restaurant_total"] == 8401 * 70 // 100
