"""§10 retries and §1 under concurrency: 50 requests in flight, racing keys."""
from concurrent.futures import ThreadPoolExecutor

import httpx

from conftest import BASE_URL, C1, LIMIT, OPS, U1, U2, expect, key


def test_repeat_returns_first_response_and_changes_nothing(svc):
    k = key()
    first = expect(svc.place(100, idem=k), 201)
    again = expect(svc.place(100, idem=k), 201)
    assert again.json() == first.json()
    assert svc.summary()["accepted"] == 1
    assert len(expect(svc.orders(), 200).json()["orders"]) == 1


def test_repeat_after_state_moved_on_returns_original(svc):
    k = key()
    first = expect(svc.place(100, idem=k), 201).json()
    expect(svc.tick(3000), 200)
    # Retry is recognised before stale_time and returns the original body, unchanged.
    again = expect(svc.place(100, idem=k), 201).json()
    assert again == first


def test_repeat_of_a_tick_does_not_redispatch(svc):
    order, ds = svc.accepted(100)
    k = key()
    t1 = expect(svc.tick(160, idem=k), 200).json()
    t2 = expect(svc.tick(160, idem=k), 200).json()
    assert t1 == t2
    expect(svc.tick(220), 200)
    t3 = expect(svc.tick(160, idem=k), 200).json()
    assert t3 == t1


def test_repeat_of_a_report_gives_one_ledger_entry(svc):
    order, ds = svc.accepted(100)
    cid, d_at = svc.until_dispatched(order, ds, 100)
    pick = max(d_at + 2000, order["ready_at"])
    expect(svc.report(cid, "picked_up", order["order_id"], pick), 200)
    k = key()
    first = expect(svc.report(cid, "delivered", order["order_id"], pick + 100, idem=k), 200)
    again = expect(svc.report(cid, "delivered", order["order_id"], pick + 100, idem=k), 200)
    assert again.json() == first.json()
    assert len(expect(svc.ledger(), 200).json()["entries"]) == 1
    assert expect(svc.courier(cid), 200).json()["delivered_count"] == 1


def test_refusals_are_replayed_too(svc):
    expect(svc.tick(1000), 200)
    k = key()
    first = expect(svc.place(500, idem=k), 409, "stale_time")
    again = expect(svc.place(500, idem=k), 409, "stale_time")
    assert again.json() == first.json()
    # A report refused for its state is replayed even when it would now succeed.
    order, ds = svc.accepted(1000)
    cid, d_at = svc.until_dispatched(order, ds, 1000)
    k2 = key()
    early = order["ready_at"] - 1
    if d_at <= early:
        expect(svc.report(cid, "picked_up", order["order_id"], early, idem=k2), 409, "not_ready")
        expect(svc.report(cid, "picked_up", order["order_id"], early, idem=k2), 409, "not_ready")
        rec = expect(svc.order(order["order_id"]), 200).json()
        assert rec["status"] == "dispatched"


def test_same_key_different_body_is_reuse(svc):
    k = key()
    expect(svc.place(100, idem=k), 201)
    expect(svc.place(100, price=8500, idem=k), 409, "idempotency_key_reuse")
    assert svc.summary()["accepted"] == 1


def test_same_key_different_path_is_reuse(svc):
    k = key()
    expect(svc.tick(60, idem=k), 200)
    # ops cannot post orders (403 comes first), so use a courier's two paths... and the
    # tick path with a different body.
    expect(svc.tick(120, idem=k), 409, "idempotency_key_reuse")
    k2 = key()
    expect(svc.report("c1", "picked_up", "x", 200, idem=k2), 409, "wrong_order")
    expect(svc.req("POST", "/couriers/c1/reports", token=C1["token"],
                   json={"event": "delivered", "order_id": "x", "at": 200}, idem=k2), 409,
           "idempotency_key_reuse")


def test_body_compared_as_json_not_bytes(svc):
    k = key()
    a = svc.req("POST", "/ticks", token=OPS, content=b'{"at": 60}', idem=k)
    b = svc.req("POST", "/ticks", token=OPS, content=b'{ "at":60 }', idem=k)
    expect(a, 200)
    expect(b, 200)
    assert a.json() == b.json()


def test_keys_are_scoped_to_the_caller(svc):
    k = key()
    a = expect(svc.place(100, idem=k, token=U1["token"]), 201).json()
    b = expect(svc.place(100, idem=k, token=U2["token"]), 201).json()
    assert a["order"]["order_id"] != b["order"]["order_id"]
    assert svc.summary()["accepted"] == 2
    # And across caller kinds.
    expect(svc.tick(100, idem=k), 200)


def test_validation_failures_do_not_claim_a_key(svc):
    """§4 checks the body before a repeated key, so a 422 never reaches the key."""
    k = key()
    expect(svc.place(100, price=1, idem=k), 422)
    expect(svc.place(100, idem=k), 201)


# -- concurrency --------------------------------------------------------------------

def _client():
    return httpx.Client(base_url=BASE_URL, timeout=LIMIT)


def test_fifty_concurrent_orders_all_answered_once(svc):
    def one(i):
        with _client() as c:
            token = U1["token"] if i % 2 else U2["token"]
            body = {"restaurant_id": "r1" if i % 3 else "r2",
                    "dropoff": {"x": 100 + i, "y": 100} if i % 3 else {"x": 300, "y": 300 - i},
                    "price": 8400, "at": 100}
            r = c.post("/orders", json=body, headers={"Authorization": f"Bearer {token}",
                                                      "Idempotency-Key": key()})
            return r.status_code, r.json()

    with ThreadPoolExecutor(50) as pool:
        results = list(pool.map(one, range(50)))
    assert all(s in (201, 409) for s, _ in results), [s for s, _ in results]
    accepted = [b for s, b in results if s == 201]
    assert svc.summary()["accepted"] == len(accepted)
    dispatched = [d for status, b in results if status == 201 for d in b["dispatches"]]
    couriers = [d["courier_id"] for d in dispatched]
    orders = [d["order_id"] for d in dispatched]
    assert len(couriers) == len(set(couriers)), "a courier was dispatched twice"
    assert len(orders) == len(set(orders)), "an order was dispatched twice"


def test_concurrent_same_key_creates_one_order(svc):
    k = key()
    body = {"restaurant_id": "r1", "dropoff": {"x": 105, "y": 105}, "price": 8400, "at": 100}

    def one(_):
        with _client() as c:
            r = c.post("/orders", json=body, headers={"Authorization": f"Bearer {U1['token']}",
                                                      "Idempotency-Key": k})
            return r.status_code, r.json()

    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(one, range(20)))
    assert {s for s, _ in results} == {201}
    assert len({b["order"]["order_id"] for _, b in results}) == 1
    assert svc.summary()["accepted"] == 1


def test_concurrent_ticks_never_double_dispatch(svc):
    for i in range(4):
        svc.place(100 + i, dropoff={"x": 105 + i, "y": 105})

    def one(i):
        with _client() as c:
            r = c.post("/ticks", json={"at": 200 + i}, headers={
                "Authorization": f"Bearer {OPS}", "Idempotency-Key": key()})
            return r.status_code, r.json()

    with ThreadPoolExecutor(30) as pool:
        results = list(pool.map(one, range(30)))
    assert all(s in (200, 409) for s, _ in results)
    ds = [d for s, b in results if s == 200 for d in b["dispatches"]]
    assert len({d["order_id"] for d in ds}) == len(ds)
    assert svc.summary()["at"] == max(200 + i for i, (s, _) in enumerate(results) if s == 200)
