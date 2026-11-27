"""stage-4.md, "Undoing a report": the `undo` report, never late, its refusals in order (each
changing nothing), and everything it puts back: the stop first in the route again, the order's
time and status, a delivered order held again in its place with its ledger entry, count and
value back, the `pay` the report added, the courier's location, the orders dispatched since
given back, the courier setting out again (eta) on a route that must start with that stop, and
the reading of the past in which the stop was never made.

Times: r1 (100,100) prep 600; c1 starts at (100,105); an order placed at 10 from r1 to
(105,105) is ready at 610 and promised by 1710; the scripted `batch` policy dispatches at tick
seconds."""
from conftest import R1, expect
from s4_local import (DROP, HOME, NEAR, R3, blocks, c1_at, entries, get_courier, get_order,
                      local, offline, placed, route, snapshot, split1, split2, stop_report,
                      summary_as_of, town3, undo)

R1_AT, R3_AT = R1["location"], R3["location"]


def with_c1(svc, restaurants=None, **extra):
    expect(svc.reset(town3(couriers=[c1_at(HOME, **extra)], restaurants=restaurants)), 204)


def dispatched_a(svc, **extra):
    with_c1(svc, **extra)
    a = placed(svc, 10)["order_id"]
    assert expect(svc.tick(60), 200).json()["dispatches"] == [{"courier_id": "c1",
                                                                "order_id": a}]
    return a


def test_an_undone_pickup_is_put_back():
    with local("batch") as svc:
        a = dispatched_a(svc)
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        assert get_courier(svc, "c1")["location"] == R1_AT
        body = expect(undo(svc, "c1", a, 620), 200).json()
        assert set(body) == {"courier", "dispatches", "routes"}, body
        rec = body["courier"]
        assert rec == get_courier(svc, "c1")
        assert (rec["route"], rec["status"], rec["order_id"], rec["order_ids"],
                rec["location"]) == (route(("pickup", a), ("dropoff", a)), "to_pickup", a, [a],
                                     HOME), rec
        assert {"courier_id": "c1", "stops": route(("pickup", a), ("dropoff", a))} in \
            body["routes"], body
        got = get_order(svc, a)
        assert (got["status"], got["picked_up_at"], got["courier_id"], got["dispatched_at"]) == (
            "dispatched", None, "c1", 60), got
        # it sets out again at 620 from (100,105): r1 at 720, (105,105) at 920
        assert got["eta"] == 620 + 20 * blocks(HOME, R1_AT) + 20 * blocks(R1_AT, DROP) == 920
        then = get_order(svc, a, as_of=615)                 # the stop was never made
        assert (then["status"], then["picked_up_at"]) == ("dispatched", None), then
        again = expect(stop_report(svc, "c1", "picked_up", a, 720), 200).json()
        assert again["courier"]["route"] == route(("dropoff", a))
        assert get_order(svc, a)["picked_up_at"] == 720


def test_an_undone_delivery_is_put_back_with_its_money():
    with local("batch") as svc:
        a = dispatched_a(svc)
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        expect(stop_report(svc, "c1", "delivered", a, 810), 200)
        assert len(entries(svc)) == 1 and svc.summary()["delivered"] == 1
        body = expect(undo(svc, "c1", a, 820), 200).json()
        rec = body["courier"]
        assert (rec["order_ids"], rec["route"], rec["status"], rec["order_id"],
                rec["delivered_count"], rec["location"]) == (
            [a], route(("dropoff", a)), "to_dropoff", a, 0, R1_AT), rec
        got = get_order(svc, a)
        assert (got["status"], got["delivered_at"], got["picked_up_at"]) == ("picked_up", None,
                                                                             610), got
        assert got["eta"] == 820 + 20 * blocks(R1_AT, DROP) == 1020
        assert entries(svc) == []
        summ = svc.summary()
        assert (summ["delivered"], summ["value"], summ["restaurant_total"],
                summ["courier_total"], summ["platform_total"]) == (0, 0, 0, 0, 0), summ
        then = get_order(svc, a, as_of=815)                 # the stop was never made
        assert (then["status"], then["delivered_at"]) == ("picked_up", None), then
        assert summary_as_of(svc, 815)["delivered"] == 0
        expect(stop_report(svc, "c1", "delivered", a, 1020), 200)
        assert [e["order_id"] for e in entries(svc)] == [a]
        assert svc.summary()["value"] == 8400


