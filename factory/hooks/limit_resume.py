#!/usr/bin/env python3
"""Claude Code StopFailure hook: resume a Band seat after an account usage limit.

When a seat's turn ends on a usage limit, the model cannot run, and after the reset nothing
wakes the seat (a seat wakes only on a message addressed to it). This hook does not think and
makes no decision about the work. It:

1. reads the reset time from the limit text Claude Code printed;
2. sleeps in its own process until the reset (plus a margin);
3. sends one room message as the same seat, mentioning the other seats, asking each of them
   to reply. Their replies wake the seat.
4. if the send fails (Band unreachable, a timeout), retries it: first after 5 minutes, then
   every 30 minutes, at most 10 times. It stops retrying as soon as the seat's transcript
   grows (the seat is awake again) or a newer hook of the same seat takes over.

It must be configured with "async": true, so it runs in the background without blocking the
seat and without a timeout. It never detaches: Band accepts a seat's message only from a
process that descends from that seat's own runtime, and a detached process is refused.
At most one waiting hook per seat runs at a time. Runs only inside a Band seat (JAM_SESSION set);
in any other Claude Code session it exits without doing anything.

Usage:
  limit_resume.py                 hook mode: reads the hook JSON on stdin
  limit_resume.py --dry-run       hook mode, but prints the plan and sends nothing
  limit_resume.py --self-test-inline <room-id> [delay-s]
                                  sends after delay-s (default 20) from this very process
  limit_resume.py --self-test <room-id>
                                  run inside a seat: fakes a limit that resets within a minute
                                  and goes through the real hook path, including the send
"""
import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SEATS = ("peer-a", "peer-b", "peer-c")
FALLBACK = timedelta(minutes=60)
STATE = Path(os.environ.get("LIMIT_RESUME_STATE",
                            Path.home() / "Library" / "Caches" / "band-limit-resume"))
BAND = os.environ.get("LIMIT_RESUME_BAND", "/Users/annblinder/.local/bin/band")  # tests only
PROJECTS = Path(os.environ.get("LIMIT_RESUME_PROJECTS",
                               Path.home() / ".claude" / "projects"))  # tests only
MARGIN = timedelta(seconds=float(os.environ.get("LIMIT_RESUME_MARGIN_S", 180)))
RETRIES = int(os.environ.get("LIMIT_RESUME_RETRIES", 10))
RETRY_FIRST = timedelta(seconds=float(os.environ.get("LIMIT_RESUME_RETRY_FIRST_S", 300)))
RETRY_EVERY = timedelta(seconds=float(os.environ.get("LIMIT_RESUME_RETRY_EVERY_S", 1800)))
SEND_TIMEOUT = float(os.environ.get("LIMIT_RESUME_SEND_TIMEOUT_S", 120))
POLL_S = float(os.environ.get("LIMIT_RESUME_POLL_S", 60))  # tests only
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def log(seat, line):
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / f"{seat}.log", "a") as f:
        f.write(f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} {line}\n")


def reset_time(text, now):
    """Parse 'resets 1:10pm (Asia/Hebron)' or 'resets Nov 28, 9am (Asia/Hebron)'."""
    m = re.search(r"resets\s+(?:([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(?:at\s+)?)?"
                  r"(\d{1,2})(?::(\d{2}))?\s*([ap]m)\s*\(([^)]+)\)", text or "", re.I)
    if not m:
        return None
    mon, day, hour, minute, ampm, tzname = m.groups()
    try:
        tz = ZoneInfo(tzname.strip())
    except Exception:
        return None
    hour = int(hour) % 12 + (12 if ampm.lower() == "pm" else 0)
    local_now = now.astimezone(tz)
    if mon and mon.lower()[:3] in MONTHS:
        t = local_now.replace(month=MONTHS[mon.lower()[:3]], day=int(day), hour=hour,
                              minute=int(minute or 0), second=0, microsecond=0)
        if t < local_now - timedelta(days=180):
            t = t.replace(year=t.year + 1)
    else:
        t = local_now.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0)
        if t <= local_now:
            t += timedelta(days=1)
    return t.astimezone(timezone.utc)


