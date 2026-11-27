"""stage-4.md, "Cancellations": `POST /orders/{order_id}/cancel` (customer), its retries (§10),
`404` for another customer's order, `cancelled` while `placed` and `409 too_late` otherwise,
the fifth status and `cancelled_at`, never dispatched, value 0 even when counted as lost, not
counted for invariant 4, `GET /orders?status=cancelled`, the summary's `cancelled`, and the
reading of the past."""
from conftest import OPS, U2, expect
from s4_local import (DROP, HOME, R1, SUMMARY_KEYS, c1_at, cancel, courier, get_courier,
                      get_order, local, placed, snapshot, stop_report, summary_as_of, town3,
                      travel)


def one_courier(svc, **extra):
    expect(svc.reset(town3(couriers=[c1_at(HOME, **extra)])), 204)


def test_a_placed_order_is_cancelled():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        order = placed(svc, 10)
        oid = order["order_id"]
        body = expect(cancel(svc, oid, 20), 200).json()
        assert set(body) == {"order", "dispatches", "routes"}, body
        assert body["dispatches"] == [] and body["routes"] == [], body
        got = body["order"]
        assert got["status"] == "cancelled" and got["cancelled_at"] == 20, got
        assert got == get_order(svc, oid)
        # nothing else of the order changes
        assert {k: v for k, v in got.items() if k not in ("status", "cancelled_at")} == \
            {k: v for k, v in order.items() if k not in ("status", "cancelled_at")}
        assert order["cancelled_at"] is None
        listed = expect(svc.orders(status="cancelled"), 200).json()["orders"]
        assert [o["order_id"] for o in listed] == [oid], listed
        assert expect(svc.orders(status="placed"), 200).json()["orders"] == []
        summ = svc.summary()
        assert set(summ) == SUMMARY_KEYS, summ
        assert (summ["accepted"], summ["cancelled"], summ["value"]) == (1, 1, 0), summ


def test_a_cancel_answers_with_the_dispatches_of_its_request():
    """The response carries `dispatches` and `routes` like any other write: a cancel at a tick
    second lets the batch policy give the courier the next order."""
    with local("batch") as svc:
        one_courier(svc)
        a = placed(svc, 10)["order_id"]
        assert expect(svc.tick(60), 200).json()["dispatches"] == [
            {"courier_id": "c1", "order_id": a}]
        b, c = placed(svc, 70)["order_id"], placed(svc, 80)["order_id"]
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        done = 610 + travel(R1["location"], DROP, 0)                   # 810
        expect(stop_report(svc, "c1", "delivered", a, done), 200)
        assert done % 60
        body = expect(cancel(svc, b, done - done % 60 + 60), 200).json()
        assert body["dispatches"] == [{"courier_id": "c1", "order_id": c}], body
        assert body["routes"] == [{"courier_id": "c1", "stops": [
            {"order_id": c, "action": "pickup"}, {"order_id": c, "action": "dropoff"}]}], body


def test_another_customers_order_is_not_found_and_other_callers_are_forbidden():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        oid = placed(svc, 10)["order_id"]
        expect(cancel(svc, oid, 20, token=U2["token"]), 404, "not_found")
        expect(cancel(svc, "o-none", 20), 404, "not_found")
        expect(cancel(svc, oid, 20, token=OPS), 403, "forbidden")
        expect(cancel(svc, oid, 20, token="tok-c1"), 403, "forbidden")
        expect(cancel(svc, oid, 20, token="nobody"), 401, "unauthenticated")
        assert get_order(svc, oid)["status"] == "placed"


def test_a_cancel_follows_the_retry_rules():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        oid = placed(svc, 10)["order_id"]
        expect(cancel(svc, oid, 20, idem=""), 422, "validation_failed")
        expect(svc.req("POST", f"/orders/{oid}/cancel", token="tok-u1", json={"at": 20}), 422,
               "validation_failed")                                  # no key at all
        assert get_order(svc, oid)["status"] == "placed"
        first = expect(cancel(svc, oid, 20, idem="k-cancel"), 200)
        expect(svc.tick(500), 200)
        again = cancel(svc, oid, 20, idem="k-cancel")              # below 500: still a repeat
        assert (again.status_code, again.content) == (first.status_code, first.content)
        expect(cancel(svc, oid, 21, idem="k-cancel"), 409, "idempotency_key_reuse")
        refused = expect(cancel(svc, oid, 600, idem="k-late"), 409, "too_late")
        again = cancel(svc, oid, 600, idem="k-late")               # a refusal is repeated too
        assert (again.status_code, again.content) == (409, refused.content)
        assert svc.summary()["cancelled"] == 1


