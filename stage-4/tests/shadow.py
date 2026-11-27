"""An independent model of a stage-2 day, rebuilt only from the service's own answers, and a
small driver that plays the courier apps the way stage-2.md says they behave.

`Shadow.apply` checks every 200/201 answer against the Capacity, Routes, Reports, courier
record and Shared travel sections of stage-2.md, and keeps what the spec says each courier
holds, its route, whether it is on its way and each order's travel pay. `Shadow.verify`
compares the service's records (GET /couriers, /ledger, /summary) with it.

`Driver` places orders, ticks every 60 s and makes each courier follow the route it is
given: it leaves at the `at` of the response that gives it a route, reaches a stop
`travel_seconds` later, waits for `ready_at` at a pickup, reports, and after the response
to that report leaves at once for its new first stop.
"""
from __future__ import annotations

import heapq

from conftest import R1, R2, U1, U2, expect, town_body

LATE = 1800


def travel(a: dict, b: dict) -> int:
    """stage-1 §3 travel_seconds: 20 s per block."""
    return 20 * blocks(a, b)


def blocks(a: dict, b: dict) -> int:
    return abs(a["x"] - b["x"]) + abs(a["y"] - b["y"])


# stage 4, Two-restaurant orders: the order object's fields for an order from one restaurant
SECOND_NONE = {"second_restaurant_id": None, "second_ready_at": None, "second_picked_up_at": None}


def split(price: int, pay: int) -> dict:
    """stage-1 §9 with the stage-2 courier part: min(600 + pay, price - restaurant)."""
    restaurant = price * 70 // 100
    courier = min(600 + pay, price - restaurant)
    return {"restaurant": restaurant, "courier": courier,
            "platform": price - restaurant - courier}


