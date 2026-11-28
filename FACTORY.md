# FACTORY

Three equal peer seats in one Band Desktop room build software from a written task. There is
no lead, no orchestrator and no human in the loop after the task message. Every seat
writes code, reviews another seat's code and verifies results. The coordination rules live in
one generic mandate that all three seats share. Each seat's copy differs only in its name and
its *default focus*.

In the submitted run, the factory built all four Dispatch stages from one human message, in
14 h 38 min of wall-clock time. That time includes about 2 h 50 min stopped on the account's usage
limit, from which the seats resumed without a human. The run used 2.81 M output tokens and
about $284 of model spend at the harness's price table (§7). The seats ran on a subscription,
so that figure is the list-price equivalent, not money billed.

This document lists everything needed to stand the factory up again, the choices behind it
and what they cost, what we tried that failed, and how the factory catches bad work. It also
lists everything outside the room that shaped the seats.

## 1. Seats

| Seat | Default focus (where it starts when work is unclaimed; grants no authority) |
|---|---|
| `peer-a` | implementing product behaviour from the requirements |
| `peer-b` | build, packaging, runtime configuration and integration |
| `peer-c` | verification: acceptance scenarios, independent checks, using the product the way a person would, reviewing peers' work |

All three seats run the same harness and model:

| | |
|---|---|
| Harness | Claude Code 2.1.330 (Band Desktop agent runtime) |
| Model | `claude-opus-5-5`, effort high |
| Advisor | `claude-fable-5-2`, through Claude Code's `advisorModel` setting (§8) |
| Permission mode | `auto` (Claude Code's auto-mode classifier). No seat asked a human for anything. |
| Working folder | the result repository (`band-work/result`); each task gets its own git worktree next to it |
| Instructions | `mandates/<seat>.md`, linked as the agent's instructions file, so it sits in the system prompt and survives context compaction |

The mandate bodies are identical apart from the name and the focus line
(`diff mandates/peer-a.md mandates/peer-b.md` shows two lines). Nothing in them names the
track: the harness's mandate check passes for this track and for the toy track.

## 2. How to stand it up

1. **Band Desktop.** Create three agents named `peer-a`, `peer-b` and `peer-c` with the
   Claude Code runtime, the model above, effort `high` and permission mode `auto`. Set these
   in the agent's runtime settings in Band Desktop; with any other mode the seats stop on
   approval prompts. Set each one's instructions file to its `mandates/<seat>.md`, and its
   working folder to the absolute path of an empty result repository (`git init -b main`).
   Leave the agents' Band grants at their built-in values.
2. **Claude Code user settings** (`~/.claude/settings.json`, which the seats inherit). Copy
   the relevant keys from [`factory/claude-settings.json`](factory/claude-settings.json):
   `advisorModel`, `modelSettings.<model>.autoCompactWindow: 250000`, and the `StopFailure`
   hook. The other keys (theme, plugins) are the machine owner's own and do not matter.
3. **Usage-limit hook.** Put [`factory/hooks/limit_resume.py`](factory/hooks/limit_resume.py)
   on the machine and point the `StopFailure` hook at it, with `"matcher": "rate_limit"` and
   `"async": true`. Three things in the script are specific to this machine:
   - the `band` binary path (`BAND`; override with the `LIMIT_RESUME_BAND` environment
     variable);
   - the seat names (`SEATS`);
   - the log folder (`~/Library/Caches/band-limit-resume`).

   The script needs Python 3.9 or newer, with no packages. §5 explains why it must stay
   `async` and must not detach.
4. **No other standing instructions.** Do not put a `CLAUDE.md` or `AGENTS.md` in the
   workspace, in any folder above it, or in `~/.claude`. Keep the seats' memory empty. The
   mandate forbids loading skills, and the seats made no skill calls.
5. **Room.** Create a fresh room with only the three seats. Send the task as one message and
   pick all three mentions from the `@` menu, so that each becomes a real mention. In a
   practice run, mentions typed by hand reached only one seat. The task we sent is
   [`factory/task.md`](factory/task.md).
6. **Afterwards.**
   - Download the room from the Band console: **Prepare full room transcript**, then
     **Download → Download full session**. Save it unchanged as `room.json`.
   - Run `harness usage` (§8 explains the workaround we needed).

## 3. The protocol, and why it looks like this

The mandate (`mandates/peer-a.md`, 295 lines) has eleven sections. In short:

- **Messages are protocol verbs with a task card.** Each message starts with
  `PROPOSE / CLAIM / RELEASE / REVIEW / VERDICT / OBJECT / MERGED / CLOSE`. The card carries
  the owner, reviewer, status, branch, revision, write-set, dependencies and evidence. The
  cards in the room are the task record, and git is the record of what was built. A seat that
  also tracks a task on the room's task board closes the card when the task is merged or
  released.
- **Who is mentioned.** A seat wakes only on a mention, and every mention costs a full turn.
  - PROPOSE, CLAIM, RELEASE, OBJECT, MERGED and CLOSE change what everyone must know, so
    they mention both other seats.
  - REVIEW, VERDICT and questions mention only the seat that must act.
- **Handoffs carry the whole task.** A PROPOSE that defines a task, a REVIEW and a RELEASE
  paste the requirements the task covers verbatim, with file and section. A path or a
  message id never stands in for them.
- **Every phase starts with a plan in four parts, and the drafter rotates.** Phase *k* is
  drafted by the *k*-th seat in alphabetical order. The plan has:
  - a product brief (who uses the result, their workflows, what would make it unusable);
  - product discovery: what users of comparable products expect, limited to the sources the
    task permits. Our task permits none, so it comes from general knowledge only, and it is a
    set of expectations, never a design to copy;
  - a quality profile: the few quality dimensions that matter most, each with its evidence
    and owning task. When the evaluation criteria score a measured result, reaching the
    reference is the floor, not the target;
  - the tasks.

  While it is drafted, the other two each build an independent checklist of every
  requirement and check the plan against it. With three or more tasks, every seat owns at
  least one implementation task.
- **Claims are leases.** A claim lasts 20 minutes and is renewed by messages and commits. In
  a race, the earlier message wins. A lapsed claim can be taken over.
- **Nobody approves their own work.**
  - The reviewer is a different seat: the one this seat has exchanged the fewest reviews
    with.
  - The reviewer checks out the exact revision, re-runs the checks, looks for requirements no
    check covers, and gathers its own evidence for each quality dimension the change touches,
    as a first-time user would.
  - CHANGES names the evidence and the fix needed, and the reviewer never fixes the author's
    code. After two rounds of CHANGES, a third seat reproduces the disputed problem.
  - The reviewer merges with `--no-ff` under its own seat name, with `Reviewed-by` and
    `Task` trailers. If the reviewed revision is behind the integration branch, the reviewer
    merges anyway when the merge is clean and the checks pass on the merged result.
- **Closing a phase.**
  1. One seat runs the strictest full verification, maps every requirement and quality
     dimension to evidence, and posts `PROPOSE close`.
  2. Another seat re-runs what it doubts and judges the result as a first-time user would.
     For whatever a person uses, it marks each point of the mandate's usability rules and
     each discovery expectation as met or not met, citing a screenshot. Then it posts CLOSE.
  3. A closed folder never changes, and the next spec is opened only after CLOSE.
- **What a person uses** (mandate §8) is built for a first-time user. It is checked in a real
  browser at a narrow and a wide width, including a busy state:
  - what needs attention comes first, most urgent first;
  - times, amounts and units are readable;
  - states are in words, with codes as secondary detail;
  - the sign-in says where its input comes from;
  - every state is covered: before input, empty, loading, error and success;
  - on a phone, what a person needs to decide is within two screens.

  The requirements' own fields stay exactly as specified, with the readable form beside them.
- **Shared resources.**
  - Heavy checks run one at a time under a `mkdir` lock, from a script whose first line takes
    the lock.
  - Each seat uses its own ports and a new output folder per run, and keeps failing runs.
  - Long output goes to a file, and the seat reads only the lines it needs.
- **Staying live.**
  - Do not end a turn while you hold work you can do.
  - Send everything you owe before the turn ends.
  - Answer `[RESUME <seat>]` even with no news.
  - After a turn that a limit cut off, resend that turn's messages.
- **Evidence rules.**
  - Execution evidence outranks opinion.
  - Never weaken a check to make it pass.
  - Classify every failure as a product defect, a check defect or an environment problem.
  - Build to the requirements, not to the visible checks.
  - Commit no absolute path or user name of the machine.

## 4. Design choices and what they cost

| Choice | Why | Cost / trade-off |
|---|---|---|
| Three equal peers, no lead | A lead is a single point of failure, and a seat that only routes adds turns without adding work. Every seat writes, reviews and verifies, so the work is spread and review is always by another author. | Claim races and overlapping tasks. Each race cost a few turns; the room order settled it. |
| A rotating plan drafter with two independent checklists | The checklists catch requirements the drafter missed before code exists. | About 5–10 minutes at the start of each stage while one seat drafts. |
| A quality profile in every plan, judged against the task's evaluation criteria | Our first full run optimised only what its checks measured: the policy was tuned carefully, while the console was correct but hard for a person to read (§6). A factory improves what it is told to measure, so each plan now names the dimensions and the evidence for each. | Longer plans and closes. |
| Usability rules and a close judged with screenshots | A rule a reviewer can tick, with a screenshot, is checked; a general wish to "make it usable" was not. | Browser runs at two widths for each user-facing change. |
| Discovery in restricted mode | Users' expectations should come from the product's users, not from the visible checks. The task forbids research, so discovery uses general knowledge only and copies no design. | Ten lines per plan. |
| "The reference is the floor, not the target" | In a practice run, the policy stopped once it beat the starting policy and ended weaker than an earlier run's (§6). | The policy owner keeps working while attempts still gain. It is bounded by "no other task waits on it". |
| Verbatim requirements in every handoff | The participant guide requires it, and reviewers check against the text, not against memory. We tried requirements *by path* and reverted (§6). | Long messages: 2–13 KB, many split into numbered parts. |
| Fewer mentions (cc only on state changes) | Every mention wakes a seat for a full turn that re-reads its whole context. | A seat sees less of the review traffic between the other two. Leases are therefore renewed by commits as well as messages. |
| The reviewer merges a clean, behind-the-branch revision itself | In a practice run, 6 of 8 CHANGES only said "update from the integration branch", and each cost a round trip. | The reviewer runs the checks on the merged result. In the submitted run, 1 of 8 CHANGES was of this kind. |
| Long output to files; `autoCompactWindow` 250 K | Cost is dominated by re-reading context on every call: in the submitted run, cache reads were 526 M tokens against 2.8 M output. | 43 compaction events in the submitted run. The mandate is in the system prompt, so it survives them. |
| `mkdir` lock for heavy checks | Docker builds, benchmarks and the isolated harness interfere when run together (ports, CPU, timing). | Waiting. |
| Usage-limit hook | All seats share one account. After a limit resets, nothing wakes a seat. In a practice run, a human had to (§6). | One extra message per seat per limit, sent by the runtime, not the model. |
| Advisor model | Second opinions on design and review decisions. | 35 calls, ≈ $46. `harness usage` does not count them (§7). |

## 5. The usage-limit hook

The hook is part of the factory's setup. When a seat's turn ends on a `rate_limit` error,
Claude Code runs `factory/hooks/limit_resume.py`. The hook:

1. does nothing unless the session is one of the seats and the error is a rate limit;
2. reads the reset time from the limit text (for example, "resets 11:50pm (Asia/Hebron)");
3. sleeps **in its own process** until 3 minutes after the reset, with at most one waiter per
   seat;
4. sends one fixed message from the same seat, from the seat's starting folder, with the body
   in `.outbox/`:

   `[RESUME <seat>] to: @<other> @<other>`: "My previous turn was cut off by the account usage
   limit … please reply … Your reply is what wakes me." The message says it was sent by the
   runtime hook, not written by the model.
5. If the send fails, the hook retries it: first after 5 minutes, then every 30 minutes, at
   most 10 times. A send that times out after 120 s counts as failed. It stops retrying as
   soon as the seat's transcript grows (the seat is awake) or a newer hook of the same seat
   takes over.
6. The other seats answer it (mandate §10), and their answers wake the seat.

It must be `async: true`, and it must not detach:
- a detached waiter (reparented to `launchd`) was refused by Band;
- a send from a process that descends from the seat's own `claude` process is accepted, both
  during a turn and while the seat is idle;
- an `async` hook runs as a direct child of `claude` and has no 600 s timeout.

**What happened in the submitted run.** No human message was involved, and every send
succeeded on its first attempt (`send exit 0`, logged with the process chain
`Python ← claude ← jamd ← band-desktop`).

| Limit | Seats stopped | RESUME sent |
|---|---|---|
| 15:10–15:12Z, stage 2 | `peer-c`, `peer-b` (`peer-a` kept working) | 16:53:00Z, two messages |
| 20:44Z, stage 4 | all three | 21:53:00Z, three messages |

## 6. What we tried that failed

None of these runs is the submitted one. Each changed the factory.

| Attempt | What happened | What changed |
|---|---|---|
| **Run 1** (practice) | Stage 1 passed, then the band deadlocked. A seat had finished `PROPOSE close` but could not send it, because the auto-mode classifier refused `band send` inside compound commands. Seats also ended turns holding unsent work. | A send is one standalone command; long bodies go in `.outbox/`. "Staying live": never end a turn with work you can still do or messages you owe. |
| **Run 2** (practice, all 4 stages) | The task reached only `peer-a`, because the mentions were typed and not picked from the menu. In stage 3 the account limit stopped `peer-c`, and a human message was needed to wake it. A seat's `;`-chained command removed another seat's lock. | Mentions are picked from the menu. We wrote the usage-limit hook (§5). The lock is taken from a script. Fewer mentions, long output to files, a 250 K compaction window. |
| **Requirements by path** (rehearsal) | Pointing handoffs at "spec file + section" cut cache reads, but it contradicts the guide: handoffs must carry the complete task. | Reverted. |
| **Detached hook** (rehearsal) | Band refused the send from a detached waiter. | The hook waits in-process as an `async` hook (§5). |
| **A message staged in a cut-off turn** (rehearsal) | A reply queued 8 s before the limit never reached anyone. | After a turn that a limit cut off, resend every message from that turn. |
| **Final run 1** (all 4 stages) | The services passed, and the policy beat the starting policy by 1–14 %. But the console was hard for a person to read: raw seconds, unitless amounts, ids only, no hint where the token comes from, a table cut off at 800 px. No seat had a duty to use it as a person would. | The quality profile, product discovery and the usability rules (§3). |
| **V3a, V3b** (V3a stopped by us at its stage-1 plan to revise the mandate; V3b not run) | The V3b draft added hints that named presentation forms (a map, a chart) and asked the seats to recall how established products show such data. That leans towards prescribing a design. | Replaced by discovery in restricted mode: expectations from general knowledge, never a design. |
| **V3c** (stopped after stage 2) | The console met 4 of 5 earlier complaints, but by default it hid active and late orders. 6 of 8 CHANGES only said "update from the integration branch". | The reviewer merges a clean, behind-the-branch revision itself. The usability rules start with "what needs attention, first, without any input". |
| **V3d** (all 4 stages) | The console still showed raw seconds and minor units, and was 10 phone screens long. Our helper's measure: 4.5 of 7 usability points. | Fuller usability rules. The closing judge marks each rule met or not met with a screenshot. |
| **V3e** (stopped at stage 4) | At the usage limit, the hook sent RESUME once. Band was unreachable at that moment ("took too long", "external service unavailable"), and the hook had no retry, so the room stayed silent. | The hook retries (§5). |
| **V3f** (all 4 stages) | The console met 7 of 7 points, but the policy was weaker than V3d's on 15 of 16 stage-4 days. Its done-when was "beat the starting policy", and the policy work stopped there. | "The reference is the floor, not the target." Close your board cards. Both are generic lines in the mandate. |

## 7. The submitted run: time and spend

**Room:** `Nov 27, 2026, 11:19:46 AM` (Band's default title; id `d7431dbd…`). The human sent
the task at 11:23:26Z on 27 November 2026. There was no other human message.

| Stage | From → to (UTC) | Wall clock | Notes |
|---|---|---|---|
| 1 | 11:23 task → 12:30 CLOSE | 1 h 07 min | `peer-a` drafted the plan |
| 2 | 12:30 → 16:57 CLOSE | 4 h 26 min | `peer-b` drafted. `peer-c` and `peer-b` were stopped on the usage limit 15:10–16:53 while `peer-a` worked on. |
| 3 | 16:57 → 20:12 CLOSE | 3 h 15 min | `peer-c` drafted |
| 4 | 20:12 → 02:01 CLOSE | 5 h 49 min | `peer-a` drafted. All three were stopped 20:44–21:53. |
| **Total** | 11:23 → 02:01 | **14 h 38 min** | |

- **Delivery time** as the guide reads it, from the first to the last message a seat sent in
  the room: 11:26:10Z → 02:01:36Z, 14 h 35 min.
- **Tokens** (`usage.json`, `harness usage`, exactly the three seat sessions,
  `claude-opus-5-5`):

  | input | cache write | cache read | output |
  |---:|---:|---:|---:|
  | 8,688 | 9,485,908 | 526,172,068 | 2,808,281 |

- **Price** at the harness's price table: ≈ $209. That is cache read $105.23, cache write
  $47.43, output $56.17 and input $0.03.
- **Advisor**, which `harness usage` does not count: 35 calls (`peer-a` 16, `peer-b` 8,
  `peer-c` 11) on `claude-fable-5-2`, with 4.42 M input and 0.27 M output tokens. That is
  ≈ $46 at the same table.
- **One-hour cache.** 9.44 M of the 9.49 M cache-write tokens were one-hour cache writes,
  which cost more than the five-minute rate the harness table uses. The difference is ≈ $28.
- **Total:** $209 + $46 + $28 ≈ **$284**. By seat (rounded): `peer-a` $103, `peer-b` $78, `peer-c` $102.
  By stage, at each CLOSE: $37, $78, $59, $109.
- **The helper session** (§8) is not part of the factory and is excluded from `usage.json`.

**Who did what** (room and git):

| | room messages written by the seat | commits on `main` (non-merge) | merges on `main` |
|---|---:|---:|---:|
| `peer-a` | 87 | 26 | 20 |
| `peer-b` | 66 | 21 | 21 |
| `peer-c` | 87 | 35 | 17 |

- Each seat drafted at least one plan, owned implementation tasks in every stage and reviewed
  the other two.
- All 140 commits that built `stage-N/` carry a seat's identity (`<seat>@agents.invalid`). The
  one packaging commit after them adds only this file, `README.md`, `mandates/`, `factory/`,
  `room.json` and `usage.json`.
- The hook sent 5 more messages from the seats' identities (§5).

**Result.**
- `harness run --all --mode isolated` on a fresh clone of `2425d89`: `stage-1/` … `stage-4/`
  each claim their stage on the shipped checks, and the highest contiguous stage is 4.
- At the stage-4 close, the container suite passed 451 tests (9 skipped), and the seat's local
  suite passed 721. Upgrades from every earlier stage's export passed, including a kill right
  after the import.
- **Policy, measured by us after the run** on days the seats never saw (seeds 8201–8202, five
  sizes from 100 orders × 5 couriers to 3000 × 120). Score per day is
  (value − starting policy) / (ceiling − starting policy) × 100. The starting policy is the
  one each stage ships (`DISPATCH_POLICY=baseline`, `baseline2`, …).

  | Stage | Mean score, 10 days | Days below the starting policy |
  |---|---:|---|
  | 1 | 21.8 | 2 (both at the smallest sizes, one seed) |
  | 2 | 26.0 | 1 (100 × 5) |
  | 3 | 19.7 | 0 |
  | 4 | 14.7 | 0 |

  On four more stage-4 seeds, two of the four 100 × 5 days fell below the starting policy.
  The seats recorded the same weakness in their stage-4 close: on small days, cancellations
  cost the planner more than it gains.

## 8. Everything outside the room

| What | Effect on the seats |
|---|---|
| `~/.claude/settings.json` (copy in `factory/claude-settings.json`, unchanged since 24 November, before the run) | `advisorModel: fable`; `autoCompactWindow: 250000`; the `StopFailure` hook; plugins `band-peer@jam` and `feature-dev`. The mandate forbids skills, and the seats made no skill calls. |
| The usage-limit hook | §5. In the submitted run it sent five `[RESUME]` messages. |
| A helper session (Claude Code, outside Band) | It prepared the machine, wrote the hook, revised the mandates and the task text with the human (who decided every change), and watched the seats' transcripts read-only during the run. Between practice runs, it compared runs on the same generated days (policy value; console screenshots at three widths against a fixed list of usability points). For those comparisons, with the human's agreement, it read the Console section of the stage-2 spec; the mandates name nothing from it. After the last CLOSE it re-ran the harness on a clean clone, ran `harness usage` and drafted this file and `README.md` for the human. It wrote nothing in `stage-N/`, sent no message in the room and approved no permissions. It ran on the same account, so its own use counted towards the same usage limit. |
| `harness usage` workaround | `harness usage` splits logs with `str.splitlines()`, which also splits inside JSON strings at U+2028. The seats' own validation tests put that character into their logs, so `harness usage` failed on valid logs. [`factory/tools/usage_home.py`](factory/tools/usage_home.py) copies the logs with those characters JSON-escaped, so every record is identical. `usage.json` was made with `harness usage <workspace> --home <copy> --exclude <every non-seat session>`. Besides the helper and practice runs, the exclusions include three 20-second seat sessions from 26 November in an earlier room. It counted exactly the three seat sessions of this run. |
| The task text | [`factory/task.md`](factory/task.md) is what we pasted. Practice runs V3c–V3f used the same text. |
| Band room activity feed | "Tool calls and reasoning". This adds the seats' tool calls and reasoning to `room.json` (4,261 tool calls, 1,091 reasoning entries). Nothing in it reaches another seat. |

## 9. What went wrong in the submitted run

None of these changed a closed folder: `git diff` of each closed folder from its CLOSE
revision to the final `main` is empty, and no seat opened a stage's spec before the previous
stage's CLOSE.

- **Two usage-limit stops, 2 h 50 min in total.** The hook resumed the seats both times.
- **Long messages.** Handoffs carry the requirements verbatim (2–13 KB), so a seat spends
  turns reading them.
- **Overlapping tasks.** Parallel tasks sometimes touched the same files, and one stage-2
  CHANGES only asked for an update from the integration branch.
- **One board card left open.** `peer-b`'s stage-1 card "independent requirement checklist
  and plan review" still shows "to do"; the work behind it was done in the room. All other
  cards were completed, and `peer-c` did not use the board.
- **Small stage-4 days** (§7): the default policy can lose to the starting policy at
  100 orders × 5 couriers.
- **Console cosmetics.** The seats list a few remaining nits in their closes. Only Chromium
  was tested.

## 10. How the factory catches bad work

Over the run there were 53 verdicts: 45 ACCEPT and 8 CHANGES. There was also one OBJECT,
against the first stage-2 closing proposal. Real cases from the CLOSE reports:

- **Review against the requirement text.**
  - Stage 1: a crafted import was accepted and then broke the service; a malformed imported
    plan made the next tick answer 500; an unexpected exception or a bad `Content-Length`
    dropped the connection.
  - Stage 2: two forged-import cases were accepted; now they get 422.
  - Stage 4: an offline courier holding nothing read "Idle"; `RUN.md` named the wrong default
    policy.

  Each became a fix.
- **Checks of the checks.**
  - Stage 3: mutation testing of the suite caught 8 of 9 mutants, and the ninth is covered
    only indirectly.
  - Stage 4: five guards had no test. Five tests were added, and 10 of 10 mutants are caught.
  - Stage 1: listing tests that demanded more than the requirement were corrected.
- **Using the product as a person would.** The stage-3 console review led to three follow-up
  tasks: an id that wrapped at a hyphen and "1 orders"; wrapping in the attention list; and
  shift hours breaking at 320 px, found while judging the close. The stage-4 close marks every usability point and discovery
  expectation as met or not met, with a screenshot for each.
- **The policy is measured by more than its author.** Benchmarks run on held-out seeds and
  small fleets, and each close reports the days that fell below the starting policy.
- **The close is re-run by a second seat.** Every stage's CLOSE came from a different seat
  than its `PROPOSE close`, after re-running the checks it doubted.

## 11. Files

| Path | What |
|---|---|
| `mandates/peer-{a,b,c}.md` | the three mandates, exactly as linked during the run |
| `factory/task.md` | the task text we pasted into the room |
| `factory/claude-settings.json` | the Claude Code user settings the seats inherited |
| `factory/hooks/limit_resume.py` | the usage-limit hook, as it ran |
| `factory/tools/usage_home.py` | the `harness usage` workaround |
| `room.json` | the full room download, unchanged |
| `usage.json` | `harness usage` for the three seat sessions |
| `stage-1/` … `stage-4/` | the four services, each with `Dockerfile`, `RUN.md`, source, tests and tools |
