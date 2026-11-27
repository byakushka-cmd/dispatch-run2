"""stage-2 Reading the past: `as_of` on GET /orders/{order_id} and GET /summary.

Two oracles:
- the live records read just before the first request with a later `at` must equal their
  `as_of=<that second>` form read at the end of the day;
- for any second, including seconds between events, the record worked out from the shadow
  model's history must equal the `as_of` form.
"""
import pytest

from conftest import C1, OPS, R1, U1, U2, expect, town_body
from shadow import LATE, Driver, busy_orders, mixed_town, value
from test_transfer_restart import kill_restart, needs_container

ORDER_FIELDS = ("order_id", "customer_id", "restaurant_id", "dropoff", "price", "status",
                "placed_at", "ready_at", "promised_by", "courier_id", "dispatched_at",
                "picked_up_at", "delivered_at", "scheduled_for",   # stage 3 adds scheduled_for
                "second_restaurant_id", "second_ready_at",         # stage 4 the second
                "second_picked_up_at",                             # restaurant's fields,
                "cancelled_at")                                    # and Cancellations


def past_order(order: dict, t: int, assignments: list | None = None) -> dict | None:
    """The spec's order record as it stood at t, or None if it was not yet placed.

    Stage 4: an order may go back to `placed` (its courier went offline, or an undo) and be
    dispatched again. `assignments`, the shadow's `[at, courier_id]` dispatches and
    `[at, None]` returns in the order they happened, then gives `courier_id` and
    `dispatched_at` at t: the last entry at or before t (plan reading E1). Without it the
    order was dispatched at most once, at its own `dispatched_at`."""
    if order["placed_at"] > t:
        return None
    rec = {name: order[name] for name in ORDER_FIELDS if name != "status"}
    for name in ("dispatched_at", "picked_up_at", "delivered_at", "second_picked_up_at",
                 "cancelled_at"):
        if rec[name] is not None and rec[name] > t:
            rec[name] = None
    if assignments is not None:
        then = [a for a in assignments if a[0] <= t]
        last = then[-1] if then else [None, None]
        rec["courier_id"], rec["dispatched_at"] = last[1], last[0] if last[1] else None
    elif rec["dispatched_at"] is None:
        rec["courier_id"] = None
    # stage 4: picked up once every pickup it needs was made by t; cancelled by t first
    both = rec["picked_up_at"] is not None and (rec["second_restaurant_id"] is None
                                                or rec["second_picked_up_at"] is not None)
    rec["status"] = ("cancelled" if rec["cancelled_at"] is not None else
                     "delivered" if rec["delivered_at"] is not None else
                     "picked_up" if both else
                     "dispatched" if rec["courier_id"] is not None else "placed")
    rec["eta"] = None                  # stage-3 Delivery estimates: null in a read of the past
    return rec


def past_summary(shadow, t: int) -> dict:
    orders = [o for o in shadow.orders.values() if o["placed_at"] <= t]
    done = {o["order_id"] for o in orders
            if o["delivered_at"] is not None and o["delivered_at"] <= t}
    # stage 4 Cancellations: cancelled by t, worth 0; one cancelled later is valued as it stood
    gone = {o["order_id"] for o in orders
            if o.get("cancelled_at") is not None and o["cancelled_at"] <= t}
    entries = [e for e in shadow.ledger if e["order_id"] in done]
    worth = 0
    for o in orders:
        if o["order_id"] in gone:
            continue
        if o["order_id"] in done:
            worth += value(o["price"], o["promised_by"], o["delivered_at"])
        elif t > o["promised_by"] + LATE:
            worth += value(o["price"], o["promised_by"], None)
    return {"at": t, "accepted": len(orders), "delivered": len(done), "value": worth,
            "cancelled": 0,                                 # stage 4: no shadow order is cancelled
            "restaurant_total": sum(e["restaurant"] for e in entries),
            "courier_total": sum(e["courier"] for e in entries),
            "platform_total": sum(e["platform"] for e in entries),
            "cancelled": len(gone)}


