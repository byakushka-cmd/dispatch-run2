"""Play seeded days against one or more running services and compare what each day was worth.

Usage (from anywhere, with the kickoff package's Python environment):

    python stage-4/tools/bench.py --kickoff <kickoff dir> \
        --target baseline=http://127.0.0.1:18081 --target candidate=http://127.0.0.1:18082 \
        --sizes 300x20,1500x40x120,5000x200x300 --seeds 43000-43007 --out <new check folder>

Run each target with `DISPATCH_POLICY=baseline4` (the stage-4 zero mark) or the policy to
compare. Days are stage-4 days by default (`--stage 4`: cancellations, couriers going offline,
reports sent by mistake and taken back, and orders from two restaurants, on top of stage 3's
traffic, shifts, scheduled orders and late reports, as the simulator draws them); `--stage 3`,
`--stage 2` and `--stage 1` play the earlier stages' days. A size is ORDERSxCOURIERS, or
ORDERSxCOURIERSxRESTAURANTS to override `--restaurants` for that size.

`--mix` changes the simulator's days, each from its own seeded rng, so that the orders,
places and couriers stay the simulator's own:
- `rush` (stage 3 or 4): heavier rush-hour traffic and every courier on a shift (rush_mix).
- `heavy` (stage 4): more of what stage 4 adds: about three times the cancellations, a
  quarter of the couriers going offline and three times the reports sent by mistake
  (heavy_mix).

`--kickoff` (or env KICKOFF_DIR) is the kickoff package folder; the bench uses its simulator
`challenges/dispatch/test/world.py`, the one the judges play days with. Each target is a
service already running at that URL; every target plays the same days. A target named
`baseline` is the zero mark: each other target's score on a day is the share of the way from
the baseline's value to the day's ceiling, as in the participant guide. The ceiling is the
sum of the prices of every order of the day, cancelled ones included: it is the same for
every target, so it scales the scores but never reorders them. The summary gives, for each
target and each size, the mean of the day scores (each clipped to 0..100 as judged) and the
losing days: days where the target is worth no more than the baseline while the baseline is
below 99.9% of the ceiling. The report is written to `<out>/bench.json`; one line per day is
printed. tools/ibench.py plays the same days in-process, without HTTP.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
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


def parse_sizes(text: str, restaurants: int) -> list[tuple[int, int, int]]:
    """`800x80,3000x120x300` -> [(orders, couriers, restaurants), ...]; a size without a
    third number has `restaurants`."""
    sizes = []
    for part in text.split(","):
        numbers = [int(n) for n in part.split("x")]
        if len(numbers) not in (2, 3):
            sys.exit(f"bad size {part!r}: ORDERSxCOURIERS or ORDERSxCOURIERSxRESTAURANTS")
        sizes.append((numbers + [restaurants])[:3])
    return [tuple(size) for size in sizes]


# The rush mix: the simulator's stage-3 day of a size, with heavier rush-hour traffic and
# every courier on a shift. It is drawn by its own rng, seeded "<seed>-rush", so the orders,
# places and couriers are the simulator's own and only the traffic and the shifts differ.
RUSH = ((0, 20), (0.12, 40), (0.26, 22), (0.58, 48), (0.80, 26))   # (share of day, s/block)
SHIFTS = ((0, 0.55), (0.40, None), (0.15, 0.85))   # early, late (to length + 7200), middle


def rush_mix(day: dict) -> dict:
    """Make `day` (a stage-3 day of `make_day`) a rush-mix day, in place, and return it:
    each rush rate is RUSH's give or take 4 s a block, and every courier works one of the
    three SHIFTS, chosen at random."""
    rng = random.Random(f"{day['seed']}-rush")
    length = day["length"]

    def minute(share: float) -> int:
        return int(length * share) // 60 * 60

    day["reset"]["traffic"] = [
        {"from": minute(share), "seconds_per_block": rate + (rng.randrange(-4, 5) if share else 0)}
        for share, rate in RUSH]
    for courier in day["reset"]["couriers"]:
        begin, end = rng.choice(SHIFTS)
        courier["shift"] = {"start": minute(begin),
                            "end": length + 7200 if end is None else minute(end)}
    return day


# The heavy mix: the simulator's stage-4 day of a size, with more of what stage 4 adds. It
# is drawn by its own rng, seeded "<seed>-heavy": the simulator's cancellations, offline
# couriers and second restaurants are kept, and more are added.
HEAVY_CANCEL = 0.12        # a further share of orders cancelled (the simulator's is 0.06)
HEAVY_OFFLINE = 0.25       # the share of couriers going offline (the simulator's is 0.12)
HEAVY_MISTAKES = 0.06      # the share of stops reported by mistake (the simulator's is 0.02)
MIXES = ("sim", "rush", "heavy")


def heavy_mix(day: dict) -> dict:
    """Make `day` (a stage-4 day of `make_day`) a heavy-mix day, in place, and return it:
    each order not already cancelled is cancelled, 20 to 239 s after it is placed, with
    chance HEAVY_CANCEL; couriers are added to the offline ones, each at a time in the
    middle 70% of the day, until HEAVY_OFFLINE of them go offline; and HEAVY_MISTAKES of
    the stops are reported by mistake first."""
    rng = random.Random(f"{day['seed']}-heavy")
    length = day["length"]
    for order in day["orders"]:
        if "cancel_at" not in order and rng.random() < HEAVY_CANCEL:
            order["cancel_at"] = order["at"] + rng.randrange(20, 240)
    offline = day.setdefault("offline", {})
    online = [c["courier_id"] for c in day["reset"]["couriers"]
              if c["courier_id"] not in offline]
    wanted = len(day["reset"]["couriers"]) * int(100 * HEAVY_OFFLINE) // 100 - len(offline)
    for courier_id in rng.sample(online, max(0, min(wanted, len(online)))):
        offline[courier_id] = rng.randrange(int(length * 0.15), int(length * 0.85))
    day["mistakes"] = {"share": HEAVY_MISTAKES}
    return day


def check_mix(mix: str, stage: int) -> None:
    """Exit unless `mix` can be played at `stage`."""
    if mix == "rush" and stage < 3:
        sys.exit("--mix rush needs --stage 3 or 4")
    if mix == "heavy" and stage != 4:
        sys.exit("--mix heavy needs --stage 4")


def make(world, seed, orders, couriers, restaurants, stage, mix) -> dict:  # pylint: disable=too-many-arguments
    """The day bench.py and ibench.py play for these arguments."""
    day = world.make_day(seed, orders=orders, couriers=couriers, restaurants=restaurants,
                         stage=stage)
    if mix == "rush":
        rush_mix(day)
    elif mix == "heavy":
        heavy_mix(day)
    return day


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


def losing(day: dict, name: str) -> bool:
    """`name` is worth no more than the baseline on `day`, while the baseline is below 99.9%
    of the ceiling (so that a day the baseline all but maxes out is not counted)."""
    mine = day["targets"][name].get("value")
    base = day["targets"].get("baseline", {}).get("value")
    if base is None:
        return False
    return (mine is None or mine <= base) and base < 0.999 * day["ceiling"]


def by_size(days: list, name: str) -> dict:
    """For each size, the mean clipped score and the losing days of `name`."""
    sizes = {}
    for day in days:
        key = f"{day['orders']}x{day['couriers']}x{day['restaurants']}"
        if day.get("mix", "sim") != "sim":
            key += f" {day['mix']}"
        sizes.setdefault(key, []).append(day)
    summary = {}
    for key, group in sizes.items():
        scores = [d["targets"][name].get("score") for d in group]
        scores = [0.0 if s is None else s for s in scores]
        summary[key] = {"days": len(group),
                        "mean_score": round(statistics.mean(scores), 1) if name != "baseline"
                        else None,
                        "losing_days": [d["seed"] for d in group if name != "baseline"
                                        and losing(d, name)]}
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--kickoff", default=os.environ.get("KICKOFF_DIR", ""))
    parser.add_argument("--target", action="append", required=True,
                        help="NAME=URL of a running service; repeat for each")
    parser.add_argument("--sizes", default="800x80,1500x40,3000x120,5000x200",
                        help="ORDERSxCOURIERS, comma separated")
    parser.add_argument("--restaurants", type=int, default=120)
    parser.add_argument("--seeds", default="1-8")
    parser.add_argument("--stage", type=int, default=4, choices=(1, 2, 3, 4))
    parser.add_argument("--mix", default="sim", choices=MIXES,
                        help="rush: heavier rush traffic and every courier on a shift "
                             "(rush_mix); heavy: more cancellations, offline couriers and "
                             "mistaken reports (heavy_mix)")
    parser.add_argument("--skip-past-audit", action="store_true",
                        help="do not fail a day on the audit's as_of part")
    parser.add_argument("--out", required=True, help="a new folder for the report")
    args = parser.parse_args()

    check_mix(args.mix, args.stage)
    world = load_world(args.kickoff)
    http_class = timed(world)
    targets = dict(t.split("=", 1) for t in args.target)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    days = []
    for orders, couriers, restaurants in parse_sizes(args.sizes, args.restaurants):
        for seed in parse_range(args.seeds):
            day = make(world, seed, orders, couriers, restaurants, args.stage, args.mix)
            row = {"seed": seed, "orders": orders, "couriers": couriers,
                   "restaurants": restaurants, "mix": args.mix,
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
            "max_ms": max(e["max_ms"] for e in entries),
            "sizes": by_size(days, name)}
    (out / "bench.json").write_text(json.dumps({"summary": summary, "days": days}, indent=1))
    print(json.dumps({"summary": summary}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
