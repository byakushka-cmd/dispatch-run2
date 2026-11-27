"""stage-2 Routes, What the courier apps do, and The courier record (with GET /couriers).

The shadow model (shadow.py) checks every answer against the Routes text: a route holds
exactly its held orders' remaining stops, pickup before dropoff; dispatches append to the end
and `routes` items apply after them; a courier is named at most once; a courier on its way
keeps its next stop, except in the answer to its own report."""
import pytest

from conftest import C1, C2, OPS, U1, expect, key, town_body
from shadow import Driver, busy_orders, mixed_town

STOP_KEYS = {"order_id", "action"}
COURIER_KEYS = {"courier_id", "status", "location", "order_id", "delivered_count",
                "capacity", "order_ids", "route", "shift",           # stage 3 adds shift,
                "offline"}                                           # stage 4 offline


# -- every answer carries routes -------------------------------------------------

def test_order_report_and_tick_answers_carry_routes(svc):
    resp = expect(svc.place(100), 201).json()
    assert set(resp) == {"order", "dispatches", "routes"} and isinstance(resp["routes"], list)
    tick = expect(svc.tick(160), 200).json()
    assert set(tick) == {"dispatches", "routes"} and isinstance(tick["routes"], list)
    order = resp["order"]
    cid, d_at = svc.until_dispatched(order, resp["dispatches"], 160)
    rep = expect(svc.report(cid, "picked_up", order["order_id"],
                            max(d_at, order["ready_at"])), 200).json()
    assert set(rep) == {"courier", "dispatches", "routes"} and isinstance(rep["routes"], list)
    for item in resp["routes"] + tick["routes"] + rep["routes"]:
        assert set(item) == {"courier_id", "stops"}
        assert all(set(s) == STOP_KEYS for s in item["stops"])


# -- days played by the courier apps, checked by the shadow model -------------------

@pytest.mark.parametrize("capacities", [(1, 1), (2, 2), (1, 2, 3, 4), (4,)])
def test_a_busy_day_follows_the_route_rules(svc, capacities):
    body = mixed_town(capacities)
    expect(svc.reset(body), 204)
    seen = []

    def midway(driver, _at):
        if len(seen) in (20, 60):            # the records mid-day, not only at the end
            driver.shadow.verify(svc, OPS)
        seen.append(1)

    shadow = Driver(svc, body, busy_orders(), on_answer=midway).play()
    shadow.verify(svc, OPS)
    assert shadow.orders, "every order refused"
    delivered = [o for o in shadow.orders.values() if o["delivered_at"] is not None]
    assert len(delivered) == len(shadow.orders)


def test_a_dispatch_adds_pickup_and_dropoff_to_the_end(svc):
    """With no `routes` item for the courier, its route is the old one followed by each
    dispatched order's pickup and dropoff, in `dispatches` order; with one, the item's stops
    are what the record shows."""
    expect(svc.reset(mixed_town((4,))), 204)
    for i in range(4):
        before = expect(svc.courier("c1"), 200).json()["route"]
        resp = svc.place(100 + i, dropoff={"x": 110 + 10 * i, "y": 100})
        if resp.status_code == 409:
            continue
        answer = expect(resp, 201).json()
        after = expect(svc.courier("c1"), 200).json()["route"]
        named = [r["stops"] for r in answer["routes"] if r["courier_id"] == "c1"]
        added = []
        for d in answer["dispatches"]:
            added += [{"order_id": d["order_id"], "action": "pickup"},
                      {"order_id": d["order_id"], "action": "dropoff"}]
        assert after == (named[0] if named else before + added)


def test_order_ids_follow_dispatch_order(svc):
    """order_ids: the held orders in the order they were dispatched; those of one answer in
    the order of its `dispatches`."""
    body = mixed_town((4,))
    expect(svc.reset(body), 204)
    dispatched = []
    for i in range(4):
        resp = svc.place(100 + i, dropoff={"x": 100 + 5 * i, "y": 120})
        if resp.status_code == 201:
            dispatched += [d["order_id"] for d in resp.json()["dispatches"]]
    tick = expect(svc.tick(400), 200).json()
    dispatched += [d["order_id"] for d in tick["dispatches"]]
    rec = expect(svc.courier("c1"), 200).json()
    assert rec["order_ids"] == dispatched


def test_stored_answers_repeat_their_routes_exactly(svc):
    """stage-1 §10 still holds: a retry gets the stored answer byte for byte, `routes`
    included, even after later answers changed the courier's route."""
    expect(svc.reset(mixed_town((2,))), 204)
    k = key()
    first = svc.place(100, idem=k)
    assert first.status_code in (201, 409)
    svc.place(101)
    expect(svc.tick(300), 200)
    again = svc.place(100, idem=k)
    assert again.status_code == first.status_code and again.content == first.content


# -- the courier record and GET /couriers ---------------------------------------------

def test_courier_record_fields_follow_the_route(svc):
    expect(svc.reset(mixed_town((2, 3))), 204)
    order, ds = svc.accepted(100)
    cid, _ = svc.until_dispatched(order, ds, 100)
    rec = expect(svc.courier(cid), 200).json()
    assert set(rec) == COURIER_KEYS
    route = rec["route"]
    assert route and all(set(s) == STOP_KEYS for s in route)
    assert rec["status"] == ("to_pickup" if route[0]["action"] == "pickup" else "to_dropoff")
    assert rec["order_id"] == route[0]["order_id"]
    assert order["order_id"] in rec["order_ids"]
    for other in expect(svc.couriers(), 200).json()["couriers"]:
        if not other["route"]:
            assert other["status"] == "idle" and other["order_id"] is None
            assert other["order_ids"] == []


def test_get_couriers_lists_every_record_in_courier_id_order(svc):
    couriers = [{"courier_id": cid, "location": {"x": 10 * i, "y": 5}, "token": f"t-{cid}",
                 "capacity": 1 + i % 4}
                for i, cid in enumerate(["c2", "c10", "a", "c1", "B"])]
    expect(svc.reset(town_body(couriers=couriers)), 204)
    listed = expect(svc.couriers(), 200).json()
    assert set(listed) == {"couriers"}
    ids = [c["courier_id"] for c in listed["couriers"]]
    assert ids == sorted(ids) == ["B", "a", "c1", "c10", "c2"]
    for rec in listed["couriers"]:
        assert rec == expect(svc.courier(rec["courier_id"]), 200).json()


def test_only_ops_lists_couriers(svc):
    expect(svc.couriers(token=None), 401, "unauthenticated")
    expect(svc.couriers(token="nobody"), 401, "unauthenticated")
    expect(svc.couriers(token=U1["token"]), 403, "forbidden")
    expect(svc.couriers(token=C1["token"]), 403, "forbidden")
    expect(svc.couriers(token=C2["token"]), 403, "forbidden")
    assert expect(svc.couriers(token=OPS), 200).json()["couriers"]
