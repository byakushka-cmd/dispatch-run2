"""§4 validation: malformed bodies, missing fields, wrong types, ranges, unknown fields and
unknown ids, for every body the service accepts, and the reset body itself."""
import pytest

from conftest import C1, OPS, U1, expect, key, town_body

GOOD_ORDER = {"restaurant_id": "r1", "dropoff": {"x": 105, "y": 105}, "price": 8400, "at": 100}


def order_with(**changes):
    body = {k: (dict(v) if isinstance(v, dict) else v) for k, v in GOOD_ORDER.items()}
    for name, val in changes.items():
        if val is ...:
            body.pop(name)
        else:
            body[name] = val
    return body


BAD_ORDERS = [
    order_with(restaurant_id=...), order_with(dropoff=...), order_with(price=...),
    order_with(at=...),
    order_with(restaurant_id="nowhere"), order_with(restaurant_id=1),
    order_with(price=999), order_with(price=100_001), order_with(price=8400.0),
    order_with(price="8400"), order_with(price=True), order_with(price=None),
    order_with(at=-1), order_with(at=1.5), order_with(at="100"), order_with(at=False),
    order_with(dropoff={"x": 400, "y": 1}), order_with(dropoff={"x": -1, "y": 1}),
    order_with(dropoff={"x": 1}), order_with(dropoff={"x": 1, "y": 2, "z": 3}),
    order_with(dropoff=[1, 2]), order_with(dropoff={"x": 1.0, "y": 2}),
    order_with(extra="field"), order_with(customer_id="u1"),
]


@pytest.mark.parametrize("body", BAD_ORDERS)
def test_bad_order_bodies(svc, body):
    expect(svc.req("POST", "/orders", token=U1["token"], json=body, idem=key()), 422,
           "validation_failed")
    assert svc.summary()["accepted"] == 0


@pytest.mark.parametrize("raw", [b"{", b"", b"[]", b"null", b"\"text\"", b"{\"at\": 1,}"])
def test_malformed_json(svc, raw):
    for token, path in ((U1["token"], "/orders"), (OPS, "/ticks"),
                        (C1["token"], "/couriers/c1/reports")):
        expect(svc.req("POST", path, token=token, content=raw, idem=key()), 422,
               "validation_failed")


def test_price_bounds_inclusive(svc):
    # The bounds are valid prices: accepted, or refused by the policy, never 422.
    for price in (1000, 100_000):
        resp = svc.place(100, price=price)
        assert resp.status_code in (201, 409), resp.text
        if resp.status_code == 409:
            assert resp.json()["error"]["code"] == "no_capacity"


@pytest.mark.parametrize("body", [{}, {"at": -1}, {"at": 1.0}, {"at": "60"}, {"at": None},
                                  {"at": True}, {"at": 60, "extra": 1}])
def test_bad_tick_bodies(svc, body):
    expect(svc.req("POST", "/ticks", token=OPS, json=body, idem=key()), 422, "validation_failed")


@pytest.mark.parametrize("body", [
    {"order_id": "o", "at": 1}, {"event": "picked_up", "at": 1},
    {"event": "picked_up", "order_id": "o"}, {"event": "arrived", "order_id": "o", "at": 1},
    {"event": "picked_up", "order_id": 5, "at": 1},
    {"event": "picked_up", "order_id": "o", "at": -3},
    {"event": "picked_up", "order_id": "o", "at": 1, "note": "x"}])
def test_bad_report_bodies(svc, body):
    expect(svc.req("POST", "/couriers/c1/reports", token=C1["token"], json=body, idem=key()),
           422, "validation_failed")


@pytest.mark.parametrize("value", [None, "", "x" * 201])
def test_idempotency_key_required(svc, value):
    hdrs = {} if value is None else {"Idempotency-Key": value}
    expect(svc.req("POST", "/ticks", token=OPS, json={"at": 60}, headers=hdrs), 422,
           "validation_failed")
    expect(svc.req("POST", "/orders", token=U1["token"], json=GOOD_ORDER, headers=hdrs), 422,
           "validation_failed")
    assert svc.summary()["accepted"] == 0