def transcript_facts(path):
    """The room of the interrupted turn and the seats' owner handle, from the transcript."""
    text = Path(path).read_text(errors="replace") if path and Path(path).exists() else ""
    rooms = re.findall(r"Room: ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", text)
    owners = re.findall(r"@([A-Za-z0-9_.-]+)/peer-[a-z]\b", text) or \
        re.findall(r"From: ([A-Za-z0-9_.-]+)/peer-[a-z]\b", text)
    return (rooms[-1] if rooms else None), (owners[-1] if owners else None)


def start_cwd(path):
    """The seat's starting working directory: the first `cwd` its transcript records."""
    try:
        with open(path) as f:
            for line in f:
                cwd = json.loads(line).get("cwd")
                if cwd:
                    return cwd
    except Exception:
        pass
    return None


def body(seat, owner, others, cut_at, test=False):
    to = " ".join(f"@{owner}/{s}" for s in others)
    note = ("This is a self-test of the limit hook, requested in the task message: no limit "
            "occurred. Answer it exactly as you would answer a real one.\n\n") if test else ""
    return note.join([
        f"[RESUME {seat}] to: {to}\n\n"
        f"My previous turn was cut off by the account usage limit at {cut_at:%H:%M}Z, and the "
        f"limit has now reset. I may have missed messages or left work unsent. Each of you, "
        f"please reply to this message: say what you are waiting on from me, or your current "
        f"state if nothing. Your reply is what wakes me, so please send it even if it carries "
        f"no news.\n\n",
        f"(Sent automatically by {seat}'s runtime limit hook, not written by the model.)\n"
    ])


def hook(dry_run, data=None, margin=MARGIN, test=False):
    seat = os.environ.get("JAM_SESSION", "")
    if seat not in SEATS:
        return 0
    if data is None:
        data = json.loads(sys.stdin.read() or "{}")
    if data.get("error") not in (None, "rate_limit"):
        return 0
    now = datetime.now(timezone.utc)
    text = " ".join(str(data.get(k) or "") for k in ("last_assistant_message", "error_details"))
    reset = reset_time(text, now)
    target = (reset + margin) if reset else (now + FALLBACK)
    room, owner = transcript_facts(data.get("transcript_path"))
    room = data.get("room") or room  # self-test names the room explicitly
    cwd = start_cwd(data.get("transcript_path")) or data.get("cwd")
    others = [s for s in SEATS if s != seat]
    plan = {"seat": seat, "room": room, "owner": owner, "others": others,
            "limit_text": text.strip()[:200], "reset": reset and reset.isoformat(),
            "wake_at": target.isoformat(), "cut_at": now.isoformat(), "test": test,
            "cwd": cwd}
    if dry_run:
        print(json.dumps(plan, indent=2))
        print("--- body ---")
        print(body(seat, owner or "<owner>", others, now, test))
        return 0
    if not room or not owner:
        log(seat, f"no room or owner in transcript; nothing scheduled: {plan}")
        return 0
    STATE.mkdir(parents=True, exist_ok=True)
    lock = STATE / f"{seat}.json"
    try:
        old = json.loads(lock.read_text())
        if old.get("pid") and _alive(old["pid"]) and old.get("room") == room:
            if old.get("phase") != "retry":
                log(seat, f"hook {old['pid']} already waiting until {old.get('wake_at')}; skip")
                return 0
            # The old hook only retries a resume for an earlier limit; this newer limit wins.
            log(seat, f"hook {old['pid']} is retrying an earlier resume; this hook takes over")
    except Exception:
        pass
    plan["pid"] = os.getpid()
    _write_lock(lock, plan)
    log(seat, f"waiting in pid {os.getpid()} (parent {os.getppid()}) until {plan['wake_at']} "
              f"room {room} (limit text: {plan['limit_text']!r})")
    while datetime.now(timezone.utc) < target:
        time.sleep(min(POLL_S, max(1, (target - datetime.now(timezone.utc)).total_seconds())))
        if not _owns(lock):
            log(seat, f"pid {os.getpid()}: another hook of this seat took over; exit")
            return 0
    deliver(plan, lock, data.get("transcript_path"))
    try:
        if _owns(lock):
            lock.unlink()
    except Exception:
        pass
    return 0


