"""State transfer (spec §11): the export document and its strict validation on import.

The document is `{"format", "version", "state", "responses", "checksum"}`. An import checks
every field it will rely on — types, ranges, enums and cross-references — before anything is
replaced, so a document this service did not produce is refused with 422 and changes nothing.
"""
from __future__ import annotations

import hashlib
import json

from .errors import ApiError, invalid, is_int, require_list, require_object
from .model import (CANCELLED, DELIVERED, DISPATCHED, DROPOFF, IDLE, PICKED_UP, PICKUP, PICKUPS,
                    PLACED, SECOND_PICKUP, TO_DROPOFF, TO_PICKUP, State, blocks, default_traffic,
                    stop)

FORMAT = "dispatch-export"
VERSION = 4            # stage 4's own documents
STAGE_3_VERSION = 3    # documents exported by the stage-3 service, upgraded on import
STAGE_2_VERSION = 2    # documents exported by the stage-2 service, upgraded on import
STAGE_1_VERSION = 1    # documents exported by the stage-1 service, upgraded on import

RESTAURANT_FIELDS = ("restaurant_id", "x", "y", "prep_seconds")
STAGE_2_COURIER_FIELDS = ("courier_id", "token", "x", "y", "capacity", "order_ids", "route",
                          "on_way", "left_at", "delivered_count")
STAGE_3_COURIER_FIELDS = STAGE_2_COURIER_FIELDS + ("shift", "reported_at")
COURIER_FIELDS = STAGE_3_COURIER_FIELDS + ("offline", "last_report")
# stage 4: what a courier's last stop report changed (service.py `_report`, `_undo`)
LAST_REPORT_FIELDS = ("order_id", "event", "at", "x", "y", "count", "index", "dispatched",
                      "pays")
STAGE_2_ORDER_FIELDS = ("order_id", "customer_id", "restaurant_id", "dx", "dy", "price",
                        "placed_at", "ready_at", "promised_by", "status", "courier_id",
                        "dispatched_at", "picked_up_at", "delivered_at", "pay")
STAGE_3_ORDER_FIELDS = STAGE_2_ORDER_FIELDS + ("scheduled_for",)
ORDER_FIELDS = STAGE_3_ORDER_FIELDS + ("cancelled_at", "second_restaurant_id",
                                       "second_ready_at", "second_picked_up_at", "assignments")
STAGE_3_LEDGER_FIELDS = ("order_id", "courier_id", "restaurant_id", "price", "restaurant",
                         "courier", "platform")
LEDGER_FIELDS = STAGE_3_LEDGER_FIELDS + ("second_restaurant_id", "second_restaurant")
STAGE_1_COURIER_FIELDS = ("courier_id", "token", "x", "y", "status", "order_id",
                          "delivered_count")
STAGE_1_ORDER_FIELDS = STAGE_2_ORDER_FIELDS[:-1]  # stage 1 had no `pay`
STAGE_2_STATE_FIELDS = ("restaurants", "couriers", "customers", "ops_token", "orders", "ledger",
                        "at", "next_order", "plan", "seeded")
STATE_FIELDS = STAGE_2_STATE_FIELDS + ("traffic",)
STORED_FIELDS = ("path", "body", "status", "response")
PROGRESS = (PLACED, DISPATCHED, PICKED_UP, DELIVERED)   # an order's statuses, in turn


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


