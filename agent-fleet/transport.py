"""One HTTPS request to Fleet, bounded in time and size.

The address is Fleet's origin only. TLS is always verified against the system's trust
store; no redirect is followed and no proxy used. Connecting takes at most 5 seconds and
the whole exchange at most 15, however slowly the other side answers.
"""

import http.client
import io
import json
import re
import socket
import ssl
import time
from urllib.parse import urlsplit

from . import contract

CONNECT_SECONDS = 5.0
TOTAL_SECONDS = 15.0
# Everything received, headers included; Fleet's answers are a few hundred bytes.
MAX_ANSWER_BYTES = 64 * 1024

# Plain http to this machine, for the plugin's own tests: they set this constant. There is
# deliberately no setting and no environment variable for it.
ALLOW_LOOPBACK_HTTP = False

ENROL_PATH = "/observe/v1/enrol"
REPORT_PATH = "/observe/v1/report"

_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|[0-9A-Fa-f:.]{2,45}")


class TransportError(Exception):
    """Fleet gave no usable answer: a constant code, never a message or an address."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class TooLarge(Exception):
    """The other side sent more than the limit of its reader."""


class Answer:
    def __init__(self, status, body, retry_after):
        self.status = status
        self.body = body  # the JSON object, or None
        self.retry_after = retry_after  # seconds, or None


def normalize_url(text):
    """Fleet's origin (`https://host[:port]`), or None when `text` is anything else."""
    if not isinstance(text, str) or len(text) > 512 or not text.isascii():
        return None
    if not text.isprintable() or " " in text or "\\" in text:
        return None
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if "@" in parts.netloc or "?" in text or "#" in text or parts.path not in ("", "/"):
        return None
    if not host or not contract.matches(_HOST, host):
        return None
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if parts.scheme != "https" and not (
        parts.scheme == "http" and loopback and ALLOW_LOOPBACK_HTTP
    ):
        return None
    name = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{name}" + (f":{port}" if port is not None else "")


class Deadline:
    def __init__(self, seconds):
        self._end = time.monotonic() + seconds

    def remaining(self):
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left


class BoundedReader(io.RawIOBase):
    """Reads from the socket with the time that is left, not a fresh timeout per read, and
    counts what it gives before http.client reads any of it: a length the answer declares
    never decides how much is read. `mirror.py` reads with it too."""

    def __init__(self, connection, deadline, limit):
        super().__init__()
        self._connection = connection
        self._deadline = deadline
        self._left = limit

    def readable(self):
        return True

    def readinto(self, buffer):
        self._connection.settimeout(self._deadline.remaining())
        count = self._connection.recv_into(buffer)
        self._left -= count
        if self._left < 0:
            raise TooLarge
        return count

    def makefile(self, _mode):  # what http.client.HTTPResponse needs of a socket
        return io.BufferedReader(self)


def connect(host, port, total):
    """The first address that accepts, all of them together within CONNECT_SECONDS."""
    budget = Deadline(min(CONNECT_SECONDS, total.remaining()))
    failure = TimeoutError()
    for family, kind, protocol, _name, address in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    ):
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(budget.remaining())
            connection.connect(address)
            return connection
        except OSError as error:
            connection.close()
            failure = error
    raise failure


def post(origin, path, body, user_agent, token=None):
    """POST `body` as JSON. Returns an Answer; raises TransportError without one."""
    if normalize_url(origin) != origin:
        raise TransportError("url_invalid")
    parts = urlsplit(origin)
    secure = parts.scheme == "https"
    port = parts.port if parts.port is not None else (443 if secure else 80)
    deadline = Deadline(TOTAL_SECONDS)
    connection = None
    try:
        connection = connect(parts.hostname, port, deadline)
        if secure:
            connection.settimeout(deadline.remaining())
            context = ssl.create_default_context()
            connection = context.wrap_socket(connection, server_hostname=parts.hostname)
        connection.settimeout(deadline.remaining())
        connection.sendall(_request(parts.netloc, path, body, user_agent, token))
        return _read_answer(connection, deadline)
    except ssl.SSLCertVerificationError:
        raise TransportError("certificate_untrusted") from None
    except ssl.SSLError as error:
        timed_out = "timed out" in str(error)
        raise TransportError("timeout" if timed_out else "tls_failed") from None
    except socket.gaierror:
        raise TransportError("host_unknown") from None
    except TimeoutError:
        raise TransportError("timeout") from None
    except TooLarge:
        raise TransportError("answer_too_large") from None
    except http.client.HTTPException:
        raise TransportError("answer_invalid") from None
    except (OSError, ValueError):
        raise TransportError("unreachable") from None
    finally:
        if connection is not None:
            connection.close()


def _request(host, path, body, user_agent, token):
    lines = [
        f"POST {path} HTTP/1.1",
        f"Host: {host}",
        f"User-Agent: {user_agent}",
        "Accept: application/json",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
        "Connection: close",
    ]
    if token is not None:
        if not contract.matches(contract.OBSERVE_TOKEN, token):
            raise ValueError
        lines.append(f"Authorization: Bearer {token}")
    return "\r\n".join(lines).encode("ascii") + b"\r\n\r\n" + body


def _read_answer(connection, deadline):
    reader = BoundedReader(connection, deadline, MAX_ANSWER_BYTES)
    response = http.client.HTTPResponse(reader, method="POST")
    try:
        response.begin()
        data = response.read(MAX_ANSWER_BYTES)
        retry_after = _seconds(response.getheader("Retry-After"))
        status = response.status
    finally:
        response.close()
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        value = None
    return Answer(status, value if isinstance(value, dict) else None, retry_after)


def _seconds(text):
    if text is None or not text.isascii() or not text.isdigit() or len(text) > 9:
        return None
    return int(text)
