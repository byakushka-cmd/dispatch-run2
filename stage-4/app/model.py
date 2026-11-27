"""The service's state: restaurants, couriers, orders, the ledger and the day's clock.

Everything here is plain data. `State.to_dict` / `State.from_dict` give the JSON form used by
snapshots, the journal and `/_test/export`.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict, dataclass, field

SECONDS_PER_BLOCK = 20
SLACK = 900        # promised_by = ready_at + travel + SLACK
LATE = 1800        # lateness beyond which a delivery is worth -price/2

IDLE, TO_PICKUP, TO_DROPOFF = "idle", "to_pickup", "to_dropoff"
PLACED, DISPATCHED, PICKED_UP, DELIVERED = "placed", "dispatched", "picked_up", "delivered"
CANCELLED = "cancelled"                 # stage 4, Cancellations: a fifth order status
ORDER_STATUSES = (PLACED, DISPATCHED, PICKED_UP, DELIVERED, CANCELLED)
COURIER_STATUSES = (IDLE, TO_PICKUP, TO_DROPOFF)


def blocks(ax: int, ay: int, bx: int, by: int) -> int:
    """Grid distance between two points."""
    return abs(ax - bx) + abs(ay - by)


def travel(ax: int, ay: int, bx: int, by: int) -> int:
    """Seconds between two points at the default rate (spec §3, no traffic). Code that has
    the state uses `State.travel`, which takes the traffic table into account."""
    return SECONDS_PER_BLOCK * blocks(ax, ay, bx, by)


def default_traffic() -> list:
    """A block takes 20 seconds all day (stage 3, Traffic, without `traffic`)."""
    return [[0, SECONDS_PER_BLOCK]]


def order_value(price: int, promised_by: int, delivered_at: int | None) -> int:
    """What an accepted order is worth (spec §9); `delivered_at` None means never delivered."""
    if delivered_at is None:
        return -(price // 2)
    late = delivered_at - promised_by
    if late <= 0:
        return price
    if late <= LATE:
        return price * (LATE - late) // LATE
    return -(price // 2)


def split(price: int, pay: int) -> tuple[int, int, int]:
    """A delivered order's price split as (restaurant, courier, platform) (spec §9, with
    stage 2's shared travel: `pay` is the order's share of the legs it was on board for)."""
    restaurant = price * 70 // 100
    courier = min(600 + pay, price - restaurant)
    return restaurant, courier, price - restaurant - courier


def split_two(price: int, pay: int) -> tuple[int, int, int, int]:
    """Stage 4, Two-restaurant orders: (restaurant, second_restaurant, courier, platform).
    The restaurants' part of `split` is shared, the second restaurant taking half of it
    rounded down; the courier's and the platform's parts are as for one restaurant."""
    restaurants, courier, platform = split(price, pay)
    second = restaurants // 2
    return restaurants - second, second, courier, platform


PICKUP, DROPOFF = "pickup", "dropoff"
SECOND_PICKUP = "second_pickup"         # stage 4, Two-restaurant orders
PICKUPS = (PICKUP, SECOND_PICKUP)       # either kind of pickup


def stop(order_id: str, action: str) -> dict:
    """One stop of a route (stage 2, Routes)."""
    return {"order_id": order_id, "action": action}


def stop_place(state, order, action: str) -> tuple[int, int, int]:
    """Where a stop is and when it can be made, as (x, y, ready): a pickup at the restaurant
    once `ready_at`, a second pickup (stage 4) at the second restaurant once
    `second_ready_at`, a dropoff at the customer at any time (ready 0). The core, eta and
    every policy place stops through this function only."""
    if action == PICKUP:
        place = state.restaurants[order.restaurant_id]
        return place.x, place.y, order.ready_at
    if action == SECOND_PICKUP:
        place = state.restaurants[order.second_restaurant_id]
        return place.x, place.y, order.second_ready_at
    return order.dx, order.dy, 0


@dataclass
class Restaurant:
    restaurant_id: str
    x: int
    y: int
    prep_seconds: int


@dataclass
class Courier:  # pylint: disable=too-many-instance-attributes
    """A courier. It holds `order_ids` (in dispatch order) and makes the stops of `route` in
    turn; `on_way` is true from a response that leaves it with a route until it reports the
    route's first stop, and `left_at` is when it left for that stop."""
    courier_id: str
    token: str
    x: int                 # where the courier was at its last report, or its seeded location
    y: int
    capacity: int = 1
    order_ids: list = field(default_factory=list)
    route: list = field(default_factory=list)       # [{"order_id", "action"}, ...]
    on_way: bool = False
    left_at: int | None = None
    delivered_count: int = 0
    shift: dict | None = None          # {"start", "end"} (stage 3, Shifts), None all day
    reported_at: int | None = None     # `at` of its previous accepted report
    offline: bool = False              # stage 4: it went offline for the rest of the day
    last_report: dict | None = None    # stage 4: what its last stop report changed, for undo

    def on_shift(self, at: int) -> bool:
        """Stage 3, Shifts: `start <= at < end`; a courier without a shift always is."""
        return self.shift is None or self.shift["start"] <= at < self.shift["end"]

    @property
    def status(self) -> str:
        """`idle` with an empty route, else what its first stop is for."""
        if not self.route:
            return IDLE
        return TO_PICKUP if self.route[0]["action"] in PICKUPS else TO_DROPOFF

    @property
    def order_id(self) -> str | None:
        """The first stop's order, or None."""
        return self.route[0]["order_id"] if self.route else None

    def has_room(self) -> bool:
        return len(self.order_ids) < self.capacity

    def public(self) -> dict:
        """The courier record (stage 2, The courier record; stage 3 adds `shift`, stage 4
        `offline`)."""
        return {"courier_id": self.courier_id, "status": self.status,
                "location": {"x": self.x, "y": self.y}, "order_id": self.order_id,
                "delivered_count": self.delivered_count, "capacity": self.capacity,
                "order_ids": list(self.order_ids),
                "route": [dict(s) for s in self.route],
                "shift": dict(self.shift) if self.shift is not None else None,
                "offline": self.offline}


