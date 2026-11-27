"""stage-4.md, "Couriers going offline": the `offline` report (no `order_id`, never late, a second
one `wrong_state`), the courier record's `offline`, the orders given back to `placed` and the
ones kept, no dispatch naming an offline courier, invariant 4 not counting one, the response,
the offline courier's remaining stops reordered, and invariant 1 as stage 4 words it."""
from conftest import OPS, expect
from s4_local import (COURIER_KEYS, DROP, HOME, c1_at, courier, get_courier, get_order, local,
                      offline, placed, route, snapshot, stop_report, town3)

FAR = {"x": 100, "y": 120}


def test_an_idle_courier_goes_offline():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        assert get_courier(svc, "c1")["offline"] is False
        body = expect(offline(svc, "c1", 10), 200).json()
        assert set(body) == {"courier", "dispatches", "routes"}, body
        rec = body["courier"]
        assert set(rec) == COURIER_KEYS, rec
        assert (rec["offline"], rec["status"], rec["route"], rec["order_ids"]) == (
            True, "idle", [], []), rec
        assert rec == get_courier(svc, "c1")
        listed = expect(svc.couriers(), 200).json()["couriers"]
        assert [(c["courier_id"], c["offline"]) for c in listed] == [("c1", True),
                                                                     ("c2", False)]


def test_an_offline_report_with_an_order_id_is_invalid():
    with local("batch") as svc:
        expect(svc.reset(town3(couriers=[c1_at(HOME)])), 204)
        oid = placed(svc, 10)["order_id"]
        expect(svc.tick(60), 200)
        before = snapshot(svc, oid, couriers=("c1",))
        expect(offline(svc, "c1", 70, order_id=oid), 422, "validation_failed")
        assert snapshot(svc, oid, couriers=("c1",)) == before


def test_an_offline_report_is_never_late():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        expect(svc.tick(100), 200)
        expect(offline(svc, "c1", 99), 409, "stale_time")
        assert get_courier(svc, "c1")["offline"] is False
        expect(offline(svc, "c1", 100), 200)                         # equal is not lower


def test_a_second_offline_report_is_wrong_state_and_a_repeat_is_not():
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        first = expect(offline(svc, "c1", 10, idem="k-off"), 200)
        expect(offline(svc, "c1", 20), 409, "wrong_state")
        again = offline(svc, "c1", 10, idem="k-off")
        assert (again.status_code, again.content) == (200, first.content)
        assert get_courier(svc, "c1")["offline"] is True


def test_unpicked_orders_go_back_picked_ones_stay_and_the_courier_finishes():
    """c1 (capacity 2) holds A and B from the tick at 60, picks A up and goes offline at once: B
    is placed again and goes to c2 at the next tick; c1 delivers A and stays offline."""
    with local("batch") as svc:
        expect(svc.reset(town3(couriers=[c1_at(HOME, capacity=2),
                                         courier("c2", {"x": 300, "y": 310})])), 204)
        a, b = placed(svc, 10)["order_id"], placed(svc, 20)["order_id"]
        assert expect(svc.tick(60), 200).json()["dispatches"] == [
            {"courier_id": "c1", "order_id": a}, {"courier_id": "c1", "order_id": b}]
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        body = expect(offline(svc, "c1", 610), 200).json()
        rec = body["courier"]
        assert (rec["order_ids"], rec["route"], rec["status"], rec["order_id"]) == (
            [a], route(("dropoff", a)), "to_dropoff", a), rec
        assert body["dispatches"] == [], body                        # 610 is no tick second
        assert {"courier_id": "c1", "stops": route(("dropoff", a))} in body["routes"], body
        back = get_order(svc, b)
        assert (back["status"], back["courier_id"], back["dispatched_at"]) == ("placed", None,
                                                                               None), back
        assert get_order(svc, a)["status"] == "picked_up"
        assert expect(svc.tick(660), 200).json()["dispatches"] == [
            {"courier_id": "c2", "order_id": b}]
        # invariant 1: one courier at a time, and the past shows each in its time
        then = get_order(svc, b, as_of=600)
        assert (then["status"], then["courier_id"], then["dispatched_at"]) == ("dispatched",
                                                                               "c1", 60), then
        gap = get_order(svc, b, as_of=630)
        assert (gap["status"], gap["courier_id"], gap["dispatched_at"]) == ("placed", None,
                                                                            None), gap
        now = get_order(svc, b)
        assert (now["courier_id"], now["dispatched_at"]) == ("c2", 660), now
        expect(stop_report(svc, "c1", "delivered", a, 810), 200)
        rec = get_courier(svc, "c1")
        assert (rec["offline"], rec["status"], rec["delivered_count"], rec["location"]) == (
            True, "idle", 1, DROP), rec
        c = placed(svc, 811)["order_id"]          # c2 is full and c1 offline: nobody takes it
        assert expect(svc.tick(840), 200).json()["dispatches"] == []
        assert get_order(svc, c)["status"] == "placed"


