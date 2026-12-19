"""One reporter per profile, whatever number of Hermes processes load the plugin.

An advisory lock on a file in the profile's data directory, never waited for. The lock
belongs to the open file, so two reporters in one process exclude each other as two
processes do, and the kernel frees it when its holder ends. Where no lock file can be
opened (a read-only data directory), a set in this process takes its place.
"""

import os
import threading

try:
    import fcntl
except ImportError:  # not a POSIX system: the in-process set is the only guard
    fcntl = None

_held = set()
_held_lock = threading.Lock()


class Lease:
    def __init__(self, path):
        self._path = str(path)
        self._descriptor = None
        self.in_memory = False

    @property
    def held(self):
        return self._descriptor is not None or self.in_memory

    def acquire(self):
        """Take the lease if it is free. Returns at once either way."""
        if self.held:
            return True
        descriptor = self._open()
        if descriptor is None:
            with _held_lock:
                if self._path in _held:
                    return False
                _held.add(self._path)
            self.in_memory = True
            return True
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            return False
        self._descriptor = descriptor
        return True

    def release(self):
        if self._descriptor is not None:
            os.close(self._descriptor)  # frees the lock
            self._descriptor = None
        if self.in_memory:
            with _held_lock:
                _held.discard(self._path)
            self.in_memory = False

    def _open(self):
        if fcntl is None:
            return None
        flags = os.O_CLOEXEC | os.O_NOFOLLOW
        for mode in (os.O_RDWR | os.O_CREAT, os.O_RDONLY):
            try:
                return os.open(self._path, mode | flags, 0o600)
            except OSError:
                continue
        return None