def test_idempotency_key_length_limits_accepted(svc):
    expect(svc.tick(60, idem="k"), 200)
    expect(svc.tick(120, idem="k" * 200), 200)


# -- reset ------------------------------------------------------------------

def _dup(field_list, _unused, key_name):
    items = [dict(x) for x in field_list]
    items[1][key_name] = items[0][key_name]
    return items


BAD_RESETS = [
    {k: v for k, v in town_body().items() if k != "ops_token"},
    {k: v for k, v in town_body().items() if k != "couriers"},
    town_body(extra=1),
    town_body(ops_token=""),
    town_body(restaurants=[{"restaurant_id": "r1", "location": {"x": 1, "y": 1}}]),
    town_body(restaurants=[{"restaurant_id": "r1", "location": {"x": 1, "y": 400},
                            "prep_seconds": 60}]),
    town_body(restaurants=[{"restaurant_id": "r1", "location": {"x": 1, "y": 1},
                            "prep_seconds": -1}]),
    town_body(restaurants=[{"restaurant_id": "", "location": {"x": 1, "y": 1},
                            "prep_seconds": 60}]),
    town_body(restaurants=[{"restaurant_id": "r1", "location": {"x": 1, "y": 1},
                            "prep_seconds": 60, "name": "x"}]),
    town_body(couriers=[{"courier_id": "c1", "location": {"x": 1, "y": 1}}]),
    town_body(couriers=[{"courier_id": "c1", "location": {"x": 1, "y": 1}, "token": "t",
                         "speed": 2}]),
    town_body(customers=[{"customer_id": "u1"}]),
    town_body(restaurants=_dup(town_body()["restaurants"], 0, "restaurant_id")),
    town_body(couriers=_dup(town_body()["couriers"], 0, "courier_id")),
    town_body(couriers=_dup(town_body()["couriers"], 0, "token")),
    town_body(customers=_dup(town_body()["customers"], 0, "customer_id")),
    town_body(customers=[{"customer_id": "u1", "token": "tok-c1"}]),   # token reused
    town_body(customers=[{"customer_id": "u1", "token": OPS}]),
    town_body(restaurants="r1"),
]


@pytest.mark.parametrize("body", BAD_RESETS)
def test_bad_reset_is_422_and_changes_nothing(svc, body):
    order, _ = svc.accepted(100)
    expect(svc.reset(body), 422, "validation_failed")
    # The earlier day is still there: same order, same tokens.
    expect(svc.order(order["order_id"]), 200)
    assert svc.summary()["accepted"] == 1


def test_reset_clears_the_day(svc):
    order, _ = svc.accepted(100)
    expect(svc.tick(5000), 200)
    expect(svc.reset(), 204)
    s = svc.summary()
    assert s["at"] == 0 and s["accepted"] == 0 and s["delivered"] == 0 and s["value"] == 0
    expect(svc.order(order["order_id"]), 404)
    c = expect(svc.courier("c1"), 200).json()
    assert c == {"courier_id": "c1", "status": "idle", "location": C1["location"],
                 "order_id": None, "delivered_count": 0, "capacity": 1, "order_ids": [],
                 "route": [], "shift": None, "offline": False}    # stage 4 adds offline
    expect(svc.tick(60), 200)     # highest at is 0 again


def test_reset_replaces_tokens(svc):
    body = town_body(ops_token="new-ops")
    expect(svc.reset(body), 204)
    expect(svc.req("GET", "/summary", token=OPS), 401)
    expect(svc.req("GET", "/summary", token="new-ops"), 200)


def test_reset_forgets_idempotency_keys(svc):
    k = key()
    expect(svc.tick(600, idem=k), 200)
    expect(svc.reset(), 204)
    # Same key, different body after reset: a new request, not a reuse.
    expect(svc.tick(60, idem=k), 200)