def _write_lock(lock, plan):
    """Replace the lock in one step, so a hook reading it never sees half a file."""
    tmp = lock.with_name(f"{lock.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(plan))
    os.replace(tmp, lock)


def _owns(lock):
    try:
        return json.loads(lock.read_text()).get("pid") == os.getpid()
    except Exception:
        return False


def _size(path):
    try:
        return os.path.getsize(path)
    except Exception:
        return -1


def deliver(plan, lock, transcript):
    """Send the resume message; after a failed send, retry up to RETRIES times.

    The first retry comes RETRY_FIRST after the failure, the rest RETRY_EVERY apart. Between
    attempts it checks every POLL_S seconds and stops when the seat's transcript has grown
    (something woke the seat, so a resume is no longer needed) or another hook of the same
    seat has taken the lock. Returns the last send's exit code, or None if it stopped early.
    """
    seat = plan["seat"]
    code = None
    for attempt in range(RETRIES + 1):
        if attempt:
            wait = RETRY_FIRST if attempt == 1 else RETRY_EVERY
            seen = _size(transcript)
            plan["phase"] = "retry"
            if _owns(lock):
                _write_lock(lock, plan)
            log(seat, f"send failed (exit {code}); retry {attempt} of {RETRIES} in "
                      f"{int(wait.total_seconds())} s")
            end = datetime.now(timezone.utc) + wait
            while datetime.now(timezone.utc) < end:
                time.sleep(min(POLL_S, max(1, (end - datetime.now(timezone.utc)).total_seconds())))
                if not _owns(lock):
                    log(seat, f"pid {os.getpid()}: another hook of this seat took over; "
                              f"no more retries")
                    return None
                if _size(transcript) != seen:
                    log(seat, "the seat's transcript grew, so the seat is awake; no more retries")
                    return None
        if not _owns(lock):
            log(seat, f"pid {os.getpid()}: another hook of this seat took over; not sending")
            return None
        code = send(plan)
        if code == 0:
            return 0
    log(seat, f"giving up: the send failed {RETRIES + 1} times (last exit {code})")
    return code


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def chain():
    """This process's ancestors as pid:name, up to launchd (names only, for diagnosis)."""
    pid, out = os.getpid(), []
    for _ in range(8):
        r = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True,
                           text=True).stdout.split(None, 1)
        if not r:
            break
        out.append(f"{pid}:{r[1].strip().split('/')[-1] if len(r) > 1 else '?'}")
        pid = int(r[0])
        if pid <= 1:
            out.append("1:launchd")
            break
    return " <- ".join(out)


def send(plan):
    seat, room, owner = plan["seat"], plan["room"], plan["owner"]
    name = f"{seat}-resume-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.md"
    text = body(seat, owner, plan["others"], datetime.fromisoformat(plan["cut_at"]),
                plan.get("test"))
    record = STATE / "outbox"
    record.mkdir(parents=True, exist_ok=True)
    (record / name).write_text(text)
    # Send the way the seat itself sends: from its starting directory, with the body in
    # .outbox/ and a relative path (Band derives scope from the directory, polices paths).
    home = plan.get("cwd")
    if home and Path(home).is_dir():
        (Path(home) / ".outbox").mkdir(exist_ok=True)
        (Path(home) / ".outbox" / name).write_text(text)
        run_cwd, rel = home, f".outbox/{name}"
    else:
        run_cwd, rel = record, name
    jam = sorted(k for k in os.environ if k.startswith("JAM_"))  # names only, never values
    log(seat, f"sending from {run_cwd} with --body-file {rel}; chain {chain()}; env names {jam}")
    try:
        r = subprocess.run([BAND, "--profile", "default", "--session", seat, "send", room,
                            "--body-file", rel], cwd=run_cwd, capture_output=True, text=True,
                           timeout=SEND_TIMEOUT)
    except subprocess.TimeoutExpired:
        log(seat, f"send timed out after {int(SEND_TIMEOUT)} s (pid {os.getpid()})")
        return 124
    except OSError as exc:
        log(seat, f"send could not start: {exc!r}")
        return 127
    log(seat, f"send exit {r.returncode} (pid {os.getpid()}, parent {os.getppid()}): "
              f"{r.stdout.strip()[:200]} {r.stderr.strip()[:300]}")
    return r.returncode


