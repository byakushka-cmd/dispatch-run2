"""Durable storage: a snapshot plus an append-only journal of commits.

Every request that changes state, or whose response must be replayed for its idempotency key,
appends one JSON line to the journal and fsyncs it before the response is sent (spec §2: every
response sent stays true after a restart without shutdown). A torn last line, written when the
process was killed mid-append, belongs to a response that was never sent and is dropped.

A snapshot replaces the journal on reset, import and start-up. Snapshots carry a generation
number and journal lines carry the generation they extend, so a crash between writing a new
snapshot and emptying the journal never replays stale lines on top of it.
"""
from __future__ import annotations

import json
import os
import pathlib

from .model import Courier, Order, PLACED, State

SNAPSHOT = "snapshot.json"
JOURNAL = "journal.jsonl"


def _fsync_dir(path: pathlib.Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class Store:
    """Owns the data directory. Not thread-safe: the service calls it under its lock."""

    def __init__(self, folder: str | os.PathLike):
        self.folder = pathlib.Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.generation = 0
        self._journal = None

    # -- loading ----------------------------------------------------------------
    def load(self) -> tuple[State, dict]:
        """The state and stored responses on disk, then compacted into a fresh snapshot."""
        state, responses = State(), {}
        snap = self.folder / SNAPSHOT
        if snap.is_file():
            doc = json.loads(snap.read_text(encoding="utf-8"))
            self.generation = doc["generation"]
            state = State.from_dict(doc["state"])
            responses = doc["responses"]
        journal = self.folder / JOURNAL
        if journal.is_file():
            with journal.open("rb") as handle:
                for raw in handle:
                    if not raw.endswith(b"\n"):
                        break                       # torn write: never acknowledged
                    try:
                        record = json.loads(raw)
                    except ValueError:
                        break
                    if record.get("g") != self.generation:
                        continue                    # belongs to an older snapshot
                    apply_record(state, responses, record)
        self.snapshot(state, responses)
        return state, responses

    # -- writing ----------------------------------------------------------------
    def snapshot(self, state: State, responses: dict) -> None:
        """Atomically replace everything on disk with this state; empty the journal."""
        self.generation += 1
        doc = {"generation": self.generation, "state": state.to_dict(), "responses": responses}
        tmp = self.folder / (SNAPSHOT + ".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(doc, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.folder / SNAPSHOT)
        _fsync_dir(self.folder)
        if self._journal is not None:
            self._journal.close()
        self._journal = open(self.folder / JOURNAL, "wb")  # pylint: disable=consider-using-with
        os.fsync(self._journal.fileno())

    def commit(self, record: dict) -> None:
        """Durably append one commit before its response is sent."""
        record["g"] = self.generation
        line = json.dumps(record, separators=(",", ":")).encode("utf-8") + b"\n"
        self._journal.write(line)
        self._journal.flush()
        os.fsync(self._journal.fileno())


def apply_record(state: State, responses: dict, record: dict) -> None:
    """Replay one journal commit onto `state` and `responses`."""
    for raw in record.get("orders", ()):
        order = Order(**raw)
        if order.order_id not in state.orders:
            state.add_order(order)
        else:
            state.orders[order.order_id] = order
        if order.status == PLACED:
            state.requeue(order.order_id)
        else:
            state.waiting.pop(order.order_id, None)
    for raw in record.get("couriers", ()):
        state.couriers[raw["courier_id"]] = Courier(**raw)
    for order_id in record.get("unledger", ()):      # stage 4: a delivery undone
        state.remove_ledger(order_id)
    for entry in record.get("ledger", ()):
        state.add_ledger(entry)
    if "at" in record:
        state.at = record["at"]
    if "next_order" in record:
        state.next_order = record["next_order"]
    if "plan" in record:
        state.plan = record["plan"]
    if "response" in record:
        scope, key, stored = record["response"]
        responses.setdefault(scope, {})[key] = stored
