"""Unit checks of the §12 starting policy on a hand-built state (no service needed):

    python -m pytest stage-1/tools/test_baseline.py
"""
from __future__ import annotations

import pathlib
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "app" / "policies"))

import baseline  # noqa: E402  pylint: disable=wrong-import-position


def state(couriers, at=0):
    return NS(restaurants={"r1": NS(restaurant_id="r1", x=100, y=100, prep_seconds=600)},
              couriers={c.courier_id: c for c in couriers}, orders={}, waiting={},
              at=at, plan={})


def courier(cid, x, y, status="idle", order_id=None):
    return NS(courier_id=cid, x=x, y=y, status=status, order_id=order_id, delivered_count=0)


def order(oid, at, dx=110, dy=100, price=8400):
    ready = at + 600
    return NS(order_id=oid, customer_id="u1", restaurant_id="r1", dx=dx, dy=dy, price=price,
              status="placed", placed_at=at, ready_at=ready,
              promised_by=ready + baseline.travel(100, 100, dx, dy) + 900, courier_id=None,
              dispatched_at=None, picked_up_at=None, delivered_at=None)


def accept(s, o):
    ok = baseline.Policy().admit(s, o)
    if ok:
        s.orders[o.order_id] = o
        s.waiting[o.order_id] = None
    return ok


def dispatch(s):
    pairs = baseline.Policy().decide(s)
    for courier_id, order_id in pairs:
        o, c = s.orders[order_id], s.couriers[courier_id]
        del s.waiting[order_id]
        o.status, o.courier_id, o.dispatched_at = "dispatched", courier_id, s.at
        c.status, c.order_id = "to_pickup", order_id
    return pairs


def test_tie_goes_to_lowest_courier_id_and_is_dispatched_at_once():
    s = state([courier("c2", 90, 100), courier("c1", 90, 100)], at=100)
    assert accept(s, order("o1", 100))
    assert s.plan["queues"]["c1"] == ["o1"]
    assert dispatch(s) == [("c1", "o1")]


def test_busy_nearer_courier_queue_versus_idle_far_courier():
    # c1 busy until 800; c2 idle far away
    s = state([courier("c1", 100, 100), courier("c2", 0, 0)], at=0)
    assert accept(s, order("o1", 0)) and dispatch(s) == [("c1", "o1")]
    assert accept(s, order("o2", 0))
    assert s.plan["queues"]["c1"] == ["o2"]         # c1 free at 800, on time; c2 would be >1800 s late
    assert dispatch(s) == []                        # c1 busy, c2 has no queue


def test_refuses_when_rise_is_below_three_quarters():
    # one courier very far: the order would be > 1800 s late -> impossible -> refuse
    s = state([courier("c1", 399, 399)], at=0)
    assert not accept(s, order("o1", 0, dx=101, dy=100))
    assert s.plan["queues"]["c1"] == []


def test_partly_late_order_below_threshold_is_refused():
    # courier needs 20*(150+150)=6000 s to reach r1: ready at 600, promised 1700 -> late 4100+
    s = state([courier("c1", 250, 250)], at=0)
    assert not accept(s, order("o1", 0))


def test_reconcile_drops_orders_dispatched_by_the_core():
    s = state([courier("c1", 100, 100), courier("c2", 100, 100)], at=0)
    assert accept(s, order("o1", 0))
    s.waiting.pop("o1")                              # the core dispatched it itself
    assert baseline.Policy().decide(s) == []
    assert s.plan["queues"]["c1"] == []
