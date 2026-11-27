"""stage-4.md, "Upgrades": "`POST /_test/import` also accepts a document exported by the service
of any earlier stage. No order in it is cancelled or has a second restaurant, and no courier
is offline. A response completed before the export is repeated exactly as it was."

Always: the recorded stage-1 day (fixtures/stage1-day.json) is imported and the stage-4
operations then work on it: a placed order is cancelled, a courier goes offline and gives its
orders back.

With DISPATCH_WORLD and a running closed service of an earlier stage (DISPATCH_STAGE1_URL,
DISPATCH_STAGE2_URL, DISPATCH_STAGE3_URL): a kickoff-simulator day is played half-way there,
exported, imported here (and, with DISPATCH_CONTAINER, the service is killed straight after
the import), audited at stage 4 and played to the end; every POST answered before the export
must come back byte for byte, and every record reads the stage-4 fields as the spec says."""
import json
import os
import pathlib
import sys
import time

import httpx
import pytest

from conftest import BASE_URL, OPS, SLOW_LIMIT, expect, key
from test_transfer_restart import CONTAINER, kill_restart

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "stage1-day.json"
DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
WORLD = os.environ.get("DISPATCH_WORLD")
EARLIER = {n: os.environ.get(f"DISPATCH_STAGE{n}_URL") for n in (1, 2, 3)}

if WORLD:
    sys.path.insert(0, WORLD)
    import world as sim  # noqa: E402  pylint: disable=import-error

    class Recorded(sim.Http):
        """A simulator connection that keeps every POST and the raw bytes of its answer."""

        def __init__(self, base_url):
            super().__init__(base_url)
            self.posts = []

        def post(self, path, token, body, key):  # pylint: disable=redefined-outer-name
            started = time.monotonic()
            resp = self.client.post(path, json=body, headers={
                "Authorization": f"Bearer {token}", "Idempotency-Key": key})
            self.calls += 1
            self.slowest = max(self.slowest, time.monotonic() - started)
            self.posts.append((path, token, body, key, resp.status_code, resp.content))
            return resp.status_code, resp.json()


def stage4_fields_are_empty(svc, ops):
    """No order is cancelled or has a second restaurant, no courier is offline, no entry has a
    second restaurant, and the summary counts no cancelled order."""
    orders, after = [], None
    while True:
        params = {"limit": 200, **({"after": after} if after else {})}
        page = expect(svc.req("GET", "/orders", token=ops, params=params), 200).json()
        orders += page["orders"]
        if not page["has_more"]:
            break
        after = page["orders"][-1]["order_id"]
    assert orders
    for order in orders:
        assert order["status"] != "cancelled" and order["cancelled_at"] is None, order
        assert (order["second_restaurant_id"], order["second_ready_at"],
                order["second_picked_up_at"]) == (None, None, None), order
    for rec in expect(svc.couriers(token=ops), 200).json()["couriers"]:
        assert rec["offline"] is False, rec
    for entry in expect(svc.req("GET", "/ledger", token=ops, params={"limit": 200}),
                        200).json()["entries"]:
        assert (entry["second_restaurant_id"], entry["second_restaurant"]) == (None, 0), entry
    assert expect(svc.req("GET", "/summary", token=ops), 200).json()["cancelled"] == 0
    return orders


def test_the_stage_4_operations_work_on_an_imported_stage_1_day(svc):
    expect(svc.req("POST", "/_test/import", json=DATA["export"], timeout=SLOW_LIMIT), 204)
    stage4_fields_are_empty(svc, OPS)
    tokens = {c["customer_id"]: c["token"] for c in DATA["reset"]["customers"]}
    at = svc.summary()["at"]
    placed = [o for o in DATA["orders"] if o["status"] == "placed"]
    held = [o for o in DATA["orders"] if o["status"] == "dispatched"]
    assert placed and held, "the fixture has a placed and a dispatched order"
    order = placed[0]
    got = expect(svc.req("POST", f"/orders/{order['order_id']}/cancel",
                         token=tokens[order["customer_id"]], json={"at": at}, idem=key()),
                 200).json()["order"]
    assert (got["status"], got["cancelled_at"]) == ("cancelled", at), got
    assert svc.summary()["cancelled"] == 1
    gone = held[0]
    cid = gone["courier_id"]
    token = {c["courier_id"]: c["token"] for c in DATA["reset"]["couriers"]}[cid]
    rec = expect(svc.req("POST", f"/couriers/{cid}/reports", token=token,
                         json={"event": "offline", "at": at}, idem=key()), 200).json()["courier"]
    assert rec["offline"] is True and gone["order_id"] not in rec["order_ids"], rec
    back = expect(svc.order(gone["order_id"]), 200).json()     # placed again, or already
    assert back["courier_id"] != cid, back                       # given to another courier
    assert back["status"] in ("placed", "dispatched"), back
    if back["status"] == "placed":
        assert back["dispatched_at"] is None, back