def _from_stage_1(raw: dict) -> dict:
    """A stage-1 (version 1) state in stage 2's form (stage-2 "Upgrades"): every courier has
    capacity 1. A courier holding an order is on its way to that order's next stop: its route
    is the stops the order still needs, and it left when the order was dispatched (for the
    pickup) or picked up (for the dropoff). An order's `pay` is what stage 1 paid for its
    travel once delivered (10 x blocks, restaurant to drop-off), else 0: the one leg still to
    go carries it alone. The stage-1 policy's `plan` is not carried over: it is another
    policy's memory, and the stage-2 policy plans again from the state. The rest of the
    document, the stored responses included, is taken as it is and then checked like a
    stage-2 document, then upgraded to stage 3 by `_from_stage_2`."""
    orders = {}
    for item in require_list(raw["orders"], "state.orders"):
        _exact(item, STAGE_1_ORDER_FIELDS, "order")
        if _str(item["order_id"], "order_id") in orders:
            _fail("order_id repeated")      # a dict would keep only the last copy
        orders[item["order_id"]] = item
    restaurants = {r["restaurant_id"]: r
                   for r in require_list(raw["restaurants"], "state.restaurants")
                   if isinstance(r, dict) and isinstance(r.get("restaurant_id"), str)}
    couriers = []
    for item in require_list(raw["couriers"], "state.couriers"):
        _exact(item, STAGE_1_COURIER_FIELDS, "courier")
        oid = item["order_id"]
        order = orders.get(oid) if isinstance(oid, str) else None
        if oid is None:
            route, left_at, status = [], None, IDLE
        elif order is None or order["status"] not in (DISPATCHED, PICKED_UP) \
                or order["courier_id"] != item["courier_id"]:
            _fail("courier order")
        elif order["status"] == DISPATCHED:
            route = [stop(oid, PICKUP), stop(oid, DROPOFF)]
            left_at, status = order["dispatched_at"], TO_PICKUP
        else:
            route, left_at, status = [stop(oid, DROPOFF)], order["picked_up_at"], TO_DROPOFF
        if item["status"] != status:
            _fail("courier status")
        couriers.append({"courier_id": item["courier_id"], "token": item["token"],
                         "x": item["x"], "y": item["y"], "capacity": 1,
                         "order_ids": [oid] if oid is not None else [], "route": route,
                         "on_way": oid is not None, "left_at": left_at,
                         "delivered_count": item["delivered_count"]})
    converted = []
    for item in orders.values():
        pay = 0
        if item["status"] == DELIVERED:
            rid = item["restaurant_id"]
            place = restaurants.get(rid) if isinstance(rid, str) else None
            if not isinstance(place, dict) or not all(
                    is_int(v) for v in (place.get("x"), place.get("y"), item["dx"], item["dy"])):
                _fail("order references")
            pay = 10 * blocks(place["x"], place["y"], item["dx"], item["dy"])
        converted.append({**item, "pay": pay})
    return {**raw, "couriers": couriers, "orders": converted, "plan": {}}


def _from_stage_2(raw: dict) -> dict:
    """A stage-2 (version 2) state, or an upgraded stage-1 one, in stage 3's form (stage-3
    "Upgrades"): no order is scheduled, no courier has a shift, and a block takes 20 seconds
    all day. A courier's previous accepted report is its latest pickup or delivery: before
    stage 3 every report was at least as late as the one before it. The rest, the policy's
    `plan` and the stored responses included, is taken as it is and then checked like a
    stage-3 document."""
    orders = []
    reported: dict = {}
    for item in require_list(raw["orders"], "state.orders"):
        _exact(item, STAGE_2_ORDER_FIELDS, "order")
        orders.append({**item, "scheduled_for": None})
        for name in ("picked_up_at", "delivered_at"):
            if is_int(item[name]) and isinstance(item["courier_id"], str):
                cid = item["courier_id"]
                reported[cid] = max(reported.get(cid, item[name]), item[name])
    couriers = []
    for item in require_list(raw["couriers"], "state.couriers"):
        _exact(item, STAGE_2_COURIER_FIELDS, "courier")
        couriers.append({**item, "shift": None,
                         "reported_at": reported.get(item["courier_id"])})
    return {**raw, "couriers": couriers, "orders": orders, "traffic": default_traffic()}


def _from_stage_3(raw: dict) -> dict:
    """A stage-3 (version 3) state, or an upgraded earlier one, in stage 4's form (stage-4
    "Upgrades"): no order is cancelled or has a second restaurant, an order was dispatched
    at most once (at its `dispatched_at`, to its `courier_id`), and no courier is offline or
    has a stop report an undo could take back until `_derive_last_reports` (reading E6)
    finds one in the checked document; every ledger entry is from one restaurant.
    The rest is checked as a stage-4 document."""
    orders = []
    for item in require_list(raw["orders"], "state.orders"):
        _exact(item, STAGE_3_ORDER_FIELDS, "order")
        sent = is_int(item["dispatched_at"]) and isinstance(item["courier_id"], str)
        orders.append({**item, "cancelled_at": None, "second_restaurant_id": None,
                       "second_ready_at": None, "second_picked_up_at": None,
                       "assignments": [[item["dispatched_at"], item["courier_id"]]]
                       if sent else []})
    couriers = []
    for item in require_list(raw["couriers"], "state.couriers"):
        _exact(item, STAGE_3_COURIER_FIELDS, "courier")
        couriers.append({**item, "offline": False, "last_report": None})
    ledger = []
    for entry in require_list(raw["ledger"], "state.ledger"):
        _exact(entry, STAGE_3_LEDGER_FIELDS, "ledger entry")
        ledger.append({**entry, "second_restaurant_id": None, "second_restaurant": 0})
    return {**raw, "couriers": couriers, "orders": orders, "ledger": ledger}


