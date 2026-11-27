"""Whole stage-3 days played with the kickoff simulator: traffic by time of day, couriers on
shifts, scheduled orders and reports sent late when a courier had no signal. The simulator
checks the rules after every request and its audit compares every order (with `eta` and
`scheduled_for`), every courier (with `shift`), the ledger, the summary and the `as_of`
readings with what happened.

Needs DISPATCH_WORLD (the folder holding the kickoff's `world.py`). DISPATCH_CONTAINER adds a
day whose service is killed (`docker restart --signal KILL`) in the middle of it, while late
reports are still to come."""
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


def stage3_day(seed, orders, couriers):
    day = sim.make_day(seed, stage=3, orders=orders, couriers=couriers, restaurants=40,
                       length=21_600)
    assert day["reset"]["traffic"] and day["late"]
    assert any("scheduled_for" in o for o in day["orders"])
    assert any("shift" in c for c in day["reset"]["couriers"])
    return day


@pytest.mark.parametrize("seed,orders,couriers", [(3301, 300, 20), (3302, 700, 18)])
def test_a_stage_3_day_plays_by_the_rules_and_adds_up(svc, seed, orders, couriers):
    http = sim.Http(BASE_URL)
    try:
        played = sim.World(stage3_day(seed, orders, couriers), http, stage=3)
        while not played.finished() and played.result.at < 10_800:
            played.step()
        sim.audit(played)                 # half-way, while estimates are still open
        played.play()
        sim.audit(played)
        assert http.slowest < LIMIT, http.slowest
        assert played.result.orders, "the service refused every order of the day"
    finally:
        http.close()


def test_a_stage_3_day_after_a_state_transfer_carries_on(svc):
    http = sim.Http(BASE_URL)
    try:
        played = sim.World(stage3_day(3303, 300, 20), http, stage=3)
        while not played.finished() and played.result.at < 9_000:
            played.step()
        doc = expect(svc.req("GET", "/_test/export"), 200).json()
        expect(svc.reset(), 204)
        expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)
        played.replay_last()
        sim.audit(played)
        played.play()
        sim.audit(played)
    finally:
        http.close()


@pytest.mark.skipif(not CONTAINER, reason="set DISPATCH_CONTAINER")
def test_a_stage_3_day_survives_a_kill_between_late_reports(svc):
    http = sim.Http(BASE_URL)
    try:
        played = sim.World(stage3_day(3304, 300, 20), http, stage=3)
        for stop_at in (6_000, 12_000):
            while not played.finished() and played.result.at < stop_at:
                played.step()
            kill_restart(svc)
            http.reconnect()
            played.replay_last()
            sim.audit(played)
        played.play()
        sim.audit(played)
    finally:
        http.close()
