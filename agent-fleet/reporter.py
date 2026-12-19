"""The background reporter: one thread, one cycle a minute, a report when something changed
or the interval is over.

It runs inside somebody else's process. Every cycle is wrapped, every wait can be
interrupted, every failure becomes a constant code that is logged once and waited out.
"""

import logging
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import PLUGIN_NAME, __version__, contract, state
from .lease import Lease

logger = logging.getLogger(__name__)

FIRST_DELAY_SECONDS = 30  # commands, cron and kanban workers are gone by then
CYCLE_SECONDS = 60
BACKOFF_FIRST_SECONDS = 5 * 60
BACKOFF_LAST_SECONDS = 60 * 60
DEFAULT_INTERVAL_MINUTES = 5

USER_AGENT = f"fleet-plugin-hermes/{__version__}"

# Answers that repeating the same report cannot change.
_STOPPING = {400: "report_refused", 401: "unauthorized", 409: "agent_mismatch", 413: "report_refused"}


def interval_minutes(value):
    """The setting within 1 to 60 minutes; the default for anything that is no number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return DEFAULT_INTERVAL_MINUTES
    return int(min(max(value, 1), 60))


def backoff_seconds(failures, retry_after=None):
    """5, 10, 20, 40, 60 minutes with up to a fifth more, or what Fleet asks within 5 to 60."""
    if retry_after is not None:
        return min(max(retry_after, BACKOFF_FIRST_SECONDS), BACKOFF_LAST_SECONDS)
    base = BACKOFF_FIRST_SECONDS * 2 ** min(max(failures, 1) - 1, 8)
    spread = 1 + random.random() / 5  # not a secret: only keeps agents from retrying together
    return min(base * spread, BACKOFF_LAST_SECONDS)


class Reporter:
    def __init__(self, profile, settings, data_dir=None):
        self._profile = profile
        self._settings = settings  # () -> (enabled, interval in minutes)
        self._data_dir = data_dir or (lambda: profile.data_dir)
        self._stop = threading.Event()
        self._lease = None
        self._enrolment_id = None
        self._memory = {}
        self._signature = None
        self._sent_at = None  # monotonic
        self._logged = None
        self.writable = True

    def stop(self):
        """Ask the thread to end. Returns at once; safe to call from anywhere, repeatedly."""
        self._stop.set()

    def run(self):
        try:
            # Loaded now, not in the first cycle: an update of the plugin's files in between
            # must not mix two versions.
            from . import inventory, transport  # noqa: F401

            if self._stop.wait(FIRST_DELAY_SECONDS):
                return
            while True:
                try:
                    self.cycle()
                except Exception as error:
                    self._log(f"cycle_failed_{type(error).__name__}", problem=True)
                if self._stop.wait(CYCLE_SECONDS):
                    return
        except Exception as error:
            self._log(f"stopped_{type(error).__name__}", problem=True)
        finally:
            if self._lease is not None:
                self._lease.release()

    # ---- one cycle -----------------------------------------------------------------------

    def cycle(self):
        from . import inventory

        enabled, minutes = self._settings()
        if not enabled:
            self._log("disabled")
            return
        directory = Path(self._data_dir())
        if self._lease is None:
            self._lease = Lease(directory / state.LEASE_FILE)
        if not self._lease.acquire():
            return  # another process reports for this profile; asked again next cycle
        enrolment = state.load_enrolment(directory)
        if enrolment is None:
            self._log("not_enrolled")
            return
        self._recall(directory, enrolment)
        if self._memory.get("stopped") is not None or self._waiting():
            return
        try:
            signature = inventory.signature(self._profile)
        except Exception:
            signature = self._signature
        due = self._sent_at is None or time.monotonic() - self._sent_at >= minutes * 60
        if due or signature != self._signature:
            self._report(directory, enrolment, minutes * 60)
            self._signature = signature

    def _recall(self, directory, enrolment):
        """What earlier runs learned about this enrolment; a new one starts afresh."""
        if self._enrolment_id == enrolment.enrolment_id:
            return
        self._enrolment_id = enrolment.enrolment_id
        self._sent_at = self._signature = None
        kept = state.read_json(directory / state.STATE_FILE) or {}
        memory = {}
        if kept.get("enrolment_id") == enrolment.enrolment_id:
            for key, kind in (("failures", int), ("retry_at", (int, float)), ("stopped", str)):
                if isinstance(kept.get(key), kind) and not isinstance(kept.get(key), bool):
                    memory[key] = kept[key]
            if not contract.matches(contract.CODE, memory.get("stopped", "ok")):
                memory.pop("stopped")
            stopped_here = kept.get("plugin_version") == __version__
            if memory.get("stopped") != "unauthorized" and not stopped_here:
                memory.pop("stopped", None)  # a new version may report what the old could not
        self._memory = memory

    def _waiting(self):
        retry_at = self._memory.get("retry_at")
        # A time further away than the longest wait is a clock that moved: do not wait for it.
        return retry_at is not None and 0 < retry_at - time.time() <= BACKOFF_LAST_SECONDS

    def _report(self, directory, enrolment, interval_seconds):
        from . import inventory, transport

        install_id = state.read_install_id(self._profile)
        if install_id is None:
            self._log("install_id_unreadable", problem=True)
            return
        extra = () if self.writable and not self._lease_in_memory() else ("state_not_writable",)
        body = inventory.build_report(self._profile, install_id, interval_seconds, extra)
        try:
            contract.check_report(body)
        except contract.ContractError as error:
            logger.warning("agent-fleet: report withheld at %s (%s)", error.path, error.rule)
            self._failed(directory, "report_invalid")
            return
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
            return
        if answer.status == 200 and answer.body is not None:
            self._sent_at = time.monotonic()
            self._memory = {}
            self._remember(directory, "reported")
        elif answer.status in _STOPPING:
            code = _STOPPING[answer.status]
            self._memory = {"stopped": code}
            self._remember(directory, code, problem=True)
        elif answer.status == 200:
            self._failed(directory, "answer_invalid")
        else:
            self._failed(directory, f"status_{answer.status}", answer.retry_after)

    def _lease_in_memory(self):
        return self._lease is not None and self._lease.in_memory

    def _failed(self, directory, code, retry_after=None):
        failures = min(self._memory.get("failures", 0) + 1, 1000)
        wait = backoff_seconds(failures, retry_after)
        self._memory = {"failures": failures, "retry_at": time.time() + wait}
        self._remember(directory, code, problem=True)

    def _remember(self, directory, code, problem=False):
        self._log(code, problem)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        kept = {
            **self._memory,
            "enrolment_id": self._enrolment_id,
            "plugin_version": __version__,
            "result": code,
            "result_at": now,
        }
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
