"""The plugin's own check of the public mirror (ADR-0060): is this version released, and is
this its commit?

One anonymous HTTPS request lists the mirror's tags (git's own `info/refs`), bounded in time
and size, with no redirect followed and no proxy used. The address is fixed here: no setting,
no environment variable and nothing Fleet answers can change it. It installs nothing, starts
no process, writes no file and logs nothing.

The tag list is read by the same rules as Fleet's (`src/integrations/github/mirror.ts`); both
are held to `tests/fixtures/mirror-tags.json`.
"""

import http.client
import re
import ssl

from . import __version__, contract, transport

HOST = "github.com"
PORT = 443
PATH = "/c15n/fleet-plugin-hermes.git/info/refs?service=git-upload-pack"
CONTENT_TYPE = "application/x-git-upload-pack-advertisement"

# The whole request, connecting included. Only the system's own name lookup cannot be
# interrupted: it ends by the resolver's limits, and then no time is left.
TOTAL_SECONDS = 15.0
# Everything received, headers included. A release adds about 130 bytes, so this is room for
# some 16 000; it is Fleet's limit too, so that a list Fleet can read is one the plugin can.
MAX_ANSWER_BYTES = 2 * 1024 * 1024

# The first release that updates itself; none older is ever installed by an update.
OLDEST = (0, 4, 0)

CONFIRMED = "confirmed"
MALFORMED = "update_malformed"
TOO_OLD = "update_version_too_old"
TAG_MISSING = "update_tag_missing"
TAG_MISMATCH = "update_tag_mismatch"
UNREACHABLE = "update_mirror_unreachable"
UNREADABLE = "update_mirror_unreadable"

_LENGTH = re.compile(rb"[0-9a-f]{4}")
_REF = re.compile(rb"([0-9a-f]{40}) ([^ \n\0]+)")
_TAGS = b"refs/tags/"
_PEELED = b"^{}"


class _Unreachable(Exception):
    """No answer in time, or not the expected status (a redirect included)."""


class _Unreadable(Exception):
    """An answer that is not a whole tag list as git writes it, or too large."""


def check(version, commit):
    """`CONFIRMED`, or the one code that says why not. Never raises.

    Every answer is a non-empty string, so compare it: `check(...) == CONFIRMED`.
    """
    try:
        if not contract.matches(contract.SEMVER, version, 64) or not contract.matches(
            contract.COMMIT, commit
        ):
            return MALFORMED
        if tuple(int(number) for number in version.split(".")) < OLDEST:
            return TOO_OLD
        tags = read_tags()
    except _Unreadable:
        return UNREADABLE
    except Exception:  # whatever else the network or this machine does: nothing is confirmed
        return UNREACHABLE
    tag = f"v{version}"
    if tag not in tags:
        return TAG_MISSING
    # A tag without a `^{}` line has None here: releases are annotated tags, this is not one.
    return CONFIRMED if tags[tag] == commit else TAG_MISMATCH


def read_tags():
    """`{tag: commit}` for every `v…` tag of the mirror, as `parse_tags` reads them."""
    status, content_type, body = _get()
    if status != 200:
        raise _Unreachable
    if (content_type or "").split(";")[0].strip() != CONTENT_TYPE:
        raise _Unreadable
    return parse_tags(body)


def parse_tags(body):
    """The `v…` tags of git's ref advertisement: the commit on a tag's `^{}` line, or None for
    a tag without one. Anything git would not write makes the whole answer unreadable."""
    packets = _packets(body)
    # The service, a flush, the refs, a flush: without the last one the answer was cut.
    if len(packets) < 3 or packets[:2] != [b"# service=git-upload-pack", None]:
        raise _Unreadable
    if packets[-1] is not None:
        raise _Unreadable
    tags = {}
    for index, packet in enumerate(packets[2:-1]):
        if packet is None:
            raise _Unreadable
        # The first line carries the server's capabilities behind a NUL.
        match = _REF.fullmatch(packet.split(b"\0", 1)[0] if index == 0 else packet)
        if match is None:
            raise _Unreadable
        commit, ref = match.group(1).decode("ascii"), match.group(2)
        if not ref.startswith(_TAGS + b"v"):
            continue
        # latin-1: any byte is a character, so a name in any language is read and not refused
        name = ref.removeprefix(_TAGS).removesuffix(_PEELED).decode("latin-1")
        if ref.endswith(_PEELED):
            if tags.get(name, commit) is not None:  # no such tag, or a second commit for it
                raise _Unreadable
            tags[name] = commit
        elif name in tags:
            raise _Unreadable
        else:
            tags[name] = None
    return tags


def _packets(body):
    """The packets of a git answer, None for a flush packet."""
    found = []
    at = 0
    while at < len(body):
        head = body[at : at + 4]
        if _LENGTH.fullmatch(head) is None:
            raise _Unreadable
        length = int(head, 16)
        if length == 0:
            found.append(None)
            at += 4
            continue
        if length <= 4 or at + length > len(body):
            raise _Unreadable
        found.append(body[at + 4 : at + length].removesuffix(b"\n"))
        at += length
    return found


def _get():
    """Status, content type and body of the one request."""
    deadline = transport.Deadline(TOTAL_SECONDS)
    connection = transport.connect(HOST, PORT, deadline)
    try:
        connection.settimeout(deadline.remaining())
        connection = ssl.create_default_context().wrap_socket(connection, server_hostname=HOST)
        connection.settimeout(deadline.remaining())
        connection.sendall(_request())
        reader = transport.BoundedReader(connection, deadline, MAX_ANSWER_BYTES)
        response = http.client.HTTPResponse(reader, method="GET")
        try:
            response.begin()
            body = response.read(MAX_ANSWER_BYTES)
            return response.status, response.getheader("Content-Type"), body
        finally:
            response.close()
    except http.client.RemoteDisconnected:
        raise _Unreachable from None  # closed without a word: no answer, not a bad one
    except (http.client.HTTPException, transport.TooLarge):
        raise _Unreadable from None
    finally:
        connection.close()


def _request():
    lines = [
        f"GET {PATH} HTTP/1.1",
        f"Host: {HOST}",
        f"User-Agent: fleet-plugin-hermes/{__version__}",
        f"Accept: {CONTENT_TYPE}",
        "Accept-Encoding: identity",
        "Connection: close",
    ]
    return "\r\n".join(lines).encode("ascii") + b"\r\n\r\n"
