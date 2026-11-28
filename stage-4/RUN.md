# Dispatch service — stage 4

Build and start (no manual setup; the service listens on `$PORT`, default 8080):

```sh
docker build -t dispatch-stage-4 .
docker run --rm -e PORT=8080 -p 8080:8080 dispatch-stage-4
```

`GET /health` answers `200 {"status": "ok"}` once the service is ready. The operations
console is at `http://localhost:8080/console` (it asks for the ops token).

Without Docker (Python 3.12, standard library only):

```sh
PORT=8080 DATA_DIR=./data python -m app.main
```

## Layout

- `app/server.py` — HTTP/1.1 front end (one thread per connection).
- `app/service.py` — every endpoint; requests run one at a time under a single lock, with
  checks in the spec's order (token, permission, path ids, body, idempotency key,
  stale time, state).
- `app/console/` — the operations console: a static page and script served at `/console`.
- `app/past.py` — reading the day as it stood earlier (`as_of`).
- `app/model.py` — the state and the spec's arithmetic (travel, value, split). Every travel
  time goes through `State.travel(ax, ay, bx, by, t)`, which uses the traffic rate in force
  at `t`, the moment the courier leaves (stage 3).
- `app/eta.py` — delivery estimates (stage 3): an order's `eta`. It walks the courier's
  route from `left_at` and its location (when and where it set out for its first stop; the
  service sets `left_at` to the highest accepted `at` at the end of the response that sent
  it, so after a late report it leaves then). Each trip takes the rate at the time it starts.
  A pickup waits for `ready_at`, and no stop is made before the highest accepted `at`. Every
  live order read (the `POST /orders` answer, `GET /orders/{id}`, `GET /orders`) adds it.
  `as_of` reads and orders not `dispatched` or `picked_up` give `null`.
- `app/store.py` — durability: an fsynced append-only journal written before each response,
  compacted into a snapshot at start-up, reset and import. State lives in `$DATA_DIR`
  (`/data` in the image) and survives a container restart, including `SIGKILL`.
- `app/policies/` — dispatch policies (which orders to accept, which courier carries what).
  `$DISPATCH_POLICY` picks one by module name; `DEFAULT` in `policies/__init__.py` otherwise.

In-process checks of the core and the policies (no service needed):
`python -m pytest stage-4/tools`. `tools/test_core.py` drives the service with a policy that
breaks the route rules on purpose; the `batcher` policy (`DISPATCH_POLICY=batcher`) makes
couriers carry several orders and re-plan their routes, to exercise the core on whole days.

Tests over HTTP: `DISPATCH_URL=http://localhost:8080 python -m pytest stage-4/tests`. The
stage-3 ones are `tests/test_s3_*.py`. Most of them start their own service from this folder
on a free port with `DISPATCH_POLICY=scripted3_policy:Policy` (`tests/scripted3_policy.py`,
whose `DISPATCH_SCRIPT` makes dispatches at known times), so every expected time is worked
out by hand from the spec. `DISPATCH_WORLD` (the kickoff's `challenges/dispatch/test`)
adds whole stage-3 days with the shipped simulator's audit (`test_s3_day.py`), and
`DISPATCH_CONTAINER` a kill in the middle of one. `DISPATCH_STAGE1_URL` and
`DISPATCH_STAGE2_URL` (running closed stage-1 and stage-2 services) add days moved to this
service half-way by their export (`test_s3_upgrade.py`).

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | 8080 | listening port |
| `DATA_DIR` | `/data` in the image, `./data` otherwise | where state is kept |
| `DISPATCH_POLICY` | `DEFAULT` in `app/policies/__init__.py` | policy module name |

## Recorded readings of the spec

Where the spec leaves a case open, the service does this:

- Ticks are refused with `409 stale_time` like every other request that carries `at`.
- Checks run in the order token → permission → path ids → body → `Idempotency-Key` → repeat
  → `stale_time` → state. Only responses produced after the repeat check are stored for
  replay; `401`, `403`, `404` and `422` are not.
- Permission is checked before path ids: a courier reading or reporting for any courier id
  other than its own gets `403`, whether that id exists or not.
- Idempotency keys are scoped to the caller's token; bodies are compared as parsed JSON.
- `GET /ledger?after=` must name an order that has a ledger entry, otherwise `422`.
- JSON booleans and non-integer numbers are wrong types for integer fields (`422`).
- `/_test/export` returns `{"format": "dispatch-export", "version": 2, "state", "responses",
  "checksum"}`; `/_test/import` refuses with `422` any document whose format, version or
  checksum does not match, and changes nothing.

### Capacity and routes (stage 2)

- A courier is **on its way** from the response that leaves it with a non-empty route until
  it reports that route's first stop; the service keeps this (`on_way`, `left_at`) in the
  journal and in exports, so the rule survives a restart or an import.
- The service, not the policy, enforces every route rule. It ignores, without an error, a
  dispatch to a courier with no room or of an order that is not waiting, and a proposed
  route that is not exactly the stops of the courier's held orders, puts a dropoff before
  its pickup, or changes the first stop of a courier on its way. The response to a
  courier's own report may reorder all of that courier's stops.
- `routes` in a response lists every courier whose route that response changed, whether by
  a dispatch, a new route or the overdue-order safety net (invariant 4), in `courier_id`
  order, each with its whole route as it then stands.
- The overdue-order safety net (invariant 4) still dispatches only to idle couriers, those
  holding no order, as invariant 4 is about idle couriers.
- Shared travel: a leg runs from where the courier is (its starting point, or its last stop)
  to the stop it reports. Its `10 × blocks` agorot are split among the orders on board when
  it left, the orders it had picked up and not yet delivered, each getting the floor of
  the share. A leg with nothing on board pays nothing. At delivery the courier is paid
  `min(600 + the order's shares, price − restaurant)` and the platform the rest.

### Reading the past and upgrades (stage 2)

- `as_of` on `GET /orders/{order_id}` and `GET /summary` is ASCII decimal digits only
  (leading zeros allowed, as for `limit`), from 0 to the highest accepted `at`, given once.
  An empty, signed, fractional, non-ASCII-digit, too large or repeated `as_of` is
  `422 validation_failed`, checked after the caller, permission and order id. After a
  reset the highest accepted `at` is 0, so `as_of=0` is valid.
- "At or before `as_of`" includes what happened at the `as_of` second itself. An order
  placed at `as_of` is shown; one placed later is `404`.
- The past is worked out from each order's own times (`placed_at`, `dispatched_at`,
  `picked_up_at`, `delivered_at`) and its ledger entry, which never change once set; no
  event log is kept, so `as_of` reads survive restarts, exports and imports with the state
  (`app/past.py`).
