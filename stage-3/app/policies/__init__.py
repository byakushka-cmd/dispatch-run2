"""Dispatch policies. A policy decides which orders to accept, which courier holds which
waiting order and in what order each courier makes its stops. See `greedy.py` for the
interface every policy implements:

- `admit(state, order) -> bool`: accept the order (not yet in `state`, `state.at` is its
  placed_at) or refuse it.
- `decide(state) -> (dispatches, routes)`, asked after every accepted order, report and
  tick:
  - `dispatches`: `[(courier_id, order_id), ...]` to make now, in order. Each names a
    courier with room and a waiting order; a courier may be named more than once, an order
    once. A dispatch appends the order's pickup and dropoff to the courier's route.
  - `routes`: `{courier_id: [(order_id, "pickup" | "dropoff"), ...]}`, applied after the
    dispatches, each replacing that courier's whole route.
  The service applies only what the rules allow and ignores the rest: a dispatch to a full
  courier or of an order that is not waiting, and a route that is not exactly the stops of
  the courier's held orders, puts a dropoff before its pickup, or changes the next stop of
  a courier on its way. A policy may also return just the dispatch list (no new routes).

A policy keeps any memory it needs in `state.plan` (JSON-serializable), never in itself,
so that restarts and state transfer carry it.
"""
from __future__ import annotations

import importlib
import os

DEFAULT = "planner2"


def make(name: str | None = None):
    """The policy called `name`, else the one named by $DISPATCH_POLICY, else DEFAULT.
    A plain name is a module of this package with a `Policy` class; `module:Class` names
    any importable class instead (test policies kept outside the app)."""
    chosen = name or os.environ.get("DISPATCH_POLICY") or DEFAULT
    if ":" in chosen:
        module_name, class_name = chosen.split(":", 1)
        return getattr(importlib.import_module(module_name), class_name)()
    module = importlib.import_module(f"{__name__}.{chosen}")
    return module.Policy()
