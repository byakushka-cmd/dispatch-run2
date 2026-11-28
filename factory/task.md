You are three autonomous peer seats. There is no lead. Coordinate only through
the peer protocol in your mandates, using direct @handle messages in this room.

Workspace root: /Users/annblinder/Projects/band
Kickoff package (read-only, never modify): /Users/annblinder/Projects/band/tlv-buildathon-2026
Participant guide: /Users/annblinder/Projects/band/tlv-buildathon-2026/docs/participant-guide.md
Track: dispatch
Specs: /Users/annblinder/Projects/band/tlv-buildathon-2026/challenges/dispatch/spec/stage-1.md to stage-4.md
Result repository: /Users/annblinder/Projects/band/band-work/result
Check outputs: /Users/annblinder/Projects/band/band-work/checks/<unique-name>
Harness: run from the kickoff folder with /Users/annblinder/Projects/band/.venv/bin/python -m harness

Task: build stages 1 to 4 in order, as far as you can complete them reliably.
- Each stage is a complete folder stage-N/ with source, Dockerfile and RUN.md.
  stage-N starts as a copy of the closed stage-(N-1); delete any copied .git.
- Open a stage's spec only after the previous stage is closed. Never change a
  closed stage folder.
- Build to the specification, not to the shipped tests. Before closing a stage,
  verify every requirement in its spec, including those no shipped check covers.
- Aim to beat the spec's starting policy on the spec's own value measure, across
  days of different sizes. Never tune to shipped data.
- The product is judged by the product rows of the Rubric in the participant guide
  ("Dispatch score" and "App"), not by tests alone. Those are the evaluation criteria:
  plan, review and close each stage against the ones that apply to it.
- Product discovery: restricted mode. Use only this task, the kickoff package and
  your general knowledge. Do not research other products or their documentation.
- Work only in the stage folders. The human prepares the repository-root files
  (README.md, FACTORY.md, mandates/, room.json, usage.json) after the run.
- Run one harness check at a time. Run each stage's final check with --mode isolated.
- Save wall-clock time: keep every seat busy within the current stage and run
  independent work in parallel, for example reviewing while a check runs. Avoid
  repeating work another seat has already verified.

This message is the only human input. Do not ask the human anything or wait for
a reply. Resolve questions among yourselves; record genuine blockers.

Close each stage with a report in the room: stage reached, committed revisions,
check results and failures, review findings and the fixes they caused, elapsed time,
known limitations. Token usage is measured outside the room after the run: do not
run harness usage.
