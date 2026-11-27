"""The service's state: restaurants, couriers, orders, the ledger and the day's clock.

Everything here is plain data. `State.to_dict` / `State.from_dict` give the JSON form used by
snapshots, the journal and `/_test/export`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

SECONDS_PER_BLOCK = 20
SLACK = 900        # promised_by = ready_at + travel + SLACK
LATE = 1800        # lateness beyond which a delivery is worth -price/2

IDLE, TO_PICKUP, TO_DROPOFF = "idle", "to_pickup", "to_dropoff"
PLACED, DISPATCHED, PICKED_UP, DELIVERED = "placed", "dispatched", "picked_up", "delivered"
ORDER_STATUSES = (PLACED, DISPATCHED, PICKED_UP, DELIVERED)
COURIER_STATUSES = (IDLE, TO_PICKUP, TO_DROPOFF)


def blocks(ax: int, ay: int, bx: int, by: int) -> int:
    """Grid distance between two points."""
    return abs(ax - bx) + abs(ay - by)


def travel(ax: int, ay: int, bx: int, by: int) -> int:
    """Seconds a courier needs between two points (spec §3)."""
    return SECONDS_PER_BLOCK * blocks(ax, ay, bx, by)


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


PICKUP, DROPOFF = "pickup", "dropoff"


def stop(order_id: str, action: str) -> dict:
    """One stop of a route (stage 2, Routes)."""
    return {"order_id": order_id, "action": action}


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

    @property
    def status(self) -> str:
        """`idle` with an empty route, else what its first stop is for."""
        if not self.route:
            return IDLE
        return TO_PICKUP if self.route[0]["action"] == PICKUP else TO_DROPOFF

    @property
    def order_id(self) -> str | None:
        """The first stop's order, or None."""
        return self.route[0]["order_id"] if self.route else None

    def has_room(self) -> bool:
        return len(self.order_ids) < self.capacity

    def public(self) -> dict:
        """The courier record (stage 2, The courier record)."""
        return {"courier_id": self.courier_id, "status": self.status,
                "location": {"x": self.x, "y": self.y}, "order_id": self.order_id,
                "delivered_count": self.delivered_count, "capacity": self.capacity,
                "order_ids": list(self.order_ids),
                "route": [dict(s) for s in self.route]}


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

    def public(self) -> dict:
        """The order object of §6."""
        return {"order_id": self.order_id, "customer_id": self.customer_id,
                "restaurant_id": self.restaurant_id, "dropoff": {"x": self.dx, "y": self.dy},
                "price": self.price, "status": self.status, "placed_at": self.placed_at,
                "ready_at": self.ready_at, "promised_by": self.promised_by,
                "courier_id": self.courier_id, "dispatched_at": self.dispatched_at,
                "picked_up_at": self.picked_up_at, "delivered_at": self.delivered_at}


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

    # -- derived lookups (rebuilt, never persisted) ---------------------------
    def __post_init__(self):
        self.tokens: dict = {}          # token -> (kind, id)
        self.ledger_index: dict = {}    # order id -> position in ledger
        self.order_index: dict = {}     # order id -> position in orders
        self.reindex()

    def reindex(self) -> None:
        """Rebuild the lookups derived from the stored data."""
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

    def add_ledger(self, entry: dict) -> None:
        """Append a ledger entry."""
        self.ledger_index[entry["order_id"]] = len(self.ledger)
        self.ledger.append(entry)

    def idle_couriers(self) -> list:
        """Idle couriers (holding no order), by courier_id."""
        return [c for _, c in sorted(self.couriers.items()) if not c.order_ids]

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
            "seeded": self.seeded,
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
            plan=data["plan"], seeded=data["seeded"])
        for raw in data["orders"]:
            state.add_order(Order(**raw))
        state.reindex()
        return state