@dataclass
class Order:  # pylint: disable=too-many-instance-attributes
    order_id: str
    customer_id: str
    restaurant_id: str
    dx: int
    dy: int
    price: int
    placed_at: int
    ready_at: int
    promised_by: int
    status: str = PLACED
    courier_id: str | None = None
    dispatched_at: int | None = None
    picked_up_at: int | None = None
    delivered_at: int | None = None
    pay: int = 0           # its share of the legs travelled with it on board, in agorot
    scheduled_for: int | None = None   # stage 3, Scheduled orders; None if not scheduled
    cancelled_at: int | None = None    # stage 4, Cancellations
    second_restaurant_id: str | None = None    # stage 4, Two-restaurant orders
    second_ready_at: int | None = None
    second_picked_up_at: int | None = None
    # stage 4: [[at, courier_id], ...], one entry per dispatch, and [at, None] when the
    # order went back to `placed`; reads of the past take courier_id and dispatched_at here.
    assignments: list = field(default_factory=list)

    def public(self) -> dict:
        """The order object of §6 (stage 3 adds `scheduled_for`; stage 4 `cancelled_at`
        and the second restaurant's fields)."""
        return {"order_id": self.order_id, "customer_id": self.customer_id,
                "restaurant_id": self.restaurant_id, "dropoff": {"x": self.dx, "y": self.dy},
                "price": self.price, "status": self.status, "placed_at": self.placed_at,
                "ready_at": self.ready_at, "promised_by": self.promised_by,
                "courier_id": self.courier_id, "dispatched_at": self.dispatched_at,
                "picked_up_at": self.picked_up_at, "delivered_at": self.delivered_at,
                "scheduled_for": self.scheduled_for, "cancelled_at": self.cancelled_at,
                "second_restaurant_id": self.second_restaurant_id,
                "second_ready_at": self.second_ready_at,
                "second_picked_up_at": self.second_picked_up_at}

    def picked_nothing_up(self) -> bool:
        """Stage 4: neither pickup has been reported, so a courier going offline gives the
        order back (an order with one of two pickups reported counts as picked up)."""
        return self.picked_up_at is None and self.second_picked_up_at is None

    def pickups(self) -> tuple:
        """The pickup stops the order needs: one, or two from two restaurants (stage 4)."""
        return (PICKUP,) if self.second_restaurant_id is None else PICKUPS

    def aboard(self) -> bool:
        """On board: from its first pickup, either one, until delivered (stage 4, Money)."""
        return self.delivered_at is None and (
            self.picked_up_at is not None or self.second_picked_up_at is not None)

    def both_picked_up(self) -> bool:
        """Every pickup the order needs has been reported (stage 4, Status)."""
        return self.picked_up_at is not None and (
            self.second_restaurant_id is None or self.second_picked_up_at is not None)


