"""The Dispatch service: every HTTP request handled against the state, one at a time.

`Service.handle` takes a parsed request and returns `(status, body)`. Checks run in the order
of spec §4: token, permission, path ids, body, idempotency key, stale_time, then state.
"""
from __future__ import annotations

import json
import sys
import threading
import traceback
from dataclasses import asdict

from . import console, past, policies
from .eta import live_order
from .errors import (ApiError, conflict, invalid, not_found, require_int,
                     require_list, require_location, require_object, require_str)
from .model import (CANCELLED, DELIVERED, DISPATCHED, DROPOFF, ORDER_STATUSES, PICKED_UP,
                    PICKUP, PICKUPS, PLACED, SECOND_PICKUP, Courier, Order, Restaurant, State,
                    blocks, order_value, split_two, stop, stop_place)
from .store import Store
from .transfer import canonical, export_document, parse_import



class Request:  # pylint: disable=too-few-public-methods
    """What the HTTP layer hands the service."""

    def __init__(self, method: str, parts: list, query: dict, headers: dict, body: bytes,
                 pairs: list | None = None):
        self.method, self.parts, self.query = method, parts, query
        self.headers, self.raw = headers, body   # header names lower-cased
        self.path = "/" + "/".join(parts)
        # every (name, value) of the query string, repeats included
        self.pairs = pairs if pairs is not None else list(query.items())

    def values(self, name: str) -> list:
        """Every value the query string gives `name`, in order."""
        return [value for key, value in self.pairs if key == name]


