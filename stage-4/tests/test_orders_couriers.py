"""§3 time, §6 orders, §7 couriers and reports, §8 dispatches."""
import pytest

from conftest import C1, R1, R2, U1, U2, expect, travel

ORDER_KEYS = {"order_id", "customer_id", "restaurant_id", "dropoff", "price", "status",
              "placed_at", "ready_at", "promised_by", "courier_id", "dispatched_at",
              "picked_up_at", "delivered_at", "scheduled_for",    # stage 3 adds scheduled_for
              "eta",                                            # and eta;
              "second_restaurant_id", "second_ready_at",        # stage 4 the second
              "second_picked_up_at",                            # restaurant's fields,
              "cancelled_at"}                                   # and Cancellations
# stage-2 "The courier record" adds capacity, order_ids and route to the stage-1 keys;
# stage-3 Shifts adds shift; stage-4 "Couriers going offline" adds offline.
COURIER_KEYS = {"courier_id", "status", "location", "order_id", "delivered_count",
                "capacity", "order_ids", "route", "shift", "offline"}


# -- §6 order record ----------------------------------------------------------

def test_order_times_and_shape(svc):
    drop = {"x": 310, "y": 290}
    order, ds = svc.accepted(1234, restaurant_id="r2", dropoff=drop, price=12500)
    assert set(order) == ORDER_KEYS
    assert order["ready_at"] == 1234 + 300
    assert order["promised_by"] == 1234 + 300 + travel(R2["location"], drop) + 900
    assert order["customer_id"] == "u1" and order["restaurant_id"] == "r2"
    assert order["dropoff"] == drop and order["price"] == 12500
    mine = [d for d in ds if d["order_id"] == order["order_id"]]
    if mine:
        assert order["status"] == "dispatched"
        assert order["courier_id"] == mine[0]["courier_id"] and order["dispatched_at"] == 1234
    else:
        assert order["status"] == "placed" and order["courier_id"] is None
        assert order["dispatched_at"] is None
    assert order["picked_up_at"] is None and order["delivered_at"] is None
    assert expect(svc.order(order["order_id"]), 200).json() == order


def test_order_ids_are_unique(svc):
    placed = svc.accept_some(5, 100)
    if len(placed) < 2:
        pytest.skip("the service accepted fewer than two orders")
    assert len({o["order_id"] for o in placed}) == len(placed)


def test_refusal_creates_nothing(svc):
    # A price no policy should take on: far away, cheap, and the town will be saturated.
    resp = svc.place(100, restaurant_id="r1", dropoff={"x": 399, "y": 399}, price=1000)
    if resp.status_code == 409:
        assert resp.json()["error"]["code"] == "no_capacity"
        assert svc.summary()["accepted"] == 0
        assert expect(svc.orders(), 200).json()["orders"] == []


# -- §6 listing -------------------------------------------------------------

def _all(svc, **params):
    got, after = [], None
    while True:
        q = dict(params)
        if after:
            q["after"] = after
        page = expect(svc.orders(**q), 200).json()
        assert set(page) == {"orders", "has_more"}
        got += page["orders"]
        if not page["has_more"]:
            return got
        after = page["orders"][-1]["order_id"]


def test_listing_order_and_paging(svc):
    placed = svc.accept_some(7, 100, tokens=[U1["token"], U2["token"]])
    n = len(placed)
    if n < 4:
        pytest.skip(f"the service accepted only {n} orders; paging needs 4")
    want = sorted(placed, key=lambda o: (o["placed_at"], o["order_id"]))
    assert [o["order_id"] for o in _all(svc, limit=2)] == [o["order_id"] for o in want]
    first = expect(svc.orders(limit=3), 200).json()
    assert len(first["orders"]) == 3 and first["has_more"] is True
    rest = expect(svc.orders(after=first["orders"][-1]["order_id"], limit=200), 200).json()
    assert len(rest["orders"]) == n - 3 and rest["has_more"] is False
    whole = expect(svc.orders(), 200).json()
    assert len(whole["orders"]) == n and whole["has_more"] is False


def test_listing_default_limit_is_50(svc):
    for i in range(52):
        resp = svc.place(100 + i, price=8400)
        assert resp.status_code in (201, 409)
    n = svc.summary()["accepted"]
    page = expect(svc.orders(), 200).json()
    assert len(page["orders"]) == min(n, 50) and page["has_more"] is (n > 50)


