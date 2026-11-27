"""Play seeded days in-process (no HTTP, no container) against one or more policies and
compare what each day was worth: bench.py's report, faster, for developing a policy.

Usage (from anywhere, with the kickoff package's Python environment):

    python stage-4/tools/ibench.py --kickoff <kickoff dir> \
        --policy baseline=baseline4 --policy candidate=planner4 \
        --sizes 300x20,1500x40,5000x200x300 --seeds 43000-43004 --audit --out <new folder>

Each `--policy NAME=POLICY` plays every day in its own `Service` (the app of this stage
folder, `DISPATCH_POLICY` POLICY) through the kickoff simulator, `World.play()`, exactly as
bench.py plays it over HTTP; only the transport differs, so values are bench.py's. A
policy named `baseline` is the zero mark. The days, sizes, `--stage`, `--mix` and the
report (`<out>/bench.json`, one line per day, the per-size clipped mean and losing days) are
bench.py's. `--audit` runs `world.audit` after each day; a broken audit is reported as the
day's `broke` and scores nothing. Days run in parallel, one process each (`--jobs`).
The slowest request is in-process time, not a container's: use bench.py for the 1 s limit.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import pathlib
import statistics
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bench  # noqa: E402  pylint: disable=wrong-import-position


class Local:
    """The simulator's `Http`, answered by a `Service` in this process."""

    def __init__(self, service, request_class):
        self.service, self.request_class = service, request_class
        self.durations = []

    def close(self) -> None:
        """Nothing to close."""

    def reconnect(self) -> None:
        """Nothing to reconnect."""

    def _call(self, method, path, token, body=None, key=None, params=None):  # pylint: disable=too-many-arguments
        headers = {"content-type": "application/json"}
        if token:
            headers["authorization"] = f"Bearer {token}"
        if key:
            headers["idempotency-key"] = key
        raw = json.dumps(body).encode() if body is not None else b""
        started = time.perf_counter()
        status, answer = self.service.handle(self.request_class(
            method, [p for p in path.split("/") if p],
            {k: str(v) for k, v in (params or {}).items()}, headers, raw))
        self.durations.append(time.perf_counter() - started)
        return status, json.loads(json.dumps(answer)) if answer is not None else {}

    def reset(self, body: dict) -> None:
        """POST /_test/reset."""
        status, answer = self._call("POST", "/_test/reset", None, body)
        if status != 204:
            raise RuntimeError(f"reset answered {status}: {answer}")

    def get(self, path: str, token: str, **params):
        """GET; the simulator wants the body of a 200."""
        status, answer = self._call("GET", path, token, params=params)
        if status != 200:
            raise RuntimeError(f"GET {path} answered {status}: {answer}")
        return answer

    def post(self, path: str, token: str, body: dict, key: str):
        """POST; (status, body)."""
        return self._call("POST", path, token, body, key)


def play(job: tuple) -> tuple:
    """Play one day with one policy in this process: (day key, policy name, entry)."""
    kickoff, name, policy, seed, size, stage, mix, audit = job
    world = bench.load_world(kickoff)
    os.fsync = lambda fd: None          # a throwaway data folder: no need to reach the disk
    from app.service import Request, Service  # pylint: disable=import-outside-toplevel
    orders, couriers, restaurants = size
    day = bench.make(world, seed, orders, couriers, restaurants, stage, mix)
    entry = {}
    with tempfile.TemporaryDirectory() as folder:
        local = Local(Service(folder, policy), Request)
        try:
            played = world.World(day, local, stage)
            started = time.monotonic()
            played.play()
            entry["seconds"] = round(time.monotonic() - started, 1)
            if audit:
                world.audit(played)
            entry.update(value=played.result.value, accepted=len(played.result.orders),
                         refused=played.result.refused, **bench.outcome(world, played))
        except (world.WorldError, RuntimeError, KeyError, TypeError, ValueError) as error:
            entry.update(value=None, broke=f"{type(error).__name__}: {error}"[:400])
    durations = sorted(local.durations) or [0.0]
    entry.update(calls=len(durations), max_ms=round(1000 * durations[-1], 1))
    return (seed, size), name, entry, sum(o["price"] for o in day["orders"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--kickoff", default=os.environ.get("KICKOFF_DIR", ""))
    parser.add_argument("--policy", action="append", required=True,
                        help="NAME=POLICY (a policy of app/policies); repeat for each")
    parser.add_argument("--sizes", default="300x20,1500x40,3000x120")
    parser.add_argument("--restaurants", type=int, default=120)
    parser.add_argument("--seeds", default="43000-43004")
    parser.add_argument("--stage", type=int, default=4, choices=(1, 2, 3, 4))
    parser.add_argument("--mix", default="sim", choices=bench.MIXES)
    parser.add_argument("--audit", action="store_true", help="world.audit every day")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    parser.add_argument("--out", required=True, help="a new folder for the report")
    args = parser.parse_args()

    bench.check_mix(args.mix, args.stage)
    policies = dict(p.split("=", 1) for p in args.policy)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    sizes = bench.parse_sizes(args.sizes, args.restaurants)
    keys = [(seed, size) for size in sizes for seed in bench.parse_range(args.seeds)]
    jobs = [(args.kickoff, name, policy, seed, size, args.stage, args.mix, args.audit)
            for seed, size in keys for name, policy in policies.items()]
    played = {}
    with multiprocessing.Pool(min(args.jobs, len(jobs))) as pool:
        for key, name, entry, ceiling in pool.imap_unordered(play, jobs):
            played.setdefault(key, {"ceiling": ceiling, "targets": {}})["targets"][name] = entry
    days = []
    for seed, size in keys:
        row = {"seed": seed, "orders": size[0], "couriers": size[1], "restaurants": size[2],
               "mix": args.mix, **played[(seed, size)]}
        row["targets"] = {name: row["targets"][name] for name in policies}
        base = row["targets"].get("baseline", {}).get("value")
        for name, entry in row["targets"].items():
            if name != "baseline":
                entry["score"] = bench.score(entry.get("value"), base, row["ceiling"])
        days.append(row)
        print(json.dumps({k: row[k] for k in ("seed", "orders", "couriers", "ceiling")}
                         | {n: {k: e.get(k) for k in ("value", "score", "refused", "max_ms",
                                                      "broke") if k in e}
                            for n, e in row["targets"].items()}), flush=True)
    summary = {}
    for name in policies:
        entries = [d["targets"][name] for d in days]
        values = [e["value"] for e in entries if e.get("value") is not None]
        scores = [e["score"] for e in entries if e.get("score") is not None]
        summary[name] = {"days": len(entries),
                         "broken": sum(1 for e in entries if e.get("value") is None),
                         "mean_value": round(statistics.mean(values), 1) if values else None,
                         "mean_score": round(statistics.mean(scores), 1) if scores else None,
                         "max_ms": max(e["max_ms"] for e in entries),
                         "sizes": bench.by_size(days, name)}
    (out / "bench.json").write_text(json.dumps({"summary": summary, "days": days}, indent=1))
    print(json.dumps({"summary": summary}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
