"""A batching policy that exercises everything stage 2 lets a policy do. It accepts every
order and gives each waiting order, most urgent first, to the nearest courier with room,
so couriers carry several orders at once. It then re-plans each changed route as
nearest-stop-next, keeping the next stop of a courier on its way. Every fifth minute it
also proposes one route the rules forbid, which the service must ignore.

It is simple rather than good: it is the core's test bed, not a candidate default."""
from __future__ import annotations

from ..model import DROPOFF, PICKUP, travel


class Policy:
    """Nearest courier with room; nearest-stop-next routes."""

    def admit(self, state, order) -> bool:  # pylint: disable=unused-argument
        return True

    def decide(self, state) -> tuple[list, dict]:
        held = {c.courier_id: len(c.order_ids) for c in state.couriers.values()}
        routes = {c.courier_id: [(s["order_id"], s["action"]) for s in c.route]
                  for c in state.couriers.values()}
        made = []
        for order in sorted((state.orders[i] for i in state.waiting),
                            key=lambda o: (o.promised_by, o.order_id)):
            room = [c for c in state.couriers.values() if held[c.courier_id] < c.capacity]
            if not room:
                break
            place = state.restaurants[order.restaurant_id]
            best = min(room, key=lambda c: (travel(c.x, c.y, place.x, place.y), c.courier_id))
            held[best.courier_id] += 1
            routes[best.courier_id] += [(order.order_id, PICKUP), (order.order_id, DROPOFF)]
            made.append((best.courier_id, order.order_id))
        proposed = {}
        for courier in state.couriers.values():
            stops = routes[courier.courier_id]
            if len(stops) > 1:
                better = self._nearest_next(state, courier, stops)
                if better != stops:
                    proposed[courier.courier_id] = better
        if state.at // 60 % 5 == 0:
            self._forbidden(state, routes, proposed)
        return made, proposed

    @staticmethod
    def _where(state, item):
        order = state.orders[item[0]]
        if item[1] == PICKUP:
            place = state.restaurants[order.restaurant_id]
            return place.x, place.y
        return order.dx, order.dy

    def _nearest_next(self, state, courier, stops):
        rest = list(stops)
        order = []
        if courier.on_way:
            order.append(rest.pop(0))
        x, y = (self._where(state, order[-1]) if order else (courier.x, courier.y))
        while rest:
            pending = {oid for oid, action in rest if action == PICKUP}
            ready = [s for s in rest if s[1] == PICKUP or s[0] not in pending]
            nxt = min(ready, key=lambda s: (travel(x, y, *self._where(state, s)), s))
            rest.remove(nxt)
            order.append(nxt)
            x, y = self._where(state, nxt)
        return order

    @staticmethod
    def _forbidden(state, routes, proposed):
        """One route the rules forbid: a new first stop for a courier on its way, else a
        dropoff before its pickup."""
        for courier_id in sorted(routes):
            stops = routes[courier_id]
            if state.couriers[courier_id].on_way and len(stops) > 1 and stops[1] != stops[0]:
                proposed[courier_id] = [stops[1], stops[0]] + stops[2:]
                return
        for courier_id in sorted(routes):
            stops = routes[courier_id]
            if stops and stops[0][1] == PICKUP:
                oid = stops[0][0]
                proposed[courier_id] = [(oid, DROPOFF)] + [s for s in stops if s != (oid, DROPOFF)][1:] \
                    + [(oid, PICKUP)]
                return
