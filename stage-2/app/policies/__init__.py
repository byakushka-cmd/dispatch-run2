"""Dispatch policies. A policy decides which orders to accept and which idle courier
carries which waiting order. See `greedy.py` for the interface every policy implements:

- `admit(state, order) -> bool`: accept the order (not yet in `state`, `state.at` is its
  placed_at) or refuse it.
- `decide(state) -> list[(courier_id, order_id)]`: dispatches to make now, after every
  accepted order, report and tick. Each names an idle courier and a waiting order, once.

A policy keeps any memory it needs in `state.plan` (JSON-serializable), never in itself,
so that restarts and state transfer carry it.
"""
from __future__ import annotations

import importlib
import os

DEFAULT = "planner"


def make(name: str | None = None):
    """The policy called `name`, else the one named by $DISPATCH_POLICY, else DEFAULT."""
    chosen = name or os.environ.get("DISPATCH_POLICY") or DEFAULT
    module = importlib.import_module(f"{__name__}.{chosen}")
    return module.Policy()
