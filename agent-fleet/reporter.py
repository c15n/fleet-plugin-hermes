"""The background reporter: one thread, one cycle a minute, a report when something changed
or the interval is over.

It runs inside somebody else's process. Every cycle is wrapped, every wait can be
interrupted, every failure becomes a constant code that is logged once and waited out.

When to ask Fleet again (ADR-0053): Fleet's answer may say `sleep` (a 200) or `stop` (a 401,
only for a token Fleet revoked). Everything else that is not a 200 is waited out and tried
again, never given up: after a rollback or a slip in the contract the agent comes back by
itself. Waits are kept in seconds next to the time they end, so a clock that moves cannot
stretch them.

Fleet's answer may also name a version to run (`update`, ADR-0060). A valid one in a 200, and
nothing else, leads to `updater.py`, in `_update`, which runs in this thread and may end it: the
new version's reporter then goes on. So every module an update needs is imported here at the
top, before anything can replace the plugin's files.

Or it asks for what this very report named by its hash: the files of skills (`skills_wanted`,
ADR-0073, made by `skills.py`) and what cron jobs do and why they failed (`jobs_wanted`, ADR-0074:
texts that `jobs.py` keeps in this process until the next report). `_send_asked` sends both with
`uploads.py`, in this thread, after the report and within the pause before the next cycle. With
`share_skills` or `share_jobs` off a report does not even say that this plugin could send them.
"""

import logging
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import PLUGIN_NAME, __version__, contract, inventory, jobs, skills, state, transport, updater, uploads
from .lease import Lease

logger = logging.getLogger(__name__)

FIRST_DELAY_SECONDS = 30  # commands, cron and kanban workers are gone by then
CYCLE_SECONDS = 60
# How long the lease must have been free before a reporter whose code is not the installed one,
# or that handed over, reports in its place: the installed version's own reporter goes first.
HEAD_START_SECONDS = 5 * 60
# A thread that handed over and came back ends once another reporter held the lease this long:
# one that only passes by, in a process about to end, is not the one it waits for.
RELIEVED_SECONDS = 60 * 60
BACKOFF_FIRST_SECONDS = 5 * 60
BACKOFF_LAST_SECONDS = 60 * 60
DAY_SECONDS = 24 * 60 * 60
SLEEP_MIN_SECONDS = 60
SLEEP_MAX_SECONDS = 7 * DAY_SECONDS
DEFAULT_INTERVAL_MINUTES = 5

USER_AGENT = f"fleet-plugin-hermes/{__version__}"

# How a refusal is named in the log and in state.json; each is waited out, none stops.
_REFUSED = {400: "report_refused", 409: "agent_mismatch", 413: "report_refused"}
# A 404 without Fleet's own error body (ADR-0064): a proxy answers so while Fleet is deployed anew.
# It is waited out like every refusal, but it says nothing about this release (`updater.verdict`).
NOT_FROM_FLEET = "answer_not_from_fleet"