def test_no_dispatch_the_policy_names_for_an_offline_courier_is_made():
    """`reckless` names every courier for every order: c1, first in courier_id order and next
    to the restaurant, is offline, so c2 gets the order."""
    with local("reckless") as svc:
        expect(svc.reset(town3()), 204)
        expect(offline(svc, "c1", 1), 200)
        body = expect(svc.place(2), 201).json()
        assert [d["courier_id"] for d in body["dispatches"]] == ["c2"], body
        assert get_courier(svc, "c1")["order_ids"] == []


def test_invariant_4_does_not_count_an_offline_courier():
    """`hold`: only the service's overdue rule dispatches. Past promised_by it gives the order to
    the idle courier on shift that is not offline, c2, though c1 is nearer; with both offline
    the order stays placed."""
    with local("hold") as svc:
        expect(svc.reset(town3()), 204)
        expect(offline(svc, "c1", 1), 200)
        late = placed(svc, 2)
        body = expect(svc.tick(late["promised_by"] + 1), 200).json()
        assert body["dispatches"] == [{"courier_id": "c2", "order_id": late["order_id"]}], body

        expect(svc.reset(town3()), 204)
        expect(offline(svc, "c1", 1), 200)
        expect(offline(svc, "c2", 1), 200)
        late = placed(svc, 2)
        assert expect(svc.tick(late["promised_by"] + 5000), 200).json()["dispatches"] == []
        assert get_order(svc, late["order_id"])["status"] == "placed"


def test_the_offline_couriers_remaining_stops_may_be_reordered_in_its_response():
    """c1 holds A and B, both picked up; `reverse_offline` proposes its dropoffs reversed when it
    is offline. It has not left yet, so the response reorders them."""
    with local("batch+pickups_first+reverse_offline") as svc:
        expect(svc.reset(town3(couriers=[c1_at(HOME, capacity=2)])), 204)
        a = placed(svc, 10)["order_id"]
        b = placed(svc, 20, dropoff=FAR)["order_id"]
        expect(svc.tick(60), 200)
        assert get_courier(svc, "c1")["route"] == route(("pickup", a), ("pickup", b),
                                                        ("dropoff", a), ("dropoff", b))
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        expect(stop_report(svc, "c1", "picked_up", b, 620), 200)
        body = expect(offline(svc, "c1", 620), 200).json()
        want = route(("dropoff", b), ("dropoff", a))
        assert body["courier"]["route"] == want, body
        assert body["routes"] == [{"courier_id": "c1", "stops": want}], body
        expect(stop_report(svc, "c1", "delivered", b, 700), 200)
        expect(stop_report(svc, "c1", "delivered", a, 900), 200)


def test_an_offline_courier_survives_export_and_import():
    with local("batch") as svc:
        expect(svc.reset(town3(couriers=[c1_at(HOME, capacity=2)])), 204)
        a, b = placed(svc, 10)["order_id"], placed(svc, 20)["order_id"]
        expect(svc.tick(60), 200)
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        expect(offline(svc, "c1", 611), 200)
        before = snapshot(svc, a, b, couriers=("c1",))
        doc = expect(svc.req("GET", "/_test/export", token=OPS), 200).json()
        expect(svc.reset(town3()), 204)
        expect(svc.req("POST", "/_test/import", json=doc, timeout=10), 204)
        assert snapshot(svc, a, b, couriers=("c1",)) == before
        expect(offline(svc, "c1", 700), 409, "wrong_state")
