"""One update of `agent-fleet` in an installation, from start to end (ADR-0060).

`Updater(profile, hand_over, may_update).run(version, commit)` runs in the reporter's own thread: the
running code finishes from what it has loaded, also after Hermes has replaced its files. So
everything it needs is imported here, at the top, and never inside a function: a later import
would bring the new version's module.

The order: one lock for the whole installation; the failure memory; the mirror's word; the own
profile, whose new version must get a report accepted or is put back; then the neighbours.
What counts as installed is the commit in Hermes' install record, never an exit code.

Nothing of Fleet's answer reaches a command but the commit, and that only after the mirror
confirmed it. Only `siblings.py` starts a process. This module never writes `state.json`: the
new version's reporter does, and that is the sign this one waits for.
"""

import os
import time

from . import __version__, contract, mirror, siblings, state
from .lease import Lease

LOCK_FILE = "update.lock"
MEMORY_FILE = state.UPDATE_FILE

# After a failure the whole installation waits; after anything was installed at least GAP.
BACKOFF_SECONDS = (5 * 60, 10 * 60, 20 * 60, 40 * 60, 60 * 60)
GAP_SECONDS = 10 * 60
BLOCKED_SECONDS = 24 * 60 * 60  # a commit that did not start
MAX_BLOCKED = 50

# From the hand-over on: how long the new version may give no sign at all, and how long it may
# be without a verdict because Fleet gives it none.
SIGN_SECONDS = 3 * 60
VERDICT_SECONDS = 30 * 60
LOOK_SECONDS = 2

# Putting back needs GitHub too: at once, then after these waits, then every last one of them,
# until PUT_BACK_SECONDS have passed. Long, because nobody else can: the release is silent.
PUT_BACK_WAITS = (60, 2 * 60, 4 * 60, 8 * 60, 15 * 60, 30 * 60)
PUT_BACK_SECONDS = 6 * 60 * 60

# What `run` answers. Always a non-empty string, so compare it.
UPDATED = "updated"
# Nothing was started and nothing remembered:
BUSY = "update_busy"
WAITING = "update_waiting"
CURRENT = "update_current"
NOT_LOADED = "update_not_loaded"  # installed already, but this process runs another version
DISABLED = "update_disabled"
NO_ANSWER = "update_hermes_no_answer"  # Hermes does not say whether the plugin is enabled
OTHER_SOURCE = "update_other_source"
PREVIOUS_UNKNOWN = "update_previous_unknown"
LOCK_UNAVAILABLE = "update_lock_unavailable"
MEMORY_UNUSABLE = "update_memory_unusable"
STATE_NOT_WRITABLE = "update_state_not_writable"
# Failures the installation remembers, beside those of `mirror.check`:
INTERRUPTED = "update_interrupted"
INSTALL_FAILED = "update_install_failed"
DID_NOT_START = "update_did_not_start"
REPORT_REFUSED = "update_report_refused"
UNCONFIRMED = "update_unconfirmed"
OVERTAKEN = "update_overtaken"  # somebody changed, disabled or excluded the plugin meanwhile
PUT_BACK_FAILED = "update_put_back_failed"
# The own profile is up to date, a neighbour is not:
NEIGHBOUR_FAILED = "update_neighbour_failed"

# How the new version's last result (`state.json`, reporter.py) reads. A result in neither set
# is no verdict on the release: Fleet away, a 429 or 5xx, or a 200 or 404 that is not Fleet's
# (`answer_invalid`, `answer_not_from_fleet`; ADR-0064).
_ACCEPTED = frozenset({"reported", "sleeping"})
_REFUSED = frozenset(
    {
        "report_refused",
        "agent_mismatch",
        "unauthorized",
        "revoked",
        # Withheld by itself: its own check refused the report, or the address of Fleet that
        # the version before had just used.
        "report_invalid",
        "url_invalid",
    }
)


class Clock:
    """The time, passed in so that tests need not wait."""

    def wall(self):
        return time.time()

    def monotonic(self):
        return time.monotonic()

    def sleep(self, seconds):
        time.sleep(seconds)


