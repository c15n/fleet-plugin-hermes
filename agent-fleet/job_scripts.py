"""The scripts of a profile's cron jobs, read for their definition (ADR-0074).

Only below `<profile home>/scripts`, as Hermes runs them, and stricter: whatever leads out of that
folder - `..`, an absolute path, a link, the folder itself being one - is `outside` and never opened.
From the folder down, each step is opened relative to the last one and never through a link, so
nothing that is exchanged meanwhile leads out either. Only an ordinary file is opened, without waiting.
"""

import os
import stat

FOLDER = "scripts"
# Read whole up to here, for the hash; of a longer one only that it is too large is known.
MAX_READ_BYTES = 1024 * 1024

OUTSIDE = "outside"
MISSING = "missing"
UNREADABLE = "unreadable"
TOO_LARGE = "too_large"

_STEP = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
_DIRECTORY = _STEP | os.O_DIRECTORY
_FILE = _STEP | os.O_NONBLOCK


class Refused(Exception):
    """Why a script is not read: a constant code, never a path."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def read(home, named):
    """`(name, bytes)` of the script a job names: the name below the scripts folder. Raises
    Refused."""
    folder = os.path.join(os.path.realpath(home), FOLDER)
    # `~` would need the environment, which this plugin never reads.
    if "\0" in named or named.startswith("~"):
        raise Refused(UNREADABLE)
    try:
        path = os.path.realpath(os.path.join(folder, named))
    except (OSError, ValueError):
        raise Refused(UNREADABLE) from None
    if not path.startswith(folder + os.sep):
        raise Refused(OUTSIDE)
    name = path[len(folder) + 1 :]
    try:
        return name, _bytes(folder, name.split(os.sep))
    except FileNotFoundError:
        raise Refused(MISSING) from None
    except (OSError, ValueError):
        raise Refused(UNREADABLE) from None


def _bytes(folder, steps):
    at = os.open(folder, _DIRECTORY)
    try:
        for step in steps[:-1]:
            below = os.open(step, _DIRECTORY, dir_fd=at)
            os.close(at)
            at = below
        # Looked at first: opening a device can do something by itself.
        if not stat.S_ISREG(os.stat(steps[-1], dir_fd=at, follow_symlinks=False).st_mode):
            raise Refused(UNREADABLE)
        file = os.open(steps[-1], _FILE, dir_fd=at)
    finally:
        os.close(at)
    try:
        if not stat.S_ISREG(os.fstat(file).st_mode):
            raise Refused(UNREADABLE)
        with os.fdopen(file, "rb", closefd=False) as opened:
            data = opened.read(MAX_READ_BYTES + 1)
    finally:
        os.close(file)
    if len(data) > MAX_READ_BYTES:
        raise Refused(TOO_LARGE)
    return data