def _assignments(value) -> list:
    """An order's dispatch history: [at, courier_id or None] entries, `at` never falling."""
    history = require_list(value, "assignments")
    for i, entry in enumerate(history):
        if not isinstance(entry, list) or len(entry) != 2 \
                or not (entry[1] is None or isinstance(entry[1], str)):
            _fail("assignments entry")
        if _int(entry[0], "assignments at") < (history[i - 1][0] if i else 0):
            _fail("assignments at")
    return history


def _last_report(taken, cid: str, courier: dict, orders: dict) -> None:
    """Stage 4: a courier's `last_report` must be one an undo can put back exactly: its
    order is the courier's and has that stop made, the orders dispatched since are held with
    nothing picked up, and the pay it added is still in the orders."""
    if taken is None:
        return
    _exact(taken, LAST_REPORT_FIELDS, "last_report")
    ids = courier["order_ids"]
    order = orders.get(taken["order_id"])
    made = {"picked_up": "picked_up_at", "second_picked_up": "second_picked_up_at",
            "delivered": "delivered_at"}.get(taken["event"])
    if order is None or made is None or order["courier_id"] != cid or order[made] is None:
        _fail("last_report order")
    _int(taken["at"], "last_report at")
    _int(taken["x"], "last_report x", 0, 399)
    _int(taken["y"], "last_report y", 0, 399)
    delivered = taken["event"] == "delivered"
    if (taken["order_id"] in ids) == delivered \
            or _int(taken["count"], "last_report count") != \
            courier["delivered_count"] - delivered \
            or _int(taken["index"], "last_report index") > len(ids) - (not delivered) \
            or (not delivered and ids[taken["index"]] != taken["order_id"]):
        _fail("last_report order")
    since = require_list(taken["dispatched"], "last_report dispatched")
    if len(set(since)) != len(since) or any(
            i not in ids or orders[i]["picked_up_at"] is not None
            or orders[i]["second_picked_up_at"] is not None for i in since):
        _fail("last_report dispatched")
    pays = taken["pays"]
    if not isinstance(pays, dict) or any(
            i not in orders or orders[i]["courier_id"] != cid
            or _int(share, "last_report pay") > orders[i]["pay"] for i, share in pays.items()):
        _fail("last_report pays")


STOP_TIMES = {"picked_up": "picked_up_at", "delivered": "delivered_at"}   # stages 1 to 3


def _derive_last_reports(raw: dict, responses: dict) -> None:
    """Stage 4, reading E6: the `last_report` of each courier of an earlier stage's (checked)
    document, so that an undo straight after the import puts back what the report changed.
    Each record is derived exactly or not at all (`None`, and an undo is `409 wrong_state`):
    see `_derived_report`. A derived record must pass the check an exported one does."""
    places = {r["restaurant_id"]: (r["x"], r["y"]) for r in raw["restaurants"]}
    orders = {o["order_id"]: o for o in raw["orders"]}
    answers: dict = {}      # courier_id -> its accepted stop reports and their answers
    for keyed in responses.values():
        for stored in keyed.values():
            parts = stored["path"].split("/")
            if stored["status"] != 200 or len(parts) != 4 \
                    or (parts[1], parts[3]) != ("couriers", "reports"):
                continue
            try:
                body = json.loads(stored["body"])
            except ValueError:
                continue
            if isinstance(body, dict) and body.get("event") in STOP_TIMES:
                answers.setdefault(parts[2], []).append((body, stored["response"]))
    for courier in raw["couriers"]:
        try:
            taken = _derived_report(courier, orders, places,
                                    answers.get(courier["courier_id"], []))
            if taken is not None:
                _last_report(taken, courier["courier_id"], courier, orders)
        except (ApiError, KeyError, TypeError, ValueError, AttributeError, IndexError):
            taken = None
        courier["last_report"] = taken