class Recorder:
    """Reads the live order records and summary at the end of every second of the day."""

    def __init__(self, svc):
        self.svc, self.live = svc, {}

    def __call__(self, driver, _at):
        nxt = driver.events[0][0] if driver.events else None
        t = driver.shadow.at
        if nxt is not None and nxt <= t:
            return                     # more requests at this second are still to come
        if len(self.live) % 7 and nxt is not None:
            self.live.setdefault(t, None)       # read only some seconds, to keep it quick
            return
        orders = {oid: expect(self.svc.order(oid), 200).json() for oid in driver.shadow.orders}
        self.live[t] = (orders, self.svc.summary())


def played_day(svc, capacities=(1, 2, 3), n=24):
    body = mixed_town(capacities)
    expect(svc.reset(body), 204)
    rec = Recorder(svc)
    driver = Driver(svc, body, busy_orders(n, every=70), on_answer=rec)
    shadow = driver.play()
    return shadow, {t: v for t, v in rec.live.items() if v is not None}


# -- validation -----------------------------------------------------------------------

BAD = ["", "-1", "+5", "1.0", "1e3", "abc", " 5", "5 ", "0x10", "١٢", "99999999999999999999"]


@pytest.mark.parametrize("bad", BAD)
def test_bad_as_of_is_422(svc, bad):
    order, _ = svc.accepted(100)
    expect(svc.tick(500), 200)
    expect(svc.order_as_of(order["order_id"], bad), 422, "validation_failed")
    expect(svc.summary_as_of(bad), 422, "validation_failed")


def test_as_of_runs_from_zero_to_the_highest_accepted_at(svc):
    order, _ = svc.accepted(100)
    expect(svc.tick(500), 200)
    oid = order["order_id"]
    for ok in (100, 499, 500):
        expect(svc.order_as_of(oid, ok), 200)
    for ok in (0, 1, 500):
        assert expect(svc.summary_as_of(ok), 200).json()["at"] == ok
    expect(svc.order_as_of(oid, 501), 422, "validation_failed")
    expect(svc.summary_as_of(501), 422, "validation_failed")


def test_a_refused_request_does_not_raise_the_bound(svc):
    svc.accepted(100)
    expect(svc.place(900, price=5), 422)                   # refused: `at` stays 100
    expect(svc.report("c1", "picked_up", "nope", 900), 409, "wrong_order")
    expect(svc.summary_as_of(900), 422, "validation_failed")
    expect(svc.summary_as_of(100), 200)


def test_as_of_zero_right_after_reset(svc):
    assert expect(svc.summary_as_of(0), 200).json() == svc.summary()
    expect(svc.summary_as_of(1), 422, "validation_failed")


def test_repeated_as_of_is_422(svc):
    """Our reading (RUN.md): a repeated parameter is not one integer."""
    svc.accepted(100)
    resp = svc.req("GET", "/summary", token=OPS, params=[("as_of", "50"), ("as_of", "60")])
    expect(resp, 422, "validation_failed")


def test_callers_and_path_are_checked_before_as_of(svc):
    """stage-1 §4 order: token, then what the caller may do, then the path id (404), and
    only then `as_of` (422)."""
    order, _ = svc.accepted(100)
    oid = order["order_id"]
    expect(svc.order_as_of(oid, "bad", token=None), 401, "unauthenticated")
    expect(svc.order_as_of(oid, "bad", token="nobody"), 401, "unauthenticated")
    expect(svc.order_as_of(oid, "bad", token=C1["token"]), 403, "forbidden")
    expect(svc.order_as_of(oid, "bad", token=U2["token"]), 404, "not_found")
    expect(svc.order_as_of("no-such-order", "bad"), 404, "not_found")
    expect(svc.summary_as_of("bad", token=None), 401, "unauthenticated")
    expect(svc.summary_as_of("bad", token=U1["token"]), 403, "forbidden")
    expect(svc.order_as_of(oid, "bad", token=U1["token"]), 422, "validation_failed")


def test_a_customer_may_read_their_own_order_as_of(svc):
    order, _ = svc.accepted(100)
    expect(svc.tick(300), 200)
    got = expect(svc.order_as_of(order["order_id"], 200, token=U1["token"]), 200).json()
    assert got["order_id"] == order["order_id"] and got["placed_at"] == 100


# -- what it shows -------------------------------------------------------------------

