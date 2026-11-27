"""A dispatch policy for the stage-3 and stage-4 tests only (test_s3_*.py, test_s4_*.py). It
makes the service face what a real policy may or may not do, so the rules of the service
itself can be checked with exact times.

DISPATCH_SCRIPT is a mode, optionally followed by flags joined with `+` (`batch+flip_two`).

Modes:
- `batch`: whenever the highest accepted `at` is a tick second (a multiple of 60), every
  waiting order goes to the lowest courier_id with room that is on shift at that `at` and not
  offline.
- `ignore_shift`: as `batch`, but shifts are ignored: the policy also names couriers who
  are off shift, and the service must not apply those dispatches.
- `hold`: never dispatches; only the service's own overdue rule (invariant 4) does.
- `reckless` (stage 4): at every request it names every courier with every order that is not
  delivered, whatever its status, the courier's shift or `offline`, couriers in courier_id
  order and orders in order_id order. The service must apply only the dispatches the rules
  allow: a dispatch names an order that is `placed` and a courier who is not offline.

Flags (stage 4), each a route the policy proposes for every courier that has one:
- `flip_two`: the two pickups of a two-restaurant order, when both are still in the route,
  swap places (the first and second pickups of the route trade order).
- `pickups_first`: every pickup of the route, in route order, then every dropoff, in order.
- `reverse_offline`: for an offline courier whose route holds only dropoffs, those dropoffs
  in reverse order.
- `dropoff_first`: the last dropoff of the route moved to the front. It is a valid route only
  when that order has been picked up; otherwise the service must keep the route it has.

Every order is accepted. Without a flag routes are left as dispatched.
"""
from __future__ import annotations

import os

PICKUPS = ("pickup", "second_pickup")


def _on_shift(courier, at: int) -> bool:
    shift = getattr(courier, "shift", None)
    return shift is None or shift["start"] <= at < shift["end"]


def _stops(route) -> list:
    """A route as (order_id, action) pairs, whatever the service's stop objects are."""
    out = []
    for item in route:
        if isinstance(item, dict):
            out.append((item["order_id"], item["action"]))
        else:
            out.append((getattr(item, "order_id", None) or item[0],
                        getattr(item, "action", None) or item[1]))
    return out


def _flip_two(route):
    route = list(route)
    for oid in {o for o, a in route if a == "second_pickup"}:
        here = [i for i, (o, a) in enumerate(route) if o == oid and a in PICKUPS]
        if len(here) == 2:
            i, j = here
            route[i], route[j] = route[j], route[i]
    return route


def _pickups_first(route):
    return [s for s in route if s[1] in PICKUPS] + [s for s in route if s[1] == "dropoff"]


def _dropoff_first(route):
    drops = [i for i, s in enumerate(route) if s[1] == "dropoff"]
    if not drops:
        return route
    last = route[drops[-1]]
    return [last] + [s for i, s in enumerate(route) if i != drops[-1]]


class Policy:
    """See the module docstring."""

    def __init__(self):
        mode, *flags = os.environ.get("DISPATCH_SCRIPT", "batch").split("+")
        self.mode, self.flags = mode, set(flags)

    def admit(self, state, order) -> bool:  # pylint: disable=unused-argument
        return True

    def decide(self, state):
        if self.mode == "reckless":
            made = [(cid, oid) for cid in sorted(state.couriers)
                    for oid in sorted(state.orders)
                    if getattr(state.orders[oid], "status", None) != "delivered"]
        else:
            made = self._batch(state)
        return made, self._routes(state, made)

    def _batch(self, state):
        made = []
        if self.mode == "hold" or state.at % 60:
            return made
        room = {cid: c.capacity - len(c.order_ids) for cid, c in sorted(state.couriers.items())
                if (self.mode == "ignore_shift" or _on_shift(c, state.at))
                and not getattr(c, "offline", False)}
        for oid in list(state.waiting):
            cid = next((c for c, n in room.items() if n > 0), None)
            if cid is None:
                break
            room[cid] -= 1
            made.append((cid, oid))
        return made

    def _routes(self, state, made):
        """The routes of the flags, for the routes the couriers will have once `made` is
        applied (assuming every dispatch in it is, which is true of `batch`)."""
        if not self.flags:
            return {}
        orders = getattr(state, "orders", {})
        proposed = {}
        for cid, courier in sorted(state.couriers.items()):
            route = _stops(courier.route)
            for c, oid in made:
                if c == cid and self.mode != "reckless":
                    two = getattr(orders.get(oid), "second_restaurant_id", None)
                    route += [(oid, "pickup")] + ([(oid, "second_pickup")] if two else []) \
                        + [(oid, "dropoff")]
            if not route:
                continue
            new = route
            if "flip_two" in self.flags:
                new = _flip_two(new)
            if "pickups_first" in self.flags:
                new = _pickups_first(new)
            if "reverse_offline" in self.flags and getattr(courier, "offline", False) \
                    and all(a == "dropoff" for _, a in new):
                new = list(reversed(new))
            if "dropoff_first" in self.flags:
                new = _dropoff_first(new)
            if new != route:
                proposed[cid] = [{"order_id": o, "action": a} for o, a in new]
        return proposed
