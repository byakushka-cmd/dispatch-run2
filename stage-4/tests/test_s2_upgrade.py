"""stage-2 Upgrades: POST /_test/import also accepts a document exported by the stage-1
service. Every courier in it has capacity 1, the day continues from where the export left it,
and a response completed before the export is repeated exactly as it was.

fixtures/stage1-day.json was recorded from the closed stage-1 service by
tools/make_stage1_day.py: the reset body, every POST with its key and raw answer, the
records at the end, and the export. DISPATCH_STAGE1_URL (a running stage-1 service) adds a
kickoff-simulator day that moves from stage 1 to stage 2 half-way."""
import json
import os
import pathlib
import sys

import httpx
import pytest

from conftest import BASE_URL, OPS, SLOW_LIMIT, U1, U2, expect
from shadow import SECOND_NONE, Driver, Shadow
from test_s2_past import past_order, past_summary

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "stage1-day.json"
DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
STAGE1 = os.environ.get("DISPATCH_STAGE1_URL")
WORLD = os.environ.get("DISPATCH_WORLD")


def upgrade(svc):
    expect(svc.req("POST", "/_test/import", json=DATA["export"], timeout=SLOW_LIMIT), 204)


def replay_all(svc):
    for call in DATA["calls"]:
        again = svc.req("POST", call["path"], token=call["token"], json=call["body"],
                        idem=call["key"])
        assert again.status_code == call["status"], call
        assert again.content == call["raw"].encode("utf-8"), (call["path"], again.text)
        assert "routes" not in again.json(), "a stage-1 answer gained a `routes` key"


def test_the_fixture_covers_every_state():
    assert {o["status"] for o in DATA["orders"]} == {"placed", "dispatched", "picked_up",
                                                     "delivered"}
    assert {c["status"] for c in DATA["calls"]} >= {201, 200, 409, 422}


def test_a_stage_1_export_imports_and_answers_as_before(svc):
    upgrade(svc)
    replay_all(svc)
    for order in DATA["orders"]:
        # stage-3 Upgrades: no order in an earlier stage's export is scheduled
        got = expect(svc.order(order["order_id"]), 200).json()
        eta = got.pop("eta")
        # stage 4 Upgrades: and no order in it is cancelled or has a second restaurant
        assert got == {**order, "scheduled_for": None, **SECOND_NONE, "cancelled_at": None}
        # stage-3 Delivery estimates: an estimate only for an order on its way (its value is
        # checked by the world audit in test_s3_upgrade.py)
        on_way = order["status"] in ("dispatched", "picked_up")
        assert (eta is not None) == on_way and (eta is None or isinstance(eta, int)), (order, eta)
    assert svc.summary() == {**DATA["summary"], "cancelled": 0}     # stage 4 adds cancelled
    # stage 4: each entry gains the second restaurant's fields, null and 0
    assert expect(svc.ledger(), 200).json()["entries"] == [
        {**e, "second_restaurant_id": None, "second_restaurant": 0} for e in DATA["ledger"]]


def test_upgraded_couriers_have_capacity_one_and_derived_routes(svc):
    upgrade(svc)
    orders = {o["order_id"]: o for o in DATA["orders"]}
    listed = expect(svc.couriers(), 200).json()["couriers"]
    assert [c["courier_id"] for c in listed] == sorted(DATA["couriers"])
    for rec in listed:
        old = DATA["couriers"][rec["courier_id"]]
        oid = old["order_id"]
        if oid is None:
            route = []
        elif orders[oid]["picked_up_at"] is None:
            route = [{"order_id": oid, "action": "pickup"}, {"order_id": oid, "action": "dropoff"}]
        else:
            route = [{"order_id": oid, "action": "dropoff"}]
        assert rec == {**old, "capacity": 1, "order_ids": [oid] if oid else [], "route": route,
                       "shift": None,           # stage-3 Upgrades: no courier has a shift
                       "offline": False}        # stage-4 Upgrades: and none is offline