def test_an_order_placed_later_is_404_and_placed_at_itself_is_visible(svc):
    order, _ = svc.accepted(100)
    expect(svc.tick(400), 200)
    oid = order["order_id"]
    expect(svc.order_as_of(oid, 99), 404, "not_found")
    now = expect(svc.order(oid), 200).json()
    assert expect(svc.order_as_of(oid, 100), 200).json() == past_order(now, 100)


def test_events_after_as_of_are_not_shown(svc):
    """Deliver one order; at each second around its events the record shows exactly what
    had happened by then."""
    oid, cid, picked, done = svc.deliver(100)
    now = expect(svc.order(oid), 200).json()
    d_at = now["dispatched_at"]
    for t, status in ((d_at - 1, "placed"), (d_at, "dispatched"), (picked - 1, "dispatched"),
                      (picked, "picked_up"), (done - 1, "picked_up"), (done, "delivered")):
        if t < 100:
            continue
        got = expect(svc.order_as_of(oid, t), 200).json()
        assert got == past_order(now, t), (t, got)
        assert got["status"] == status
        assert (got["courier_id"] == cid) == (status != "placed")
    s = expect(svc.summary_as_of(done - 1), 200).json()
    assert s["delivered"] == 0 and s["courier_total"] == 0 and s["at"] == done - 1
    s = expect(svc.summary_as_of(done), 200).json()
    assert s["delivered"] == 1 and s["value"] == now["price"]


def test_an_order_counts_as_lost_only_past_its_promise_plus_1800(svc):
    """value as of as_of: an undelivered order is -price/2 once as_of > promised_by + 1800."""
    lone = {**C1, "location": dict(R1["location"])}      # it could, but never reports
    expect(svc.reset(town_body(couriers=[lone])), 204)
    order, _ = svc.accepted(100, price=8000)
    end = order["promised_by"] + LATE
    expect(svc.tick(end + 600), 200)        # c1 never reports: the order is not delivered
    assert expect(svc.summary_as_of(end), 200).json()["value"] == 0
    assert expect(svc.summary_as_of(end + 1), 200).json()["value"] == -4000


def test_live_records_equal_their_as_of_form(svc):
    shadow, live = played_day(svc)
    assert len(live) >= 5, "too few seconds were read"
    for t, (orders, summary) in sorted(live.items()):
        assert expect(svc.summary_as_of(t), 200).json() == summary, t
        for oid, rec in orders.items():
            # stage-3 Delivery estimates: the live record has an eta, its as_of form null
            assert expect(svc.order_as_of(oid, t), 200).json() == {**rec, "eta": None}, (t, oid)
    assert shadow.orders


def test_any_second_matches_the_history(svc):
    """Seconds of events and seconds between them, worked out from the shadow history."""
    shadow, _ = played_day(svc, capacities=(2, 4), n=16)
    times = sorted({h[0] for h in shadow.history})
    seconds = set(times) | {t + 1 for t in times} | {t - 1 for t in times if t > 0}
    seconds |= {0, shadow.at}
    seconds = sorted(t for t in seconds if 0 <= t <= shadow.at)
    for t in seconds[::3] + [shadow.at]:
        assert expect(svc.summary_as_of(t), 200).json() == past_summary(shadow, t), t
        for oid, order in shadow.orders.items():
            want = past_order(order, t, shadow.assignments.get(oid))
            got = svc.order_as_of(oid, t)
            if want is None:
                expect(got, 404, "not_found")
            else:
                assert expect(got, 200).json() == want, (t, oid)


# -- the history survives restarts and transfers -------------------------------------

def _readings(svc, shadow):
    seconds = sorted({h[0] for h in shadow.history})[::4] + [shadow.at]
    return {t: (expect(svc.summary_as_of(t), 200).json(),
                {oid: svc.order_as_of(oid, t).content for oid in shadow.orders})
            for t in seconds}


def test_the_history_survives_export_and_import(svc):
    shadow, _ = played_day(svc, n=12)
    before = _readings(svc, shadow)
    doc = expect(svc.req("GET", "/_test/export"), 200).json()
    expect(svc.reset(), 204)
    expect(svc.req("POST", "/_test/import", json=doc, timeout=10), 204)
    assert _readings(svc, shadow) == before


@needs_container
def test_the_history_survives_a_kill(svc):
    shadow, _ = played_day(svc, n=12)
    before = _readings(svc, shadow)
    kill_restart(svc)
    assert _readings(svc, shadow) == before
