"""The profile's cron jobs as Hermes keeps them, for the report's block `schedules` (ADR-0071).

Hermes publishes no way to list them, and its own reader repairs the file while reading. So the
file is read here, and only read: never written, locked or handed to Hermes. Each value is picked
by name and checked against the contract; a job that does not fit is counted.

Never picked: the prompt, the output, an error's text, a script, an address, where a job delivers,
why it is paused, the schedule as somebody typed it. The prompt and the script are only compared
with the name: Hermes names a job after them when nobody else did.
"""

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

from . import contract

JOBS_FILE = Path("cron") / "jobs.json"
MAX_FILE_BYTES = 8 * 1024 * 1024  # it holds every prompt in full
MAX_LOOKED_AT = 1000  # jobs; more are only counted
MAX_NAME_READ = 200  # characters of a name; it is shown with 80
MAX_BLOCK_BYTES = 16 * 1024  # of the report's 64 KiB
# What the block takes with no job in it: `,"schedules":{"jobs":[],"unlisted_count":100000}`.
ENVELOPE_BYTES = 48
# Hermes renews the claim of a job every minute while it runs. An older one is left from a
# process that died.
CLAIM_SECONDS = 5 * 60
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


def read(home):
    """The block of all jobs, those that run first, not yet cut to a size. No file is no
    jobs. Raises Unreadable."""
    try:
        entries = _entries(_load(Path(home) / JOBS_FILE))
    except (OSError, ValueError, RecursionError):
        raise Unreadable from None
    now = datetime.now(timezone.utc)
    jobs = [job for entry in entries[:MAX_LOOKED_AT] if (job := _fitting(entry, now)) is not None]
    jobs.sort(key=lambda job: _RANK[job["state"]])
    del jobs[contract.MAX_SCHEDULES :]
    return _block(jobs, len(entries))


def within(block, room):
    """The block with as many of its jobs as `room` bytes of the report hold; the rest counted."""
    room = min(room, MAX_BLOCK_BYTES) - ENVELOPE_BYTES
    jobs = []
    for job in block["jobs"]:
        room -= len(json.dumps(job, separators=(",", ":"), ensure_ascii=True)) + 1
        if room < 0:
            break
        jobs.append(job)
    return _block(jobs, len(block["jobs"]) + block["unlisted_count"])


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
        "name": _name(entry),
        "schedule": _schedule(entry.get("schedule")),
        "state": state,
        # A paused job keeps its old one, and a running one has the next but one.
        "next_run_at": _instant(entry.get("next_run_at")) if state == "scheduled" else None,
        "last_run_at": _instant(entry.get("last_run_at")),
        "last_result": _code(entry.get("last_status")),
    }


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
    at = _moment(claim.get("at")) if isinstance(claim, dict) else None
    return at is not None and -60 <= (now - at).total_seconds() < CLAIM_SECONDS


def _moment(value):
    """An aware time. One without an offset is the machine's own, as Hermes reads it."""
    try:
        found = datetime.fromisoformat(value)
        return found if found.tzinfo is not None else found.astimezone()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _instant(value):
    found = _moment(value)
    text = found.isoformat() if found is not None else None
    return text if contract.matches(contract.DATETIME, text) else None


def _code(value):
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


def _name(entry):
    """The name somebody gave the job, or None: one Hermes made from the prompt or the script, one
    that may be such a cut, and a path or an address never leave."""
    given = entry.get("name")
    if not isinstance(given, str):
        return None
    given = given.strip()
    if CUT - 1 <= len(given) <= CUT:
        return None  # the prompt may have been changed since: then nothing shows where it is from
    name = _shown(given[:MAX_NAME_READ])
    if not name or _PATH_OR_URL.search(name):
        return None
    for key in _NAMED_AFTER:
        source = entry.get(key)
        if isinstance(source, str) and name == _shown(source.strip()[:CUT]):
            return None
    return name[: contract.MAX_SCHEDULE_NAME].strip()


def _shown(text):
    """One line of what a reader sees: other characters out, any white space one space."""
    text = " ".join(text.split())
    return "".join(c for c in text if not contract.unseen(c)).strip()