def test_the_upgraded_day_continues_at_stage_2(svc):
    upgrade(svc)
    shadow = Shadow(DATA["reset"])
    at = DATA["summary"]["at"]
    shadow.seed(DATA["orders"], DATA["couriers"],
                [{**e, "second_restaurant_id": None, "second_restaurant": 0}   # stage 4
                 for e in DATA["ledger"]], at)
    more = [(at + 30 * i, "r1" if i % 2 else "r2", {"x": 110 + 3 * i, "y": 105 + 2 * i},
             6400 + 100 * i, U1["token"] if i % 2 else U2["token"]) for i in range(1, 9)]
    driver = Driver(svc, DATA["reset"], more, start=at)
    driver.shadow = shadow
    driver.resume(DATA["left_at"])
    driver.play()
    shadow.verify(svc, OPS)
    assert all(o["delivered_at"] is not None for o in shadow.orders.values())
    replay_all(svc)                   # still exactly as they were, after a day at stage 2
    # The history from before the upgrade reads as it stood.
    for t in (0, 100, 400, 760, at - 1, at, shadow.at):
        assert expect(svc.summary_as_of(t), 200).json() == past_summary(shadow, t), t
        for oid, order in shadow.orders.items():
            want = past_order(order, t, shadow.assignments.get(oid))
            got = svc.order_as_of(oid, t)
            if want is None:
                expect(got, 404, "not_found")
            else:
                assert expect(got, 200).json() == want, (t, oid)


def test_an_upgraded_day_survives_its_own_export(svc):
    upgrade(svc)
    doc = expect(svc.req("GET", "/_test/export"), 200).json()
    expect(svc.reset(), 204)
    expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)
    replay_all(svc)
    assert svc.summary() == {**DATA["summary"], "cancelled": 0}     # stage 4 adds cancelled


def test_a_tampered_stage_1_export_is_still_refused(svc):
    expect(svc.tick(77), 200)
    broken = json.loads(json.dumps(DATA["export"]))
    broken["state"] = {**broken["state"], "at": 5} if isinstance(broken["state"], dict) \
        else broken["state"]
    broken["checksum"] = "0" * len(str(DATA["export"]["checksum"]))
    resp = svc.req("POST", "/_test/import", json=broken, timeout=SLOW_LIMIT)
    expect(resp, 422, "validation_failed")
    assert svc.summary()["at"] == 77


def forged(change):
    """The fixture export changed by `change(doc)` and sealed again with the service's own
    checksum, so only the import's checks of the content can refuse it."""
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    from app.transfer import checksum  # pylint: disable=import-outside-toplevel
    doc = json.loads(json.dumps(DATA["export"]))
    change(doc)
    doc["checksum"] = checksum(doc["state"], doc["responses"])
    return doc


def test_a_resealed_export_with_no_change_still_imports(svc):
    """The control for the test below: resealing alone does not make a document refused."""
    expect(svc.req("POST", "/_test/import", json=forged(lambda d: None), timeout=SLOW_LIMIT), 204)
    replay_all(svc)


@pytest.mark.parametrize("name, change", [
    ("a repeated order", lambda d: d["state"]["orders"].append(
        {**d["state"]["orders"][0], "price": 99999})),
    ("version true", lambda d: d.update(version=True)),
])
def test_a_stage_1_export_the_service_did_not_produce_is_refused(svc, name, change):
    """stage-1 §11: "An import of a document the service did not produce is
    `422 validation_failed` and changes nothing"."""
    expect(svc.tick(77), 200)
    resp = svc.req("POST", "/_test/import", json=forged(change), timeout=SLOW_LIMIT)
    expect(resp, 422, "validation_failed")
    assert svc.summary()["at"] == 77, name


@pytest.mark.skipif(not (STAGE1 and WORLD), reason="set DISPATCH_STAGE1_URL and DISPATCH_WORLD")
def test_a_simulated_day_moves_from_stage_1_to_stage_2(svc):
    """The kickoff simulator plays half a day on the stage-1 service; its export goes into
    this service, and the day ends here with every audit passing."""
    sys.path.insert(0, WORLD)
    import world as sim  # noqa: E402  pylint: disable=import-error,import-outside-toplevel
    day = sim.make_day(41, stage=1, orders=400, couriers=20, restaurants=40, length=21_600)
    old, new = sim.Http(STAGE1), sim.Http(BASE_URL)
    try:
        played = sim.World(day, old, stage=1)
        while not played.finished() and played.result.at < 9_000:
            played.step()
        doc = expect(httpx.get(STAGE1.rstrip("/") + "/_test/export", timeout=SLOW_LIMIT),
                     200).json()
        expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)
        played.service = new
        played.replay_last()          # the last stage-1 answer, repeated by this service
        played.stage = 2
        played.play()
        sim.audit(played)
    finally:
        old.close()
        new.close()
