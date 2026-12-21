"""What the plugin keeps on disk: small files in its own data directory, nothing else.

`<profile home>/plugin-data/agent-fleet/`
    enrolment.json   Fleet's address, the observe token, the agent id (0600)
    state.json       the last result, the backoff, why reporting stopped
    lease.lock       one reporter per profile (lease.py)
`<root home>/plugin-data/agent-fleet/install_id`
    one random UUID per installation, shared by its profiles

Every write goes to a temporary file first and replaces the old one in one step.
"""

import json
import os
import time
import uuid
from pathlib import Path

from . import contract

PLUGIN_DIR_NAME = "agent-fleet"
ENROLMENT_FILE = "enrolment.json"
STATE_FILE = "state.json"
LEASE_FILE = "lease.lock"
INSTALL_ID_FILE = "install_id"
MAX_FILE_BYTES = 64 * 1024


class StateError(Exception):
    """A constant code; never a path or a value."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class Profile:
    """The profile a Hermes home belongs to: the root home, or `<root>/profiles/<name>`."""

    def __init__(self, home):
        self.home = Path(os.path.abspath(home))
        self.is_root = self.home.parent.name != "profiles"
        self.root = self.home if self.is_root else self.home.parent.parent
        self.native_key = "default" if self.is_root else self.home.name

    @property
    def data_dir(self):
        return self.home / "plugin-data" / PLUGIN_DIR_NAME

    @property
    def root_data_dir(self):
        return self.root / "plugin-data" / PLUGIN_DIR_NAME


def read_bytes(path, limit=MAX_FILE_BYTES):
    """The file's bytes, at most `limit`; None when missing, unreadable, larger or a link."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, "rb") as file:
            data = file.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


def read_json(path, limit=MAX_FILE_BYTES):
    """The file's JSON object, or None for anything else."""
    data = read_bytes(path, limit)
    if data is None:
        return None
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


class Reservation:
    """A private temporary file whose space is taken before it is needed.

    An enrolment code works once per agent, so the plugin makes sure it can keep the
    token before it asks for one: the file exists and is written through to disk first.
    """

    SIZE = 4096

    def __init__(self, path):
        self._path = str(path)
        self._temporary = f"{self._path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW
        self._descriptor = os.open(self._temporary, flags, 0o600)
        try:
            _write_all(self._descriptor, b" " * self.SIZE)
            os.fsync(self._descriptor)
        except BaseException:
            self.cancel()
            raise

    def commit(self, data):
        try:
            os.lseek(self._descriptor, 0, os.SEEK_SET)
            _write_all(self._descriptor, data)
            os.ftruncate(self._descriptor, len(data))
            os.fsync(self._descriptor)
            os.replace(self._temporary, self._path)
        except BaseException:
            self.cancel()
            raise
        os.close(self._descriptor)
        self._descriptor = None

    def cancel(self):
        if self._descriptor is None:
            return
        os.close(self._descriptor)
        self._descriptor = None
        try:
            os.unlink(self._temporary)
        except OSError:
            pass


def _write_all(descriptor, data):
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


def write_json(path, value):
    """Replace the file with `value` (0600). Raises OSError when it cannot be kept."""
    reservation = Reservation(path)
    reservation.commit(json.dumps(value, sort_keys=True).encode("utf-8"))


# ---- the enrolment ---------------------------------------------------------------------


class Enrolment:
    def __init__(self, fleet_url, token, agent_id, enrolment_id, native_key=None):
        self.fleet_url = fleet_url
        self.token = token
        self.agent_id = agent_id
        # A local random id: tells a new enrolment from the old one without the token.
        self.enrolment_id = enrolment_id
        # The profile it was made for (0.3.0 on): a copy in another profile is not used.
        self.native_key = native_key

    def __repr__(self):
        return "Enrolment(…)"  # never the token, wherever this is printed

    def to_json(self):
        found = {
            "fleet_url": self.fleet_url,
            "token": self.token,
            "agent_id": self.agent_id,
            "enrolment_id": self.enrolment_id,
        }
        if self.native_key is not None:
            found["native_key"] = self.native_key
        return found


def load_enrolment(data_dir, native_key=None):
    """The profile's enrolment, or None when there is none, the file is damaged, or it was
    made for another profile than `native_key` (a copy: `hermes profile create --clone-all`).
    An enrolment of 0.2.0 names no profile and is taken as it is."""
    raw = read_json(Path(data_dir) / ENROLMENT_FILE)
    if raw is None:
        return None
    url, token = raw.get("fleet_url"), raw.get("token")
    agent_id, enrolment_id = raw.get("agent_id"), raw.get("enrolment_id")
    if not isinstance(url, str) or not contract.matches(contract.OBSERVE_TOKEN, token):
        return None
    if not contract.matches(contract.UUID, agent_id) or not contract.matches(
        contract.UUID, enrolment_id
    ):
        return None
    owner = raw.get("native_key")
    if owner is not None and not contract.matches(contract.PROFILE_NAME, owner):
        return None
    if native_key is not None and owner is not None and owner != native_key:
        return None
    return Enrolment(url, token, agent_id, enrolment_id, owner)


# ---- the installation id ---------------------------------------------------------------


def read_install_id(profile):
    """The installation's id, or None when it was never made or cannot be read."""
    data = read_bytes(profile.root_data_dir / INSTALL_ID_FILE, 256)
    if data is None:
        return None
    value = data.decode("ascii", "replace").strip()
    return value if contract.matches(contract.UUID, value) else None


def ensure_install_id(profile):
    """The installation's id, made by whichever profile asks first.

    The full file is linked into place, which fails when another profile was faster; that
    one's id then counts. A damaged file is never replaced: other profiles may be enrolled
    with it.
    """
    path = profile.root_data_dir / INSTALL_ID_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not os.path.lexists(path):
            _create_once(path, f"{uuid.uuid4()}\n".encode("ascii"))
    except OSError:
        raise StateError("install_id_not_writable") from None
    for _ in range(20):
        value = read_install_id(profile)
        if value is not None:
            return value
        time.sleep(0.05)  # only where links are missing: another process is mid-write
    raise StateError("install_id_unreadable")


def _create_once(path, data):
    temporary = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW
    descriptor = os.open(temporary, flags, 0o600)
    try:
        try:
            _write_all(descriptor, data)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
        except OSError:  # a file system without hard links
            try:
                descriptor = os.open(path, flags, 0o600)
            except FileExistsError:
                return
            try:
                _write_all(descriptor, data)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        os.unlink(temporary)
