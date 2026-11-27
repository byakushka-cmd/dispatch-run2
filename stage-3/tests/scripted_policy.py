"""A dispatch policy for tests only (test_s2_scripted.py). It makes the service face what a
real policy may or may not do, so the service's own rules can be checked:

DISPATCH_SCRIPT=
- `batch`: on a tick second (at % 60 == 0) every waiting order goes to the lowest
  courier_id with room, several to one courier in one answer; routes are left as dispatched.
- `pickups_first`: as `batch`, and each courier's route becomes its pickups, then its
  dropoffs, both in order_ids order, keeping the first stop of a courier on its way.
- `rogue`: as `batch`, and every answer also asks for what the rules forbid: a dispatch of
  an order already held and one to a full courier, a route with a dropoff before its pickup,
  and for every courier a route that starts with a different stop (see `rogue_route`). The
  service must apply only what is allowed.

The policy reads the service's state (app/model.py: State, Courier, Order).
"""
from __future__ import annotations

import os


def rogue_route(held: list, picked: set, at: int) -> list:
    """Pickups of the held orders not yet picked up, rotated by the minute, then the dropoffs
    in reverse order_ids order. Valid for the held orders, but with a new first stop."""
    pickups = [oid for oid in held if oid not in picked]
    if pickups:
        k = (at // 60) % len(pickups)
        pickups = pickups[k:] + pickups[:k]
    return [(oid, "pickup") for oid in pickups] + [(oid, "dropoff") for oid in reversed(held)]


class Policy:
    """See the module docstring."""

    def __init__(self):
        self.mode = os.environ.get("DISPATCH_SCRIPT", "batch")

    def admit(self, state, order) -> bool:  # pylint: disable=unused-argument
        return True

    def decide(self, state):
        made, routes = [], {}
        room = {cid: c.capacity - len(c.order_ids) for cid, c in sorted(state.couriers.items())}
        if state.at % 60 == 0:
            for oid in list(state.waiting):
                cid = next((c for c, n in room.items() if n > 0), None)
                if cid is None:
                    break
                room[cid] -= 1
                made.append((cid, oid))
        holds = {cid: list(c.order_ids) for cid, c in state.couriers.items()}
        for cid, oid in made:
            holds[cid].append(oid)
        picked = {oid for oid, o in state.orders.items() if o.picked_up_at is not None}
        if self.mode == "pickups_first":
            for cid, c in state.couriers.items():
                held = holds[cid]
                want = [(o, "pickup") for o in held if o not in picked] + \
                       [(o, "dropoff") for o in held]
                if c.on_way and c.route and want and \
                        (c.route[0]["order_id"], c.route[0]["action"]) != want[0]:
                    first = (c.route[0]["order_id"], c.route[0]["action"])
                    want = [first] + [s for s in want if s != first]
                if want:
                    routes[cid] = want
        elif self.mode == "rogue":
            for cid in state.couriers:
                if holds[cid]:
                    routes[cid] = rogue_route(holds[cid], picked, state.at)
            held_any = [(cid, h[0]) for cid, h in sorted(holds.items()) if h]
            if held_any:
                cid, oid = held_any[0]
                made.append((cid, oid))                      # already held
                full = [c for c, n in room.items() if n <= 0]
                if full and state.waiting:
                    made.append((full[0], next(iter(state.waiting))))   # no room
                # a dropoff before its pickup, for the first courier holding an unpicked order
                for c, h in sorted(holds.items()):
                    loose = [o for o in h if o not in picked]
                    if loose and c != cid:
                        routes[c] = [(loose[0], "dropoff"), (loose[0], "pickup")] + \
                            [s for s in rogue_route(h, picked, state.at)
                             if s[0] != loose[0]]
                        break
        return made, routes
