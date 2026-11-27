"""Contract suite for the stage-2 Dispatch service, written from stage-1.md and stage-2.md.

The stage-1 tests (test_<area>.py) still apply, adapted only where stage-2.md replaces the
stage-1 text; the stage-2 sections are tested in test_s2_<area>.py.

Every test talks to a running service over HTTP only. Point it at one with

    DISPATCH_URL=http://localhost:8080 python -m pytest stage-2/tests

The suite resets the service before each test, so never point it at a service whose
state matters.
"""
from __future__ import annotations

import os
import uuid

import httpx
import pytest

BASE_URL = os.environ.get("DISPATCH_URL", "http://localhost:8080").rstrip("/")
LIMIT = float(os.environ.get("DISPATCH_LIMIT", "1.0"))     # spec §2 per-request timeout
SLOW_LIMIT = 10.0                                            # reset and import

OPS = "tok-ops"
R1 = {"restaurant_id": "r1", "location": {"x": 100, "y": 100}, "prep_seconds": 600}
R2 = {"restaurant_id": "r2", "location": {"x": 300, "y": 300}, "prep_seconds": 300}
C1 = {"courier_id": "c1", "location": {"x": 100, "y": 105}, "token": "tok-c1"}
C2 = {"courier_id": "c2", "location": {"x": 300, "y": 310}, "token": "tok-c2"}
U1 = {"customer_id": "u1", "token": "tok-u1"}
U2 = {"customer_id": "u2", "token": "tok-u2"}


def town_body(**changes) -> dict:
    """A small town: two restaurants far apart, a courier next to each, two customers."""
    body = {"restaurants": [dict(R1), dict(R2)], "couriers": [dict(C1), dict(C2)],
            "customers": [dict(U1), dict(U2)], "ops_token": OPS}
    body.update(changes)
    return body


def key() -> str:
    """A fresh Idempotency-Key."""
    return uuid.uuid4().hex


def travel(a: dict, b: dict) -> int:
    """§3 travel_seconds."""
    return 20 * (abs(a["x"] - b["x"]) + abs(a["y"] - b["y"]))


def error_code(resp: httpx.Response) -> str | None:
    """The §4 error code of a response, asserting the envelope's shape."""
    body = resp.json()
    assert set(body) == {"error"}, body
    assert isinstance(body["error"].get("code"), str), body
    assert isinstance(body["error"].get("message"), str), body
    return body["error"]["code"]


def expect(resp: httpx.Response, status: int, code: str | None = None) -> httpx.Response:
    """Assert a status (and, for errors, the error code)."""
    assert resp.status_code == status, (resp.status_code, resp.text[:400])
    if code is not None:
        assert error_code(resp) == code, resp.text[:400]
    return resp