def test_an_undone_delivery_is_valued_as_an_order_not_delivered():
    """Delivered 290 s late it is worth part of its price; taken back at 3600, past
    promised_by + 1800 = 3510, it is an undelivered order counted as lost."""
    with local("batch") as svc:
        a = dispatched_a(svc)
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        expect(stop_report(svc, "c1", "delivered", a, 2000), 200)
        assert svc.summary()["value"] == 8400 * (1800 - 290) // 1800
        expect(svc.tick(3600), 200)
        expect(undo(svc, "c1", a, 3600), 200)
        assert svc.summary()["value"] == -4200


def test_a_delivered_order_is_held_again_in_its_place():
    with local("batch+pickups_first") as svc:
        with_c1(svc, capacity=2)
        a, b = placed(svc, 10)["order_id"], placed(svc, 20)["order_id"]
        expect(svc.tick(60), 200)
        assert get_courier(svc, "c1")["order_ids"] == [a, b]
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        expect(stop_report(svc, "c1", "picked_up", b, 620), 200)
        expect(stop_report(svc, "c1", "delivered", a, 820), 200)
        assert get_courier(svc, "c1")["order_ids"] == [b]
        rec = expect(undo(svc, "c1", a, 830), 200).json()["courier"]
        assert rec["order_ids"] == [a, b], rec
        assert rec["route"] == route(("dropoff", a), ("dropoff", b)), rec


def test_the_pay_an_undone_report_added_is_taken_off():
    """r1 (100,100) and r3 (100,140), both orders to (105,105). c1 picks A up at r1, then
    reports B's pickup at r3 by mistake, takes it back and makes it later. A travels r1 -> r3
    (40 blocks, alone) once only: its pay is 400 + 40 x 10 / 2 = 600, not 1000."""
    with local("batch+pickups_first") as svc:
        with_c1(svc, restaurants=NEAR, capacity=2)
        a = placed(svc, 10)["order_id"]
        b = placed(svc, 20, restaurant_id="r3")["order_id"]
        expect(svc.tick(60), 200)
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        expect(stop_report(svc, "c1", "picked_up", b, 1410), 200)
        rec = expect(undo(svc, "c1", b, 1420), 200).json()["courier"]
        assert rec["location"] == R1_AT and rec["route"] == route(
            ("pickup", b), ("dropoff", a), ("dropoff", b)), rec
        expect(stop_report(svc, "c1", "picked_up", b, 2220), 200)
        expect(stop_report(svc, "c1", "delivered", a, 3020), 200)
        expect(stop_report(svc, "c1", "delivered", b, 3020), 200)
        got = {e["order_id"]: e for e in entries(svc)}
        assert got[a]["courier"] == split1(8400, 400 + 200)["courier"], got[a]
        assert got[b]["courier"] == split1(8400, 200)["courier"], got[b]


def test_orders_dispatched_in_the_reports_response_or_since_go_back():
    """c1 (capacity 4) holds A and D from 60. Its pickup of A at 660, a tick second, is answered
    with B dispatched to it; C follows at the tick at 720. Undoing the pickup gives B and C back
    and keeps D."""
    with local("batch") as svc:
        with_c1(svc, capacity=4)
        a, d = placed(svc, 10)["order_id"], placed(svc, 20)["order_id"]
        expect(svc.tick(60), 200)
        b = placed(svc, 620)["order_id"]
        assert expect(stop_report(svc, "c1", "picked_up", a, 660), 200).json()["dispatches"] == [
            {"courier_id": "c1", "order_id": b}]
        c = placed(svc, 670)["order_id"]
        assert expect(svc.tick(720), 200).json()["dispatches"] == [{"courier_id": "c1",
                                                                    "order_id": c}]
        body = expect(undo(svc, "c1", a, 730), 200).json()
        assert body["dispatches"] == [], body                      # 730 is no tick second
        rec = body["courier"]
        assert rec["order_ids"] == [a, d], rec
        assert rec["route"] == route(("pickup", a), ("dropoff", a), ("pickup", d),
                                     ("dropoff", d)), rec
        for oid in (b, c):
            got = get_order(svc, oid)
            assert (got["status"], got["courier_id"], got["dispatched_at"]) == ("placed", None,
                                                                                None), got
        assert get_order(svc, d)["status"] == "dispatched"
        then = get_order(svc, b, as_of=700)       # changed at the undo's own at
        assert (then["status"], then["courier_id"], then["dispatched_at"]) == ("dispatched",
                                                                               "c1", 660), then
        assert get_order(svc, b, as_of=730)["status"] == "placed"
        assert {x["order_id"] for x in expect(svc.tick(780), 200).json()["dispatches"]} == {b, c}


