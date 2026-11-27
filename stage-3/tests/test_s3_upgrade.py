"""stage-3.md, "Upgrades": `POST /_test/import` accepts a document exported by the service of
any earlier stage. No order in it is scheduled, no courier has a shift, a block takes 20
seconds all day, and a response completed before the export is repeated exactly as it was.

The day is played half-way by the kickoff simulator on the closed service of an earlier
stage, moved here by its export, and played to the end at stage 3 with every audit passing
(the audit includes `eta`, so the estimates of couriers already on their way are checked).
Every POST answered before the export is then sent again with its key and must come back
byte for byte.

Needs DISPATCH_WORLD and a running earlier-stage service: DISPATCH_STAGE1_URL (stage 1) and
DISPATCH_STAGE2_URL (stage 2)."""
import os
import sys
import time

import httpx
import pytest

from conftest import BASE_URL, SLOW_LIMIT, expect

WORLD = os.environ.get("DISPATCH_WORLD")
EARLIER = {1: os.environ.get("DISPATCH_STAGE1_URL"), 2: os.environ.get("DISPATCH_STAGE2_URL")}

if WORLD:
    sys.path.insert(0, WORLD)
    import world as sim  # noqa: E402  pylint: disable=import-error

    class Recorded(sim.Http):
        """A simulator connection that keeps every POST and the raw bytes of its answer."""

        def __init__(self, base_url):
            super().__init__(base_url)
            self.posts = []

        def post(self, path, token, body, key):
            started = time.monotonic()
            resp = self.client.post(path, json=body, headers={
                "Authorization": f"Bearer {token}", "Idempotency-Key": key})
            self.calls += 1
            self.slowest = max(self.slowest, time.monotonic() - started)
            self.posts.append((path, token, body, key, resp.status_code, resp.content))
            return resp.status_code, resp.json()


@pytest.mark.parametrize("stage", [1, 2])
def test_a_day_moves_from_an_earlier_stage_to_stage_3(svc, stage):
    if not (WORLD and EARLIER[stage]):
        pytest.skip(f"set DISPATCH_WORLD and DISPATCH_STAGE{stage}_URL")
    day = sim.make_day(3400 + stage, stage=stage, orders=400, couriers=20, restaurants=40,
                       length=21_600)
    old, new = Recorded(EARLIER[stage]), sim.Http(BASE_URL)
    try:
        played = sim.World(day, old, stage=stage)
        while not played.finished() and played.result.at < 9_000:
            played.step()
        before = list(old.posts)
        doc = expect(httpx.get(EARLIER[stage].rstrip("/") + "/_test/export",
                               timeout=SLOW_LIMIT), 200).json()
        expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)

        played.service = new
        played.stage = 3
        played.replay_last()
        sim.audit(played)              # no shift, nothing scheduled, estimates at 20 s a block
        ops = day["reset"]["ops_token"]
        for rec in expect(svc.couriers(token=ops), 200).json()["couriers"]:
            assert rec["shift"] is None, rec
        for order in expect(svc.req("GET", "/orders", token=ops, params={"limit": 200}),
                            200).json()["orders"]:
            assert order["scheduled_for"] is None, order
        played.play()
        sim.audit(played)
        assert played.result.orders and any(o["delivered_at"] for o in played.result.orders.values())

        for path, token, body, key, status, raw in before:
            again = svc.req("POST", path, token=token, json=body, idem=key)
            assert (again.status_code, again.content) == (status, raw), (path, body)
    finally:
        old.close()
        new.close()
