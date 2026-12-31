"""Sends what Fleet asked for in its answer to a report: the files of skills (ADR-0073) and the texts
of cron jobs (ADR-0074).

Each kind has a Sender of its own, with its own waits and its own memory of what Fleet refused, so
that trouble with one never holds back the other. Both run in the reporter's thread, after the
report, and share one minute, which the reporter takes from the pause before its next cycle: the
next report comes when it would have come anyway. A round ends within a second once Hermes unloads
the plugin. What is left is asked for again with the next report.

Nothing of what is sent is ever logged, not even its hash: only constant codes.
"""

import json
import logging
import time

from . import PLUGIN_NAME, contract, transport

logger = logging.getLogger(__name__)

# For everything one answer asks for, together. Not more than the reporter's pause between two cycles.
ROUND_SECONDS = 60.0
# With less than this left, a round begins no further upload.
LEAST_SECONDS = 15.0

# Fleet's word that this very content is none it can take: it is not sent again.
_FINAL = (400, 413)


class Kind:
    def __init__(self, name, asked, most, path, check):
        self.name = name  # as Fleet's codes and the log begin
        self.asked = asked  # the answer's field
        self.most = most
        self.path = path
        self.check = check  # raises ContractError unless a body is one Fleet can take


SKILL = Kind(
    "skill", "skills_wanted", contract.MAX_SKILLS_WANTED,
    transport.SKILL_CONTENTS_PATH, contract.check_skill_content,
)  # fmt: skip
JOB = Kind(
    "job", "jobs_wanted", contract.MAX_JOBS_WANTED,
    transport.JOB_CONTENTS_PATH, contract.check_job_content,
)  # fmt: skip


def wanted(answer, kind):
    """The hashes Fleet asks for; none for a list that is not whole, or beside `next`."""
    if not isinstance(answer, dict) or "next" in answer:
        return []
    found = answer.get(kind.asked)
    if not isinstance(found, list) or not 1 <= len(found) <= kind.most:
        return []
    if not all(contract.matches(contract.SHA256, item) for item in found):
        return []
    return list(dict.fromkeys(found))


def round_end():
    """When a round that begins now ends, on this module's clock."""
    return time.monotonic() + ROUND_SECONDS


def encode(body):
    """As UTF-8, not with `\\u` escapes: a full skill with long names must stay below 2 MiB."""
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class Sender:
    """Sends one kind, and remembers what a refusal means:

    - final, of this very content (400, 413, another hash): not sent again while this plugin runs;
    - not wanted (any more): dropped, and sent again when a later answer asks;
    - anything else but a 401, and no answer: the round ends, and the next one waits.
    """

    def __init__(self, kind, allowed, stopped, backoff):
        self._kind = kind
        self._allowed = allowed  # () -> bool: the settings as they are now
        self._stopped = stopped
        self._backoff = backoff
        self._logged = None
        self.forget()

    def forget(self):
        """A new enrolment starts afresh."""
        self._refused = set()
        self._failures = 0
        self._retry_at = None  # monotonic

    def send(self, enrolment, hashes, content, user_agent, end):
        """One round, until `end` (`round_end`) at the latest. `content(hash)` is the body for Fleet, or
        None when there is none (any more). The answer when it is a 401, which is about the
        token, else None."""
        if self._retry_at is not None and time.monotonic() < self._retry_at:
            return None
        for digest in hashes:
            if digest in self._refused:
                continue
            if end - time.monotonic() < LEAST_SECONDS:
                return None
            body = content(digest)
            if body is None:
                continue
            try:
                self._kind.check(body)
            except contract.ContractError as error:
                self._refused.add(digest)
                self._log(f"withheld_{error.rule}")
                continue
            data = encode(body)
            if self._stopped() or not self._allowed():
                return None
            try:
                answer = transport.post(
                    enrolment.fleet_url,
                    self._kind.path,
                    data,
                    user_agent,
                    enrolment.token,
                    seconds=max(end - time.monotonic(), 1.0),
                    stopped=self._stopped,
                )
            except transport.TransportError as error:
                if error.code != transport.STOPPED:
                    self._failed(error.code)
                return None
            if answer.status == 401:
                return answer
            if not self._goes_on(answer, digest):
                return None
        return None

    def _goes_on(self, answer, digest):
        """What an answer means for this content, and whether the round goes on."""
        said = answer.body.get("error") if isinstance(answer.body, dict) else None
        mismatch, not_wanted = f"{self._kind.name}_hash_mismatch", f"{self._kind.name}_not_wanted"
        if answer.status == 200:
            self._failures, self._retry_at, self._logged = 0, None, None
        elif answer.status in _FINAL or (answer.status == 409 and said == mismatch):
            self._refused.add(digest)
            self._log(f"refused_{answer.status}")
        elif not (answer.status == 409 and said == not_wanted):
            self._failed(f"status_{answer.status}", answer.retry_after)
            return False
        return True

    def _failed(self, code, retry_after=None):
        self._failures = min(self._failures + 1, 1000)
        self._retry_at = time.monotonic() + self._backoff(self._failures, retry_after)
        self._log(f"upload_{code}")

    def _log(self, code):
        """One line per change: the code only."""
        if code != self._logged:
            self._logged = code
            logger.warning("%s: %s_%s", PLUGIN_NAME, self._kind.name, code)