def test_refusals_come_in_order_and_change_nothing():
    with local("batch") as svc:
        with_c1(svc, capacity=2)
        a, d = placed(svc, 10)["order_id"], placed(svc, 20)["order_id"]
        expect(svc.tick(60), 200)

        def refused(order_id, at, code):
            before = snapshot(svc, a, d, couriers=("c1",))
            expect(undo(svc, "c1", order_id, at), 409, code)
            assert snapshot(svc, a, d, couriers=("c1",)) == before

        refused(a, 70, "wrong_state")              # no report yet
        refused("o-none", 70, "wrong_state")       # wrong_state is checked before wrong_order
        expect(stop_report(svc, "c1", "picked_up", a, 610), 200)
        refused(d, 620, "wrong_order")             # held, but not the report's order
        refused("o-none", 620, "wrong_order")
        expect(svc.tick(700), 200)
        refused(a, 650, "stale_time")              # never late, though after its last report
        replay = expect(undo(svc, "c1", a, 700, idem="k-undo"), 200)
        again = undo(svc, "c1", a, 700, idem="k-undo")
        assert (again.status_code, again.content) == (200, replay.content)
        refused(a, 710, "wrong_state")             # the last report is an undo
        expect(stop_report(svc, "c1", "picked_up", a, 800), 200)
        expect(offline(svc, "c1", 800), 200)
        refused(a, 810, "wrong_state")             # the last report is offline


def test_after_an_undo_the_route_starts_with_the_stop_taken_back():
    """A two-restaurant order X (r1 then r3). `flip_two` proposes its two pickups swapped
    whenever both are in the route: at the dispatch c1 has not left, so the route becomes
    second_pickup, pickup, dropoff. After the second pickup is taken back the courier is on its
    way to it again, so the swapped route the policy proposes is refused."""
    with local("batch+flip_two") as svc:
        with_c1(svc, restaurants=NEAR)
        x = placed(svc, 10, second="r3")["order_id"]
        body = expect(svc.tick(60), 200).json()
        flipped = route(("second_pickup", x), ("pickup", x), ("dropoff", x))
        assert body["routes"] == [{"courier_id": "c1", "stops": flipped}], body
        expect(stop_report(svc, "c1", "second_picked_up", x, 320), 200)
        body = expect(undo(svc, "c1", x, 330), 200).json()
        assert body["courier"]["route"] == flipped, body
        expect(svc.tick(360), 200)
        assert get_courier(svc, "c1")["route"] == flipped
        got = get_order(svc, x)
        assert (got["status"], got["second_picked_up_at"]) == ("dispatched", None), got
        expect(stop_report(svc, "c1", "second_picked_up", x, 400), 200)


def test_an_undone_second_pickup_is_put_back_with_its_pay():
    """X from r1 and r3 to (105,105): picked up at r1 at 610, at r3 at 1410 (40 blocks on), so
    it is picked_up. The second pickup is taken back: X is dispatched again, c1 is at r1 and
    makes the r3 stop again; X's pay is the 40 blocks r1 -> r3 once and r3 -> (105,105)."""
    with local("batch") as svc:
        with_c1(svc, restaurants=NEAR)
        x = placed(svc, 10, second="r3")["order_id"]
        expect(svc.tick(60), 200)
        expect(stop_report(svc, "c1", "picked_up", x, 610), 200)
        expect(stop_report(svc, "c1", "second_picked_up", x, 1410), 200)
        assert get_order(svc, x)["status"] == "picked_up"
        rec = expect(undo(svc, "c1", x, 1420), 200).json()["courier"]
        assert (rec["route"], rec["status"], rec["location"]) == (
            route(("second_pickup", x), ("dropoff", x)), "to_pickup", R1_AT), rec
        got = get_order(svc, x)
        assert (got["status"], got["picked_up_at"], got["second_picked_up_at"]) == (
            "dispatched", 610, None), got
        assert get_order(svc, x, as_of=1415)["second_picked_up_at"] is None
        expect(stop_report(svc, "c1", "second_picked_up", x, 2220), 200)
        expect(stop_report(svc, "c1", "delivered", x, 3020), 200)
        [entry] = entries(svc)
        pay = 10 * blocks(R1_AT, R3_AT) + 10 * blocks(R3_AT, DROP)
        want = split2(8400, pay)
        assert {k: entry[k] for k in want} == want, entry
        assert entry["second_restaurant_id"] == "r3"