class Service:
    """Owns the state, the store and the policy, behind one lock."""

    def __init__(self, data_dir: str, policy_name: str | None = None):
        self.lock = threading.Lock()
        self.store = Store(data_dir)
        self.state, self.responses = self.store.load()
        self.policy = policies.make(policy_name)
        self._touched_orders: dict = {}
        self._touched_couriers: dict = {}
        self._new_ledger: list = []
        self._gone_ledger: list = []     # stage 4: order ids whose ledger entry an undo removed

    # ======================================================================
    def handle(self, req: Request) -> tuple[int, dict | None]:
        with self.lock:
            try:
                return self._route(req)
            except ApiError as error:
                return error.status, error.body()
            except Exception:  # pylint: disable=broad-except
                # Never drop a connection: answer 500, and put memory back to what is on
                # disk so a half-applied change is not kept.
                traceback.print_exc(file=sys.stderr)
                self.state, self.responses = self.store.load()
                return 500, {"error": {"code": "internal", "message": "unexpected error"}}

    def _route(self, req: Request):  # pylint: disable=too-many-return-statements
        parts, method = req.parts, req.method
        if parts == ["health"] and method == "GET":
            return 200, {"status": "ok"}
        if parts[:1] == ["console"] and method == "GET":
            return console.serve(parts[1:])
        if parts[:1] == ["_test"] and len(parts) == 2:
            if parts[1] == "reset" and method == "POST":
                return self._reset(req)
            if parts[1] == "export" and method == "GET":
                return self._export()
            if parts[1] == "import" and method == "POST":
                return self._import(req)
            raise not_found("no such endpoint")
        route = self._match(parts, method)
        if route is None:
            raise not_found("no such endpoint")
        handler, allowed = route
        caller = self._caller(req)
        if caller[0] not in allowed:
            raise ApiError(403, "forbidden", "this caller may not make this call")
        return handler(req, caller)

    def _match(self, parts, method):
        """(handler, caller kinds allowed) for a known endpoint, else None."""
        table = {
            ("POST", "orders"): (self._place, {"customer"}),
            ("GET", "orders"): (self._list_orders, {"ops"}),
            ("POST", "ticks"): (self._tick, {"ops"}),
            ("GET", "ledger"): (self._ledger, {"ops"}),
            ("GET", "summary"): (self._summary, {"ops"}),
            ("GET", "couriers"): (self._list_couriers, {"ops"}),
        }
        if len(parts) == 1:
            return table.get((method, parts[0]))
        if len(parts) == 2 and parts[0] == "orders" and method == "GET":
            return self._get_order, {"customer", "ops"}
        if len(parts) == 2 and parts[0] == "couriers" and method == "GET":
            return self._get_courier, {"courier", "ops"}
        if len(parts) == 3 and parts[0] == "couriers" and parts[2] == "reports" \
                and method == "POST":
            return self._report, {"courier"}
        if len(parts) == 3 and parts[0] == "orders" and parts[2] == "cancel" \
                and method == "POST":
            return self._cancel, {"customer"}
        return None

    def _caller(self, req: Request) -> tuple:
        header = req.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        found = self.state.tokens.get(token.strip()) if scheme.lower() == "bearer" else None
        if found is None:
            raise ApiError(401, "unauthenticated", "a known bearer token is required")
        return found

    # -- bodies and keys ---------------------------------------------------
    @staticmethod
    def _json(req: Request):
        try:
            return json.loads(req.raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise invalid("the body is not valid JSON") from None

    def _key(self, req: Request, caller: tuple, body) -> tuple | None:
        """Check the Idempotency-Key; a stored response for a repeat, else None."""
        key = req.headers.get("idempotency-key")
        if key is None or not 1 <= len(key) <= 200:
            raise invalid("Idempotency-Key header of 1 to 200 characters is required")
        stored = self.responses.get(self._scope(caller), {}).get(key)
        if stored is None:
            return None
        if stored["path"] != req.path or stored["body"] != canonical(body):
            raise conflict("idempotency_key_reuse", "this key was used for another request")
        return stored["status"], stored["response"]

    @staticmethod
    def _scope(caller: tuple) -> str:
        return f"{caller[0]}:{caller[1] or ''}"

    def _stale(self, at: int) -> None:
        if at < self.state.at:
            raise conflict("stale_time", f"at {at} is before the latest accepted at "
                                         f"{self.state.at}")

    def _stale_report(self, courier: Courier, event, order_id, at: int) -> None:
        """Stage 3, Late reports: a report may be below the highest accepted `at`; it is
        stale only before the courier's previous accepted report or, for `picked_up`, before
        the order was dispatched to it."""
        if courier.reported_at is not None and at < courier.reported_at:
            raise conflict("stale_time", f"at {at} is before this courier's previous report "
                                         f"at {courier.reported_at}")
        order = self.state.orders.get(order_id)
        if event in PICKUP_EVENTS and order_id in courier.order_ids \
                and order.dispatched_at is not None and at < order.dispatched_at:
            raise conflict("stale_time", f"at {at} is before the order was dispatched at "
                                         f"{order.dispatched_at}")

    def _keyed(self, req, caller, body, work):
        """Run a keyed mutation: replay a repeat, else run `work` and store its response
        durably together with the changes it made."""
        repeat = self._key(req, caller, body)
        if repeat is not None:
            return repeat
        self._touched_orders, self._touched_couriers, self._new_ledger = {}, {}, []
        self._gone_ledger = []
        self._routes_before = {}
        before = self.state.at
        try:
            status, response = work()
        except ApiError as error:
            status, response = error.status, error.body()
        record = {"response": [self._scope(caller), req.headers["idempotency-key"],
                               {"path": req.path, "body": canonical(body),
                                "status": status, "response": response}],
                  "plan": self.state.plan}
        if status < 300:
            record.update(
                at=self.state.at, next_order=self.state.next_order,
                orders=[asdict(o) for o in self._touched_orders.values()],
                couriers=[asdict(c) for c in self._touched_couriers.values()],
                ledger=self._new_ledger, unledger=self._gone_ledger)
        else:
            self.state.at = before
        self.store.commit(record)
        self.responses.setdefault(record["response"][0], {})[record["response"][1]] = \
            record["response"][2]
        return status, response

    # ======================================================================
    # §4 reset, §11 export / import
    def _reset(self, req):
        body = self._json(req)
        state = self._parse_reset(body)
        self.state, self.responses = state, {}
        self.store.snapshot(self.state, self.responses)
        return 204, None

    @staticmethod
    def _parse_reset(body) -> State:
        require_object(body, "body", ("restaurants", "couriers", "customers", "ops_token"),
                       ("traffic",))
        state = State(ops_token=require_str(body["ops_token"], "ops_token"), seeded=True)
        if "traffic" in body:
            state.traffic = _parse_traffic(body["traffic"])
        tokens = {state.ops_token}
        for i, raw in enumerate(require_list(body["restaurants"], "restaurants")):
            where = f"restaurants[{i}]"
            require_object(raw, where, ("restaurant_id", "location", "prep_seconds"))
            rid = require_str(raw["restaurant_id"], f"{where}.restaurant_id")
            x, y = require_location(raw["location"], f"{where}.location")
            prep = require_int(raw["prep_seconds"], f"{where}.prep_seconds", 0)
            if rid in state.restaurants:
                raise invalid(f"{where}.restaurant_id is repeated")
            state.restaurants[rid] = Restaurant(rid, x, y, prep)
        for i, raw in enumerate(require_list(body["couriers"], "couriers")):
            where = f"couriers[{i}]"
            require_object(raw, where, ("courier_id", "location", "token"),
                           ("capacity", "shift"))
            cid = require_str(raw["courier_id"], f"{where}.courier_id")
            x, y = require_location(raw["location"], f"{where}.location")
            token = require_str(raw["token"], f"{where}.token")
            capacity = require_int(raw.get("capacity", 1), f"{where}.capacity", 1, 4)
            if cid in state.couriers or token in tokens:
                raise invalid(f"{where} repeats an id or a token")
            tokens.add(token)
            shift = _parse_shift(raw["shift"], f"{where}.shift") if "shift" in raw else None
            state.couriers[cid] = Courier(cid, token, x, y, capacity=capacity, shift=shift)
        for i, raw in enumerate(require_list(body["customers"], "customers")):
            where = f"customers[{i}]"
            require_object(raw, where, ("customer_id", "token"))
            uid = require_str(raw["customer_id"], f"{where}.customer_id")
            token = require_str(raw["token"], f"{where}.token")
            if uid in state.customers or token in tokens:
                raise invalid(f"{where} repeats an id or a token")
            tokens.add(token)
            state.customers[uid] = token
        state.reindex()
        return state

    def _export(self):
        return 200, export_document(self.state, self.responses)

    def _import(self, req):
        self.state, self.responses = parse_import(self._json(req))
        self.store.snapshot(self.state, self.responses)
        return 204, None

    # ======================================================================
    # §6 orders
    def _place(self, req, caller):
        body = self._json(req)
        require_object(body, "body", ("restaurant_id", "dropoff", "price", "at"),
                       ("scheduled_for", "second_restaurant_id"))
        if not isinstance(body["restaurant_id"], str) \
                or body["restaurant_id"] not in self.state.restaurants:
            raise invalid("restaurant_id is not a known restaurant")
        second = None
        if "second_restaurant_id" in body:
            # stage 4, Two-restaurant orders: a known restaurant other than restaurant_id
            other = body["second_restaurant_id"]
            if not isinstance(other, str) or other not in self.state.restaurants \
                    or other == body["restaurant_id"]:
                raise invalid("second_restaurant_id must be a known restaurant other than "
                              "restaurant_id")
            second = self.state.restaurants[other]
        dx, dy = require_location(body["dropoff"], "dropoff")
        price = require_int(body["price"], "price", 1000, 100000)
        at = require_int(body["at"], "at", 0)
        place = self.state.restaurants[body["restaurant_id"]]
        scheduled = None
        if "scheduled_for" in body:
            # stage 3, Scheduled orders: no earlier than the restaurant can have it ready
            scheduled = require_int(body["scheduled_for"], "scheduled_for",
                                    at + place.prep_seconds)

        def work():
            self._stale(at)
            ready = at + place.prep_seconds if scheduled is None else scheduled
            order = Order(order_id=f"o{self.state.next_order:06d}", customer_id=caller[1],
                          restaurant_id=place.restaurant_id, dx=dx, dy=dy, price=price,
                          placed_at=at, ready_at=ready, scheduled_for=scheduled,
                          promised_by=ready + self.state.travel(place.x, place.y, dx, dy,
                                                                ready) + 900)
            if second is not None:
                self._second_restaurant(order, place, second)
            self.state.at = at
            if not self.policy.admit(self.state, order):
                raise conflict("no_capacity", "the service cannot take this order now")
            self.state.next_order += 1
            self.state.add_order(order)
            self._touched_orders[order.order_id] = order
            dispatches, routes = self._decide()
            return 201, {"order": live_order(self.state, order), "dispatches": dispatches, "routes": routes}
        return self._keyed(req, caller, body, work)

    def _second_restaurant(self, order: Order, place: Restaurant, second: Restaurant) -> None:
        """Stage 4, Two-restaurant orders: the second restaurant's ready time, and the promise
        from the later of the two ready times, both legs at the rate in force then."""
        travel = self.state.travel
        order.second_restaurant_id = second.restaurant_id
        order.second_ready_at = (order.placed_at + second.prep_seconds
                                 if order.scheduled_for is None else order.scheduled_for)
        ready = max(order.ready_at, order.second_ready_at)
        order.promised_by = (ready + travel(place.x, place.y, second.x, second.y, ready)
                             + travel(second.x, second.y, order.dx, order.dy, ready) + 900)

    def _get_order(self, req, caller):
        order = self.state.orders.get(req.parts[1])
        if order is None or (caller[0] == "customer" and order.customer_id != caller[1]):
            raise not_found("no such order")
        if "as_of" in req.query:
            return 200, past.order_as_of(self.state, order, req.values("as_of"))
        return 200, live_order(self.state, order)

    def _cancel(self, req, caller):
        """Stage 4, Cancellations: a `placed` order becomes `cancelled`; any other is
        `409 too_late`. Another customer's order is `404`, like an unknown one."""
        order = self.state.orders.get(req.parts[1])
        if order is None or order.customer_id != caller[1]:
            raise not_found("no such order")
        body = self._json(req)
        require_object(body, "body", ("at",))
        at = require_int(body["at"], "at", 0)

        def work():
            self._stale(at)
            if order.status != PLACED:
                raise conflict("too_late", f"the order is {order.status}, no longer placed")
            self.state.at = at
            order.status, order.cancelled_at = CANCELLED, at
            del self.state.waiting[order.order_id]
            self._touched_orders[order.order_id] = order
            self._release(None, [order.order_id])
            dispatches, routes = self._decide()
            return 200, {"order": live_order(self.state, order), "dispatches": dispatches,
                         "routes": routes}
        return self._keyed(req, caller, body, work)

    def _page(self, req, known: dict):
        """`limit` and `after` query parameters."""
        limit = req.query.get("limit", "50")
        if not limit.isdigit() or not 1 <= int(limit) <= 200:
            raise invalid("limit must be an integer from 1 to 200")
        after = req.query.get("after")
        if after is not None and after not in known:
            raise invalid("after is not a known order_id")
        return int(limit), (known[after] + 1 if after is not None else 0)

    def _list_orders(self, req, _caller):
        status = req.query.get("status")
        if status is not None and status not in ORDER_STATUSES:
            raise invalid("status is not an order status")
        limit, start = self._page(req, self.state.order_index)
        rows, more = [], False
        for order in list(self.state.orders.values())[start:]:
            if status is not None and order.status != status:
                continue
            if len(rows) == limit:
                more = True
                break
            rows.append(live_order(self.state, order))
        return 200, {"orders": rows, "has_more": more}

    # ======================================================================
    # §7 couriers
    def _get_courier(self, req, caller):
        courier_id = req.parts[1]
        if caller[0] == "courier" and caller[1] != courier_id:
            raise ApiError(403, "forbidden", "a courier reads only its own record")
        courier = self.state.couriers.get(courier_id)
        if courier is None:
            raise not_found("no such courier")
        return 200, courier.public()

    def _list_couriers(self, _req, _caller):
        return 200, {"couriers": [c.public() for _, c in sorted(self.state.couriers.items())]}

    def _report(self, req, caller):
        courier_id = req.parts[1]
        if caller[1] != courier_id:
            raise ApiError(403, "forbidden", "a courier reports only for itself")
        courier = self.state.couriers[courier_id]
        body = self._json(req)
        if not isinstance(body, dict) \
                or body.get("event") not in (*EVENT_ACTIONS, "offline", "undo"):
            raise invalid("event must be picked_up, second_picked_up, delivered, offline or undo")
        if body["event"] == "offline":
            require_object(body, "body", ("event", "at"))     # an order_id is refused
            return self._offline(req, caller, courier, require_int(body["at"], "at", 0), body)
        require_object(body, "body", ("event", "order_id", "at"))
        if not isinstance(body["order_id"], str):
            raise invalid("order_id must be a string")
        at = require_int(body["at"], "at", 0)
        if body["event"] == "undo":
            return self._undo(req, caller, courier, at, body)

        def work():
            self._stale_report(courier, body["event"], body["order_id"], at)
            order_id = body["order_id"]
            if order_id not in courier.order_ids:
                raise conflict("wrong_order", "this courier does not hold that order")
            action = EVENT_ACTIONS[body["event"]]
            if courier.route[0] != stop(order_id, action):
                raise conflict("wrong_state", "that is not the first stop of the route")
            order = self.state.orders[order_id]
            if action in PICKUPS and at < stop_place(self.state, order, action)[2]:
                raise conflict("not_ready", "the order is not ready yet")
            # stage 3, Late reports: the stop takes effect at the report's own `at`, but the
            # highest accepted `at` never goes down; dispatches below are made at it.
            self.state.at = max(self.state.at, at)
            courier.reported_at = at
            self._routes_before[courier.courier_id] = list(courier.route)
            # stage 4, Undoing a report: what this report changes, so an undo can put it back
            # (`dispatched` grows with every dispatch to the courier until its next report)
            courier.last_report = {
                "order_id": order_id, "event": body["event"], "at": at,
                "x": courier.x, "y": courier.y, "count": courier.delivered_count,
                "index": courier.order_ids.index(order_id), "dispatched": [], "pays": {}}
            courier.last_report["pays"] = self._travel(courier, order, action)
            courier.route.pop(0)
            courier.on_way, courier.left_at = False, None   # it has not left yet
            if action == PICKUP:
                order.picked_up_at = at
            elif action == SECOND_PICKUP:
                order.second_picked_up_at = at
            else:
                self._deliver(courier, order, at)
            if action in PICKUPS and order.both_picked_up():
                order.status = PICKED_UP    # stage 4: once both pickups are reported
            self._touched_orders[order.order_id] = order
            self._touched_couriers[courier.courier_id] = courier
            dispatches, routes = self._decide()
            return 200, {"courier": courier.public(), "dispatches": dispatches,
                         "routes": routes}
        return self._keyed(req, caller, body, work)

    def _offline(self, req, caller, courier: Courier, at: int, body):
        """Stage 4, Couriers going offline: for the rest of the day. The orders it has
        picked nothing up for go back to `placed`; it keeps the rest and finishes its route,
        which may be reordered, as it has not left for its next stop yet."""
        def work():
            self._stale(at)                     # never late
            if courier.offline:
                raise conflict("wrong_state", "the courier is already offline")
            self.state.at = at
            self._changing(courier)
            courier.offline, courier.last_report, courier.reported_at = True, None, at
            courier.on_way, courier.left_at = False, None
            released = [self.state.orders[i] for i in courier.order_ids
                        if self.state.orders[i].picked_nothing_up()]
            for order in released:
                self._unassign(courier, order)
            self._release(courier.courier_id, [o.order_id for o in released])
            dispatches, routes = self._decide()
            return 200, {"courier": courier.public(), "dispatches": dispatches,
                         "routes": routes}
        return self._keyed(req, caller, body, work)

    def _undo(self, req, caller, courier: Courier, at: int, body):  # pylint: disable=too-many-arguments
        """Stage 4, Undoing a report: put back what the courier's last stop report changed.
        The stop is first in its route again and the courier sets out for it now, from where
        it was before that report; the orders dispatched to it since go back to `placed`."""
        def work():
            self._stale(at)                     # never late
            taken = courier.last_report
            if taken is None:
                raise conflict("wrong_state", "the courier's last report is not a stop report")
            if body["order_id"] != taken["order_id"]:
                raise conflict("wrong_order", "the courier's last report is for another order")
            self.state.at = at
            self._changing(courier)
            order, action = self.state.orders[taken["order_id"]], EVENT_ACTIONS[taken["event"]]
            released = [self.state.orders[i] for i in taken["dispatched"]
                        if i in courier.order_ids and self.state.orders[i].picked_nothing_up()]
            for other in released:
                self._unassign(courier, other)
            for held_id, share in taken["pays"].items():
                held = self.state.orders[held_id]
                held.pay -= share
                self._touched_orders[held_id] = held
            if action == PICKUP:
                order.picked_up_at = None
            elif action == SECOND_PICKUP:
                order.second_picked_up_at = None
            else:   # held again, in its place; its ledger entry and the count go back
                order.delivered_at = None
                courier.order_ids.insert(taken["index"], order.order_id)
                courier.delivered_count = taken["count"]
                self.state.remove_ledger(order.order_id)
                self._gone_ledger.append(order.order_id)
            order.status = PICKED_UP if order.both_picked_up() else DISPATCHED
            courier.x, courier.y = taken["x"], taken["y"]
            courier.route = [stop(order.order_id, action)] + courier.route
            courier.on_way, courier.left_at = True, at      # it sets out for the stop again
            courier.last_report, courier.reported_at = None, at
            self._touched_orders[order.order_id] = order
            self._release(courier.courier_id, [o.order_id for o in released])
            dispatches, routes = self._decide()
            return 200, {"courier": courier.public(), "dispatches": dispatches,
                         "routes": routes}
        return self._keyed(req, caller, body, work)

    def _unassign(self, courier: Courier, order: Order) -> None:
        """Stage 4: give an order its courier has picked nothing up for back to `placed`:
        `courier_id` and `dispatched_at` null again, its stops out of the route, waiting to
        be dispatched again (to anyone), and the return kept in its `assignments`."""
        self._changing(courier)
        order.status, order.courier_id, order.dispatched_at = PLACED, None, None
        order.assignments.append([self.state.at, None])
        courier.order_ids.remove(order.order_id)
        courier.route = [s for s in courier.route if s["order_id"] != order.order_id]
        self.state.requeue(order.order_id)
        self._touched_orders[order.order_id] = order

    def _travel(self, courier: Courier, order: Order, action: str) -> dict:
        """The leg to the stop just reached: the orders on board when the courier left
        share its pay, and the courier is now at the stop (stage 2, Shared travel). Returns
        the pay added to each order."""
        x, y, _ = stop_place(self.state, order, action)
        aboard = [self.state.orders[i] for i in courier.order_ids
                  if self.state.orders[i].aboard()]
        added = {}
        if aboard:
            share = 10 * blocks(courier.x, courier.y, x, y) // len(aboard)
            for held in aboard:
                held.pay += share
                added[held.order_id] = share
                self._touched_orders[held.order_id] = held
        courier.x, courier.y = x, y
        return added

    def _deliver(self, courier: Courier, order: Order, at: int) -> None:
        order.status, order.delivered_at = DELIVERED, at
        courier.order_ids.remove(order.order_id)
        courier.delivered_count += 1
        restaurant, second, pay, platform = split_two(order.price, order.pay)
        if order.second_restaurant_id is None:
            restaurant, second = restaurant + second, 0
        entry = {"order_id": order.order_id, "courier_id": courier.courier_id,
                 "restaurant_id": order.restaurant_id, "price": order.price,
                 "restaurant": restaurant, "courier": pay, "platform": platform,
                 "second_restaurant_id": order.second_restaurant_id,
                 "second_restaurant": second}
        self.state.add_ledger(entry)
        self._new_ledger.append(entry)

    # ======================================================================
    # §8 dispatches
    def _tick(self, req, caller):
        body = self._json(req)
        require_object(body, "body", ("at",))
        at = require_int(body["at"], "at", 0)

        def work():
            self._stale(at)
            self.state.at = at
            dispatches, routes = self._decide()
            return 200, {"dispatches": dispatches, "routes": routes}
        return self._keyed(req, caller, body, work)

    def _decide(self) -> tuple[list, list]:
        """Ask the policy for dispatches and routes and apply those the rules allow, make
        sure no courier on shift is left idle while an accepted order is undispatched past
        its promised_by (§1.4; stage 3, Shifts), then answer `(dispatches, routes)`: every courier whose route
        this request changed, in courier_id order."""
        state, made = self.state, []
        decided = self.policy.decide(state)
        planned, proposed = (decided, {}) if isinstance(decided, list) else decided
        for courier_id, order_id in planned:
            courier, order = state.couriers.get(courier_id), state.orders.get(order_id)
            if courier is None or order is None or not courier.has_room() \
                    or order_id not in state.waiting or not state.available(courier):
                continue        # never act on a dispatch the rules forbid
            self._dispatch(courier, order, made)
        for courier_id, stops in sorted(proposed.items()):
            courier = state.couriers.get(courier_id)
            if courier is not None:
                self._reroute(courier, stops)
        overdue = sorted((state.orders[i] for i in state.waiting
                          if state.orders[i].promised_by < state.at),
                         key=lambda o: (o.promised_by, o.order_id))
        for order in overdue:
            idle = [c for c in state.idle_couriers() if state.available(c)]
            if not idle:
                break
            place = state.restaurants[order.restaurant_id]
            nearest = min(idle, key=lambda c: (state.travel(c.x, c.y, place.x, place.y,
                                                            state.at),
                                               c.courier_id))
            self._dispatch(nearest, order, made)
        routes = []
        for courier_id, before in sorted(self._routes_before.items()):
            courier = state.couriers[courier_id]
            if courier.route and not courier.on_way:
                courier.on_way, courier.left_at = True, state.at   # it leaves now
            if courier.route != before:
                routes.append({"courier_id": courier_id,
                               "stops": [dict(s) for s in courier.route]})
        return made, routes

    def _release(self, courier_id: str | None, order_ids: list) -> None:
        """Stage 4: tell the policy, if it wants to know, that the core sent `order_ids` back
        to `placed` from `courier_id` (offline, undo) or cancelled them (no courier); called
        before `decide` in the same request. Policies of stages 1-3 have no `release`."""
        hook = getattr(self.policy, "release", None)
        if hook is not None:
            hook(self.state, courier_id, list(order_ids))

    def _changing(self, courier: Courier) -> None:
        """Remember a courier's route as it was before this request first changed it."""
        self._routes_before.setdefault(courier.courier_id, list(courier.route))
        self._touched_couriers[courier.courier_id] = courier

    def _dispatch(self, courier: Courier, order: Order, made: list) -> None:
        at = self.state.at
        self._changing(courier)
        order.status, order.courier_id, order.dispatched_at = DISPATCHED, courier.courier_id, at
        order.assignments.append([at, courier.courier_id])
        courier.order_ids.append(order.order_id)
        if courier.last_report is not None:     # stage 4: an undo of that report releases it
            courier.last_report["dispatched"].append(order.order_id)
        courier.route += [stop(order.order_id, action)
                          for action in (*order.pickups(), DROPOFF)]
        del self.state.waiting[order.order_id]
        made.append({"courier_id": courier.courier_id, "order_id": order.order_id})
        self._touched_orders[order.order_id] = order

    def _reroute(self, courier: Courier, stops) -> None:
        """Replace a courier's route with `stops` if it is a valid route for the orders it
        holds and keeps the next stop of a courier on its way; otherwise keep it."""
        try:
            route = [stop(item["order_id"], item["action"]) if isinstance(item, dict)
                     else stop(*item) for item in stops]
        except (TypeError, ValueError, KeyError):
            return
        need = []
        for item in courier.route:
            need.append((item["order_id"], item["action"]))
        if sorted(need) != sorted((s["order_id"], s["action"]) for s in route):
            return
        pending = set(need)
        for item in route:
            here = (item["order_id"], item["action"])
            pending.discard(here)
            if item["action"] == DROPOFF and any(
                    (item["order_id"], kind) in pending for kind in PICKUPS):
                return          # a dropoff before a pickup of its order
        if courier.on_way and route[:1] != courier.route[:1]:
            return
        if route != courier.route:
            self._changing(courier)
            courier.route = route

    # ======================================================================
    # §9 ledger and summary
    def _ledger(self, req, _caller):
        limit, start = self._page(req, self.state.ledger_index)
        rows = self.state.ledger[start:start + limit]
        return 200, {"entries": rows, "has_more": start + limit < len(self.state.ledger)}

    def _summary(self, req, _caller):
        if "as_of" in req.query:
            return 200, past.summary_as_of(self.state, req.values("as_of"))
        state = self.state
        value = cancelled = 0
        for order in state.orders.values():
            if order.status == CANCELLED:
                cancelled += 1          # value 0, even if it had been counted as lost
            elif order.delivered_at is not None:
                value += order_value(order.price, order.promised_by, order.delivered_at)
            elif state.at > order.promised_by + 1800:
                value += order_value(order.price, order.promised_by, None)
        totals = [0, 0, 0]
        for entry in state.ledger:
            totals[0] += entry["restaurant"] + entry.get("second_restaurant", 0)
            totals[1] += entry["courier"]
            totals[2] += entry["platform"]
        return 200, {"at": state.at, "accepted": len(state.orders),
                     "delivered": len(state.ledger), "value": value,
                     "restaurant_total": totals[0], "courier_total": totals[1],
                     "platform_total": totals[2], "cancelled": cancelled}


# The stop each report event makes (stage 2; stage 4 adds `second_picked_up`).
EVENT_ACTIONS = {"picked_up": PICKUP, "second_picked_up": SECOND_PICKUP, "delivered": DROPOFF}
PICKUP_EVENTS = ("picked_up", "second_picked_up")


def _parse_traffic(value) -> list:
    """The reset's `traffic` table (stage 3, Traffic), kept as [[from, seconds_per_block]]."""
    table = []
    for i, raw in enumerate(require_list(value, "traffic")):
        where = f"traffic[{i}]"
        require_object(raw, where, ("from", "seconds_per_block"))
        start = require_int(raw["from"], f"{where}.from", 0)
        rate = require_int(raw["seconds_per_block"], f"{where}.seconds_per_block", 5, 120)
        if (not table and start != 0) or (table and start <= table[-1][0]):
            raise invalid(f"{where}.from must be 0 for the first entry and rise strictly")
        table.append([start, rate])
    if not table:
        raise invalid("traffic must have at least one entry")
    return table


def _parse_shift(value, where: str) -> dict:
    """A courier's `shift` (stage 3, Shifts): integers with 0 <= start < end."""
    require_object(value, where, ("start", "end"))
    start = require_int(value["start"], f"{where}.start", 0)
    end = require_int(value["end"], f"{where}.end", 0)
    if start >= end:
        raise invalid(f"{where}.start must be before its end")
    return {"start": start, "end": end}