def test_listing_status_filter(svc):
    oid, *_ = svc.deliver(100)
    other, _ = svc.accepted(5000)
    delivered = expect(svc.orders(status="delivered"), 200).json()["orders"]
    assert [o["order_id"] for o in delivered] == [oid]
    for status in ("placed", "dispatched", "picked_up"):
        rows = expect(svc.orders(status=status), 200).json()["orders"]
        assert all(o["status"] == status for o in rows)
    assert sum(len(expect(svc.orders(status=s), 200).json()["orders"])
               for s in ("placed", "dispatched", "picked_up", "delivered")) == 2
    assert other["order_id"] not in [o["order_id"] for o in delivered]


def test_listing_bad_parameters(svc):
    svc.accepted(100)
    for params in ({"status": "lost"}, {"limit": 0}, {"limit": 201}, {"limit": "x"},
                   {"limit": -5}, {"after": "nope"}):
        expect(svc.orders(**params), 422, "validation_failed")
    expect(svc.orders(limit=1), 200)
    expect(svc.orders(limit=200), 200)


def test_customer_reads_own_order_record(svc):
    order, _ = svc.accepted(100, token=U2["token"])
    assert expect(svc.order(order["order_id"], token=U2["token"]), 200).json()["customer_id"] == "u2"


# -- §3 time -------------------------------------------------------------------

def test_stale_time_changes_nothing(svc):
    expect(svc.tick(600), 200)
    expect(svc.place(599), 409, "stale_time")
    expect(svc.tick(599), 409, "stale_time")
    assert svc.summary()["accepted"] == 0
    expect(svc.tick(600), 200)    # equal is not stale


def test_at_rises_only_with_success(svc):
    expect(svc.tick(600), 200)
    # Refusals do not raise the highest at.
    expect(svc.report("c1", "picked_up", "none", 900), 409, "wrong_order")
    expect(svc.place(900, price=5), 422)
    expect(svc.tick(700), 200)
    assert svc.summary()["at"] == 700


def test_summary_at_is_highest_accepted(svc):
    assert svc.summary()["at"] == 0
    expect(svc.tick(61), 200)        # any at is a valid tick
    assert svc.summary()["at"] == 61


# -- §7 reports ------------------------------------------------------------------

def test_courier_record_shape(svc):
    c = expect(svc.courier("c1"), 200).json()
    assert c == {"courier_id": "c1", "status": "idle", "location": C1["location"],
                 "order_id": None, "delivered_count": 0, "capacity": 1, "order_ids": [],
                 "route": [], "shift": None, "offline": False}     # stage 4 adds offline


def test_report_refusal_order(svc):
    order, ds = svc.accepted(100)
    cid, d_at = svc.until_dispatched(order, ds, 100)
    other = "c2" if cid == "c1" else "c1"
    oid = order["order_id"]
    # Not this courier's order (idle courier, no order at all).
    expect(svc.report(other, "picked_up", oid, d_at), 409, "wrong_order")
    expect(svc.report(cid, "picked_up", "unknown", d_at), 409, "wrong_order")
    # Right order, wrong state: delivered while its first stop is the pickup (stage-2
    # Reports: the reported stop is not the route's first stop).
    expect(svc.report(cid, "delivered", oid, d_at), 409, "wrong_state")
    # Before ready_at.
    if d_at < order["ready_at"]:
        expect(svc.report(cid, "picked_up", oid, order["ready_at"] - 1), 409, "not_ready")
    rec = expect(svc.order(oid), 200).json()
    assert rec["status"] == "dispatched" and rec["picked_up_at"] is None
    # At ready_at it works; then picked_up again is wrong_state.
    at = max(d_at, order["ready_at"])
    picked = expect(svc.report(cid, "picked_up", oid, at), 200).json()
    assert set(picked) == {"courier", "dispatches", "routes"}     # stage-2 Reports
    c = picked["courier"]
    assert set(c) == COURIER_KEYS
    assert c["status"] == "to_dropoff" and c["order_id"] == oid
    assert c["location"] == {"r1": R1, "r2": R2}[order["restaurant_id"]]["location"]
    expect(svc.report(cid, "picked_up", oid, at), 409, "wrong_state")
    rec = expect(svc.order(oid), 200).json()
    assert rec["status"] == "picked_up" and rec["picked_up_at"] == at
    done = expect(svc.report(cid, "delivered", oid, at + 300), 200).json()
    assert done["courier"]["status"] in ("idle", "to_pickup")
    assert done["courier"]["location"] == order["dropoff"]
    assert done["courier"]["delivered_count"] == 1
    rec = expect(svc.order(oid), 200).json()
    assert rec["status"] == "delivered" and rec["delivered_at"] == at + 300
    # Delivered order is no longer the courier's: wrong_order.
    expect(svc.report(cid, "delivered", oid, at + 400), 409, "wrong_order")