def _derived_report(courier: dict, orders: dict, places: dict, answers: list):
    """The courier's last stop report is the one stop of its orders made at `reported_at`
    (no stop of its is later: before stage 4 a courier's reports never went back in time),
    with the stored 200 answer to it. From them:
    - `x`, `y`: the place of the stop it made before that one, where it set out from;
    - `dispatched`: the orders it holds now that the answer's `courier` did not hold before
      the answer's own dispatches;
    - `index`: a picked-up order's place among the orders held before; a delivered one's by
      `dispatched_at` (`order_ids` keep the order of dispatch), a tie settled by another
      answer of the courier's that lists them all;
    - `pays`: 10 x the blocks of that last leg, shared by the orders on board for it.
    `None` when any of it is not known exactly: no report, two stops at that time, no stored
    answer, or no stop before it (where the courier started the day is not exported)."""
    cid, at = courier["courier_id"], courier["reported_at"]

    def place(order, event):
        return places[order["restaurant_id"]] if event == "picked_up" \
            else (order["dx"], order["dy"])

    stops = [(o[name], event, o) for o in orders.values() if o["courier_id"] == cid
             for event, name in STOP_TIMES.items() if o[name] is not None]
    last = [s for s in stops if s[0] == at]
    earlier = [s for s in stops if s[0] < at]
    if at is None or len(last) != 1 or not earlier or len(last) + len(earlier) != len(stops):
        return None
    _, event, order = last[0]
    oid, delivered = order["order_id"], event == "delivered"
    then = max(s[0] for s in earlier)
    origins = {place(o, e) for t, e, o in earlier if t == then}
    mine = [answer for body, answer in answers
            if (body.get("order_id"), body.get("at"), body["event"]) == (oid, at, event)]
    if len(origins) != 1 or len(mine) != 1 \
            or place(order, event) != (courier["x"], courier["y"]):
        return None
    after = mine[0]["courier"]
    sent = {d["order_id"] for d in mine[0]["dispatches"] if d["courier_id"] == cid}
    held_after = after["order_ids"] if "order_ids" in after \
        else [after["order_id"]] if after["order_id"] is not None else []     # stage 1
    held = [i for i in held_after if i not in sent]
    if any(i not in courier["order_ids"] for i in held) or (oid in held) == delivered:
        return None
    if delivered:
        mark = order["dispatched_at"]
        tied = [i for i in held if orders[i]["dispatched_at"] == mark]
        index = sum(1 for i in held if orders[i]["dispatched_at"] < mark)
        if tied:
            known = [answer["courier"].get("order_ids", []) for _, answer in answers]
            known = [ids for ids in known if all(i in ids for i in [oid, *tied])]
            if not known:
                return None
            index += sum(1 for i in tied if known[0].index(i) < known[0].index(oid))
    else:
        index = held.index(oid)
    aboard = [i for i in held if orders[i]["picked_up_at"] is not None and i != oid] \
        + ([oid] if delivered else [])
    (x, y), (sx, sy) = origins.pop(), place(order, event)
    share = 10 * blocks(x, y, sx, sy) // len(aboard) if aboard else 0
    return {"order_id": oid, "event": event, "at": at, "x": x, "y": y,
            "count": courier["delivered_count"] - delivered, "index": index,
            "dispatched": [i for i in courier["order_ids"] if i not in held],
            "pays": {i: share for i in aboard}}


def _traffic(value) -> list:
    """The traffic table: at least one [from, seconds_per_block], the first `from` 0, `from`
    rising strictly, `seconds_per_block` from 5 to 120 (stage 3, Traffic)."""
    table = require_list(value, "state.traffic")
    if not table:
        _fail("traffic")
    for i, entry in enumerate(table):
        if not isinstance(entry, list) or len(entry) != 2:
            _fail("traffic entry")
        _int(entry[0], "traffic from")
        _int(entry[1], "traffic seconds_per_block", 5, 120)
        if (i == 0 and entry[0] != 0) or (i > 0 and entry[0] <= table[i - 1][0]):
            _fail("traffic from")
    return table


def _shift(value):
    """None, or {"start", "end"} with 0 <= start < end (stage 3, Shifts)."""
    if value is not None:
        _exact(value, ("start", "end"), "shift")
        if _int(value["start"], "shift start") >= _int(value["end"], "shift end"):
            _fail("shift")
    return value


