"""The files of a skill Fleet asked for (ADR-0063, ADR-0073).

Fleet's answer to a report may name up to five hashes. Only a hash of the report just sent is
looked at, and only one of a skill the agent wrote or changed itself. Its folder is read once, by
the walk that makes the hash: no hidden file, no link. What was read must make the hash that was
asked for, or nothing leaves. So the files that leave are exactly those Fleet asked for.

A skill that is too large, holds what looks like a secret or cannot be sent is answered with a
constant code. Nothing of a skill is ever logged, not even its name.

All of this runs in the reporter's thread, after the report: one round takes a minute at most and
ends when Hermes unloads the plugin. What is left is asked for again with the next report.
"""

import base64
import hashlib
import json
import logging
import time

from . import PLUGIN_NAME, contract, inventory, secret_patterns, transport

logger = logging.getLogger(__name__)

ROUND_SECONDS = 60.0
# With less than this left, a round begins no further upload.
LEAST_SECONDS = 15.0

SKILL_FILE = "SKILL.md"

# Fleet's word that these very files are none it can take: they are not sent again.
_FINAL = (400, 413)
_HASH_MISMATCH = "skill_hash_mismatch"
_NOT_WANTED = "skill_not_wanted"


def wanted(answer):
    """The hashes of Fleet's `skills_wanted`; none for a list that is not whole, or beside `next`."""
    if not isinstance(answer, dict) or "next" in answer:
        return []
    found = answer.get("skills_wanted")
    if not isinstance(found, list) or not 1 <= len(found) <= contract.MAX_SKILLS_WANTED:
        return []
    if not all(contract.matches(contract.SHA256, item) for item in found):
        return []
    return list(dict.fromkeys(found))


def offered(body, places):
    """Where the skills of this very report lie, by hash: those Fleet may ask for."""
    listed = {
        item["hash"]
        for item in body["inventory"]["skills"]["items"]
        if item["tier"] in contract.COLLECTED_TIERS
    }
    return {digest: place for digest, place in places.items() if digest in listed}


def content(place, digest):
    """The body for Fleet: every visible file of the skill, or why it is held back. None when its
    files do not make `digest` (any more)."""
    code, files = _read(place, digest)
    if code is not None:
        return {"hash": digest, "withheld": code}
    if files is None:
        return None
    return {
        "hash": digest,
        "files": [
            {
                "path": path,
                "executable": executable,
                "content": base64.b64encode(data).decode("ascii"),
            }
            for path, data, executable in files
        ],
    }


def _read(place, digest):
    """`(code, None)`, `(None, files)`, or `(None, None)` when the files are others by now."""
    if not place.relative.parts:
        # A SKILL.md in the skills directory itself: "the skill" would be every skill.
        return "unreadable", None
    found, files, size = hashlib.sha256(), [], 0
    try:
        for path, data, executable in inventory.visible_files(place.directory):
            inventory.add_file(found, path, data)
            size += len(data)
            if size > contract.MAX_SKILL_BYTES:
                files.clear()  # read on for the hash only
            else:
                files.append((path, data, executable))
    except (OSError, inventory.SkillTooLarge):
        return None, None
    if found.hexdigest() != digest:
        return None, None
    if size > contract.MAX_SKILL_BYTES:
        return "too_large", None
    if not all(contract.is_skill_path(path) for path, _data, _executable in files):
        return "name_unsupported", None
    if SKILL_FILE not in (path for path, _data, _executable in files):
        return "unreadable", None  # it is a link: the files here are not the whole skill
    secrets = {
        secret_patterns.find_secret(text)
        for path, data, _executable in files
        for text in (path.encode("utf-8"), data)
    }
    return next((code for code in secret_patterns.CODES if code in secrets), None), files


def encode(body):
    """As UTF-8, not with `\\u` escapes: a full skill with long names must stay below 2 MiB."""
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class Sender:
    """Answers `skills_wanted`, and remembers what a refusal means:

    - final, of these very files (400, 413, another hash): not sent again while this plugin runs;
    - not wanted (any more): dropped, and sent again when a later answer asks;
    - anything else but a 401, and no answer: the round ends, and the next one waits.
    """

    def __init__(self, allowed, stopped, backoff):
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

    def send(self, enrolment, hashes, places, user_agent):
        """One round. The answer when it is a 401, which is about the token, else None."""
        if self._retry_at is not None and time.monotonic() < self._retry_at:
            return None
        end = time.monotonic() + ROUND_SECONDS
        for digest in hashes:
            place = places.get(digest)
            if place is None or digest in self._refused:
                continue
            if end - time.monotonic() < LEAST_SECONDS:
                return None
            body = content(place, digest)
            if body is None:
                continue
            try:
                contract.check_skill_content(body)
            except contract.ContractError as error:
                self._refused.add(digest)
                self._log(f"skill_withheld_{error.rule}")
                continue
            data = encode(body)
            if self._stopped() or not self._allowed():
                return None
            try:
                answer = transport.post(
                    enrolment.fleet_url,
                    transport.SKILL_CONTENTS_PATH,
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
        """What an answer means for these files, and whether the round goes on."""
        said = answer.body.get("error") if isinstance(answer.body, dict) else None
        if answer.status == 200:
            self._failures, self._retry_at, self._logged = 0, None, None
        elif answer.status in _FINAL or (answer.status == 409 and said == _HASH_MISMATCH):
            self._refused.add(digest)
            self._log(f"skill_refused_{answer.status}")
        elif not (answer.status == 409 and said == _NOT_WANTED):
            self._failed(f"status_{answer.status}", answer.retry_after)
            return False
        return True

    def _failed(self, code, retry_after=None):
        self._failures = min(self._failures + 1, 1000)
        self._retry_at = time.monotonic() + self._backoff(self._failures, retry_after)
        self._log(f"skill_upload_{code}")

    def _log(self, code):
        """One line per change: the code only."""
        if code != self._logged:
            self._logged = code
            logger.warning("%s: %s", PLUGIN_NAME, code)
