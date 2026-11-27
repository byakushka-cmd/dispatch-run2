"""State transfer (spec §11): the export document and its strict validation on import.

The document is `{"format", "version", "state", "responses", "checksum"}`. An import checks
every field it will rely on — types, ranges, enums and cross-references — before anything is
replaced, so a document this service did not produce is refused with 422 and changes nothing.
"""
from __future__ import annotations

import hashlib
import json

from .errors import invalid, is_int, require_list, require_object
from .model import (COURIER_STATUSES, DELIVERED, DISPATCHED, IDLE, ORDER_STATUSES, PICKED_UP,
                    PLACED, TO_DROPOFF, TO_PICKUP, State)

FORMAT = "dispatch-export"
VERSION = 1

RESTAURANT_FIELDS = ("restaurant_id", "x", "y", "prep_seconds")
COURIER_FIELDS = ("courier_id", "token", "x", "y", "status", "order_id", "delivered_count")
ORDER_FIELDS = ("order_id", "customer_id", "restaurant_id", "dx", "dy", "price", "placed_at",
                "ready_at", "promised_by", "status", "courier_id", "dispatched_at",
                "picked_up_at", "delivered_at")
LEDGER_FIELDS = ("order_id", "courier_id", "restaurant_id", "price", "restaurant", "courier",
                 "platform")
STATE_FIELDS = ("restaurants", "couriers", "customers", "ops_token", "orders", "ledger", "at",
                "next_order", "plan", "seeded")
STORED_FIELDS = ("path", "body", "status", "response")


def canonical(value) -> str:
    """A JSON value's comparable form."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def checksum(state_doc, responses) -> str:
    raw = canonical({"state": state_doc, "responses": responses}).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def export_document(state: State, responses: dict) -> dict:
    state_doc = state.to_dict()
    return {"format": FORMAT, "version": VERSION, "state": state_doc, "responses": responses,
            "checksum": checksum(state_doc, responses)}


def _fail(what: str):
    raise invalid(f"not a document this service exported: {what}")


def _int(value, what: str, low: int = 0, high: int | None = None) -> int:
    if not is_int(value) or value < low or (high is not None and value > high):
        _fail(what)
    return value


def _opt_int(value, what: str):
    return None if value is None else _int(value, what)


def _str(value, what: str) -> str:
    if not isinstance(value, str) or not value:
        _fail(what)
    return value


def _exact(value, fields: tuple, what: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(fields):
        _fail(what)
    return value


def parse_import(doc) -> tuple[State, dict]:
    """The state and stored responses of an exported document; 422 for anything else."""
    require_object(doc, "body", ("format", "version", "state", "responses", "checksum"))
    if doc["format"] != FORMAT or doc["version"] != VERSION:
        _fail("format or version")
    if not isinstance(doc["checksum"], str) or \
            doc["checksum"] != checksum(doc["state"], doc["responses"]):
        _fail("checksum")
    raw = _exact(doc["state"], STATE_FIELDS, "state")
    tokens: set = set()

    def token(value, what):
        _str(value, what)
        if value in tokens:
            _fail(f"{what} repeated")
        tokens.add(value)

    restaurants = {}
    for item in require_list(raw["restaurants"], "state.restaurants"):
        _exact(item, RESTAURANT_FIELDS, "restaurant")
        rid = _str(item["restaurant_id"], "restaurant_id")
        _int(item["x"], "restaurant x", 0, 399)
        _int(item["y"], "restaurant y", 0, 399)
        _int(item["prep_seconds"], "prep_seconds")
        if rid in restaurants:
            _fail("restaurant_id repeated")
        restaurants[rid] = item
    customers = {}
    for item in require_list(raw["customers"], "state.customers"):
        _exact(item, ("customer_id", "token"), "customer")
        uid = _str(item["customer_id"], "customer_id")
        token(item["token"], "customer token")
        if uid in customers:
            _fail("customer_id repeated")
        customers[uid] = item
    if not isinstance(raw["seeded"], bool):
        _fail("seeded")
    if raw["ops_token"] is not None or raw["seeded"]:
        token(raw["ops_token"], "ops_token")
    couriers = {}
    for item in require_list(raw["couriers"], "state.couriers"):
        _exact(item, COURIER_FIELDS, "courier")
        cid = _str(item["courier_id"], "courier_id")
        token(item["token"], "courier token")
        _int(item["x"], "courier x", 0, 399)
        _int(item["y"], "courier y", 0, 399)
        _int(item["delivered_count"], "delivered_count")
        if item["status"] not in COURIER_STATUSES or cid in couriers:
            _fail("courier status or id")
        if (item["status"] == IDLE) != (item["order_id"] is None):
            _fail("courier order_id")
        couriers[cid] = item
    orders, held = {}, {}
    for item in require_list(raw["orders"], "state.orders"):
        _exact(item, ORDER_FIELDS, "order")
        oid = _str(item["order_id"], "order_id")
        if oid in orders or item["customer_id"] not in customers \
                or item["restaurant_id"] not in restaurants:
            _fail("order references")
        _int(item["dx"], "dropoff x", 0, 399)
        _int(item["dy"], "dropoff y", 0, 399)
        _int(item["price"], "price", 1000, 100000)
        for name in ("placed_at", "ready_at", "promised_by"):
            _int(item[name], name)
        times = [_opt_int(item[n], n) for n in ("dispatched_at", "picked_up_at",
                                                "delivered_at")]
        status = item["status"]
        if status not in ORDER_STATUSES:
            _fail("order status")
        reached = ORDER_STATUSES.index(status)      # placed 0 .. delivered 3
        if any((t is not None) != (reached > i) for i, t in enumerate(times)):
            _fail("order times")
        if (item["courier_id"] is None) != (status == PLACED):
            _fail("order courier")
        if status != PLACED:
            if item["courier_id"] not in couriers:
                _fail("order courier")
            if status in (DISPATCHED, PICKED_UP):
                held[item["courier_id"]] = (oid, status)
        orders[oid] = item
    for cid, item in couriers.items():
        want = {DISPATCHED: TO_PICKUP, PICKED_UP: TO_DROPOFF}
        holding = held.get(cid)
        if item["order_id"] is None:
            if holding is not None:
                _fail("courier holds an order")
        elif holding is None or holding[0] != item["order_id"] \
                or want[holding[1]] != item["status"]:
            _fail("courier order")
    seen = set()
    for entry in require_list(raw["ledger"], "state.ledger"):
        _exact(entry, LEDGER_FIELDS, "ledger entry")
        order = orders.get(entry["order_id"])
        if order is None or order["status"] != DELIVERED or entry["order_id"] in seen:
            _fail("ledger order")
        seen.add(entry["order_id"])
        for name in ("price", "restaurant", "courier", "platform"):
            _int(entry[name], f"ledger {name}")
    if len(seen) != sum(1 for o in orders.values() if o["status"] == DELIVERED):
        _fail("ledger count")
    _int(raw["at"], "at")
    _int(raw["next_order"], "next_order", 1)
    if not isinstance(raw["plan"], dict):
        _fail("plan")
    responses = doc["responses"]
    if not isinstance(responses, dict):
        _fail("responses")
    for keyed in responses.values():
        if not isinstance(keyed, dict):
            _fail("responses scope")
        for key, stored in keyed.items():
            _exact(stored, STORED_FIELDS, "stored response")
            if not 1 <= len(key) <= 200 or not isinstance(stored["path"], str) \
                    or not isinstance(stored["body"], str) \
                    or not is_int(stored["status"]) \
                    or not isinstance(stored["response"], dict):
                _fail("stored response")
    return State.from_dict(raw), responses
