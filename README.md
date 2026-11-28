# Dispatch: built by a three-seat Band factory

**Team:** Chana Blinder
**Track:** `dispatch`, the backend and operations console of a food-delivery platform
**Reached:** all four stages. `harness run --all --mode isolated` on a fresh clone of `2425d89`,
the seats' last commit, reports that `stage-1/` … `stage-4/` each claim their stage on the
shipped checks.

Three equal Claude Code seats in Band Desktop (`peer-a`, `peer-b`, `peer-c`) built
everything under `stage-N/`. They had no lead, and the task message was the only human input.
The seats planned, wrote, reviewed and merged all of it in one room. The room is `room.json`,
and the git history is the record of what they built: the 140 commits that built `stage-N/` all
carry a seat's identity. The one packaging commit after them adds this README, `FACTORY.md`,
`mandates/`, `factory/`, `room.json` and `usage.json`, and changes nothing under `stage-N/`.

## How to read this repository

| Path | What it is |
|---|---|
| [`FACTORY.md`](FACTORY.md) | **Start here.** The factory: seats, setup, protocol, design choices and their cost, what we tried that failed, measured time and spend, how bad work is caught, and everything outside the room |
| [`mandates/`](mandates/) | the three seat mandates (generic; identical except for the seat name and its default focus) |
| [`factory/`](factory/) | what else is needed to stand the factory up: the task text, the Claude Code settings the seats inherited, the usage-limit hook and the `harness usage` workaround |
| [`room.json`](room.json) | the full room download from Band, unchanged |
| [`usage.json`](usage.json) | `harness usage` for the three seat sessions (FACTORY.md §8 says how it was made) |
| [`stage-1/`](stage-1/) … [`stage-4/`](stage-4/) | the four services. Each folder is complete on its own, with its `Dockerfile`, `RUN.md`, source, black-box tests and policy tools |

Each stage folder is the previous one copied forward and extended. A folder never changed
after its stage closed.

## Run the service

From the repository root (stage 4 shown):

```sh
docker build -t dispatch-stage-4 stage-4
docker run --rm -e PORT=8080 -p 8080:8080 dispatch-stage-4
```

Each stage's `RUN.md` is the authoritative guide: readiness, the API, the dispatch policies
(`DISPATCH_POLICY`), the operations console (stages 2–4) and how to run the tests and the
benchmark.

## The run in numbers

| | |
|---|---|
| Wall clock, task to last CLOSE | 14 h 38 min, including about 2 h 50 min stopped on the account usage limit. The seats resumed without a human. |
| Delivery time, first to last seat message | 14 h 35 min |
| Model spend | ≈ $284 at the harness's price table (the seats ran on a subscription, so this was not billed): $209 for the seats' `claude-opus-5-5` tokens in `usage.json` (2.81 M output), plus the `claude-fable-5-2` advisor and one-hour cache writes, which `harness usage` does not count |
| Seat messages and commits | 240 room messages and 140 commits, spread across all three seats |
| Review | 53 verdicts (8 CHANGES) and 1 OBJECT |

The details, and what went wrong, are in [FACTORY.md](FACTORY.md).
