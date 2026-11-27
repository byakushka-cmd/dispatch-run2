"""Play seeded days against one or more running services and compare what each day was worth.

Usage (from anywhere, with the kickoff package's Python environment):

    python stage-2/tools/bench.py --kickoff <kickoff dir> \
        --target baseline=http://127.0.0.1:18081 --target candidate=http://127.0.0.1:18082 \
        --sizes 800x80,1500x40,3000x120,5000x200 --seeds 1-8 --out <new check folder>

Run each target with `DISPATCH_POLICY=baseline2` (the stage-2 zero mark) or the policy to
compare. Days are stage-2 days (`--stage 2`: couriers of capacity 1 to 3, as the simulator
draws them); `--stage 1` plays stage-1 days.

`--kickoff` (or env KICKOFF_DIR) is the kickoff package folder; the bench uses its simulator
`challenges/dispatch/test/world.py`, the one the judges play days with. Each target is a
service already running at that URL; every target plays the same days. A target named
`baseline` is the zero mark: each other target's score on a day is the share of the way from
the baseline's value to the day's ceiling (every order delivered on time), as in the
participant guide. The report is written to `<out>/bench.json`; one line per day is printed.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import statistics
import sys
import time


def load_world(kickoff: str):
    """Import the kickoff simulator."""
    folder = pathlib.Path(kickoff).expanduser().resolve() / "challenges" / "dispatch" / "test"
    if not (folder / "world.py").is_file():
        sys.exit(f"no simulator at {folder}/world.py: pass --kickoff or set KICKOFF_DIR")
    sys.path.insert(0, str(folder))
    import world  # pylint: disable=import-outside-toplevel
    return world


def timed(world):
    """An `Http` that remembers how long every POST took."""
    class TimedHttp(world.Http):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.durations = []

        def post(self, path, token, body, key):
            started = time.monotonic()
            try:
                return super().post(path, token, body, key)
            finally:
                self.durations.append(time.monotonic() - started)
    return TimedHttp


def parse_range(text: str) -> list[int]:
    """`1-8` or `1,4,9`."""
    seeds = []
    for part in text.split(","):
        low, _, high = part.partition("-")
        seeds += range(int(low), int(high or low) + 1)
    return seeds


def parse_sizes(text: str) -> list[tuple[int, int]]:
    """`800x80,3000x120` -> [(orders, couriers), ...]."""
    return [tuple(int(n) for n in part.split("x")) for part in text.split(",")]


def outcome(world, played) -> dict:
    """What the simulator saw: counts by how late each accepted order arrived."""
    counts = {"on_time": 0, "late": 0, "very_late": 0, "undelivered": 0}
    for order in played.result.orders.values():
        if order["delivered_at"] is None:
            counts["undelivered"] += 1
            continue
        late = order["delivered_at"] - order["promised_by"]
        counts["on_time" if late <= 0 else "late" if late <= world.LATE else "very_late"] += 1
    return counts


def audit(world, played, skip_past: bool) -> None:
    """world.audit; with `skip_past`, a mismatch in its reading-the-past part is noted
    rather than fatal (for services that do not read the past yet)."""
    try:
        world.audit(played)
    except world.WorldError as error:
        if not (skip_past and " as of " in str(error)):
            raise


def play_one(world, http_class, url: str, day: dict, stage: int,  # pylint: disable=too-many-arguments
             skip_past: bool) -> dict:
    """Play `day` against the service at `url` and audit it."""
    service = http_class(url)
    entry = {}
    try:
        played = world.World(day, service, stage)
        started = time.monotonic()
        played.play()
        entry["seconds"] = round(time.monotonic() - started, 1)
        audit(world, played, skip_past)
        entry.update(value=played.result.value, accepted=len(played.result.orders),
                     refused=played.result.refused, **outcome(world, played))
    except (world.WorldError, world.httpx.HTTPError, KeyError, TypeError, ValueError) as error:
        entry.update(value=None, broke=f"{type(error).__name__}: {error}"[:400])
    durations = sorted(service.durations) or [0.0]
    entry.update(calls=len(service.durations), max_ms=round(1000 * durations[-1], 1),
                 p99_ms=round(1000 * durations[int(0.99 * (len(durations) - 1))], 1))
    service.close()
    return entry


def score(value, baseline, ceiling):
    """Share of the way from the baseline's value to the ceiling, 0..100 as judged."""
    if value is None or baseline is None or ceiling == baseline:
        return None
    return round(100 * min(1.0, max(0.0, (value - baseline) / (ceiling - baseline))), 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--kickoff", default=os.environ.get("KICKOFF_DIR", ""))
    parser.add_argument("--target", action="append", required=True,
                        help="NAME=URL of a running service; repeat for each")
    parser.add_argument("--sizes", default="800x80,1500x40,3000x120,5000x200",
                        help="ORDERSxCOURIERS, comma separated")
    parser.add_argument("--restaurants", type=int, default=120)
    parser.add_argument("--seeds", default="1-8")
    parser.add_argument("--stage", type=int, default=2, choices=(1, 2))
    parser.add_argument("--skip-past-audit", action="store_true",
                        help="do not fail a day on the audit's as_of part")
    parser.add_argument("--out", required=True, help="a new folder for the report")
    args = parser.parse_args()

    world = load_world(args.kickoff)
    http_class = timed(world)
    targets = dict(t.split("=", 1) for t in args.target)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    days = []
    for orders, couriers in parse_sizes(args.sizes):
        for seed in parse_range(args.seeds):
            day = world.make_day(seed, orders=orders, couriers=couriers,
                                 restaurants=args.restaurants, stage=args.stage)
            row = {"seed": seed, "orders": orders, "couriers": couriers,
                   "ceiling": sum(o["price"] for o in day["orders"]), "targets": {}}
            for name, url in targets.items():
                row["targets"][name] = play_one(world, http_class, url, day, args.stage,
                                                args.skip_past_audit)
            base = row["targets"].get("baseline", {}).get("value")
            for name, entry in row["targets"].items():
                if name != "baseline":
                    entry["score"] = score(entry.get("value"), base, row["ceiling"])
            days.append(row)
            print(json.dumps({k: row[k] for k in ("seed", "orders", "couriers", "ceiling")}
                             | {n: {k: e.get(k) for k in ("value", "score", "refused",
                                                          "max_ms", "broke") if k in e}
                                for n, e in row["targets"].items()}), flush=True)
            (out / "bench.json").write_text(json.dumps({"days": days}, indent=1))

    summary = {}
    for name in targets:
        entries = [d["targets"][name] for d in days]
        scores = [e["score"] for e in entries if e.get("score") is not None]
        summary[name] = {
            "days": len(entries), "broken": sum(1 for e in entries if e.get("value") is None),
            "mean_value": round(statistics.mean(e["value"] for e in entries
                                                if e.get("value") is not None), 1)
            if any(e.get("value") is not None for e in entries) else None,
            "mean_score": round(statistics.mean(scores), 1) if scores else None,
            "days_below_baseline": sum(
                1 for d in days if name != "baseline" and d["targets"][name].get("value")
                is not None and d["targets"].get("baseline", {}).get("value") is not None
                and d["targets"][name]["value"] < d["targets"]["baseline"]["value"]),
            "max_ms": max(e["max_ms"] for e in entries)}
    (out / "bench.json").write_text(json.dumps({"summary": summary, "days": days}, indent=1))
    print(json.dumps({"summary": summary}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