def value(price: int, promised_by: int, delivered_at: int | None) -> int:
    """stage-1 §9 order value; `delivered_at` None for an order that never arrived."""
    if delivered_at is None or delivered_at - promised_by > LATE:
        return -(price // 2)
    late = delivered_at - promised_by
    return price if late <= 0 else price * (LATE - late) // LATE


def stop_dict(stop: tuple) -> dict:
    return {"order_id": stop[0], "action": stop[1]}


def mixed_town(capacities=(1, 2, 3, 4)) -> dict:
    couriers = []
    for i, cap in enumerate(capacities):
        couriers.append({"courier_id": f"c{i + 1}", "capacity": cap, "token": f"tok-c{i + 1}",
                         "location": {"x": 100 + 70 * i, "y": 100 + 70 * i}})
    return town_body(couriers=couriers)


def busy_orders(n=40, start=100, every=45):
    """Orders at both restaurants, close in time, so that couriers have several to hold."""
    out = []
    for i in range(n):
        rid = "r1" if i % 3 else "r2"
        base = (R1 if rid == "r1" else R2)["location"]
        drop = {"x": base["x"] + (7 * i) % 40 - 20, "y": base["y"] + (11 * i) % 30 - 15}
        out.append((start + every * i, rid, drop, 6000 + 100 * (i % 7),
                    U1["token"] if i % 2 else U2["token"]))
    return out


class Shadow:  # pylint: disable=too-many-instance-attributes
    """What the spec says the day is, from the reset body and the answers alone."""

    def __init__(self, reset_body: dict):
        self.places = {r["restaurant_id"]: r["location"] for r in reset_body["restaurants"]}
        self.couriers = {}
        for c in reset_body["couriers"]:
            self.couriers[c["courier_id"]] = {
                "capacity": c.get("capacity", 1), "held": [], "route": [],
                "on_way": False, "location": dict(c["location"]), "delivered_count": 0,
                "token": c["token"], "shift": c.get("shift"), "offline": False}
        self.orders: dict = {}
        self.ledger: list = []
        self.at = 0
        self.loads_seen: set = set()     # n of every paid leg, to tell which floors ran
        self.batched_responses = 0       # responses naming one courier in several dispatches
        self.reordered = 0               # `routes` items that changed a courier's stop order
        self.history: list = []          # (at, kind, order_id, courier_id) for as_of oracles
        self.assignments: dict = {}      # stage 4: order_id -> [[at, courier_id or None], ...]

    def seed(self, orders: list, couriers: dict, ledger: list, at: int) -> None:
        """Start from a day already under way (an imported stage-1 export): its order
        records, courier records (each holding at most one order, so capacity 1), ledger and
        highest accepted `at`. Every courier holding an order is on its way."""
        self.at = at
        for o in orders:
            # stage-3 Upgrades: no order of an earlier stage's export is scheduled
            # stage 4: and none of them is from two restaurants
            self.orders[o["order_id"]] = {"scheduled_for": None, **SECOND_NONE,
                                          "cancelled_at": None, **o, "pay": 0}
            if o["dispatched_at"] is not None:
                self.assignments[o["order_id"]] = [[o["dispatched_at"], o["courier_id"]]]
        for cid, rec in couriers.items():
            c = self.couriers[cid]
            c.update(location=dict(rec["location"]), delivered_count=rec["delivered_count"])
            oid = rec["order_id"]
            if oid is not None:
                c["held"] = [oid]
                c["route"] = ([] if self.orders[oid]["picked_up_at"] is not None
                              else [(oid, "pickup")]) + [(oid, "dropoff")]
                c["on_way"] = True
        self.ledger = list(ledger)

    # -- the spec's views ----------------------------------------------------
    def record(self, courier_id: str) -> dict:
        """The courier record (stage 2; stage 3 adds `shift`, stage 4 `offline`)."""
        c = self.couriers[courier_id]
        route = [stop_dict(s) for s in c["route"]]
        return {"courier_id": courier_id,
                "status": "idle" if not route else
                ("to_pickup" if route[0]["action"] == "pickup" else "to_dropoff"),
                "location": c["location"], "order_id": route[0]["order_id"] if route else None,
                "delivered_count": c["delivered_count"], "capacity": c["capacity"],
                "order_ids": list(c["held"]), "route": route, "shift": c["shift"],
                "offline": c["offline"]}

    def summary(self) -> dict:
        done = [o for o in self.orders.values() if o["delivered_at"] is not None]
        settled = [value(o["price"], o["promised_by"], o["delivered_at"])
                   for o in self.orders.values()
                   if o["delivered_at"] is not None or self.at > o["promised_by"] + LATE]
        return {"at": self.at, "accepted": len(self.orders), "delivered": len(done),
                "value": sum(settled),
                "cancelled": 0,                  # stage 4: a shadow day cancels nothing
                "restaurant_total": sum(e["restaurant"] for e in self.ledger),
                "courier_total": sum(e["courier"] for e in self.ledger),
                "platform_total": sum(e["platform"] for e in self.ledger),
                "cancelled": sum(o.get("cancelled_at") is not None
                                 for o in self.orders.values())}

    def where(self, stop: tuple) -> dict:
        order = self.orders[stop[0]]
        return self.places[order["restaurant_id"]] if stop[1] == "pickup" else order["dropoff"]

    def waiting(self) -> list:
        return [i for i, o in self.orders.items() if o["courier_id"] is None]

    # -- answers ---------------------------------------------------------------
    def apply(self, at: int, answer: dict, *, order: dict | None = None,
              report: tuple | None = None) -> None:
        """Check and apply one 200/201 answer of POST /orders (`order` is its new order),
        a courier report (`report` = (courier_id, event, order_id)) or a tick."""
        self.at = max(self.at, at)
        assert "routes" in answer and isinstance(answer["routes"], list), \
            f"stage-2 Routes: every 200/201 answer carries `routes`: {answer}"
        assert isinstance(answer.get("dispatches"), list), answer
        reporter = None
        if order is not None:
            assert set(answer) == {"order", "dispatches", "routes"}, sorted(answer)
            oid = order["order_id"]
            assert oid not in self.orders, f"order id {oid} reused"
            self.orders[oid] = {**order, "courier_id": None, "dispatched_at": None,
                                "picked_up_at": None, "delivered_at": None, "pay": 0}
            self.history.append((at, "placed", oid, None))
        if report is not None:
            assert set(answer) == {"courier", "dispatches", "routes"}, sorted(answer)
            reporter, event, oid = report
            self._report(at, reporter, event, oid)
        self._dispatches(at, answer["dispatches"])
        self._routes(at, answer["routes"], reporter)
        for c in self.couriers.values():
            if c["route"]:
                c["on_way"] = True        # a response leaves it with a route
        if reporter is not None:
            assert answer["courier"] == self.record(reporter), \
                ("Reports: the courier is shown as this response's dispatches and routes "
                 f"leave it", answer["courier"], self.record(reporter))
        self._invariants()

    def _report(self, at, courier_id, event, oid):
        c = self.couriers[courier_id]
        if event == "offline":
            self._offline(at, courier_id)
            return
        action = {"picked_up": "pickup", "delivered": "dropoff"}[event]
        assert c["route"] and c["route"][0] == (oid, action), \
            (f"Reports: a report is allowed only for the route's first stop; {courier_id} "
             f"reported {event} {oid} with route {c['route']}")
        order = self.orders[oid]
        if action == "pickup":
            assert at >= order["ready_at"], "Reports: picked_up still needs at >= ready_at"
        there = self.where((oid, action))
        aboard = [i for i in c["held"] if self.orders[i]["picked_up_at"] is not None]
        if aboard:   # Shared travel: the leg is shared by the orders on board when leaving
            self.loads_seen.add(len(aboard))
            for i in aboard:
                self.orders[i]["pay"] += 10 * blocks(c["location"], there) // len(aboard)
        c["route"].pop(0)
        c["on_way"] = False
        c["location"] = dict(there)
        if action == "pickup":
            order["picked_up_at"] = at
            self.history.append((at, "picked_up", oid, courier_id))
        else:
            order["delivered_at"] = at
            c["held"].remove(oid)
            c["delivered_count"] += 1
            self.ledger.append({"order_id": oid, "courier_id": courier_id,
                                "restaurant_id": order["restaurant_id"],
                                "price": order["price"], **split(order["price"], order["pay"]),
                                # stage 4: an order from one restaurant
                                "second_restaurant_id": None, "second_restaurant": 0})
            self.history.append((at, "delivered", oid, courier_id))

    def _offline(self, at, courier_id):
        """stage-4 "Couriers going offline": every order it holds and has picked nothing up
        for goes back to `placed`, its stops leaving the route; it keeps the rest."""
        c = self.couriers[courier_id]
        assert not c["offline"], "Couriers going offline: a second offline is wrong_state"
        c["offline"], c["on_way"] = True, False
        for oid in [i for i in c["held"] if self.orders[i]["picked_up_at"] is None]:
            c["held"].remove(oid)
            c["route"] = [s for s in c["route"] if s[0] != oid]
            self.orders[oid].update(courier_id=None, dispatched_at=None)
            self.assignments[oid].append([at, None])
            self.history.append((at, "returned", oid, courier_id))

    def _dispatches(self, at, dispatches):
        named = [d.get("order_id") for d in dispatches]
        assert len(named) == len(set(named)), f"a response names an order twice: {dispatches}"
        per_courier: dict = {}
        for d in dispatches:
            assert set(d) == {"courier_id", "order_id"}, d
            cid, oid = d["courier_id"], d["order_id"]
            assert cid in self.couriers and oid in self.orders, f"unknown in dispatch {d}"
            c, order = self.couriers[cid], self.orders[oid]
            assert order["courier_id"] is None, f"invariant 3: {oid} was already dispatched"
            assert not c["offline"], f"Couriers going offline: a dispatch names offline {cid}"
            assert len(c["held"]) < c["capacity"], \
                f"invariant 3: {cid} holds {len(c['held'])} of {c['capacity']}"
            order.update(courier_id=cid, dispatched_at=at)
            self.assignments.setdefault(oid, []).append([at, cid])
            c["held"].append(oid)
            c["route"] += [(oid, "pickup"), (oid, "dropoff")]   # added to the end
            per_courier[cid] = per_courier.get(cid, 0) + 1
            self.history.append((at, "dispatched", oid, cid))
        if any(n > 1 for n in per_courier.values()):
            self.batched_responses += 1

    def _routes(self, at, routes, reporter):  # pylint: disable=unused-argument
        named = set()
        for item in routes:
            assert set(item) == {"courier_id", "stops"}, item
            cid = item["courier_id"]
            assert cid in self.couriers, f"route for unknown courier {item}"
            assert cid not in named, f"a response names courier {cid} in two routes"
            named.add(cid)
            stops = [(s["order_id"], s["action"]) for s in item["stops"]]
            assert all(set(s) == {"order_id", "action"} for s in item["stops"]), item
            c = self.couriers[cid]
            assert sorted(stops) == sorted(c["route"]), \
                (f"Routes: {cid}'s route must hold exactly the stops its held orders still "
                 f"need: {c['route']}, got {stops}")
            for oid, action in stops:
                if action == "pickup":
                    assert stops.index((oid, "pickup")) < stops.index((oid, "dropoff")), \
                        f"Routes: {oid}'s pickup must come before its dropoff: {stops}"
            if c["on_way"] and cid != reporter:
                assert stops[0] == c["route"][0], \
                    (f"A courier on its way keeps its next stop: {cid} was going to "
                     f"{c['route'][0]}, new route {stops}")
            if stops != c["route"]:
                self.reordered += 1
            c["route"] = stops

    def _invariants(self):
        for cid, c in self.couriers.items():
            assert len(c["held"]) <= c["capacity"], f"invariant 2: {cid} {c['held']}"
            want = []
            for oid in c["held"]:
                if self.orders[oid]["picked_up_at"] is None:
                    want.append((oid, "pickup"))
                want.append((oid, "dropoff"))
            assert sorted(want) == sorted(c["route"]), (cid, want, c["route"])
        overdue = [i for i in self.waiting() if self.orders[i]["promised_by"] < self.at]
        idle = [cid for cid, c in self.couriers.items()        # stage 4: not offline
                if not c["held"] and not c["offline"]]
        assert not (overdue and idle), \
            f"invariant 4: at {self.at} {idle} idle while {overdue} wait past promised_by"

    # -- the service's records against the model -------------------------------
    def verify(self, svc, ops: str) -> None:
        listed = expect(svc.req("GET", "/couriers", token=ops), 200).json()
        assert set(listed) == {"couriers"}
        want = [self.record(cid) for cid in sorted(self.couriers)]
        assert listed["couriers"] == want
        entries, after = [], None
        while True:
            page = expect(svc.req("GET", "/ledger", token=ops,
                                  params={"limit": 200, **({"after": after} if after else {})}),
                          200).json()
            entries += page["entries"]
            if not page["has_more"]:
                break
            after = entries[-1]["order_id"]
        assert entries == self.ledger
        assert expect(svc.req("GET", "/summary", token=ops), 200).json() == self.summary()


class Driver:  # pylint: disable=too-many-instance-attributes
    """Plays a day: orders at their times, a tick every `tick` s, couriers following routes.

    `orders` is a list of (at, restaurant_id, dropoff, price, customer_token). Every answer
    goes through the shadow, and `on_answer(driver, at)` (if given) runs after each one."""

    ORDER, REPORT, TICK = 1, 0, 2       # at one instant: reports, then orders, then the tick

    def __init__(self, svc, reset_body: dict, orders: list, *, tick: int = 60,
                 until: int | None = None, on_answer=None, start: int = 0):
        self.svc, self.reset_body = svc, reset_body
        self.ops = reset_body["ops_token"]
        self.shadow = Shadow(reset_body)
        self.events: list = []
        self.count = 0
        self.trip = {cid: 0 for cid in self.shadow.couriers}
        self.moving = {cid: False for cid in self.shadow.couriers}
        self.refused = 0
        self.on_answer = on_answer
        self.last_at = 0
        for spec in orders:
            self._push(spec[0], self.ORDER, spec)
        self.until = until if until is not None else \
            (max(o[0] for o in orders) if orders else 0) + 4 * 3600
        self.tick_every = tick
        if tick:
            self._push(start + tick, self.TICK, None)

    def resume(self, left_at: dict) -> None:
        """For a seeded shadow: the couriers already on their way left at `left_at`."""
        for cid, when in left_at.items():
            c = self.shadow.couriers[cid]
            self.moving[cid] = True
            self.trip[cid] += 1
            stop = c["route"][0]
            made = when + travel(c["location"], self.shadow.where(stop))
            if stop[1] == "pickup":
                made = max(made, self.shadow.orders[stop[0]]["ready_at"])
            self._push(max(made, self.shadow.at), self.REPORT, (self.trip[cid], cid, stop))

    def _push(self, at, rank, data):
        self.count += 1
        heapq.heappush(self.events, (at, rank, self.count, data))

    def busy(self) -> bool:
        """Whether an order is still to be placed or an accepted one is undelivered."""
        return any(o["delivered_at"] is None for o in self.shadow.orders.values()) or \
            any(e[1] == self.ORDER for e in self.events)

    def play(self, stop_at: int | None = None):
        """Run the day to its end, or up to (not including) the first event after
        `stop_at`."""
        while self.events:
            if stop_at is not None and self.events[0][0] > stop_at:
                break
            at, rank, _n, data = heapq.heappop(self.events)
            if rank == self.TICK and (at > self.until or not self.busy()):
                continue                      # no more ticks once the day is over
            self.step(at, rank, data)
        return self.shadow

    def step(self, at, rank, data):
        sh = self.shadow
        if rank == self.ORDER:
            _at, rid, drop, price, token = data
            resp = self.svc.place(at, restaurant_id=rid, dropoff=drop, price=price, token=token)
            if resp.status_code == 409:
                expect(resp, 409, "no_capacity")
                self.refused += 1
                return
            body = expect(resp, 201).json()
            sh.apply(at, body, order=body["order"])
        elif rank == self.REPORT:
            trip, cid, stop = data
            if trip != self.trip[cid]:
                return
            event = "picked_up" if stop[1] == "pickup" else "delivered"
            body = expect(self.svc.report(cid, event, stop[0], at,
                                          token=sh.couriers[cid]["token"]), 200).json()
            self.moving[cid] = False
            sh.apply(at, body, report=(cid, event, stop[0]))
        else:
            body = expect(self.svc.tick(at, token=self.ops), 200).json()
            sh.apply(at, body)
            self._push(at + self.tick_every, self.TICK, None)
        self.last_at = max(self.last_at, at)
        self._leave(sh.at)
        if self.on_answer:
            self.on_answer(self, at)

    def _leave(self, at):
        """Every courier with a route that is not moving leaves now for its first stop."""
        for cid, c in self.shadow.couriers.items():
            if c["route"] and not self.moving[cid]:
                self.moving[cid] = True
                self.trip[cid] += 1
                stop = c["route"][0]
                where = self.shadow.where(stop)
                made = at + travel(c["location"], where)
                if stop[1] == "pickup":
                    made = max(made, self.shadow.orders[stop[0]]["ready_at"])
                self._push(made, self.REPORT, (self.trip[cid], cid, stop))