class Service:
    """The service under test, with one helper per spec operation."""

    def __init__(self, base_url: str):
        self.http = httpx.Client(base_url=base_url, timeout=LIMIT)

    def close(self):
        self.http.close()

    # -- raw ---------------------------------------------------------------
    def req(self, method, path, token=None, json=None, content=None, idem=None,
            params=None, headers=None, timeout=None):
        hdrs = dict(headers or {})
        if token is not None:
            hdrs["Authorization"] = f"Bearer {token}"
        if idem is not None:
            hdrs["Idempotency-Key"] = idem
        kw = {"headers": hdrs}
        if json is not None:
            kw["json"] = json
        if content is not None:
            kw["content"] = content
            hdrs.setdefault("Content-Type", "application/json")
        if params is not None:
            kw["params"] = params
        if timeout is not None:
            kw["timeout"] = timeout
        return self.http.request(method, path, **kw)

    # -- operations --------------------------------------------------------
    def reset(self, body=None):
        return self.req("POST", "/_test/reset", json=town_body() if body is None else body,
                        timeout=SLOW_LIMIT)

    def place(self, at, restaurant_id="r1", dropoff=None, price=8400, token=U1["token"],
              idem=None):
        body = {"restaurant_id": restaurant_id,
                "dropoff": dropoff or {"x": 105, "y": 105}, "price": price, "at": at}
        return self.req("POST", "/orders", token=token, json=body, idem=idem or key())

    def report(self, courier_id, event, order_id, at, token=None, idem=None):
        token = token or {"c1": C1["token"], "c2": C2["token"]}.get(courier_id, "none")
        return self.req("POST", f"/couriers/{courier_id}/reports", token=token,
                        json={"event": event, "order_id": order_id, "at": at},
                        idem=idem or key())

    def tick(self, at, idem=None, token=OPS):
        return self.req("POST", "/ticks", token=token, json={"at": at}, idem=idem or key())

    def order(self, order_id, token=OPS):
        return self.req("GET", f"/orders/{order_id}", token=token)

    def courier(self, courier_id, token=OPS):
        return self.req("GET", f"/couriers/{courier_id}", token=token)

    def summary(self):
        return expect(self.req("GET", "/summary", token=OPS), 200).json()

    def couriers(self, token=OPS):
        return self.req("GET", "/couriers", token=token)

    def order_as_of(self, order_id, as_of, token=OPS):
        return self.req("GET", f"/orders/{order_id}", token=token, params={"as_of": as_of})

    def summary_as_of(self, as_of, token=OPS):
        return self.req("GET", "/summary", token=token, params={"as_of": as_of})

    def ledger(self, **params):
        return self.req("GET", "/ledger", token=OPS, params=params or None)

    def orders(self, **params):
        return self.req("GET", "/orders", token=OPS, params=params or None)

    # -- composite ---------------------------------------------------------
    def accepted(self, at, **kw) -> tuple[dict, list]:
        """Place an order and return (order, dispatches).

        §6 lets the service refuse any order (`409 no_capacity`). A refusal leaves the
        calling test nothing to check, so it ends as skipped rather than failed."""
        resp = self.place(at, **kw)
        if resp.status_code == 409 and error_code(resp) == "no_capacity":
            pytest.skip(f"the service refused the order at {at} (409 no_capacity)")
        body = expect(resp, 201).json()
        return body["order"], body["dispatches"]

    def accept_some(self, want: int, at: int, tries: int = 40, tokens=None) -> list[dict]:
        """Place up to `tries` orders, two at each minute so that some share a placed_at
        (the §6 order_id tie-break), until `want` are accepted; order i is
        placed with tokens[i % len(tokens)] when tokens are given. Refusals (§6) are
        allowed. Returns the accepted orders."""
        got = []
        for i in range(tries):
            kw = {"token": tokens[i % len(tokens)]} if tokens else {}
            resp = self.place(at + 60 * (i // 2), **kw)
            if resp.status_code == 409 and error_code(resp) == "no_capacity":
                continue
            got.append(expect(resp, 201).json()["order"])
            if len(got) == want:
                break
        return got

    def until_dispatched(self, order: dict, dispatches: list, start_at: int):
        """Tick every 60 s from `start_at` until the order is dispatched.
        Returns (courier_id, dispatch at)."""
        for d in dispatches:
            if d["order_id"] == order["order_id"]:
                return d["courier_id"], start_at
        at = start_at
        while at <= order["promised_by"] + 60:
            at += 60
            got = expect(self.tick(at), 200).json()["dispatches"]
            for d in got:
                if d["order_id"] == order["order_id"]:
                    return d["courier_id"], at
        raise AssertionError(f"order {order['order_id']} never dispatched")

    def deliver(self, at=100, **kw):
        """Place, dispatch, pick up and deliver one order, the courier taking exactly the
        travel times of §3. Returns (order_id, courier_id, picked_at, delivered_at)."""
        order, ds = self.accepted(at, **kw)
        courier_id, d_at = self.until_dispatched(order, ds, at)
        here = expect(self.courier(courier_id), 200).json()["location"]
        restaurant = {"r1": R1, "r2": R2}[order["restaurant_id"]]["location"]
        picked = max(d_at + travel(here, restaurant), order["ready_at"])
        expect(self.report(courier_id, "picked_up", order["order_id"], picked), 200)
        done = picked + travel(restaurant, order["dropoff"])
        expect(self.report(courier_id, "delivered", order["order_id"], done), 200)
        return order["order_id"], courier_id, picked, done


@pytest.fixture
def svc():
    service = Service(BASE_URL)
    expect(service.reset(), 204)
    yield service
    service.close()