- `POST /_test/import` also takes a stage-1 export (`"version": 1`). Every courier gets
  capacity 1. A courier holding an order is on its way to that order's next stop: its route
  is the order's remaining stops (pickup and dropoff, or dropoff), and it left when the
  order was dispatched or picked up. A delivered order's travel share is what stage 1 paid
  (`10 × blocks`, restaurant to drop-off); an undelivered one starts at 0, its one leg
  still to go carrying it alone. The stage-1 policy's memory (`plan`) is not carried over:
  the stage-2 policy plans again from the orders and couriers. Stored responses are kept as
  they were, so a repeat of a stage-1 request returns the stage-1 bytes, with no `routes`.

### The operations console (stage 2)

- `GET /console` and its files (`/console/console.js`, `/console/console.css`) are served
  without a token: the page asks for the ops token itself and sends it as a bearer token to
  `GET /summary`, `GET /couriers` and `GET /orders`. Nothing comes from any other host.
- "The token is not the ops token" is any `401` or `403` answer (an unknown token, or a
  courier's or customer's token). Then `console-error` shows and the whole day is taken off
  the page, including after an earlier successful open.
- Any other failure (the service unreachable, a `5xx`) is not `console-error`: a read is
  tried once more, then a notice says what failed, and the last day read stays on screen.
- The page also reads every undelivered order (paged by status) to list those late or due
  within 10 minutes, most urgent first; the `orders` rows stay exactly the first 50 of
  `GET /orders` with the chosen status.

### The operations console (stage 3)

- `courier-{courier_id}-shift` holds exactly `start-end` (for example `3600-28800`), and
  nothing for a courier without a shift. Beside it, and larger, the shift reads as clock
  times (`01:00–08:00`, or "All day"), with a word for where the courier is in it at the
  day clock (the summary's `at`, never the browser's clock): "On shift", "Ends in N min"
  (within 30 minutes), "Starts in N min" (within an hour) or "Starts at HH:MM", and "Off
  shift", or "Off shift · finishing N orders" for a courier still carrying orders. An "Off
  shift" chip narrows the courier list to couriers not on shift.
- An order's `eta` shows under its promised time as "Estimated HH:MM:SS", with "N min late"
  when it is after `promised_by`. A scheduled order shows "Booked for HH:MM" under its id.
- The attention list has three kinds, most urgent first: Late (`promised_by` has passed,
  longest overdue first), Will be late (`eta` after `promised_by`, earliest promise first)
  and Due within 10 min. An order booked for later is not listed until one of these holds.
  An item whose order has an `eta` also says when it is estimated to arrive.

### The operations console (stage 4)

- `orders-status` has a sixth option, `cancelled` ("Cancelled by the customer"). A cancelled
  order's row says when it was cancelled ("cancelled at HH:MM:SS"), shows no estimate and no
  "none yet" courier, and is never in the attention list, which reads only orders that are
  `placed`, `dispatched` or `picked_up`. An order sent back to `placed` because its courier
  went offline is listed there by the same rules as any waiting order.
