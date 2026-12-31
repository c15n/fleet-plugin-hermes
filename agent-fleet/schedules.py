"""The profile's cron jobs as Hermes keeps them, for the report's block `schedules` (ADR-0071,
ADR-0074).

Hermes publishes no way to list them, and its own reader repairs the file while reading. So the
file is read here, and only read: never written, locked or handed to Hermes. Each value is picked
by name and checked against the contract; a job that does not fit is counted.

Never in the block: the prompt, the output, an error's text, a script, an address, where a job
delivers, why it is paused, the schedule as somebody typed it. The prompt and the script are only
compared with the name: Hermes names a job after them when nobody else did. Of a job that recurs the
block may hold hashes over what it does and what happened to it; `jobs.py` makes them.
"""

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

from . import contract, secret_patterns

JOBS_FILE = Path("cron") / "jobs.json"
MAX_FILE_BYTES = 8 * 1024 * 1024  # it holds every prompt in full
MAX_LOOKED_AT = 1000  # jobs; more are only counted
MAX_NAME_READ = 200  # characters of a name; it is shown with 80 …
MAX_NAME_SEARCHED = 2048  # … and searched for secrets this far: a cut would leave a piece of one
MAX_BLOCK_BYTES = 32 * 1024  # of the report's 64 KiB
# What the block takes with no job in it: `,"schedules":{"jobs":[],"unlisted_count":100000}`.
ENVELOPE_BYTES = 48
# Hermes renews the claim of a job every minute while it runs. An older one is left from a
# process that died.
CLAIM_SECONDS = 5 * 60
FAILURES = "failures_in_a_row"
# What makes room for another job: the hashes first, then the number.
EXTRAS = ("definition", "events", FAILURES)
MAX_REPEATS = 2**53 - 1  # the largest number Fleet's JSON holds
# `name = name or label[:50].strip()` (`cron/jobs.py`), with a space or none at the cut.
CUT = 50
_NAMED_AFTER = ("prompt", "script", "monitor_script", "monitor_url")
_PATH_OR_URL = re.compile(
    r"://|(?:^|[^\w.\s/])~?/\S|(?:^|\s)(?:~?/\S|www\.|\.\.?/|[A-Za-z]:[\\/]|\\\\)"  # /x, =/x, C:\\x
    r"|\.[A-Za-z]{2,10}/\S|:\d+/|\?\w+=|/\S*\.\w{1,5}(?:\W|$)"  # example.com/x, :80/x, ?x=, a/x.py
    r"|:-?\d{6,}"  # a chat: telegram:-1001234567890
)
# Whose jobs go first when there is no room for all.
_RANK = {"error": 0, "running": 0, "scheduled": 0, "paused": 1, "finished": 2}


class Unreadable(Exception):
    """There is a job file and it tells nothing: the jobs may not be running. Never says why."""


def read(home, contents=None):
    """The block of all jobs, those that run first, not yet cut to a size. No file is no
    jobs. Raises Unreadable. `contents` (`jobs.Contents`) says that this profile shares what its jobs
    do: it gains the texts, and the block their hashes."""
    try:
        entries = _entries(_load(Path(home) / JOBS_FILE))
    except (OSError, ValueError, RecursionError):
        raise Unreadable from None
    now = datetime.now(timezone.utc)
    found = [
        (job, entry) for entry in entries[:MAX_LOOKED_AT] if (job := _fitting(entry, now)) is not None
    ]
    found.sort(key=lambda one: _RANK[one[0]["state"]])
    del found[contract.MAX_SCHEDULES :]
    return _block([{**job, **_extras(entry, job, contents)} for job, entry in found], len(entries))


def within(block, room):
    """The block with as many of its jobs as `room` bytes of the report hold; the rest counted. What
    is left after them goes to their hashes and numbers, job by job."""
    room = min(room, MAX_BLOCK_BYTES) - ENVELOPE_BYTES
    jobs = []
    for job in block["jobs"]:
        plain = {key: value for key, value in job.items() if key not in EXTRAS}
        size = _size(plain) + 1
        if size > room:
            break
        room -= size
        jobs.append(plain)
    for job, whole in zip(jobs, block["jobs"]):
        for keys in (EXTRAS, (FAILURES,)):
            extras = {key: whole[key] for key in keys if key in whole}
            size = _size(extras) - 1  # without its braces, with a comma
            if extras and size <= room:
                room -= size
                job.update(extras)
                break
    return _block(jobs, len(block["jobs"]) + block["unlisted_count"])


def _size(value):
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=True))


def _block(jobs, total):
    return {"jobs": jobs, "unlisted_count": min(total - len(jobs), contract.MAX_COUNT)}


# ---- the file ----------------------------------------------------------------------------