@dataclass
class State:  # pylint: disable=too-many-instance-attributes
    """All state the service keeps. `waiting` holds accepted, undispatched order ids in the
    order they were accepted. `plan` belongs to the dispatch policy."""
    restaurants: dict = field(default_factory=dict)     # id -> Restaurant
    couriers: dict = field(default_factory=dict)        # id -> Courier
    customers: dict = field(default_factory=dict)       # id -> token
    ops_token: str | None = None
    orders: dict = field(default_factory=dict)          # id -> Order, in placement order
    waiting: dict = field(default_factory=dict)         # order id -> None
    ledger: list = field(default_factory=list)          # ledger entries (dicts), in order
    at: int = 0                                         # highest accepted `at`
    next_order: int = 1                                 # sequence for new order ids
    plan: dict = field(default_factory=dict)            # the policy's own data
    seeded: bool = False                                # a reset has happened
    traffic: list = field(default_factory=default_traffic)  # [[from, seconds_per_block]]

    # -- derived lookups (rebuilt, never persisted) ---------------------------
    def __post_init__(self):
        self.tokens: dict = {}          # token -> (kind, id)
        self.ledger_index: dict = {}    # order id -> position in ledger
        self.order_index: dict = {}     # order id -> position in orders
        self.traffic_from: list = []    # the `from` of each traffic entry, for `rate`
        self.reindex()

    def reindex(self) -> None:
        """Rebuild the lookups derived from the stored data (call it after changing them)."""
        self.traffic_from = [entry[0] for entry in self.traffic]
        self.tokens = {}
        if self.ops_token is not None:
            self.tokens[self.ops_token] = ("ops", None)
        for courier in self.couriers.values():
            self.tokens[courier.token] = ("courier", courier.courier_id)
        for customer_id, token in self.customers.items():
            self.tokens[token] = ("customer", customer_id)
        self.ledger_index = {entry["order_id"]: i for i, entry in enumerate(self.ledger)}
        self.order_index = {order_id: i for i, order_id in enumerate(self.orders)}

    def add_order(self, order: Order) -> None:
        """Insert a newly accepted order."""
        self.order_index[order.order_id] = len(self.orders)
        self.orders[order.order_id] = order
        if order.status == PLACED:
            self.waiting[order.order_id] = None

    def requeue(self, order_id: str) -> None:
        """Put an order that went back to `placed` (stage 4) into `waiting` at its place in
        acceptance order, the order `waiting` has after a restart too."""
        if order_id not in self.waiting:
            self.waiting[order_id] = None
            self.waiting = dict.fromkeys(sorted(self.waiting, key=self.order_index.__getitem__))

    def add_ledger(self, entry: dict) -> None:
        """Append a ledger entry."""
        self.ledger_index[entry["order_id"]] = len(self.ledger)
        self.ledger.append(entry)

    def remove_ledger(self, order_id: str) -> None:
        """Stage 4: remove the ledger entry of a delivery an undo took back."""
        del self.ledger[self.ledger_index[order_id]]
        self.ledger_index = {entry["order_id"]: i for i, entry in enumerate(self.ledger)}

    def rate(self, t: int) -> int:
        """Seconds per block at `t`: the last traffic entry whose `from` is at most `t`."""
        return self.traffic[max(0, bisect_right(self.traffic_from, t) - 1)][1]

    def travel(self, ax: int, ay: int, bx: int, by: int, t: int) -> int:
        """Stage 3: seconds from a to b for a courier leaving a at `t`; the whole trip takes
        the rate in force when it starts."""
        return self.rate(t) * blocks(ax, ay, bx, by)

    def idle_couriers(self) -> list:
        """Idle couriers (holding no order), by courier_id."""
        return [c for _, c in sorted(self.couriers.items()) if not c.order_ids]

    def available(self, courier) -> bool:
        """A courier a dispatch may name: on shift (stage 3) and not offline (stage 4)."""
        return courier.on_shift(self.at) and not courier.offline

    # -- JSON form ------------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "restaurants": [asdict(r) for r in self.restaurants.values()],
            "couriers": [asdict(c) for c in self.couriers.values()],
            "customers": [{"customer_id": k, "token": v} for k, v in self.customers.items()],
            "ops_token": self.ops_token,
            "orders": [asdict(o) for o in self.orders.values()],
            "ledger": list(self.ledger),
            "at": self.at, "next_order": self.next_order, "plan": self.plan,
            "seeded": self.seeded, "traffic": [list(e) for e in self.traffic],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "State":
        """Rebuild a state from `to_dict` output. Raises on any structural problem."""
        state = cls(
            restaurants={r["restaurant_id"]: Restaurant(**r) for r in data["restaurants"]},
            couriers={c["courier_id"]: Courier(**c) for c in data["couriers"]},
            customers={c["customer_id"]: c["token"] for c in data["customers"]},
            ops_token=data["ops_token"],
            ledger=list(data["ledger"]), at=data["at"], next_order=data["next_order"],
            plan=data["plan"], seeded=data["seeded"],
            traffic=[list(e) for e in data["traffic"]])
        for raw in data["orders"]:
            state.add_order(Order(**raw))
        state.reindex()
        return state
