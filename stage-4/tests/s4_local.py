"""Helpers for the stage-4 tests (test_s4_*.py): the stage-4 operations over HTTP and the
stage-4 arithmetic, written from stage-4.md. The services are those of s3_local.local(), with
the scripted policy of scripted3_policy.py."""
from __future__ import annotations

import os

from conftest import C1, OPS, R1, U1, expect
from s3_local import courier, local, travel, town3  # noqa: F401  (re-exported)

DROP = {"x": 105, "y": 105}
# A town whose second restaurant is close to the first, so a two-restaurant order's pay stays
# below the courier's cap and every amount of the split shows: r1 (100,100) prep 600 and
# r3 (100,140) prep 300.
R3 = {"restaurant_id": "r3", "location": {"x": 100, "y": 140}, "prep_seconds": 300}
NEAR = [dict(R1), dict(R3)]

ORDER_KEYS = {"order_id", "customer_id", "restaurant_id", "dropoff", "price", "status",
              "placed_at", "ready_at", "promised_by", "courier_id", "dispatched_at",
              "picked_up_at", "delivered_at", "scheduled_for", "eta", "cancelled_at",
              "second_restaurant_id", "second_ready_at", "second_picked_up_at"}
COURIER_KEYS = {"courier_id", "status", "location", "order_id", "delivered_count", "capacity",
                "order_ids", "route", "shift", "offline"}
LEDGER_KEYS = {"order_id", "courier_id", "restaurant_id", "price", "restaurant", "courier",
               "platform", "second_restaurant_id", "second_restaurant"}
SUMMARY_KEYS = {"at", "accepted", "delivered", "value", "restaurant_total", "courier_total",
                "platform_total", "cancelled"}


def key() -> str:
    return os.urandom(8).hex()


def cancel(svc, order_id: str, at: int, token=U1["token"], idem=None):
    """POST /orders/{order_id}/cancel (customer)."""
    return svc.req("POST", f"/orders/{order_id}/cancel", token=token, json={"at": at},
                   idem=idem if idem is not None else key())


def offline(svc, cid: str, at: int, idem=None, **extra):
    """An `offline` report, with no `order_id` unless one is given in `extra`."""
    return svc.req("POST", f"/couriers/{cid}/reports", token=f"tok-{cid}",
                   json={"event": "offline", "at": at, **extra},
                   idem=idem if idem is not None else key())


def undo(svc, cid: str, order_id, at: int, idem=None):
    """An `undo` report taking back the courier's last report of a stop."""
    return svc.req("POST", f"/couriers/{cid}/reports", token=f"tok-{cid}",
                   json={"event": "undo", "order_id": order_id, "at": at},
                   idem=idem if idem is not None else key())


def stop_report(svc, cid: str, event: str, order_id: str, at: int):
    """A `picked_up`, `second_picked_up` or `delivered` report with the courier's token."""
    return svc.report(cid, event, order_id, at, token=f"tok-{cid}")


def place(svc, at: int, restaurant_id="r1", second=None, dropoff=None, price=8400,
          token=U1["token"], scheduled_for=None):
    """POST /orders, with `second_restaurant_id` and `scheduled_for` when given."""
    body = {"restaurant_id": restaurant_id, "dropoff": dict(dropoff or DROP), "price": price,
            "at": at}
    if second is not None:
        body["second_restaurant_id"] = second
    if scheduled_for is not None:
        body["scheduled_for"] = scheduled_for
    return svc.req("POST", "/orders", token=token, json=body, idem=key())


def placed(svc, at: int, **kw) -> dict:
    """An accepted order (the scripted policy accepts every order)."""
    return expect(place(svc, at, **kw), 201).json()["order"]


def get_order(svc, order_id: str, as_of=None) -> dict:
    resp = svc.order(order_id) if as_of is None else svc.order_as_of(order_id, as_of)
    return expect(resp, 200).json()


def get_courier(svc, cid: str) -> dict:
    return expect(svc.courier(cid), 200).json()


def summary_as_of(svc, as_of: int) -> dict:
    return expect(svc.summary_as_of(as_of), 200).json()


def entries(svc) -> list:
    return expect(svc.req("GET", "/ledger", token=OPS, params={"limit": 200}), 200).json()[
        "entries"]


def route(*stops) -> list:
    """A route from (action, order_id) pairs, as the courier record shows it."""
    return [{"order_id": oid, "action": action} for action, oid in stops]


def snapshot(svc, *order_ids, couriers=("c1", "c2")) -> tuple:
    """Everything a refusal must leave unchanged."""
    return ([get_order(svc, o) for o in order_ids], [get_courier(svc, c) for c in couriers],
            svc.summary(), entries(svc))


def split2(price: int, pay: int) -> dict:
    """stage-4.md, Two-restaurant orders, Money."""
    restaurants = price * 70 // 100
    second = restaurants // 2
    courier_part = min(600 + pay, price - restaurants)
    return {"restaurant": restaurants - second, "second_restaurant": second,
            "courier": courier_part, "platform": price - restaurants - courier_part}


def split1(price: int, pay: int) -> dict:
    """stage-1 §9 with stage-2 shared travel, for an order from one restaurant."""
    restaurant = price * 70 // 100
    courier_part = min(600 + pay, price - restaurant)
    return {"restaurant": restaurant, "second_restaurant": 0, "courier": courier_part,
            "platform": price - restaurant - courier_part}


def blocks(a: dict, b: dict) -> int:
    return abs(a["x"] - b["x"]) + abs(a["y"] - b["y"])


def c1_at(location: dict, **extra) -> dict:
    return courier("c1", location, **extra)


HOME = dict(C1["location"])