def _load(path):
    """What the file holds; no jobs when there is none. An empty one is broken: Hermes then runs
    no job and creates none. A link is followed: Hermes
    does so too, and a job file kept elsewhere is no broken one."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    try:  # `fdopen` refuses a directory and then leaves the descriptor open
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise Unreadable
        with os.fdopen(descriptor, "rb", closefd=False) as file:
            data = file.read(MAX_FILE_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(data) > MAX_FILE_BYTES:
        raise Unreadable
    # Control characters inside a string are what Hermes forgives too.
    return json.loads(data.decode("utf-8-sig"), strict=False)


def _entries(value):
    """The jobs in any of the shapes Hermes takes: `{"jobs": [...]}`, a bare list, or jobs by
    their id."""
    jobs = value.get("jobs", []) if isinstance(value, dict) else value
    if isinstance(jobs, dict):
        return [
            {**job, "id": job.get("id") or key} if isinstance(job, dict) else job
            for key, job in jobs.items()
        ]
    if not isinstance(jobs, list):
        raise Unreadable
    return jobs


# ---- one job -----------------------------------------------------------------------------


def _fitting(entry, now):
    """The job as the contract takes it, or None."""
    try:
        job = _job(entry, now)
        contract.check_scheduled_job(job, "job")
    except Exception:  # one odd job never costs the others
        return None
    return job


def _job(entry, now):
    state = _state(entry, now)
    return {
        "id": entry["id"],
        "name": name_of(entry)[0],
        "schedule": _schedule(entry.get("schedule")),
        "state": state,
        # A paused job keeps its old one, and a running one has the next but one.
        "next_run_at": _instant(entry.get("next_run_at")) if state == "scheduled" else None,
        "last_run_at": _instant(entry.get("last_run_at")),
        "last_result": code_of(entry.get("last_status")),
    }


def _extras(entry, job, contents):
    """What a job that recurs says beyond its state. Nothing of one that runs once, or whose
    schedule or number of runs cannot be read (ADR-0074)."""
    if job["schedule"] is None or job["schedule"]["kind"] == "once" or repeats(entry) == 1:
        return {}
    extras = contents.hashes(entry, job) if contents is not None else {}
    failures = failures_of(entry)
    if failures is not None:
        extras[FAILURES] = failures
    try:
        contract.check_scheduled_job({**job, **extras}, "job")
    except contract.ContractError:
        return {}
    return extras


def repeats(entry):
    """How often a job runs in all: None is for ever, as Hermes counts (`_advance_after_run`). What
    is no number counts as once: rather too little said of a job than too much."""
    repeat = entry.get("repeat")
    times = repeat.get("times") if isinstance(repeat, dict) else repeat
    if times is None:
        return None
    if isinstance(times, bool) or not isinstance(times, int):
        return 1
    return min(times, MAX_REPEATS) if times > 0 else None


def failures_of(entry):
    """Failed runs since the last good one."""
    count = entry.get("failure_streak")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return None
    return min(count, contract.MAX_FAILURES_IN_A_ROW)


def _state(entry, now):
    """As Hermes decides whether a job may run (`is_job_runnable`, `effective_job_state`): both
    `enabled` and the pause marks count."""
    stored = entry.get("state")
    if stored == "completed":
        return "finished"
    if stored == "error":
        return "error"
    if not entry.get("enabled", True) or stored == "paused" or entry.get("paused_at"):
        return "paused"
    claims = (entry.get("fire_claim"), entry.get("run_claim"))
    return "running" if any(_live(claim, now) for claim in claims) else "scheduled"


def _live(claim, now):
    at = moment_of(claim.get("at")) if isinstance(claim, dict) else None
    return at is not None and -60 <= (now - at).total_seconds() < CLAIM_SECONDS


def moment_of(value):
    """An aware time. One without an offset is the machine's own, as Hermes reads it."""
    try:
        found = datetime.fromisoformat(value)
        return found if found.tzinfo is not None else found.astimezone()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _instant(value):
    found = moment_of(value)
    text = found.isoformat() if found is not None else None
    return text if contract.matches(contract.DATETIME, text) else None


def code_of(value):
    return value if contract.matches(contract.CODE, value) else None


def _schedule(value):
    """By what it computes with, never by its `display`, which is what somebody typed."""
    if not isinstance(value, dict):
        return None
    kind = value.get("kind")
    if kind == "cron":
        expression = value.get("expr")
        if not isinstance(expression, str):
            return None
        found = {"kind": "cron", "expression": " ".join(expression.split()).upper()}
    elif kind == "interval":
        found = {"kind": "interval", "minutes": value.get("minutes")}
    elif kind == "once":
        found = {"kind": "once", "at": _instant(value.get("run_at"))}
    else:
        return None
    try:
        contract.check_schedule(found, "schedule")
    except contract.ContractError:
        return None
    return found


def name_of(entry):
    """`(name, None)`, `(None, code)` for one with a secret in it, or `(None, None)`. The name is one
    somebody gave the job: one Hermes made from the prompt or the script, one that may be such a cut,
    and a path or an address never leave."""
    given = entry.get("name")
    if not isinstance(given, str):
        return None, None
    given = given.strip()
    if CUT - 1 <= len(given) <= CUT:
        return None, None  # the prompt may have been changed since: then nothing shows where it is from
    name = _shown(given[:MAX_NAME_READ])
    if not name or _PATH_OR_URL.search(name):
        return None, None
    for key in _NAMED_AFTER:
        source = entry.get(key)
        if isinstance(source, str) and name == _shown(source.strip()[:CUT]):
            return None, None
    code = secret_patterns.find_secret(_shown(given[:MAX_NAME_SEARCHED]).encode("utf-8"))
    return (name[: contract.MAX_SCHEDULE_NAME].strip(), None) if code is None else (None, code)


def _shown(text):
    """One line of what a reader sees: other characters out, any white space one space."""
    text = " ".join(text.split())
    return "".join(c for c in text if not contract.unseen(c)).strip()
