"""Whole stage-4 days played with the kickoff simulator: everything of stage 3, and customers
cancelling, couriers going offline in the middle of the day, reports sent by mistake and taken
back with `undo`, and orders from two restaurants. The simulator checks the rules after every
request, and its audit (`world.audit` at stage 4) compares every order, courier, ledger entry,
the summary and the `as_of` readings with what happened.

Needs DISPATCH_WORLD (the folder holding the kickoff's `world.py`). DISPATCH_CONTAINER adds a
day whose service is killed (`docker restart --signal KILL`) while a report sent by mistake
waits for its undo. DISPATCH_FULL=1 adds a day at the size of a real one."""
import os
import sys

import pytest

from conftest import BASE_URL, LIMIT, SLOW_LIMIT, expect
from test_transfer_restart import CONTAINER, kill_restart

WORLD = os.environ.get("DISPATCH_WORLD")
pytestmark = pytest.mark.skipif(not WORLD, reason="set DISPATCH_WORLD")

if WORLD:
    sys.path.insert(0, WORLD)
    import world as sim  # noqa: E402  pylint: disable=import-error

    class Counted(sim.Http):
        """A simulator connection that counts the stage-4 requests it sends."""

        def __init__(self, base_url):
            super().__init__(base_url)
            self.sent = {"cancel": 0, "offline": 0, "undo": 0}

        def post(self, path, token, body, key):
            if path.endswith("/cancel"):
                self.sent["cancel"] += 1
            elif body.get("event") in ("offline", "undo"):
                self.sent[body["event"]] += 1
            return super().post(path, token, body, key)


def stage4_day(seed, orders, couriers):
    day = sim.make_day(seed, stage=4, orders=orders, couriers=couriers, restaurants=40,
                       length=21_600)
    assert day["offline"] and day["mistakes"] and day["late"]
    assert any("cancel_at" in o for o in day["orders"])
    assert any("second_restaurant_id" in o for o in day["orders"])
    return day


def exercised(played, http):
    """The day did what a stage-4 day does: some orders cancelled, some from two restaurants
    delivered, couriers offline and undos sent."""
    orders = played.result.orders.values()
    assert any(o.get("cancelled_at") is not None for o in orders), "no order was cancelled"
    assert any(o.get("second_restaurant_id") and o["delivered_at"] for o in orders), \
        "no two-restaurant order was delivered"
    assert http.sent["offline"] and http.sent["undo"], http.sent


def mistake_open(played) -> bool:
    return any(c["mistaken"] for c in played.couriers.values())


@pytest.mark.parametrize("seed,orders,couriers", [(4501, 300, 20), (4502, 900, 24)])
def test_a_stage_4_day_plays_by_the_rules_and_adds_up(svc, seed, orders, couriers):
    http = Counted(BASE_URL)
    try:
        played = sim.World(stage4_day(seed, orders, couriers), http, stage=4)
        while not played.finished() and played.result.at < 10_800:
            played.step()
        sim.audit(played)                 # half-way, while estimates and mistakes are open
        played.play()
        sim.audit(played)
        assert http.slowest < LIMIT, http.slowest
        exercised(played, http)
    finally:
        http.close()


@pytest.mark.skipif(os.environ.get("DISPATCH_FULL") != "1", reason="set DISPATCH_FULL=1")
def test_a_full_size_stage_4_day(svc):
    http = Counted(BASE_URL)
    try:
        played = sim.World(stage4_day(4503, 3000, 120), http, stage=4)
        played.play()
        sim.audit(played)
        assert http.slowest < LIMIT, http.slowest
        exercised(played, http)
    finally:
        http.close()


def test_a_stage_4_day_after_a_state_transfer_carries_on(svc):
    """The export is taken while a report sent by mistake waits for its undo."""
    http = Counted(BASE_URL)
    try:
        played = sim.World(stage4_day(4504, 300, 20), http, stage=4)
        while not played.finished() and (played.result.at < 9_000 or not mistake_open(played)):
            played.step()
        assert mistake_open(played)
        doc = expect(svc.req("GET", "/_test/export"), 200).json()
        expect(svc.reset(), 204)
        expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)
        played.replay_last()
        sim.audit(played)
        played.play()
        sim.audit(played)
        exercised(played, http)
    finally:
        http.close()


@pytest.mark.skipif(not CONTAINER, reason="set DISPATCH_CONTAINER")
def test_a_stage_4_day_survives_kills_between_a_mistake_and_its_undo(svc):
    http = Counted(BASE_URL)
    try:
        played = sim.World(stage4_day(4505, 300, 20), http, stage=4)
        for stop_at in (6_000, 12_000):
            while not played.finished() and (played.result.at < stop_at
                                              or not mistake_open(played)):
                played.step()
            assert mistake_open(played), "the day ended before a mistake was open"
            kill_restart(svc)
            http.reconnect()
            played.replay_last()
            sim.audit(played)
        played.play()
        sim.audit(played)
        exercised(played, http)
    finally:
        http.close()