- `summary-cancelled` holds the summary's `cancelled`, in its own "Cancelled" figure beside
  Delivered, with the share of accepted orders.
- `courier-{courier_id}-route` lists every stop as `action order_id` joined by ` > `, so a
  second pickup reads `second_pickup o4`. The line above it names the next stop in words,
  with the restaurant of a pickup ("Next: second pickup o4 at r2").
- A two-restaurant order shows "From r1 and r2" under its id. While it is `dispatched`, its
  status words say "Heading to 2 restaurants" or "1 of 2 pickups made"; its details give
  both restaurants and both ready times.
- A courier whose record has `offline` true reads "Offline", or "Offline · finishing N
  orders" while it still holds some, in place of its shift word; `courier-{id}-status` keeps
  the API's status. An "Offline" chip narrows the list to those couriers, and "Idle" counts
  only couriers who are idle and not offline, since an offline courier takes no order.

### The stage-2 starting policy (`DISPATCH_POLICY=baseline2`)

`app/policies/baseline2.py` is the spec's stage-2 starting policy, the zero mark of the
day's value; `tools/bench.py` plays the same fresh days against it and another policy and
prints value, ceiling and score per day. Where its text leaves a choice open, it does this:

- A plan's timeline starts now at the courier's location, except for a courier on its way:
  it left `left_at` from its location for its route's first stop, and reaches it
  `travel_seconds` later. At a pickup the courier waits until `ready_at`.
- "Leave for an order's pickup" is the moment the courier leaves the stop before it, after
  any wait there (or now, from where it is). A courier on its way has already left for its
  first stop, so that stop is not checked against this rule.
- The plan includes the orders the courier holds, so their worth counts in the plan's value
  and the impossibility rules apply to them too. The value before an insertion is the
  current plan's, worked out even if that plan has become impossible.
- "Orders on board" are those picked up and not yet delivered; capacity limits them, while
  dispatching needs room among the orders held.
- "The planned orders whose pickups come first in its plan": the undispatched orders of the
  plan in the order of their pickups, as many as the courier has room for.
- A plan that no longer fits its route (after a report, or a dispatch made by the
  overdue-order safety net) is rebuilt as the route followed by its still-waiting planned
  orders, each pickup then dropoff, in plan order.

### The stage-2 default policy (`planner2`)