def test_courier_record_follows_reports(svc):
    oid, cid, picked, done = svc.deliver(100)
    c = expect(svc.courier(cid), 200).json()
    assert c["delivered_count"] == 1
    if c["status"] == "idle":
        assert c["order_id"] is None
    assert c["location"] == expect(svc.order(oid), 200).json()["dropoff"]


# -- §8 dispatches -----------------------------------------------------------------

def _check_dispatches(svc, ds, at):
    # stage-2 Routes: "One response may name a courier in several dispatches; it still never
    # names an order twice." The courier's order_id is its first stop's order, so the
    # dispatched order is checked in order_ids instead.
    orders = [d["order_id"] for d in ds]
    assert len(set(orders)) == len(orders)
    for d in ds:
        assert set(d) == {"courier_id", "order_id"}
        o = expect(svc.order(d["order_id"]), 200).json()
        assert o["courier_id"] == d["courier_id"] and o["dispatched_at"] == at
        c = expect(svc.courier(d["courier_id"]), 200).json()
        assert d["order_id"] in c["order_ids"] or o["status"] == "delivered"


def test_dispatch_takes_effect_at_request_at(svc):
    seen = {}
    at = 100
    for i in range(6):
        body = svc.place(at, restaurant_id="r1" if i % 2 else "r2",
                         dropoff={"x": 110, "y": 100} if i % 2 else {"x": 300, "y": 290})
        assert body.status_code in (201, 409)
        if body.status_code == 201:
            ds = body.json()["dispatches"]
            _check_dispatches(svc, ds, at)
            for d in ds:
                assert d["order_id"] not in seen
                seen[d["order_id"]] = d["courier_id"]
    while at < 4000:
        at += 60
        ds = expect(svc.tick(at), 200).json()["dispatches"]
        _check_dispatches(svc, ds, at)
        for d in ds:
            assert d["order_id"] not in seen, "order dispatched twice"
            seen[d["order_id"]] = d["courier_id"]
        if seen:
            break


def test_no_idle_courier_while_order_overdue(svc):
    """§1.4: after every response, no idle courier while an accepted order is undispatched
    past its promised_by."""
    orders = []
    for i in range(4):
        resp = svc.place(100 + i, restaurant_id="r1", dropoff={"x": 120, "y": 120})
        if resp.status_code == 201:
            orders.append(resp.json()["order"])
    at = 103
    while orders and at < max(o["promised_by"] for o in orders) + 200:
        at += 60
        expect(svc.tick(at), 200)
        idle = [c for c in ("c1", "c2")
                if expect(svc.courier(c), 200).json()["status"] == "idle"]
        overdue = [o for o in orders
                   if expect(svc.order(o["order_id"]), 200).json()["courier_id"] is None
                   and at > o["promised_by"]]
        assert not (idle and overdue), (at, idle, [o["order_id"] for o in overdue])


def test_courier_freed_by_delivery_can_be_dispatched_in_same_response(svc):
    """Deliveries free a courier; whatever the policy does, the response's courier is shown
    as the response's own dispatches leave it."""
    first, ds = svc.accepted(100)
    second, ds2 = svc.accepted(101)
    cid, d_at = svc.until_dispatched(first, ds + ds2, 101)
    picked = max(d_at + 2000, first["ready_at"])
    expect(svc.report(cid, "picked_up", first["order_id"], picked), 200)
    done = expect(svc.report(cid, "delivered", first["order_id"], picked + 200), 200).json()
    mine = [d for d in done["dispatches"] if d["courier_id"] == cid]
    if mine:
        # stage-2: it holds only what this response dispatched, so its first stop is one of
        # those orders' pickups, whatever order `routes` puts them in.
        assert done["courier"]["status"] == "to_pickup"
        assert done["courier"]["order_id"] in [d["order_id"] for d in mine]
        assert done["courier"]["order_ids"] == [d["order_id"] for d in mine]
    else:
        assert done["courier"]["status"] == "idle" and done["courier"]["order_id"] is None
