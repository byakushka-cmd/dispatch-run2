"""A dispatch policy for the stage-3 tests only (test_s3_*.py). It makes the service face
what a real policy may or may not do, so the stage-3 rules of the service itself can be
checked with exact times.

DISPATCH_SCRIPT=
- `batch`: whenever the highest accepted `at` is a tick second (a multiple of 60), every
  waiting order goes to the lowest courier_id with room that is on shift at that `at`.
- `ignore_shift`: as `batch`, but shifts are ignored: the policy also names couriers who
  are off shift, and the service must not apply those dispatches.
- `hold`: never dispatches; only the service's own overdue rule (invariant 4) does.

Every order is accepted. Routes are left as dispatched.
"""
from __future__ import annotations

import os


def _on_shift(courier, at: int) -> bool:
    shift = getattr(courier, "shift", None)
    return shift is None or shift["start"] <= at < shift["end"]


class Policy:
    """See the module docstring."""

    def __init__(self):
        self.mode = os.environ.get("DISPATCH_SCRIPT", "batch")

    def admit(self, state, order) -> bool:  # pylint: disable=unused-argument
        return True

    def decide(self, state):
        made = []
        if self.mode == "hold" or state.at % 60:
            return made, {}
        room = {cid: c.capacity - len(c.order_ids) for cid, c in sorted(state.couriers.items())
                if self.mode == "ignore_shift" or _on_shift(c, state.at)}
        for oid in list(state.waiting):
            cid = next((c for c, n in room.items() if n > 0), None)
            if cid is None:
                break
            room[cid] -= 1
            made.append((cid, oid))
        return made, {}