def interval_minutes(value):
    """The setting within 1 to 60 minutes; the default for anything that is no number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return DEFAULT_INTERVAL_MINUTES
    return int(min(max(value, 1), 60))


def backoff_seconds(failures, retry_after=None):
    """5, 10, 20, 40, 60 minutes with up to a fifth more, or what Fleet asks within five
    minutes and a day."""
    if retry_after is not None:
        return min(max(retry_after, BACKOFF_FIRST_SECONDS), DAY_SECONDS)
    base = BACKOFF_FIRST_SECONDS * 2 ** min(max(failures, 1) - 1, 8)
    spread = 1 + random.random() / 5  # not a secret: only keeps agents from retrying together
    return min(base * spread, BACKOFF_LAST_SECONDS)


def sleep_seconds(answer):
    """The seconds of Fleet's `next: {action: "sleep", seconds}`, or None for anything else."""
    found = answer.get("next") if isinstance(answer, dict) else None
    if not isinstance(found, dict) or found.get("action") != "sleep":
        return None
    seconds = found.get("seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        return None
    if not SLEEP_MIN_SECONDS <= seconds <= SLEEP_MAX_SECONDS:
        return None
    return seconds


def update_offer(answer):
    """`(version, commit)` of Fleet's `next: {action: "update", version, commit}`, or None for
    anything else: an update that is not whole is no update (ADR-0060)."""
    found = answer.get("next") if isinstance(answer, dict) else None
    if not isinstance(found, dict) or found.get("action") != "update":
        return None
    version, commit = found.get("version"), found.get("commit")
    if not contract.matches(contract.SEMVER, version, 64) or not contract.matches(
        contract.COMMIT, commit
    ):
        return None
    return version, commit


def deployment_of(answer):
    """The id of this agent's deployment, or None: an older Fleet does not send it."""
    found = answer.get("deployment_id") if isinstance(answer, dict) else None
    return found.lower() if contract.matches(contract.UUID, found) else None


def says_stop(answer):
    """Whether a 401 carries Fleet's `next: {action: "stop"}` (a token it revoked)."""
    found = answer.get("next") if isinstance(answer, dict) else None
    return isinstance(found, dict) and found.get("action") == "stop"


def refusal(answer):
    """The code of an answer that is neither a 200 nor a 401."""
    if answer.status == 404:
        found = answer.body.get("error") if isinstance(answer.body, dict) else None
        if not isinstance(found, str):
            return NOT_FROM_FLEET
    return _REFUSED.get(answer.status, f"status_{answer.status}")


def _spread(seconds):
    """Up to a tenth later: agents told to wait together do not come back together."""
    return seconds * (1 + random.random() / 10)


class Reporter:
    def __init__(self, profile, settings, data_dir=None, share_skills=None, share_jobs=None):
        self._profile = profile
        self._settings = settings  # () -> (enabled, interval in minutes, auto_update)
        self._data_dir = data_dir or (lambda: profile.data_dir)
        self._share_skills = share_skills or (lambda: False)
        self._share_jobs = share_jobs or (lambda: False)
        self._jobs = jobs.Contents()
        self._stop = threading.Event()
        stopped = self._stop.is_set
        self._job_sender = uploads.Sender(uploads.JOB, self._may_send_jobs, stopped, backoff_seconds)
        self._skill_sender = uploads.Sender(
            uploads.SKILL, self._may_send_skills, stopped, backoff_seconds
        )
        # What the last answer asked for, and where the skills lie.
        self._jobs_wanted, self._skills_wanted, self._places = [], [], {}
        self._sending = 0.0  # seconds of this cycle's pause that uploads took
        self._lease = None
        self._enrolment_id = None
        self._memory = {}
        self._signature = None
        self._sent_at = None  # monotonic
        self._accepted = None  # the commit that ran when Fleet last accepted a report
        self._update_code = None  # why the last update offered to this reporter failed
        self._logged = self._update_logged = None
        self._handed_over = False
        self._took_back = False
        self._free_since = None  # monotonic: when a stand-in first found the lease free …
        self._busy_since = None  # … and when one that came back first found it taken
        self._standing_in = False  # holds the lease for this cycle only
        self.writable = True

    def stop(self):
        """Ask the thread to end. Returns at once; safe to call from anywhere, repeatedly."""
        self._stop.set()

    def hand_over(self):
        """Give the profile to a newly installed version (ADR-0060): called in this reporter's
        own thread, which reports no more and does not write state.json: the new version writes
        its sign there, and an older entry must not replace it. Only `_take_back` ends that."""
        self._handed_over = True
        self._stop.set()
        if self._lease is not None:
            self._lease.release()

    def run(self):
        try:
            if self._stop.wait(FIRST_DELAY_SECONDS):
                return
            while True:
                try:
                    self.cycle()
                except Exception as error:
                    self._log(f"cycle_failed_{type(error).__name__}", problem=True)
                # Uploads take their time from the pause: they never put off the next cycle.
                if self._stop.wait(max(CYCLE_SECONDS - self._sending, 0)):
                    return
        except Exception as error:
            self._log(f"stopped_{type(error).__name__}", problem=True)
        finally:
            if self._lease is not None:
                self._lease.release()

    # ---- one cycle -----------------------------------------------------------------------

    def cycle(self):
        self._sending = 0.0
        if self._handed_over:
            return
        enabled, minutes, auto_update = self._settings()
        if not enabled:
            self._log("disabled")
            self._jobs.forget()
            self._unshare(self._profile.data_dir)
            return
        directory = Path(self._data_dir())
        if self._lease is None:
            self._lease = Lease(directory / state.LEASE_FILE)
        try:
            if self._may_report():
                self._held_cycle(directory, minutes, auto_update)
        finally:
            if self._standing_in:
                self._standing_in = False
                self._lease.release()

    def _may_report(self):
        """Whether the profile is this reporter's to report for; then it holds the lease.

        A stand-in — its code is not the installed one, or it handed over and came back — waits
        until the lease was free for HEAD_START_SECONDS and holds it for one cycle at a time, so
        that a reporter Hermes loads later gets it. A holder becomes one at its next cycle once
        the files were replaced under it, also while Fleet accepts its reports: Hermes does not
        reload every process that loaded the plugin, and one that goes on keeps the installed
        version from being heard (ADR-0067)."""
        installed = inventory.installed_version(self._profile.home)
        outdated = installed not in (None, __version__)
        if self._lease.held:
            if not outdated:
                return True
            self._lease.release()
            self._free_since = None  # the head start counts from here, also the second time
        now = time.monotonic()
        if outdated or self._took_back:
            # Hermes tells such a one nothing any more: disabled or removed meanwhile?
            if (self._took_back and installed is None) or not inventory.switched_on():
                self._free_since = None
                return False
        if not self._lease.acquire():  # another one reports for this profile
            self._free_since = None
            if self._took_back:
                if self._busy_since is None:
                    self._busy_since = now
                if now - self._busy_since >= RELIEVED_SECONDS:
                    self._stop.set()  # the one this thread was waiting for
            return False
        self._busy_since = None
        if not outdated and not self._took_back:
            return True
        if self._free_since is None:
            self._free_since = now
        self._standing_in = True
        return now - self._free_since >= HEAD_START_SECONDS

    def _held_cycle(self, directory, minutes, auto_update):
        enrolment = state.load_enrolment(directory, self._profile.native_key)
        if enrolment is None:
            copied = state.load_enrolment(directory) is not None
            self._log("enrolment_of_another_profile" if copied else "not_enrolled", copied)
            return
        self._recall(directory, enrolment)
        if self._memory.get("stopped") is not None:
            self._unshare(directory)
            return
        self._share(directory, enrolment, auto_update)  # also while it waits
        if self._waiting():
            return
        try:
            signature = inventory.signature(self._profile)
        except Exception:
            signature = self._signature
        due = self._sent_at is None or time.monotonic() - self._sent_at >= minutes * 60
        if due or signature != self._signature:
            offer = self._report(directory, enrolment, minutes * 60, auto_update)
            self._signature = signature  # this report is done, whatever an update does
            if offer is not None:
                self._update(offer)
            if offer is None:
                self._send_asked(directory, enrolment)

    def _may_send_jobs(self):
        """The settings as they are now, asked before every upload."""
        enabled, _minutes, _auto_update = self._settings()
        return enabled and self._share_jobs()

    def _may_send_skills(self):
        """The settings as they are now, asked before every upload."""
        enabled, _minutes, _auto_update = self._settings()
        return enabled and self._share_skills()

    def _send_asked(self, directory, enrolment):
        """What Fleet asked for in the answer to the report just sent, all of it before one end. Jobs
        first: the next report may no longer have their texts. Only a refused token is the
        report's business too, and then nothing more is sent with it."""
        began, end = time.monotonic(), uploads.round_end()
        try:
            answer = self._job_sender.send(
                enrolment, self._jobs_wanted, self._jobs.content, USER_AGENT, end
            )
            if answer is None:
                answer = self._skill_sender.send(
                    enrolment, self._skills_wanted, self._skill_content, USER_AGENT, end
                )
            if answer is not None:
                self._token_refused(directory, answer)
        finally:
            self._jobs_wanted, self._skills_wanted, self._places = [], [], {}
            self._sending = time.monotonic() - began

    def _skill_content(self, digest):
        return skills.content(self._places.get(digest), digest)

    def _update(self, offer):
        """The one way to `updater.py` (ADR-0060): Fleet accepted the report just sent and its
        answer held a whole `update`."""
        if not self._may_update():
            return
        code = updater.Updater(self._profile, self.hand_over, self._may_update).run(*offer)
        if code in contract.UPDATE_FAILURES:
            self._update_code = code
        elif code in (updater.UPDATED, updater.CURRENT):
            self._update_code = None
        if code not in (updater.BUSY, updater.WAITING, updater.CURRENT, self._update_logged):
            self._update_logged = code
            level = logging.INFO if code == updater.UPDATED else logging.WARNING
            logger.log(level, "%s: %s", PLUGIN_NAME, code)
        # The new version was heard, or somebody else decided. After anything else it is not
        # sure that Hermes runs a reporter again: it may not have reloaded the plugin.
        left = (updater.UPDATED, updater.UNCONFIRMED, updater.NEIGHBOUR_FAILED, updater.OVERTAKEN)
        if self._handed_over and code not in left:
            self._take_back()

    def _may_update(self):
        """The settings as they are now, and Hermes still runs this copy. Asked here and once
        more directly before the install."""
        enabled, _minutes, auto_update = self._settings()
        return enabled and auto_update and not self._stop.is_set()

    def _take_back(self):
        """Go on after a hand-over, as a stand-in: this thread ends when another reporter has
        kept the lease for RELIEVED_SECONDS, which is the usual case."""
        self._took_back, self._sent_at = True, None
        self._free_since = self._busy_since = None
        self._handed_over = False
        self._stop.clear()

    # ---- what the installation's other profiles may read ---------------------------------

    def _share(self, directory, enrolment, auto_update, answer=None):
        """Keep `shared.json` true: at once when something changed, else every
        SHARED_REFRESH_SECONDS. The deployment is the one Fleet's newest answer named. Whoever
        does not know it leaves no file: other profiles then do not touch this one."""
        path = directory / state.SHARED_FILE
        kept = state.read_json(path) or {}
        if answer is not None:
            deployment_id = deployment_of(answer)
        elif kept.get("enrolment_id") == enrolment.enrolment_id:
            deployment_id = deployment_of(kept)
        else:
            deployment_id = None
        if deployment_id is None:
            self._unshare(directory)
            return
        wanted = {
            "enrolment_id": enrolment.enrolment_id,
            "deployment_id": deployment_id,
            "auto_update": auto_update,
        }
        now = time.time()
        since = state.age(kept.get("refreshed_at"), now)
        same = all(kept.get(key) == value for key, value in wanted.items())
        if same and since is not None and since < state.SHARED_REFRESH_SECONDS:
            return
        try:
            state.write_json(path, {**wanted, "refreshed_at": int(now)})
        except OSError:
            self._unshare(directory)  # rather unknown than outdated

    @staticmethod
    def _unshare(directory):
        try:
            os.unlink(directory / state.SHARED_FILE)
        except OSError:
            pass  # none there, or it cannot be changed: then it grows too old by itself

    def _recall(self, directory, enrolment):
        """What earlier runs learned about this enrolment; a new one starts afresh."""
        if self._enrolment_id == enrolment.enrolment_id:
            return
        self._enrolment_id = enrolment.enrolment_id
        self._skill_sender.forget()
        self._job_sender.forget()
        self._jobs.forget()
        self._sent_at = self._signature = self._accepted = self._update_code = None
        kept = state.read_json(directory / state.STATE_FILE) or {}
        memory = {}
        accepted = kept.get("accepted_commit")
        if kept.get("enrolment_id") == enrolment.enrolment_id and contract.matches(
            contract.COMMIT, accepted
        ):
            self._accepted = accepted  # of whichever version: it names its commit
        # A new enrolment or a new plugin version asks at once (ADR-0053).
        if (
            kept.get("enrolment_id") == enrolment.enrolment_id
            and kept.get("plugin_version") == __version__
        ):
            for key, kind in (
                ("failures", int),
                ("retry_at", (int, float)),
                ("wait", (int, float)),
                ("stopped", str),
            ):
                if isinstance(kept.get(key), kind) and not isinstance(kept.get(key), bool):
                    memory[key] = kept[key]
            if memory.get("stopped") != "revoked":
                memory.pop("stopped", None)
        self._memory = memory

    def _waiting(self):
        """Whether the last wait still runs. Its end further away than its own length (with a
        tenth's spread) is a clock that moved: then it is over."""
        retry_at, wait = self._memory.get("retry_at"), self._memory.get("wait")
        if retry_at is None:
            return False
        longest = min(wait, SLEEP_MAX_SECONDS) * 1.1 + 60 if wait else BACKOFF_LAST_SECONDS
        return 0 < retry_at - time.time() <= longest

    def _report(self, directory, enrolment, interval_seconds, auto_update):
        """Send one report and keep what came of it. The update Fleet offered in its answer
        (`update_offer`), or None."""
        install_id = state.read_install_id(self._profile)
        if install_id is None:
            self._log("install_id_unreadable", problem=True)
            return None
        installed = inventory.source_of(self._profile.home)[1]
        extra = self._update_warnings(installed, auto_update)
        if not self.writable or self._lease_in_memory():
            extra.add("state_not_writable")
        self._jobs_wanted, self._skills_wanted, self._places = [], [], {}
        places = {} if self._share_skills() else None
        contents = self._jobs if self._share_jobs() else None
        if contents is None:
            self._jobs.forget()
        body = inventory.build_report(
            self._profile, install_id, interval_seconds, extra, places, contents
        )
        try:
            contract.check_report(body)
        except contract.ContractError as error:
            logger.warning("agent-fleet: report withheld at %s (%s)", error.path, error.rule)
            self._failed(directory, "report_invalid")
            return None
        try:
            answer = transport.post(
                enrolment.fleet_url,
                transport.REPORT_PATH,
                inventory.encode(body),
                USER_AGENT,
                enrolment.token,
            )
        except transport.TransportError as error:
            self._failed(directory, error.code)
            return None
        if answer.status == 200 and answer.body is not None:
            self._sent_at = time.monotonic()
            if inventory.installed_version(self._profile.home) == __version__:
                self._accepted = installed  # not when the files were replaced under this code
            # Before state.json: that is the sign an updater waits for, and it reads this next.
            self._share(directory, enrolment, auto_update, answer.body)
            seconds = sleep_seconds(answer.body)
            if seconds is None:
                self._memory = {}
                self._remember(directory, "reported")
            else:
                self._wait(directory, "sleeping", seconds, failures=0)
            if places:
                self._skills_wanted = uploads.wanted(answer.body, uploads.SKILL)
                self._places = skills.offered(body, places)
            if contents is not None:
                self._jobs_wanted = uploads.wanted(answer.body, uploads.JOB)
            offer = update_offer(answer.body)
            if offer is None:
                self._update_code = None  # it was sent, and nobody asks for that update now
            return offer
        if answer.status == 200:
            self._failed(directory, "answer_invalid")
        elif answer.status == 401:
            self._token_refused(directory, answer)
        else:
            self._failed(directory, refusal(answer), answer.retry_after)
        return None

    def _token_refused(self, directory, answer):
        """A 401, to a report or to what Fleet asked for. No text is kept for the day that follows."""
        self._jobs.forget()
        if says_stop(answer.body):
            self._memory = {"stopped": "revoked"}
            self._unshare(directory)
            self._remember(directory, "revoked", problem=True)
            return
        # Unknown to Fleet now; after a rollback or a restore it may be valid again.
        failures = min(self._memory.get("failures", 0) + 1, 1000)
        self._wait(directory, "unauthorized", DAY_SECONDS, failures, problem=True)

    def _update_warnings(self, installed, auto_update):
        """What a report says about updates of this plugin (ADR-0060): that they are off here,
        that this copy cannot update itself, and the last failure as long as it holds."""
        obstacle = inventory.update_obstacle(self._profile.home)
        found = {self._update_code, obstacle, None if auto_update else contract.AUTO_UPDATE_OFF}
        failure = state.load_update_failure(self._profile)
        if failure is not None:
            code, commit = failure
            # Over once that very commit runs here: after its first accepted report, and one
            # that was only cut short needs none, since it is the commit that reports now.
            over = commit == installed and (
                commit == self._accepted or code == contract.UPDATE_INTERRUPTED
            )
            if not over:
                found.add(code)
        return found - {None}

    def _lease_in_memory(self):
        return self._lease is not None and self._lease.in_memory

    def _failed(self, directory, code, retry_after=None):
        failures = min(self._memory.get("failures", 0) + 1, 1000)
        wait = backoff_seconds(failures, retry_after)
        self._memory = {"failures": failures, "retry_at": time.time() + wait, "wait": wait}
        self._remember(directory, code, problem=True)

    def _wait(self, directory, code, seconds, failures, problem=False):
        wait = _spread(seconds)
        self._memory = {"retry_at": time.time() + wait, "wait": wait}
        if failures:
            self._memory["failures"] = failures
        self._remember(directory, code, problem)

    def _remember(self, directory, code, problem=False):
        self._log(code, problem)
        if self._handed_over:
            return
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        kept = {
            **self._memory,
            "enrolment_id": self._enrolment_id,
            "plugin_version": __version__,
            "result": code,
            "result_at": now,
        }
        if self._accepted is not None:
            kept["accepted_commit"] = self._accepted
        try:
            state.write_json(directory / state.STATE_FILE, kept)
            self.writable = True
        except OSError:
            self.writable = False  # the same facts stay in memory

    def _log(self, code, problem=False):
        """One line per change of state: the code only."""
        if code == self._logged:
            return
        self._logged = code
        logger.log(logging.WARNING if problem else logging.INFO, "%s: %s", PLUGIN_NAME, code)
