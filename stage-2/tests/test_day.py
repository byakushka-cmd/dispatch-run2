"""Whole days played against the service with the kickoff simulator, which checks the §1
rules after every request and audits the service's records against what happened. The days
are stage-2 days: every courier has a capacity of 1, 2 or 3, and the audit also compares
capacity, order_ids, routes, shared-travel pay and the `as_of` readings.

Needs DISPATCH_WORLD: the folder holding the kickoff's `world.py`
(tlv-buildathon-2026/challenges/dispatch/test). DISPATCH_FULL=1 also plays a day at the
§2 data volume (300 restaurants, 200 couriers, 5,000 orders) and times the slowest request
and the export.
"""
import os
import sys
import time

import pytest

from conftest import BASE_URL, LIMIT, expect

WORLD = os.environ.get("DISPATCH_WORLD")
pytestmark = pytest.mark.skipif(not WORLD, reason="set DISPATCH_WORLD")

if WORLD:
    sys.path.insert(0, WORLD)
    import world as sim  # noqa: E402  pylint: disable=import-error


def play(seed, **size):
    day = sim.make_day(seed, stage=2, **size)
    http = sim.Http(BASE_URL)
    try:
        played = sim.World(day, http, stage=2)
        played.play()
        sim.audit(played)
        return played, http.slowest
    finally:
        http.close()


@pytest.mark.parametrize("seed,orders,couriers", [(11, 300, 20), (12, 600, 15)])
def test_a_day_plays_by_the_rules_and_adds_up(svc, seed, orders, couriers):
    played, slowest = play(seed, orders=orders, couriers=couriers, restaurants=40,
                           length=21_600)
    assert slowest < LIMIT, slowest
    assert played.result.orders, "the service refused every order of the day"


def test_a_day_after_a_state_transfer_carries_on(svc):
    day = sim.make_day(21, stage=2, orders=300, couriers=20, restaurants=40, length=21_600)
    http = sim.Http(BASE_URL)
    try:
        played = sim.World(day, http, stage=2)
        while not played.finished() and played.result.at < 10_000:
            played.step()
        doc = expect(svc.req("GET", "/_test/export"), 200).json()
        expect(svc.reset(), 204)
        expect(svc.req("POST", "/_test/import", json=doc, timeout=10), 204)
        played.play()
        sim.audit(played)
    finally:
        http.close()


@pytest.mark.skipif(os.environ.get("DISPATCH_FULL") != "1", reason="set DISPATCH_FULL=1")
def test_full_volume_day_stays_within_limits(svc):
    played, slowest = play(31, orders=5000, couriers=200, restaurants=300)
    assert slowest < LIMIT, slowest
    # The largest capacity the spec allows, on every courier: the most stops per route.
    day = sim.make_day(32, stage=2, orders=5000, couriers=200, restaurants=300)
    for courier in day["reset"]["couriers"]:
        courier["capacity"] = 4
    http = sim.Http(BASE_URL)
    try:
        world = sim.World(day, http, stage=2)
        world.play()
        sim.audit(world)
        slowest = http.slowest
    finally:
        http.close()
    assert slowest < LIMIT, slowest
    started = time.monotonic()
    resp = svc.req("GET", "/_test/export", timeout=5)
    took = time.monotonic() - started
    expect(resp, 200)
    assert took < LIMIT, f"export took {took:.2f} s"
    for path in ("/summary", "/ledger", "/orders"):
        started = time.monotonic()
        expect(svc.req("GET", path, token=day["reset"]["ops_token"], params=None), 200)
        assert time.monotonic() - started < LIMIT
