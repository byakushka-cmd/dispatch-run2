"""§11 state transfer and §2/§10 restarts.

The restart tests need the container's name in DISPATCH_CONTAINER (they run
`docker restart --signal KILL <name>`, which gives the process no chance to shut down) and
are skipped without it.
"""
import os
import subprocess
import time

import httpx
import pytest

from conftest import OPS, SLOW_LIMIT, U1, expect, key, town_body

CONTAINER = os.environ.get("DISPATCH_CONTAINER")


def export(svc):
    resp = svc.req("GET", "/_test/export")
    expect(resp, 200)
    return resp.json()


def do_import(svc, doc=None, content=None):
    return svc.req("POST", "/_test/import", json=doc, content=content, timeout=SLOW_LIMIT)


def snapshot(svc):
    """Everything an ops caller can read."""
    orders = expect(svc.orders(limit=200), 200).json()["orders"]
    couriers = [expect(svc.courier(c), 200).json() for c in ("c1", "c2")]
    return {"summary": svc.summary(), "orders": orders, "couriers": couriers,
            "ledger": expect(svc.ledger(limit=200), 200).json()}


def busy_day(svc):
    """A day with a delivered, a dispatched and maybe a waiting order. Returns the keys of
    requests whose responses must replay."""
    oid, cid, picked, done = svc.deliver(100)
    k = key()
    first = expect(svc.place(done + 1, idem=k), 201).json()
    later = svc.place(done + 2, restaurant_id="r2", dropoff={"x": 310, "y": 300})
    assert later.status_code in (201, 409)
    expect(svc.tick(done + 60), 200)
    return k, first, done + 1


def test_export_import_round_trip(svc):
    k, first, at = busy_day(svc)
    before = snapshot(svc)
    doc = export(svc)
    expect(svc.reset(town_body(ops_token="other")), 204)
    expect(do_import(svc, doc), 204)
    assert snapshot(svc) == before
    # Completed responses came along: the retry replays, the highest at came along.
    assert expect(svc.place(at, idem=k), 201).json() == first
    expect(svc.tick(before["summary"]["at"] - 1), 409, "stale_time")
    # The tokens came along too.
    expect(svc.req("GET", "/summary", token="other"), 401)


def test_import_then_continue_like_the_exporter(svc):
    busy_day(svc)
    doc = export(svc)
    at = svc.summary()["at"] + 60
    a = expect(svc.tick(at, idem="same"), 200).json()
    after_a = snapshot(svc)
    expect(do_import(svc, doc), 204)
    b = expect(svc.tick(at, idem="same"), 200).json()
    assert a == b and snapshot(svc) == after_a


@pytest.mark.parametrize("doc", [{}, {"orders": []}, [], {"format": "something-else"},
                                 town_body()])
def test_foreign_document_is_422_and_changes_nothing(svc, doc):
    busy_day(svc)
    before = snapshot(svc)
    expect(do_import(svc, doc), 422, "validation_failed")
    assert snapshot(svc) == before


def test_garbled_export_is_422(svc):
    busy_day(svc)
    before = snapshot(svc)
    raw = svc.req("GET", "/_test/export").content
    expect(do_import(svc, content=raw[: len(raw) // 2]), 422, "validation_failed")
    expect(do_import(svc, content=b"not json"), 422, "validation_failed")
    assert snapshot(svc) == before


def test_tampered_export_is_422(svc):
    busy_day(svc)
    before = snapshot(svc)
    doc = export(svc)
    # Drop one top-level part of the service's own format.
    for name in list(doc)[:3]:
        broken = {k: v for k, v in doc.items() if k != name}
        expect(do_import(svc, broken), 422, "validation_failed")
    assert snapshot(svc) == before


# -- restarts --------------------------------------------------------------------------

needs_container = pytest.mark.skipif(not CONTAINER, reason="set DISPATCH_CONTAINER")


def kill_restart(svc):
    subprocess.run(["docker", "restart", "--signal", "KILL", CONTAINER], check=True,
                   capture_output=True, timeout=60)
    svc.http.close()
    svc.http = httpx.Client(base_url=str(svc.http.base_url), timeout=svc.http.timeout)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if svc.req("GET", "/health").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise AssertionError("service not healthy within 60 s of restart")


@needs_container
def test_every_response_survives_a_kill(svc):
    k, first, at = busy_day(svc)
    before = snapshot(svc)
    kill_restart(svc)
    assert snapshot(svc) == before
    assert expect(svc.place(at, idem=k), 201).json() == first      # replay after restart
    expect(svc.tick(before["summary"]["at"] - 1), 409, "stale_time")


@needs_container
def test_kill_right_after_each_response(svc):
    """Kill straight after a response, repeatedly: the last answer still holds."""
    at = 100
    for _ in range(3):
        resp = expect(svc.place(at, idem=f"k{at}"), 201).json()
        kill_restart(svc)
        assert expect(svc.order(resp["order"]["order_id"]), 200).json()["order_id"] == \
            resp["order"]["order_id"]
        assert expect(svc.place(at, idem=f"k{at}"), 201).json() == resp
        at += 60


@needs_container
def test_reset_and_import_survive_a_kill(svc):
    busy_day(svc)
    doc = export(svc)
    expect(svc.reset(), 204)
    kill_restart(svc)
    assert svc.summary()["accepted"] == 0
    expect(do_import(svc, doc), 204)
    after = snapshot(svc)
    kill_restart(svc)
    assert snapshot(svc) == after
    expect(svc.req("GET", "/summary", token=OPS), 200)
    resp = svc.place(after["summary"]["at"], token=U1["token"])
    assert resp.status_code in (201, 409), resp.text
