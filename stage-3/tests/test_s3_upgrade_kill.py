"""stage-3.md, "Upgrades", with the service killed straight after the import:
"`POST /_test/import` also accepts a document exported by the service of any earlier stage.
No order in it is scheduled, no courier has a shift, and a block takes 20 seconds all day. A
response completed before the export is repeated exactly as it was."

The import's 204 is a completed response, so what it imported must outlive a SIGKILL that
follows it at once. A day is played half-way by the kickoff simulator on the closed service
of an earlier stage and exported. The export is imported here, and the stage-3 container is
killed (`docker restart --signal KILL`) before any other request. The day then goes on at
stage 3:
- the shifts and scheduled times read null;
- world.audit passes straight away and at the end of the day (the audit includes `eta`, at
  20 seconds a block);
- every POST answered before the export comes back byte for byte when it is sent again.

Needs DISPATCH_CONTAINER, DISPATCH_WORLD and a running earlier-stage service:
DISPATCH_STAGE1_URL (stage 1) and DISPATCH_STAGE2_URL (stage 2)."""
import os
import sys
import time

import httpx
import pytest

from conftest import BASE_URL, SLOW_LIMIT, expect
from test_transfer_restart import CONTAINER, kill_restart

WORLD = os.environ.get("DISPATCH_WORLD")
EARLIER = {1: os.environ.get("DISPATCH_STAGE1_URL"), 2: os.environ.get("DISPATCH_STAGE2_URL")}

if WORLD:
    sys.path.insert(0, WORLD)
    import world as sim  # noqa: E402  pylint: disable=import-error

    class Kept(sim.Http):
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
def test_an_imported_earlier_day_survives_a_kill_straight_after_the_import(svc, stage):
    if not (CONTAINER and WORLD and EARLIER[stage]):
        pytest.skip(f"set DISPATCH_CONTAINER, DISPATCH_WORLD and DISPATCH_STAGE{stage}_URL")
    day = sim.make_day(3500 + stage, stage=stage, orders=400, couriers=20, restaurants=40,
                       length=21_600)
    old, new = Kept(EARLIER[stage]), sim.Http(BASE_URL)
    try:
        played = sim.World(day, old, stage=stage)
        while not played.finished() and played.result.at < 10_000:
            played.step()
        before = list(old.posts)
        doc = expect(httpx.get(EARLIER[stage].rstrip("/") + "/_test/export",
                               timeout=SLOW_LIMIT), 200).json()
        expect(svc.req("POST", "/_test/import", json=doc, timeout=SLOW_LIMIT), 204)
        kill_restart(svc)                       # nothing else reaches the service first

        played.service = new
        played.stage = 3
        played.replay_last()
        sim.audit(played)
        ops = day["reset"]["ops_token"]
        for rec in expect(svc.couriers(token=ops), 200).json()["couriers"]:
            assert rec["shift"] is None, rec
        for order in expect(svc.req("GET", "/orders", token=ops, params={"limit": 200}),
                            200).json()["orders"]:
            assert order["scheduled_for"] is None, order
        for path, token, body, key, status, raw in before:
            again = svc.req("POST", path, token=token, json=body, idem=key)
            assert (again.status_code, again.content) == (status, raw), (path, body)
        played.play()
        sim.audit(played)
        assert any(o["delivered_at"] for o in played.result.orders.values())
    finally:
        old.close()
        new.close()