`app/policies/planner2.py` was the stage-2 default (stage 3's is `planner3`, below). It
keeps the starting policy's plans of stops, its rules for an impossible plan and its
placement (where the plan's value rises most; lowest `courier_id`, then the earliest
positions, on a tie), and differs in five ways:

- Late binding: a planned order is dispatched only when its courier must leave for the pickup
  now (an idle courier leaving at the next tick would arrive after `ready_at`, or the courier
  already holds orders and is not on its way). Until then the order may still move to
  another plan.
- Re-planning: once a minute, up to 50 undispatched orders of plans that deliver late move to
  the place in another plan that raises the planned value by at least 100 agorot.
- Admission: an order is accepted if its best place raises a plan's value by at least a
  quarter of its price, and the rise also pays for the courier time it adds, priced by the
  share of couriers whose plans run more than 30 minutes ahead (cubed, 12 agorot a second
  when all are). An idle courier with an empty plan is never refused on price.
- Orphans: a waiting order no plan holds (after an upgrade import) is placed again.
- Pulling: an idle courier with an empty plan takes an undispatched order off a plan that
  runs more than 30 minutes ahead, when the planned value does not fall.

Everything it keeps is in `state.plan`, so it is journaled, restored and exported.
`tools/bench.py` compares it with `baseline2` on fresh days: run one service with
`DISPATCH_POLICY=baseline2` as the `baseline` target and one without it as the candidate.

## Stage 3

`stage-3/` started as a copy of the closed `stage-2/`. The state now carries the stage-3 data:
the traffic table (20 seconds a block all day without one), each courier's `shift` and the
`at` of its previous accepted report, and each order's `scheduled_for`. The export document is
version 3. An import also takes a stage-1 (version 1) or stage-2 (version 2) document: no
order is scheduled, no courier has a shift, a block takes 20 seconds all day, and a courier's
previous report is its latest pickup or delivery. The upgraded state is written as a stage-3
snapshot before the import answers `204`, so a `SIGKILL` straight after it loses nothing
(`tests/test_s3_upgrade_kill.py`, from live stage-1 and stage-2 containers).

### The stage-3 core (`app/service.py`)

- Reset: `traffic` is checked (at least one entry, the first `from` 0, `from` rising strictly,
  `seconds_per_block` an integer from 5 to 120) and kept as `[[from, seconds_per_block]]`; a
  courier's `shift` is checked (integers, `0 ≤ start < end`). Either fault is `422`.
- `POST /orders` with `scheduled_for`: an integer of at least `at + prep_seconds`, checked
  with the rest of the body (before the repeated-key and `stale_time` checks); `ready_at` is
  then `scheduled_for`, and the promise uses the rate at `ready_at`.
- Reports: `stale_time` only for an `at` lower than the courier's previous accepted report
  (`Courier.reported_at`) or, for `picked_up` of an order it holds, lower than the order's
  `dispatched_at`. The stop takes effect at the report's own `at`; the highest accepted `at`
  (`state.at`) only rises. Other requests keep the stage-1 rule against `state.at`.
- Dispatches, the policy's and the safety net's, go only to couriers on shift at `state.at`,
  the highest accepted `at`, which is when they are made. A courier keeps what it holds after
  its shift ends.
- Recorded reading: "a dispatch names a courier who is on shift at the request's `at`" is
  read with "dispatches in its response are made at the highest accepted `at`": for a late
  report the shift is checked at `state.at`. A courier on shift when it made the stop but off
  shift at `state.at` gets nothing new, and one on shift at `state.at` can be given an order
  in that response. The invariant-4 check of the shipped world uses the same time.

### The stage-3 starting policy (`DISPATCH_POLICY=baseline3`)

`app/policies/baseline3.py` is the spec's stage-3 starting policy, the zero mark of a stage-3
day: baseline2 (above) with the three changes and nothing else. `tools/test_baseline3.py`
checks each sentence of the changes on hand-built states; `tools/bench.py --stage 3`
compares another policy with it. Where the text leaves a choice open, it does this:

- Every trip of a plan takes `state.travel(..., t)`, `t` being when the courier leaves:
  now or `left_at` for the first stop, and after any wait for the food at a pickup.
- "A courier whose last report was late leaves its stop no earlier than the highest
  accepted `at` then" holds through the core: after a late report a courier with stops left
  sets out at the highest accepted `at` (its `left_at`), and a plan of a courier on its way
  starts from `left_at`.
- A plan starts at the later of now and its shift's start, except for a courier on its way
  (which set out on shift). "Leave for an order's pickup at or after the end of its shift"
  is checked like the `promised_by` rule, at the moment the courier leaves the stop before
  it; the next stop of a courier on its way is not checked. The rule covers the pickups of
  orders already held too, as the stage-2 rules do.
- "Within that time": the request's highest accepted `at` is at least `ready_at − 1800`.
  Orders passed over keep their place in the plan and use no room.
- A courier off shift at the highest accepted `at` is dispatched nothing (stage-3
  "Shifts": a dispatch names a courier on shift); its route still follows its plan.
- The search stays exact: since a trip's time depends on when it starts, leaving later can
  arrive earlier, so a plan that is impossible as it stands is still searched for insertions
  before its first impossible stop. A test compares the search with trying every pair of
  positions on thousands of random plans, traffic tables and shifts.

### The stage-3 default policy (`planner3`)

`app/policies/planner3.py` was the stage-3 default (stage 4's is `planner4`, below). It is planner2 (above)
planned with baseline3's timeline: each trip takes the rate in force when it starts, a plan
starts no earlier than its courier's shift, a courier does not leave for a pickup at or after
its shift ends, and the insertion search stays exact under traffic. Four more changes:

- Binding late: a pickup is dispatched when an idle courier leaving at the next tick, at the
  rate then, would reach the restaurant after `ready_at`, or when the next tick is at or after
  the end of its shift. Nothing is dispatched to a courier off shift.
- How booked the fleet is counts only couriers who work in the next 30 minutes.
- Courier time is counted in trips: a plan's end, for admission's price, for how booked a
  courier is and for what pulling saves, is its start plus its trips, without the waits for
  food. Pricing the wait for a scheduled order's food as work refused most scheduled orders.
- 8 agorot a second of trips when every courier is booked (planner2: 12 a second of plan).

Its state is planner2's (`plans`, `replanned_at` in `state.plan`), so a stage-2 export's plan
state carries over unchanged. `tools/test_planner3.py` checks each change on hand-built states.

Measured on stage-3 days of the shipped simulator, with its audit on every day. The score is
the share of the way from baseline3's value to the day's ceiling, clipped at 0. The seeds
31000-31019 were used to choose the changes; 39000-39009 were played once, at the end:

| days (hold-out seeds) | mean score | lowest day | days not above baseline3 |
|---|---|---|---|
| 150x10, 10 days | 0.147 | 0.008 | 0 |
| 300x10, 10 days | 0.117 | 0.043 | 0 |
| 300x20, 10 days | 0.261 | 0.162 | 0 |
| 600x15, 10 days | 0.146 | 0.091 | 0 |
| 1500x40, 10 days | 0.190 | 0.157 | 0 |
| 3000x120, 10 days | 0.296 | 0.255 | 0 |
| 5000x200, 5 days | 0.313 | 0.301 | 0 |
| 1500x40 rush mix, 5 days | 0.153 | 0.131 | 0 |

The rush mix is `tools/bench.py --stage 3 --mix rush`: the simulator's day with heavier rush-hour
traffic and every courier on one of three shifts. The days most at risk are the smallest
(150x10 and 300x10). There a handful of orders decides the day, and baseline3 already makes
about 60% of the ceiling on some of them.

What was tried on the dev seeds, mean change in score against the kept version:

| change | small sizes (80 days) | 1500x40 and 3000x120 (20 days) |
|---|---|---|
| without the working-couriers share | −0.017 (50 days down) | −0.041 (17 down) |
| plan end with the waits (planner2's), PRICE 8 | −0.034 (60 down) | −0.036 (19 down) |
| plan end with the waits, PRICE 12 | −0.033 (61 down) | −0.025 (17 down) |
| SHARE 0.5 instead of 0.25 | −0.001 (40 down, 40 up) | +0.003 (7 down, 13 up) |
| SHARE 0.75 | −0.032 (61 down) | −0.009 (16 down) |
| PRICE 6 | −0.006 (43 down) | −0.001 (11 down) |
| moving a late order within its own plan too | +0.001 (23 up, 19 down) | −0.003 (10 down, 10 up) |

The SHARE and PRICE 6 rows were measured on a version that also moved orders within their own
plans, and against that version. The neutral changes were left out.

## Stage 4

`stage-4/` started as a copy of the closed `stage-3/`. The first change only places what the
stage-4 work builds on, and it changes no answer:

- `model.stop_place(state, order, action)` gives where a stop is and when it can be made, for
  `pickup`, `second_pickup` and `dropoff`. eta and every policy's plan stops use it.
- An order keeps `assignments`, one `[at, courier_id]` per dispatch. Reads of the past use
  it once an order can go back to `placed` and be dispatched again.
- Orders and couriers carry the stage-4 fields (`cancelled_at`, the second restaurant's
  fields, `offline`, and `last_report`, what a courier's last stop report changed), kept in
  snapshots. `assignments` and `last_report` are never in an answer.
- After the core sends orders back to `placed` or cancels them, the service calls the
  policy's `release(state, courier_id, order_ids)`, if it has one, before `decide`.
- The export document carries those fields too and says version 4. An import also takes the
  documents of the stage-1, stage-2 and stage-3 services (versions 1 to 3, each with exactly
  its own stage's fields): no order in them is cancelled or from two restaurants, an order's
  `assignments` is its one dispatch, and no courier is offline or has a report to undo.

### Cancellations and couriers going offline

- `POST /orders/{order_id}/cancel` checks, in turn: the token; that the caller is a customer
  (`403` otherwise); the order (`404` if unknown or another customer's); the body (`{"at"}`
  only); the `Idempotency-Key` and a repeat; `409 stale_time`; then `409 too_late` unless the
  order is `placed`, cancelled orders included. A cancelled order leaves the waiting orders,
  its `eta` is null, and the summary values it at 0.
- An `offline` report: an `order_id` or any other field is `422`; then the key, then
  `409 stale_time` for an `at` below the highest accepted one, then `409 wrong_state` for a
  courier already offline. It is the courier's accepted report at its `at` (the floor for
  its later late reports) and leaves no report to undo.
- The orders it gives back are those with neither pickup reported. Each is `placed` again,
  back among the waiting orders in acceptance order (as after a restart), with `[at, null]`
  added to its `assignments`. The courier has not left: it sets out for what is left of its
  route at the report's `at`, from where it is, unless the policy reroutes it first.
- Reads of the past take `courier_id` and `dispatched_at` from the last `assignments` entry
  at or before `as_of` (of several in one second, the last made). An order cancelled by
  `as_of` is `cancelled` and worth 0; one cancelled later reads as it stood.
- No dispatch, the policy's or the overdue rule's, names an offline courier. The stage-1 to
  stage-3 policies do not know couriers can go offline: the core passes over what they plan
  for one, and the stage-4 policies plan around it.

### Undoing a report

- An `undo` report needs `order_id` (a string) and `at`, nothing else (`422` otherwise).
  Then the key, then `409 stale_time` for an `at` below the highest accepted one (an undo is
  never late), then `409 wrong_state` unless the courier's last accepted report is a stop
  report (none yet, or `offline` or `undo` last), then `409 wrong_order` unless `order_id` is
  that report's order. Each refusal changes nothing.
- The last accepted report is the last one in acceptance order, a late one included. Each
  stop report keeps, with the courier, what it changed: the stop, where the courier was
  before it, the pay it added to each order on board, the delivered count, the order's place
  among those the courier holds, and every order dispatched to the courier in its answer or
  since. An undo puts all of that back exactly: the stop's time is null again and the
  status follows; a delivered order is held again in its place and its ledger entry is
  removed, so it is valued as an order not delivered (0, then `-price/2` from
  `promised_by + 1800`); the orders dispatched since go back to `placed`, as when a courier
  goes offline, and the policy hears of them through `release`.
- The courier then sets out for the stop again at the undo's `at`, from where it was before
  the report; it is the first stop of its route, and a route a policy proposes for it is
  taken only if it still starts with that stop. The undo is the courier's accepted report at
  its `at`, so the stop's report must come at or after it, and a second undo is
  `409 wrong_state`.
- In a read of the past the stop was never made: no time shows it, and no summary counts
  the delivery. The released orders were dispatched until the undo's `at`.
- What a report changed is kept in snapshots and exports. An import checks that the undo it
  allows can be made exactly, and refuses the document otherwise.
- Documents of the stage-1 to stage-3 services keep no such record, so the import derives
  it (`transfer._derive_last_reports`). The last report is the one stop of the courier's
  orders made at its `reported_at`. Its stored answer gives the orders the courier held
  before it and those dispatched to it since. The place it set out from is that of the stop
  it made before. The pay is that leg's blocks shared by the orders on board, and a delivered
  order goes back to its place by `dispatched_at`. The record is derived exactly or not at
  all. These cases leave no report to undo, and the undo is `409 wrong_state`:
  - the courier's first stop of the day, since where it started is not exported;
  - two stops at the report's second;
  - two stops at different places at the second before it;
  - a report without exactly one stored answer;
  - a delivered order dispatched at the same second as another one held, with no stored
    answer listing both;
  - a courier that is not at the place of the stop the report names.

  The first three can arise on a real day. The earlier stages keep every answer, accept a stop
  once and leave a courier at its last stop, so only a hand-edited document reaches the last
  three; they are a second line of defence.

  `tools/test_s4_upgrade_undo.py` plays days here and imports them as stage-3 documents. It
  checks that the derived record is the kept one and that both services undo alike. It also
  has one day for each case above, where that guard alone decides.

### Two-restaurant orders (stage 4)

An order may name a `second_restaurant_id`: a known restaurant other than `restaurant_id`.
Anything else, `null` included, is `422 validation_failed`. The order object, and with it
every read, now carries `second_restaurant_id`, `second_ready_at` and `second_picked_up_at`,
null for an order from one restaurant.

- **The promise.** Both legs use the rate in force at `ready`, the later of the two ready
  times: `ready + travel(first, second, ready) + travel(second, dropoff, ready) + 900`.
  A scheduled order's earliest `scheduled_for` follows from the first restaurant alone,
  and both restaurants have it ready at `scheduled_for`.
- **Stops.** A dispatch adds `pickup`, `second_pickup`, `dropoff`. A route a policy proposes
  is taken only if it holds exactly the stops still to be made, and each dropoff comes after
  every pickup of its order still to be made. The two pickups may come in either order.
- **Reports.** `second_picked_up` is refused like `picked_up`: `stale_time` (stage 3's late
  report rules, including "before the order was dispatched"), `wrong_order`, `wrong_state`
  when it is not the first stop (always so for an order from one restaurant), and
  `not_ready` before `second_ready_at`. The courier is then at the second restaurant.
- **Status.** The order stays `dispatched` until both pickups are reported, and a courier
  whose first stop is either pickup is `to_pickup`. A read of the past applies the same rule
  to what had been reported by `as_of`.
- **Money.** The order is on board from its first pickup, either one, so it shares the legs
  from there. The restaurants' 70% is split, the second restaurant getting half rounded
  down. Every ledger entry carries `second_restaurant_id` and `second_restaurant` (null and 0
  for one restaurant), and `restaurant_total` adds both parts. A ledger entry imported from
  a stage-1, -2 or -3 document gets null and 0.
- **Capacity (reading).** The spec counts a courier's capacity in orders. A two-restaurant
  order is one order: it takes one place from its dispatch to its dropoff, as any order
  does.
- **The starting policies of stages 1 to 3** plan an order as one pickup and one dropoff.
  For a two-restaurant order, the core adds the three stops at dispatch and refuses any
  proposed route that drops the second pickup, so the courier makes them in that order.
  Planning both pickups is the stage-4 policies' job.

### Tests (stage 4)

The stage-4 sections are tested over HTTP in `tests/test_s4_*.py`, written from `stage-4.md`:
- `test_s4_cancels.py`: Cancellations;
- `test_s4_offline_reports.py`: Couriers going offline;
- `test_s4_undo_reports.py`: Undoing a report;
- `test_s4_two_restaurants.py`: Two-restaurant orders;
- `test_s4_upgrades.py`: Upgrades;
- `test_s4_days.py`: whole stage-4 days.

The first four
start their own service with the scripted policy. Its `DISPATCH_SCRIPT` takes the stage-4 mode
`reckless`, which names every courier for every order so that the service must refuse
dispatches to cancelled orders and offline couriers. It also takes route flags joined with `+`
(for example `batch+flip_two`), which propose reordered routes the service must take or refuse.
`batch` skips offline couriers.

The stages 1-3 tests whose exact answers stage 4 changes now expect the stage-4 fields:
`cancelled_at` on the order, `offline` on the courier, `cancelled` in the summary, and the
second restaurant's fields on the order and the ledger entry. The shadow model (`tests/shadow.py`)
plays offline reports, and the `as_of` oracle (`tests/test_s2_past.py`) reads cancellations
and orders dispatched again.

The optional parts are switched on by these settings:
- `DISPATCH_WORLD` adds stage-4 simulator days with cancels, couriers going offline, mistakes
  and undos, and two-restaurant orders, audited half-way and at the end.
- `DISPATCH_CONTAINER` adds a day killed twice while a mistake waits for its undo, and an
  upgrade killed straight after its import.
- `DISPATCH_STAGE1_URL`, `DISPATCH_STAGE2_URL` and `DISPATCH_STAGE3_URL` (closed services of
  stages 1 to 3) add days moved here by their export.
- `DISPATCH_FULL=1` adds a 3000-order day.

### The stage-4 starting policy (`DISPATCH_POLICY=baseline4`)

`app/policies/baseline4.py` is the spec's stage-4 starting policy, the zero mark of a stage-4
day: baseline3 (above) with the six changes and nothing else. `tools/test_baseline4.py`
checks each change on hand-built states, and plays each against baseline4 without that
change, which must answer otherwise. Where the text leaves a choice open, it does this:

- A two-restaurant order is planned with all three stops. It is on board, and counts once
  against the capacity, from whichever pickup comes first. Either pickup counts as "a
  pickup" for the stage-2 and stage-3 rules on leaving for a pickup. A plan rebuilt from
  the state keeps all three stops.
- The pickups are tried as an adjacent pair at every position, `pickup` then
  `second_pickup` and the other way round, with the dropoff at every later position. On a
  tie the earlier positions win, then `pickup` first.
- "Within 1,800 seconds of its `ready_at`" reads the order's `ready_at`, its first
  restaurant's, whichever pickup the plan makes first.
- "A cancelled order leaves the plan it was in" holds through the reconciliation of the
  plans with the state, which keeps only waiting orders. `release` runs it at once.
- When a courier goes offline, the orders that leave its plan are the ones the core gave
  back and the ones planned for it but not yet dispatched. Both are tried in the other
  plans as newly placed orders are.
- After an undo the stop taken back goes back to the front of the courier's plan, and the
  rest of the plan keeps its order; the orders that went back to `placed` then leave it.
- Orders re-tried after an offline report or an undo go earliest `promised_by` first, and
  the earliest accepted on a tie. An order no plan takes is in no plan, and is dispatched
  only by the overdue rule.
- The overdue rule runs after the plans' dispatches. Overdue orders go earliest
  `promised_by` first, then by `order_id`, the core's own order for its overdue rule. Idle couriers go lowest `courier_id` first,
  and "idle" means holding no order once the plans' dispatches are made. The order's stops
  become the front of that courier's plan.

On stage-3 days (no cancellations, no one offline, no mistakes, one restaurant per order),
baseline4 without the overdue rule gives baseline3's value on every day tried. The overdue
rule alone moves it, since baseline3 leaves overdue orders to the core, which picks the
nearest idle courier.

`tools/bench.py` and `tools/ibench.py` play stage-4 days by default (`--stage 4`). They take
`--mix heavy`: about three times the cancellations, a quarter of the couriers going offline
and three times the reports sent by mistake. A heavy day is drawn by its own seeded rng on
top of the simulator's own day.

### The stage-4 default policy (`planner4`)

`app/policies/planner4.py` is the default (no `DISPATCH_POLICY` set). It is planner3 (above)
planned with baseline4's plans:

- A two-restaurant order is planned with its three stops, its pickups tried next to each
  other in either order, and it counts once against the capacity (baseline4's timeline).
- The plans are reconciled with the state as baseline4 reconciles them: a cancelled order
  leaves its plan, an offline courier's plan keeps only the orders it holds, and after an
  undo the plan starts with the stop taken back.
- No order is planned for, or dispatched to, an offline courier, and an offline courier is
  no one's capacity when admission prices how booked the fleet is.
- The orders the core gives back (offline, undo) are placed again at once where they fit
  best, with no price threshold: they are already accepted. One no plan takes in time goes
  after the plan, of a courier not offline, that ends first.
- Binding late reads the place and ready time of the plan's first stop, which may be the
  second restaurant.

Its state is planner3's (`plans`, `replanned_at` in `state.plan`), so a stage-3 export's
plan state is its own: on a day of one-restaurant orders with no one offline it answers as
planner3 does. `tools/test_planner4.py` checks each stage-4 rule on hand-built states,
most against planner4 without that rule, which must answer otherwise.

Measured on stage-4 days of the shipped simulator (`make_day(stage=4)`), in-process
(`tools/ibench.py --audit`), with its audit on every day. The score is the share of the way
from baseline4's value to the day's ceiling (every order on time), in percent, clipped at 0.
Development seeds 43000-43019, 20 days a size:

| days | planner4 mean | lowest | days not above baseline4 | planner3 mean | planner3 days not above |
|---|---|---|---|---|---|
| 150x10 | 15.1 | 0.0 | 1 | 7.4 | 6 |
| 300x10 | 10.0 | 0.0 | 1 | 5.7 | 3 |
| 300x20 | 13.5 | 0.5 | 0 | 5.9 | 3 |
| 600x15 | 12.2 | 6.8 | 0 | 6.5 | 2 |
| 1500x40 | 17.7 | 13.8 | 0 | 7.5 | 0 |
| 3000x120 | 24.8 | 17.4 | 0 | 9.4 | 0 |
| 5000x200 (300 restaurants) | 27.2 | 24.9 | 0 | 10.8 | 0 |

What was tried on the same seeds (150x10, 300x10, 600x15 and 1500x40, 80 days), the mean
change in score against the kept version, and the days up/down:

| change | 150x10 | 300x10 | 600x15 | 1500x40 | all |
|---|---|---|---|---|---|
| SHARE 0.10 | +0.13 | −0.33 | −0.20 | +0.28 | −0.03 (15 up, 23 down) |
| SHARE 0.40 | +1.52 | +1.19 | −0.06 | −0.25 | +0.60 (43 up, 29 down) |
| SHARE 0.55 | −1.19 | +0.98 | +0.04 | +0.46 | +0.07 (44 up, 32 down) |
| PRICE 4 | +0.50 | +0.51 | −1.19 | −3.40 | −0.89 |
| PRICE 12 | −2.92 | −1.85 | −1.02 | −1.95 | −1.94 |
| PRICE 16 | −5.97 | −2.44 | −2.61 | −3.60 | −3.66 |
| booked to the power 1, not 3 | −6.01 | −1.14 | −0.57 | −1.65 | −2.34 |
| bind a pickup up to 120 s before the food is ready | −0.11 | +0.13 | −0.73 | −0.17 | −0.22 |
| bind up to 300 s before | −0.54 | −0.37 | −0.53 | +0.14 | −0.33 |
| bind up to 600 s before | −0.62 | −0.30 | −0.81 | −0.75 | −0.62 |

SHARE 0.40 and 0.55 change sign from one size to the next, and from each other: seed noise,
so SHARE stays 0.25. On the five-seed screen, dispatching every planned order the courier
has room for at once scored 0.4 against 15.4, and never binding late 1.2: a courier sent
early waits at the restaurant, and is no longer free for an order that fits it better.

Where the fleet is short, a refusal almost never leaves a courier unused (150x10, 300x10
and 600x15, five days each: 31 of 2,905 refusals). The value lost is in refusals and late
deliveries, not in idle couriers.

The hold-out seeds were played once, on the version above (49000-49009, five days at
5000x200; the heavy mix is `tools/ibench.py --mix heavy`):

| days (hold-out seeds) | mean score | lowest day | days not above baseline4 |
|---|---|---|---|
| 150x10, 10 days | 14.9 | 0.0 | 1 (49002) |
| 300x10, 10 days | 13.4 | 2.8 | 0 |
| 300x20, 10 days | 17.6 | 9.1 | 0 |
| 600x15, 10 days | 12.1 | 0.0 | 1 (49002) |
| 1500x40, 10 days | 17.1 | 8.6 | 0 |
| 3000x120, 10 days | 24.6 | 18.4 | 0 |
| 5000x200 (300 restaurants), 5 days | 25.3 | 23.7 | 0 |
| 300x20 heavy mix, 5 days | 12.0 | 3.1 | 0 |
| 1500x40 heavy mix, 5 days | 12.0 | 9.9 | 0 |

The days lost are lost to cancellations. A customer can cancel only while the order is
`placed`, and planner4 keeps an accepted order placed until a courier is about to need it,
where baseline4 dispatches it as soon as it is within 1,800 s of `ready_at`. So more of
planner4's orders are cancelled: 38 against 16 on the ten 150x10 days, 330 against 193 on
the ten 1500x40 days. On 49002 at 150x10 planner4 is 1,689 below baseline4 with three orders
cancelled against none; at 600x15 it is 14,455 below, with 11 cancelled against 8 and 26
fewer orders accepted. Sending couriers earlier did not win this back (the rows above for
binding up to 120, 300 and 600 s before the food is ready).

At 5000/200/300, as a container (`--cpus 2`, two sim days played over HTTP with
`tools/bench.py`), the longest request took 203 ms and the container used 48 MiB; each day's
value equalled the in-process one.