def self_test_inline(room, delay=20):
    """Like --self-test, but never detaches: sleeps `delay` seconds and sends from this process."""
    seat = os.environ.get("JAM_SESSION", "")
    if seat not in SEATS:
        print(f"not a seat session (JAM_SESSION={seat!r}); nothing done")
        return 1
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    own = glob.glob(str(PROJECTS / "*" / f"{sid}.jsonl")) if sid else []
    if not own:
        print("own transcript not found (CLAUDE_CODE_SESSION_ID); nothing done")
        return 1
    _, owner = transcript_facts(own[0])
    now = datetime.now(timezone.utc)
    plan = {"seat": seat, "room": room, "owner": owner,
            "others": [s for s in SEATS if s != seat], "cut_at": now.isoformat(),
            "test": True, "cwd": start_cwd(own[0])}
    log(seat, f"inline self-test: sending in {delay}s from pid {os.getpid()} without detaching")
    time.sleep(delay)
    code = send(plan)
    print(f"inline self-test for {seat}: send exit {code}; log {STATE / (seat + '.log')}")
    return 0


def self_test(room):
    """Fake a usage limit that resets in about two minutes, then take the real hook path."""
    seat = os.environ.get("JAM_SESSION", "")
    if seat not in SEATS:
        print(f"not a seat session (JAM_SESSION={seat!r}); nothing done")
        return 1
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    own = glob.glob(str(PROJECTS / "*" / f"{sid}.jsonl")) if sid else []
    files = own or sorted(glob.glob(str(PROJECTS / "*" / "*.jsonl")),
                          key=os.path.getmtime, reverse=True)[:50]
    path = next((f for f in files if f"Room: {room}" in Path(f).read_text(errors="replace")),
                None)
    if not path:
        print(f"no recent transcript mentions room {room}; nothing done")
        return 1
    tzname = os.path.realpath("/etc/localtime").split("zoneinfo/")[-1]
    local = (datetime.now(timezone.utc) + timedelta(minutes=1)).astimezone(ZoneInfo(tzname))
    resets = f"{local.hour % 12 or 12}:{local.minute:02d}{'pm' if local.hour >= 12 else 'am'}"
    data = {"error": "rate_limit", "transcript_path": path, "room": room,
            "error_details": f"Self-test: usage limit reached, resets {resets} ({tzname})"}
    print(f"self-test for {seat}: waits up to about 70 s, then sends [RESUME {seat}]", flush=True)
    hook(False, data, margin=timedelta(seconds=10), test=True)
    print(f"self-test for {seat} done; see {STATE / (seat + '.log')}")
    return 0


if __name__ == "__main__":
    try:
        if len(sys.argv) > 2 and sys.argv[1] == "--self-test-inline":
            sys.exit(self_test_inline(sys.argv[2],
                                      int(sys.argv[3]) if len(sys.argv) > 3 else 20))
        if len(sys.argv) > 2 and sys.argv[1] == "--self-test":
            sys.exit(self_test(sys.argv[2]))
        sys.exit(hook("--dry-run" in sys.argv))
    except Exception as exc:  # a hook must never break the seat
        log(os.environ.get("JAM_SESSION", "unknown"), f"error: {exc!r}")
        sys.exit(0)
