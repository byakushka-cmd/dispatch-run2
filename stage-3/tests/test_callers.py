"""§4 check order and §5 callers: who may do what, and which failure is reported first."""
import pytest

from conftest import C1, C2, OPS, U1, U2, expect, key


def test_health_needs_no_token(svc):
    resp = svc.req("GET", "/health")
    assert resp.status_code == 200


@pytest.mark.parametrize("method,path", [
    ("GET", "/orders"), ("GET", "/orders/x"), ("GET", "/couriers/c1"), ("GET", "/ledger"),
    ("GET", "/summary"), ("POST", "/orders"), ("POST", "/ticks"),
    ("POST", "/couriers/c1/reports")])
@pytest.mark.parametrize("token", [None, "nobody"])
def test_missing_or_unknown_token_is_401(svc, method, path, token):
    expect(svc.req(method, path, token=token, json={"at": 1}, idem=key()), 401,
           "unauthenticated")


def test_malformed_authorization_header_is_401(svc):
    expect(svc.req("GET", "/summary", headers={"Authorization": OPS}), 401, "unauthenticated")
    expect(svc.req("GET", "/summary", headers={"Authorization": f"Basic {OPS}"}), 401,
           "unauthenticated")


@pytest.mark.parametrize("token", [C1["token"], OPS])
def test_only_customers_place_orders(svc, token):
    expect(svc.place(100, token=token), 403, "forbidden")


@pytest.mark.parametrize("token", [U1["token"], C1["token"]])
def test_only_ops_ticks(svc, token):
    expect(svc.tick(60, token=token), 403, "forbidden")


@pytest.mark.parametrize("path", ["/orders", "/ledger", "/summary", "/couriers/c1"])
def test_customer_reads_only_own_orders(svc, path):
    expect(svc.req("GET", path, token=U1["token"]), 403, "forbidden")


@pytest.mark.parametrize("path", ["/orders", "/ledger", "/summary", "/couriers/c2"])
def test_courier_reads_only_own_record(svc, path):
    expect(svc.req("GET", path, token=C1["token"]), 403, "forbidden")
    expect(svc.courier("c1", token=C1["token"]), 200)


def test_courier_cannot_read_orders(svc):
    order, _ = svc.accepted(100)
    expect(svc.order(order["order_id"], token=C1["token"]), 403, "forbidden")


def test_reports_only_by_that_courier(svc):
    order, _ = svc.accepted(100)
    for token in (C2["token"], OPS, U1["token"]):
        expect(svc.report("c1", "picked_up", order["order_id"], 200, token=token), 403,
               "forbidden")


def test_customer_sees_own_order_and_not_anothers(svc):
    order, _ = svc.accepted(100)
    expect(svc.order(order["order_id"], token=U1["token"]), 200)
    expect(svc.order(order["order_id"], token=U2["token"]), 404, "not_found")
    expect(svc.order("no-such-order", token=U1["token"]), 404, "not_found")


def test_ops_reads_any_order_and_courier(svc):
    order, _ = svc.accepted(100)
    assert expect(svc.order(order["order_id"]), 200).json()["order_id"] == order["order_id"]
    expect(svc.courier("c2"), 200)


def test_unknown_path_ids_are_404_for_ops(svc):
    expect(svc.order("missing"), 404, "not_found")
    expect(svc.courier("missing"), 404, "not_found")


# -- §4 check order: token, permission, path ids, body, repeated key, stale_time, state ----

def test_token_before_permission_before_path_before_body(svc):
    bad = {"nonsense": True}
    expect(svc.req("POST", "/couriers/zz/reports", token="nobody", json=bad, idem=key()), 401)
    expect(svc.req("POST", "/couriers/zz/reports", token=OPS, json=bad, idem=key()), 403)
    expect(svc.req("GET", "/orders/zz", token=C1["token"]), 403)


def test_path_id_before_body(svc):
    # A courier's own path is fine; an unknown order path for ops is 404 before anything else.
    expect(svc.req("GET", "/orders/zz", token=OPS, params={"limit": "bad"}), 404, "not_found")


def test_body_before_stale_time(svc):
    order, _ = svc.accepted(500)
    expect(svc.tick(600), 200)
    # Stale and invalid: the body is checked first.
    expect(svc.place(100, price=5), 422, "validation_failed")
    expect(svc.tick(-1), 422, "validation_failed")


def test_permission_before_body(svc):
    expect(svc.req("POST", "/orders", token=OPS, json={"x": 1}, idem=key()), 403, "forbidden")


def test_idempotency_key_reuse_before_stale_time(svc):
    k = key()
    expect(svc.tick(600, idem=k), 200)
    # Same key, different body, and stale: reuse is reported, not stale_time.
    expect(svc.tick(100, idem=k), 409, "idempotency_key_reuse")


def test_stale_time_before_state(svc):
    """A report is stale before the courier's previous accepted report (stage-3 Late
    reports); wrong_order would be the state failure, and stale_time comes first."""
    order, ds = svc.accepted(100)
    cid, d_at = svc.until_dispatched(order, ds, 100)
    picked = max(d_at, order["ready_at"])
    expect(svc.report(cid, "picked_up", order["order_id"], picked), 200)
    expect(svc.tick(picked + 900), 200)
    expect(svc.report(cid, "picked_up", "nonexistent", picked - 1), 409, "stale_time")
    # below the highest accepted at but not below its previous report: not stale
    expect(svc.report(cid, "picked_up", "nonexistent", picked + 1), 409, "wrong_order")