def parse_import(doc) -> tuple[State, dict]:
    """The state and stored responses of an exported document; 422 for anything else."""
    require_object(doc, "body", ("format", "version", "state", "responses", "checksum"))
    if doc["format"] != FORMAT or not is_int(doc["version"]) \
            or doc["version"] not in (STAGE_1_VERSION, STAGE_2_VERSION, STAGE_3_VERSION,
                                      VERSION):  # True == 1
        _fail("format or version")
    if not isinstance(doc["checksum"], str) or \
            doc["checksum"] != checksum(doc["state"], doc["responses"]):
        _fail("checksum")
    version = doc["version"]
    raw = _exact(doc["state"], STATE_FIELDS if version >= STAGE_3_VERSION
                 else STAGE_2_STATE_FIELDS, "state")
    if version == STAGE_1_VERSION:
        raw = _from_stage_1(raw)
    if version < STAGE_3_VERSION:
        raw = _from_stage_2(raw)
    if version < VERSION:
        raw = _from_stage_3(raw)
    _traffic(raw["traffic"])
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
        _int(item["capacity"], "capacity", 1, 4)
        _shift(item["shift"])
        _opt_int(item["reported_at"], "reported_at")
        if not isinstance(item["offline"], bool) \
                or not (item["last_report"] is None or isinstance(item["last_report"], dict)):
            _fail("courier offline or last_report")
        if cid in couriers:
            _fail("courier_id repeated")
        ids = require_list(item["order_ids"], "order_ids")
        if not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids) \
                or len(ids) > item["capacity"]:
            _fail("courier order_ids")
        for place in require_list(item["route"], "route"):
            _exact(place, ("order_id", "action"), "route stop")
            if place["order_id"] not in ids or place["action"] not in (*PICKUPS, DROPOFF):
                _fail("route stop")
        if not isinstance(item["on_way"], bool) \
                or item["on_way"] != (_opt_int(item["left_at"], "left_at") is not None) \
                or (item["on_way"] and not item["route"]):
            _fail("courier on_way")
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
        if status not in PROGRESS + (CANCELLED,):
            _fail("order status")
        # placed 0 .. delivered 3; a cancelled order was cancelled while placed
        reached = PROGRESS.index(status) if status != CANCELLED else 0
        if item["second_restaurant_id"] is None:
            if any(item[n] is not None for n in ("second_ready_at", "second_picked_up_at")) \
                    or any((t is not None) != (reached > i) for i, t in enumerate(times)):
                _fail("order times")
        else:   # stage 4: `dispatched` until both pickups are made, either one first
            picks = (times[1], _opt_int(item["second_picked_up_at"], "second_picked_up_at"))
            made = sum(t is not None for t in picks)
            if item["second_ready_at"] is None or item["second_restaurant_id"] == \
                    item["restaurant_id"] or (times[0] is not None) != (reached > 0) \
                    or (times[2] is not None) != (reached > 2) \
                    or (made == 2) != (reached > 1) or (reached == 0 and made):
                _fail("order times")
        if (_opt_int(item["cancelled_at"], "cancelled_at") is not None) != (status == CANCELLED):
            _fail("order cancelled_at")
        if (item["courier_id"] is None) != (status in (PLACED, CANCELLED)):
            _fail("order courier")
        history = _assignments(item["assignments"])
        last = history[-1] if history else None     # the order's dispatch now, if any
        if (last != [item["dispatched_at"], item["courier_id"]]) if item["courier_id"] \
                else (last is not None and last[1] is not None):
            _fail("order assignments")
        if item["courier_id"] is not None:
            if item["courier_id"] not in couriers:
                _fail("order courier")
            if status in (DISPATCHED, PICKED_UP):
                held.setdefault(item["courier_id"], {})[oid] = item
        _int(item["pay"], "pay")
        _opt_int(item["scheduled_for"], "scheduled_for")
        for name in ("second_ready_at", "second_picked_up_at"):
            _opt_int(item[name], name)
        if item["second_restaurant_id"] is not None \
                and item["second_restaurant_id"] not in restaurants:
            _fail("order references")
        orders[oid] = item
    for cid, item in couriers.items():
        holding = held.get(cid, {})
        if sorted(holding) != sorted(item["order_ids"]):
            _fail("courier order_ids")
        need = sorted([(oid, DROPOFF) for oid in holding] +
                      [(oid, PICKUP) for oid, o in holding.items() if o["picked_up_at"] is None]
                      + [(oid, SECOND_PICKUP) for oid, o in holding.items()
                         if o["second_restaurant_id"] is not None
                         and o["second_picked_up_at"] is None])
        route = [(place["order_id"], place["action"]) for place in item["route"]]
        if sorted(route) != need or any(
                route.index((oid, action)) > route.index((oid, DROPOFF))
                for oid, action in route if action in PICKUPS):
            _fail("courier route")
        _last_report(item["last_report"], cid, item, orders)
    seen = set()
    for entry in require_list(raw["ledger"], "state.ledger"):
        _exact(entry, LEDGER_FIELDS, "ledger entry")
        order = orders.get(entry["order_id"])
        if order is None or order["status"] != DELIVERED or entry["order_id"] in seen:
            _fail("ledger order")
        seen.add(entry["order_id"])
        for name in ("price", "restaurant", "courier", "platform", "second_restaurant"):
            _int(entry[name], f"ledger {name}")
        if entry["second_restaurant_id"] != order["second_restaurant_id"]:
            _fail("ledger second restaurant")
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
    if version < VERSION:
        _derive_last_reports(raw, responses)
    return State.from_dict(raw), responses