class _Unusable(Exception):
    """The failure memory is damaged or cannot be written."""


def verdict(result):
    """True when Fleet accepted a report of the new version, False when it was refused or
    withheld, None while neither is known."""
    if result in _ACCEPTED:
        return True
    if result in _REFUSED:
        return False
    if isinstance(result, str) and result.startswith("status_4") and result != "status_429":
        return False
    return None


def _number(value):
    """A finite number, not a truth value."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 1e12


class Memory:
    """What the installation remembers of its updates: `update.json` beside the lock, read and
    written only by whoever holds that lock.

    A moment is kept twice, by the clock on the wall and by the machine's running time, and a
    wait is over as soon as either says so. A clock set back is then caught by the running time,
    and a restart, which begins that at zero, by the wall clock. If both happen, a moment that
    lies in the future counts as past.
    """

    def __init__(self, path, clock):
        self._path = path
        self._clock = clock
        self.failures = 0
        self.wait = 0
        self.since = None
        self.blocked = {}
        self._load()

    def _load(self):
        if not os.path.lexists(self._path):
            return
        kept = state.read_json(self._path)
        if kept is None:
            raise _Unusable
        failures, wait, blocked = kept.get("failures"), kept.get("wait"), kept.get("blocked")
        if isinstance(failures, bool) or not isinstance(failures, int) or failures < 0:
            raise _Unusable
        if not _number(wait) or wait < 0 or not isinstance(blocked, dict):
            raise _Unusable
        for commit, since in blocked.items():
            if not contract.matches(contract.COMMIT, commit) or not self._is_moment(since):
                raise _Unusable
        if not self._is_moment(kept.get("since")):
            raise _Unusable
        self.failures, self.since, self.blocked = failures, kept["since"], blocked
        self.wait = min(wait, BACKOFF_SECONDS[-1])

    @staticmethod
    def _is_moment(value):
        return isinstance(value, list) and len(value) == 2 and all(map(_number, value))

    def _now(self):
        return [self._clock.wall(), self._clock.monotonic()]

    def _runs(self, since, seconds):
        """Whether a wait of `seconds` that began at the moment `since` still runs."""
        wall, running = (now - then for now, then in zip(self._now(), since, strict=True))
        return 0 <= wall < seconds and running < seconds

    def waiting(self, commit):
        if self.since is not None and self._runs(self.since, self.wait):
            return True
        return commit in self.blocked and self._runs(self.blocked[commit], BLOCKED_SECONDS)

    def keep(self, code, failures, installed, about, block=None):
        """Remember how an update stands, from this moment on. Raises _Unusable when that
        cannot be written. `about` names the version, the commit and the profile."""
        wait = 0
        if failures:
            wait = BACKOFF_SECONDS[min(failures, len(BACKOFF_SECONDS)) - 1]
        self.failures = min(failures, 1000)
        self.wait = max(wait, GAP_SECONDS) if installed else wait
        self.since = self._now()
        if block is not None:
            self.blocked.pop(block, None)
            self.blocked[block] = self._now()
        running = [(c, s) for c, s in self.blocked.items() if self._runs(s, BLOCKED_SECONDS)]
        running.sort(key=lambda entry: entry[1])
        self.blocked = dict(running[-MAX_BLOCKED:])
        try:
            state.write_json(
                self._path,
                {
                    **about,
                    "code": code,
                    "failures": self.failures,
                    "wait": self.wait,
                    "since": self.since,
                    "blocked": self.blocked,
                },
            )
        except OSError:
            raise _Unusable from None


class Updater:
    """`hand_over()` ends the running reporter's part (`Reporter.hand_over`): it releases the
    profile's lease and does not write `state.json`. `may_update()` says whether the profile's
    own settings still allow an update."""

    def __init__(self, profile, hand_over, may_update, clock=None):
        self._profile = profile
        self._root = profile.root
        self._hand_over = hand_over
        self._may_update = may_update
        self._clock = clock or Clock()

    def run(self, version, commit):
        """Bring this profile, then its neighbours, to a released version. One of the codes
        above or of `mirror.check`; never raises."""
        if not contract.matches(contract.SEMVER, version, 64) or not contract.matches(
            contract.COMMIT, commit
        ):
            return mirror.MALFORMED
        directory = self._profile.root_data_dir
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            return LOCK_UNAVAILABLE
        lock = Lease(directory / LOCK_FILE)
        try:
            if not lock.acquire():
                return BUSY
            if lock.in_memory:  # no lock file: other processes would not see it
                return LOCK_UNAVAILABLE
            return self._locked(directory, version, commit)
        except _Unusable:
            return MEMORY_UNUSABLE
        except Exception:
            # Once an update has begun, the memory already says so, and that it did not end.
            return INTERRUPTED
        finally:
            lock.release()

    # ---- under the lock ------------------------------------------------------------------

    def _locked(self, directory, version, commit):
        memory = Memory(directory / MEMORY_FILE, self._clock)
        if memory.waiting(commit):
            return WAITING
        profile = self._profile
        # Without a commit from the mirror to put back, nothing is begun.
        obstacle, _ = self._start(version, commit)
        if obstacle is not None:
            return obstacle
        enabled = siblings.is_enabled(self._root, profile.native_key)
        if enabled is not True:
            return DISABLED if enabled is False else NO_ANSWER
        # Read again: Hermes has now put right what a killed install may have left.
        obstacle, previous = self._start(version, commit)
        if obstacle is not None:
            return obstacle
        if not self._state_is_writable():
            return STATE_NOT_WRITABLE
        about = {"version": version, "commit": commit, "profile": profile.native_key}
        failures = memory.failures + 1
        # Counted before anything happens: an update that is killed is a failure as well, and
        # a memory that cannot be written stops it here.
        memory.keep(INTERRUPTED, failures, False, about)
        confirmed = mirror.check(version, commit)
        if confirmed != mirror.CONFIRMED:
            memory.keep(confirmed, failures, False, about)
            return confirmed
        # Asked again: the mirror may have taken its time, and `--enable` would switch on what
        # an admin has disabled meanwhile. The setting too, for one switched off meanwhile.
        enabled = siblings.is_enabled(self._root, profile.native_key)
        if enabled is not True or not self._may_update():
            memory.keep(OVERTAKEN, failures, False, about)
            return OVERTAKEN
        memory.keep(INTERRUPTED, failures, True, about)
        code = self._own(memory, failures, about, previous)
        if code != UPDATED:
            block = commit if code == DID_NOT_START else None
            memory.keep(code, failures, True, about, block)
            return code
        # The release is good from here on, whatever becomes of the neighbours.
        memory.keep(UPDATED, 0, True, about)
        if not self._neighbours(commit):
            code = NEIGHBOUR_FAILED
        memory.keep(code, 0, True, about)
        return code

    def _start(self, version, commit):
        """`(why not to begin, the commit installed now)` from Hermes' install record."""
        source, installed = siblings.source_of(self._profile.home)
        if not contract.matches(siblings.MIRROR_SOURCE, source):
            return OTHER_SOURCE, None
        if installed is None:
            return PREVIOUS_UNKNOWN, None
        if installed == commit:
            return (CURRENT if version == __version__ else NOT_LOADED), None
        return None, installed

    def _state_is_writable(self):
        """Room for the sign and the right to put it there, without touching `state.json`."""
        try:
            state.Reservation(self._profile.data_dir / state.STATE_FILE).cancel()
        except OSError:
            return False
        return True

    def _installed(self, name, home, commit):
        """Install, then read what is there. True when it is this commit."""
        siblings.install(self._root, name, siblings.MIRROR_INSTALL, commit, True)
        siblings.is_enabled(self._root, name)  # only to let Hermes finish or undo it
        return siblings.source_of(home)[1] == commit

    # ---- the own profile -----------------------------------------------------------------

    def _own(self, memory, failures, about, previous):
        profile, commit = self._profile, about["commit"]
        if not self._installed(profile.native_key, profile.home, commit):
            return INSTALL_FAILED
        # Read before the lease is free: whatever differs from it later was written after the
        # hand-over, whichever way the clock moves.
        before = self._state()
        self._hand_over()
        code = self._outcome(about["version"], before)
        if code not in (DID_NOT_START, REPORT_REFUSED):
            return code
        # Remembered before the version is put back, which may take long or be killed.
        try:
            memory.keep(code, failures, True, about, commit if code == DID_NOT_START else None)
        except _Unusable:
            pass  # the entry of the start stands; putting back matters more
        return self._put_back(commit, previous, code)

    def _state(self):
        return state.read_bytes(self._profile.data_dir / state.STATE_FILE)

    def _outcome(self, version, before):
        """Wait for the new version's own word in `state.json`."""
        began, heard = self._clock.monotonic(), False
        while True:
            now = self._state()
            if now is not None and now != before:
                kept = state.read_json(self._profile.data_dir / state.STATE_FILE) or {}
                if kept.get("plugin_version") == version:
                    heard = True
                    accepted = verdict(kept.get("result"))
                    if accepted is not None:
                        return UPDATED if accepted else REPORT_REFUSED
            waited = self._clock.monotonic() - began
            if not heard and waited >= SIGN_SECONDS:
                return DID_NOT_START
            if waited >= VERDICT_SECONDS:
                return UNCONFIRMED
            self._clock.sleep(LOOK_SECONDS)

    def _put_back(self, commit, previous, code):
        """The commit from before again, unless somebody else has decided meanwhile."""
        profile = self._profile
        began, tries = self._clock.monotonic(), 0
        while True:
            try:
                enabled = siblings.is_enabled(self._root, profile.native_key)
                source, installed = siblings.source_of(profile.home)
                if installed == previous:
                    return code
                mirrored = contract.matches(siblings.MIRROR_SOURCE, source)
                if enabled is False or installed != commit or not mirrored:
                    # Disabled, removed or replaced by hand: an update never switches it on.
                    return OVERTAKEN
                if enabled and self._installed(profile.native_key, profile.home, previous):
                    return code
            except Exception:
                pass  # one more try that failed: giving up here would leave the bad release
            wait = PUT_BACK_WAITS[min(tries, len(PUT_BACK_WAITS) - 1)]
            tries += 1
            if self._clock.monotonic() - began + wait > PUT_BACK_SECONDS:
                return PUT_BACK_FAILED
            self._clock.sleep(wait)

    # ---- the neighbours ------------------------------------------------------------------

    def _neighbours(self, commit):
        """The other profiles this update may touch, one after another. False when one of them
        could not be updated; one that is skipped is no failure."""
        deployment, _ = state.load_shared(self._profile, self._clock.wall())
        if deployment is None:
            return True  # nobody is known to be in the same one
        good = True
        for name in siblings._profiles(self._root):
            home = siblings._home(self._root, name)
            if home == self._profile.home or not self._may_touch(name, home, deployment, commit):
                continue
            good = self._installed(name, home, commit) and good
        return good

    def _may_touch(self, name, home, deployment, commit):
        if not contract.matches(contract.SLUG, name, 63) or not siblings._owned_by_us(home):
            return False
        if siblings.installed_version(home) is None:
            return False  # an update installs it nowhere new
        source, installed = siblings.source_of(home)
        if not contract.matches(siblings.MIRROR_SOURCE, source) or installed in (None, commit):
            return False
        if state.load_shared(state.Profile(home), self._clock.wall()) != (deployment, True):
            return False
        # Asked last, directly before the install: `--enable` would switch it on again. Hermes
        # takes a while to say so; the setting may have changed in that time.
        if siblings.is_enabled(self._root, name) is not True:
            return False
        return state.load_shared(state.Profile(home), self._clock.wall()) == (deployment, True)
