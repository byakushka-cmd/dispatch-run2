"""Delivery estimates (stage 3): an order's `eta`.

`order_eta(state, order)` is when the order will be delivered if every courier makes the
stops of its route in turn and every trip takes exactly its travel time, worked out from
the routes as they stand at the highest accepted `at`. It is None for an order that is not
dispatched or picked up. (Placed by S3-T0 as a stub; S3-T2 implements it.)
"""
from __future__ import annotations


def order_eta(state, order) -> int | None:  # pylint: disable=unused-argument
    """The order's `eta`, or None."""
    return None