def test_a_cancel_below_the_highest_at_is_stale():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        oid = placed(svc, 10)["order_id"]
        expect(svc.tick(100), 200)
        expect(cancel(svc, oid, 99), 409, "stale_time")
        assert get_order(svc, oid)["status"] == "placed"
        assert expect(cancel(svc, oid, 100), 200).json()["order"]["cancelled_at"] == 100


def test_in_any_other_status_a_cancel_is_too_late_and_changes_nothing():
    with local("batch") as svc:
        one_courier(svc)
        oid = placed(svc, 10)["order_id"]
        expect(svc.tick(60), 200)                                     # dispatched to c1

        def refused(at):
            before = snapshot(svc, oid, couriers=("c1",))
            expect(cancel(svc, oid, at), 409, "too_late")
            assert snapshot(svc, oid, couriers=("c1",)) == before

        refused(61)
        expect(stop_report(svc, "c1", "picked_up", oid, 610), 200)
        refused(611)
        expect(stop_report(svc, "c1", "delivered", oid, 710), 200)
        refused(711)
        other = placed(svc, 720 + 1)["order_id"]
        expect(cancel(svc, other, 722), 200)
        before = snapshot(svc, other, couriers=("c1",))
        expect(cancel(svc, other, 723), 409, "too_late")               # already cancelled
        assert snapshot(svc, other, couriers=("c1",)) == before


def test_a_dispatch_the_policy_names_for_a_cancelled_order_is_never_made():
    """`reckless` names every courier with every order not delivered, cancelled ones included."""
    with local("reckless") as svc:
        expect(svc.reset(town3()), 204)
        # a reckless policy dispatches at once, so the order is cancelled before any courier
        # could take it only if both couriers are busy: give them an order each first
        first = [placed(svc, 1)["order_id"], placed(svc, 2)["order_id"]]
        assert all(get_order(svc, o)["status"] == "dispatched" for o in first)
        oid = placed(svc, 3)["order_id"]
        assert get_order(svc, oid)["status"] == "placed"              # nobody has room
        expect(cancel(svc, oid, 4), 200)
        held = {o: get_order(svc, o)["courier_id"] for o in first}
        for o, c in held.items():
            expect(stop_report(svc, c, "picked_up", o, 610), 200)
        for o, c in held.items():
            body = expect(stop_report(svc, c, "delivered", o, 9000), 200).json()
            assert body["dispatches"] == [], body               # the cancelled order stays
        assert expect(svc.tick(99999), 200).json()["dispatches"] == []
        got = get_order(svc, oid)
        assert (got["status"], got["courier_id"], got["dispatched_at"]) == ("cancelled", None,
                                                                             None)
        assert get_courier(svc, "c1")["status"] == "idle"


def test_a_cancelled_order_does_not_count_for_invariant_4():
    """`hold` never dispatches; long past its promised_by a cancelled order is still not given
    to the idle courier by the service's own overdue rule."""
    with local("hold") as svc:
        one_courier(svc)
        order = placed(svc, 10)
        expect(cancel(svc, order["order_id"], 20), 200)
        assert expect(svc.tick(order["promised_by"] + 5000), 200).json()["dispatches"] == []
        assert get_courier(svc, "c1")["status"] == "idle"


def test_a_lost_order_once_cancelled_has_value_0_and_the_past_keeps_it():
    """The only courier's shift is over, so the order stays placed and is counted as lost past
    promised_by + 1800; cancelled, it is worth 0. As of a time before the cancel it is valued as
    it stood then, and not counted as cancelled."""
    with local("hold") as svc:
        expect(svc.reset(town3(couriers=[courier("c1", HOME, shift={"start": 0, "end": 50})])),
               204)
        order = placed(svc, 60, price=9000)
        lost = order["promised_by"] + 1801
        expect(svc.tick(lost), 200)
        assert svc.summary()["value"] == -4500
        body = expect(cancel(svc, order["order_id"], lost + 5), 200).json()
        assert body["order"]["cancelled_at"] == lost + 5
        summ = svc.summary()
        assert (summ["value"], summ["cancelled"], summ["accepted"]) == (0, 1, 1), summ
        then = summary_as_of(svc, lost + 4)
        assert (then["value"], then["cancelled"], then["accepted"]) == (-4500, 0, 1), then
        now = summary_as_of(svc, lost + 5)
        assert (now["value"], now["cancelled"]) == (0, 1), now
        old = get_order(svc, order["order_id"], as_of=lost + 4)
        assert (old["status"], old["cancelled_at"]) == ("placed", None), old
        new = get_order(svc, order["order_id"], as_of=lost + 5)
        assert (new["status"], new["cancelled_at"]) == ("cancelled", lost + 5), new