@pytest.mark.parametrize("killed", [False, True], ids=["import", "import-then-kill"])
@pytest.mark.parametrize("stage", [1, 2, 3])
def test_a_day_moves_from_an_earlier_stage_to_stage_4(svc, stage, killed):
    if not (WORLD and EARLIER[stage]):
        pytest.skip(f"set DISPATCH_WORLD and DISPATCH_STAGE{stage}_URL")
    if killed and not CONTAINER:
        pytest.skip("set DISPATCH_CONTAINER")
    day = sim.make_day(4400 + 10 * stage + killed, stage=stage, orders=400, couriers=20,
                       restaurants=40, length=21_600)
    old, new = Recorded(EARLIER[stage]), sim.Http(BASE_URL)
    try:
        played = sim.World(day, old, stage=stage)
        while not played.finished() and played.result.at < 9_000:
            played.step()
        before = list(old.posts)
        doc = expect(httpx.get(EARLIER[stage].rstrip("/") + "/_test/export",
                               timeout=SLOW_LIMIT), 200).json()
        expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)
        if killed:
            kill_restart(svc)                   # nothing else reaches the service first
            new.reconnect()

        played.service = new
        played.stage = 4
        played.replay_last()
        sim.audit(played)
        ops = day["reset"]["ops_token"]
        stage4_fields_are_empty(svc, ops)
        for path, token, body, k, status, raw in before:
            again = svc.req("POST", path, token=token, json=body, idem=k)
            assert (again.status_code, again.content) == (status, raw), (path, body)
        played.play()
        sim.audit(played)
        assert any(o["delivered_at"] for o in played.result.orders.values())
    finally:
        old.close()
        new.close()



def exported_state(svc):
    return expect(svc.req("GET", "/_test/export", timeout=SLOW_LIMIT), 200).json()["state"]


def undo_each_last_stop(svc, ops):
    """Stage 4, reading E6: straight after an import of an earlier stage's document, each
    courier's latest stop is undone. Either it is taken back, so the courier is again where
    its stop before that one was, and the stop is unmade and first on its route; or the
    document cannot tell what the report changed, and the undo is `409 wrong_state` and
    changes nothing. Returns how many were taken back and how many refused."""
    taken = refused = 0
    for cid in [c["courier_id"] for c in exported_state(svc)["couriers"]]:
        state = exported_state(svc)
        places = {r["restaurant_id"]: (r["x"], r["y"]) for r in state["restaurants"]}
        token = next(c["token"] for c in state["couriers"] if c["courier_id"] == cid)
        stops = sorted((o[name], action, o["order_id"],
                        places[o["restaurant_id"]] if action == "pickup" else (o["dx"], o["dy"]))
                       for o in state["orders"] if o["courier_id"] == cid
                       for action, name in (("pickup", "picked_up_at"),
                                            ("dropoff", "delivered_at"))
                       if o[name] is not None)
        if not stops:
            continue
        at, action, order_id, _ = stops[-1]
        answer = svc.req("POST", f"/couriers/{cid}/reports", token=token,
                         json={"event": "undo", "order_id": order_id, "at": state["at"]},
                         idem=key())
        if answer.status_code == 409:
            assert answer.json()["error"]["code"] == "wrong_state", answer.text
            assert exported_state(svc) == state
            refused += 1
            continue
        rec = expect(answer, 200).json()["courier"]
        earlier = [t for t, *_ in stops if t < at]
        assert earlier, f"{cid}'s first stop was taken back, but where it started is not known"
        then = max(earlier)
        came_from = {place for t, *_, place in stops if t == then}
        assert len(came_from) == 1, stops
        assert (rec["location"]["x"], rec["location"]["y"]) == came_from.pop(), rec
        assert rec["route"][0] == {"order_id": order_id, "action": action}, rec
        now = expect(svc.order(order_id, token=ops), 200).json()
        assert now["picked_up_at" if action == "pickup" else "delivered_at"] is None, now
        taken += 1
    return taken, refused


@pytest.mark.parametrize("source", ["recorded-stage-1", 1, 2, 3])
def test_a_report_is_undone_straight_after_an_earlier_stages_import(svc, source):
    """Reading E6 on documents of earlier stages: the recorded stage-1 day, and, with
    DISPATCH_WORLD and DISPATCH_STAGE{N}_URL, a kickoff-simulator day played to 9000 s on the
    closed service of stage N."""
    if source == "recorded-stage-1":
        doc, ops = DATA["export"], OPS
    elif not (WORLD and EARLIER[source]):
        pytest.skip(f"set DISPATCH_WORLD and DISPATCH_STAGE{source}_URL")
    else:
        day = sim.make_day(4500 + source, stage=source, orders=200, couriers=12)
        old = sim.Http(EARLIER[source])
        try:
            played = sim.World(day, old, stage=source)
            while not played.finished() and played.result.at < 9_000:
                played.step()
        finally:
            old.close()
        doc = expect(httpx.get(EARLIER[source].rstrip("/") + "/_test/export",
                               timeout=SLOW_LIMIT), 200).json()
        ops = day["reset"]["ops_token"]
    expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)
    taken, refused = undo_each_last_stop(svc, ops)
    assert taken, f"no last report could be taken back ({refused} refused)"
