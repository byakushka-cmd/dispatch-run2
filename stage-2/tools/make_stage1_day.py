"""Record part of a day on a running *stage-1* service, and its export, for the stage-2
upgrade tests (tests/test_s2_upgrade.py).

    python stage-2/tools/make_stage1_day.py --url http://localhost:8080 \
        --out stage-2/tests/fixtures/stage1-day.json

Run it against the closed stage-1 service (`git archive <closed rev> stage-1`, then
`python -m app.main` or its container). It plays a small town until the day holds an order in
every state (delivered, picked up, dispatched, waiting), plus stored refusals, then writes:

- `reset`: the reset body;
- `calls`: every POST with its token, Idempotency-Key, body, status and the raw answer;
- `orders`, `couriers`, `ledger`, `summary`: what the stage-1 service showed at the end;
- `left_at`: for each courier holding an order, the `at` it left for its next stop;
- `export`: GET /_test/export, as it was.
"""
from __future__ import annotations

import argparse
import json
import uuid

import httpx

OPS = "tok-ops"
RESET = {
    "restaurants": [
        {"restaurant_id": "r1", "location": {"x": 100, "y": 100}, "prep_seconds": 600},
        {"restaurant_id": "r2", "location": {"x": 140, "y": 120}, "prep_seconds": 300}],
    "couriers": [
        {"courier_id": "c1", "location": {"x": 100, "y": 104}, "token": "tok-c1"},
        {"courier_id": "c2", "location": {"x": 138, "y": 120}, "token": "tok-c2"},
        {"courier_id": "c3", "location": {"x": 120, "y": 110}, "token": "tok-c3"}],
    "customers": [{"customer_id": "u1", "token": "tok-u1"},
                  {"customer_id": "u2", "token": "tok-u2"}],
    "ops_token": OPS}
PLACES = {r["restaurant_id"]: r["location"] for r in RESET["restaurants"]}
TOKENS = {c["courier_id"]: c["token"] for c in RESET["couriers"]}


def travel(a, b):
    return 20 * (abs(a["x"] - b["x"]) + abs(a["y"] - b["y"]))


class Recorder:
    def __init__(self, url):
        self.http = httpx.Client(base_url=url, timeout=5)
        self.calls = []

    def post(self, path, token, body):
        k = uuid.uuid4().hex
        resp = self.http.post(path, json=body, headers={
            "Authorization": f"Bearer {token}", "Idempotency-Key": k})
        self.calls.append({"path": path, "token": token, "key": k, "body": body,
                           "status": resp.status_code, "raw": resp.text})
        return resp.status_code, resp.json()

    def get(self, path, **params):
        resp = self.http.get(path, params=params or None,
                             headers={"Authorization": f"Bearer {OPS}"})
        resp.raise_for_status()
        return resp.json()


def main():  # pylint: disable=too-many-locals
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    rec = Recorder(args.url)
    assert rec.http.post("/_test/reset", json=RESET).status_code == 204
    held, left = {}, {}           # courier -> order id, courier -> at it left
    orders = {}
    at = 100

    def apply(answer, when):
        for d in answer.get("dispatches", []):
            held[d["courier_id"]] = d["order_id"]
            left[d["courier_id"]] = when

    drops = [{"x": 104, "y": 112}, {"x": 150, "y": 126}, {"x": 96, "y": 90},
             {"x": 130, "y": 100}, {"x": 145, "y": 140}, {"x": 110, "y": 130}]
    for i, drop in enumerate(drops):
        status, answer = rec.post("/orders", "tok-u1" if i % 2 else "tok-u2",
                                  {"restaurant_id": "r1" if i % 2 else "r2", "dropoff": drop,
                                   "price": 7000 + 500 * i, "at": at + 10 * i})
        if status == 201:
            orders[answer["order"]["order_id"]] = answer["order"]
            apply(answer, at + 10 * i)
    at += 60
    rec.post("/orders", "tok-u1", {"restaurant_id": "r1", "dropoff": {"x": 1, "y": 1},
                                   "price": 5, "at": at})                  # stored 422
    rec.post("/couriers/c1/reports", "tok-c1",
             {"event": "delivered", "order_id": "no-such-order", "at": at})  # stored 409
    # Play until one order is delivered and another picked up, ticking each minute.
    stage = {}                    # courier -> "picked" once its order is picked up
    delivered = picked = 0
    while at < 6000 and not (delivered >= 1 and picked >= 1 and len(held) >= 2):
        at += 60
        status, answer = rec.post("/ticks", OPS, {"at": at})
        apply(answer, at)
        for cid, oid in sorted(held.items()):
            order = orders[oid]
            place = PLACES[order["restaurant_id"]]
            here = rec.get(f"/couriers/{cid}")["location"]
            if stage.get(cid) is None:
                arrive = max(left[cid] + travel(here, place), order["ready_at"])
                if arrive <= at and (picked == 0 or delivered == 0):
                    status, answer = rec.post(f"/couriers/{cid}/reports", TOKENS[cid],
                                              {"event": "picked_up", "order_id": oid,
                                               "at": at})
                    stage[cid], left[cid] = "picked", at
                    picked += 1
                    apply(answer, at)
            elif delivered == 0 and left[cid] + travel(place, order["dropoff"]) <= at:
                status, answer = rec.post(f"/couriers/{cid}/reports", TOKENS[cid],
                                          {"event": "delivered", "order_id": oid, "at": at})
                del held[cid]
                stage.pop(cid)
                picked -= 1
                delivered += 1
                apply(answer, at)
    # One more order that waits: every courier is busy, so the policy may hold it.
    for i in range(6):
        status, answer = rec.post("/orders", "tok-u2",
                                  {"restaurant_id": "r1",
                                   "dropoff": {"x": 100 + 2 * i, "y": 96}, "price": 9000,
                                   "at": at})
        if status == 201:
            orders[answer["order"]["order_id"]] = answer["order"]
            apply(answer, at)
            if not answer["dispatches"]:
                break
    listed = []
    after = None
    while True:
        page = rec.get("/orders", limit=200, **({"after": after} if after else {}))
        listed += page["orders"]
        if not page["has_more"]:
            break
        after = listed[-1]["order_id"]
    couriers = {cid: rec.get(f"/couriers/{cid}") for cid in TOKENS}
    statuses = sorted({o["status"] for o in listed})
    doc = {"reset": RESET, "calls": rec.calls, "orders": listed, "couriers": couriers,
           "ledger": rec.get("/ledger")["entries"], "summary": rec.get("/summary"),
           "left_at": {cid: left[cid] for cid in held},
           "export": rec.http.get("/_test/export").json()}
    with open(args.out, "w", encoding="utf-8") as out:
        json.dump(doc, out, indent=1)        # key order kept: answers replay byte-exact
        out.write("\n")
    print("statuses:", statuses, "calls:", len(rec.calls), "at:", at)


if __name__ == "__main__":
    main()
