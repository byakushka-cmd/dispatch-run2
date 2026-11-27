"""Helpers for the stage-3 tests: the spec's stage-3 arithmetic, written from stage-3.md,
and a local service started from this folder's source with the scripted stage-3 policy
(scripted3_policy.py), spoken to over HTTP only."""
from __future__ import annotations

import contextlib
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

import httpx

from conftest import C1, C2, OPS, R1, R2, U1, U2, Service

HERE = pathlib.Path(__file__).resolve().parent


# -- stage-3.md, Traffic ---------------------------------------------------------------
def rate(traffic: list | None, t: int) -> int:
    """The `seconds_per_block` of the last entry whose `from` is at most `t`; 20 without a
    table."""
    if not traffic:
        return 20
    return [e["seconds_per_block"] for e in traffic if e["from"] <= t][-1]


def travel(a: dict, b: dict, t: int, traffic: list | None = None) -> int:
    """travel_seconds(a, b, t) = rate(t) x (|a.x - b.x| + |a.y - b.y|)."""
    return rate(traffic, t) * (abs(a["x"] - b["x"]) + abs(a["y"] - b["y"]))


def promise(ready_at: int, restaurant: dict, dropoff: dict, traffic=None) -> int:
    """promised_by = ready_at + travel_seconds(restaurant, dropoff, ready_at) + 900."""
    return ready_at + travel(restaurant, dropoff, ready_at, traffic) + 900


def town3(couriers=None, traffic=None, restaurants=None) -> dict:
    """The conftest town, with stage-3 couriers (each may carry `shift` and `capacity`) and
    an optional traffic table."""
    body = {"restaurants": restaurants or [dict(R1), dict(R2)],
            "couriers": couriers if couriers is not None else [dict(C1), dict(C2)],
            "customers": [dict(U1), dict(U2)], "ops_token": OPS}
    if traffic is not None:
        body["traffic"] = traffic
    return body


def courier(cid: str, at: dict, **extra) -> dict:
    """A reset courier `cid` at location `at` (token tok-<cid>)."""
    return {"courier_id": cid, "location": dict(at), "token": f"tok-{cid}", **extra}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def local(mode: str = "batch"):
    """A service from this folder's source on a free port, with DISPATCH_POLICY set to the
    scripted stage-3 policy in `mode`. Fails the test if the service logged a traceback."""
    port = free_port()
    with tempfile.TemporaryDirectory() as data:
        env = {**os.environ, "PORT": str(port), "DATA_DIR": os.path.join(data, "state"),
               "DISPATCH_POLICY": "scripted3_policy:Policy", "DISPATCH_SCRIPT": mode,
               "PYTHONPATH": str(HERE), "PYTHONDONTWRITEBYTECODE": "1"}
        log = open(os.path.join(data, "service.log"), "w+b")  # pylint: disable=consider-using-with
        proc = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=HERE.parent, env=env,
                                stdout=log, stderr=subprocess.STDOUT)
        svc = Service(f"http://127.0.0.1:{port}")
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    if svc.req("GET", "/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                assert proc.poll() is None and time.monotonic() < deadline, "did not start"
                time.sleep(0.1)
            yield svc
        finally:
            svc.close()
            proc.terminate()
            proc.wait(timeout=10)
            log.seek(0)
            err = log.read()
            log.close()
            assert b"Traceback" not in err, err.decode(errors="replace")[-3000:]


def report(svc, cid: str, event: str, order_id: str, at: int):
    """A courier report with the courier's own token (tok-<cid>)."""
    return svc.report(cid, event, order_id, at, token=f"tok-{cid}")


def scheduled(svc, at: int, scheduled_for, restaurant_id="r1", dropoff=None, price=8400,
              token=None):
    """POST /orders with `scheduled_for`."""
    body = {"restaurant_id": restaurant_id, "dropoff": dropoff or {"x": 105, "y": 105},
            "price": price, "at": at, "scheduled_for": scheduled_for}
    return svc.req("POST", "/orders", token=token or U1["token"], json=body,
                   idem=os.urandom(8).hex())
