"""The plugin's own check of the public mirror (ADR-0060), against a stand-in on this machine
that speaks TLS: confirmed only for a released version's own commit, a fixed code for
everything else, whatever the answer is and however it arrives. Nothing here asks GitHub."""

import json
import re
import shutil
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import PluginCase, make_certificate, part

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mirror-tags.json"
COMMIT, OTHER, TAG_OBJECT = "a" * 40, "b" * 40, "c" * 40
# Text of the answer that must never come back out.
PLANTED = "planted-by-the-mirror"

CODES = {
    "confirmed", "update_malformed", "update_version_too_old", "update_tag_missing",
    "update_tag_mismatch", "update_mirror_unreachable", "update_mirror_unreadable",
}


def packet(line):
    return b"%04x" % (len(line) + 4) + line


def advertisement(*tags, first=b"HEAD"):
    """Git's answer for `(name, commit, annotated)`; an annotated tag has two lines."""
    lines = [COMMIT.encode() + b" " + first + b"\0agent=" + PLANTED.encode()]
    for name, commit, annotated in tags:
        ref = f" refs/tags/{name}".encode()
        if annotated:
            lines += [TAG_OBJECT.encode() + ref, commit.encode() + ref + b"^{}"]
        else:
            lines.append(commit.encode() + ref)
    body = b"".join(packet(line + b"\n") for line in lines)
    return packet(b"# service=git-upload-pack\n") + b"0000" + body + b"0000"


def answer(body, status=b"200 OK", kind=b"application/x-git-upload-pack-advertisement", more=b""):
    head = b"HTTP/1.1 " + status + b"\r\nContent-Type: " + kind + b"\r\n" + more
    return head + b"Content-Length: %d\r\n\r\n" % len(body) + body


class Mirror:
    """A TLS server on 127.0.0.1: reads one request, then `serve(connection)` answers."""

    def __init__(self, certificate, serve):
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(*certificate)
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._serve = serve
        self.port = self._listener.getsockname()[1]
        self.requests = []
        self.closing = threading.Event()
        self._threads = []
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            try:
                connection, _address = self._listener.accept()
            except OSError:
                return
            thread = threading.Thread(target=self._one, args=(connection,), daemon=True)
            self._threads.append(thread)
            thread.start()

    def _one(self, connection):
        with connection:
            try:
                connection.settimeout(10)
                with self._context.wrap_socket(connection, server_side=True) as secure:
                    request = b""
                    while not request.endswith(b"\r\n\r\n"):
                        received = secure.recv(4096)
                        if not received:
                            return
                        request += received
                    self.requests.append(request.decode("ascii"))
                    self._serve(secure)
            except OSError:
                pass  # a client that hangs up, or refuses the certificate, is what a test wants

    def close(self):
        self.closing.set()
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()
        self._thread.join(5)
        for thread in self._threads:
            thread.join(15)


class MirrorCase(PluginCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.certificates = tempfile.mkdtemp(prefix="agent-fleet-")
        cls.addClassCleanup(shutil.rmtree, cls.certificates, ignore_errors=True)
        cls.certificate = make_certificate(cls.certificates)

    def setUp(self):
        super().setUp()
        self.mirror = part("mirror")

    def replace(self, name, value):
        patch = mock.patch.object(self.mirror, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def trust(self):
        """The plugin's own TLS context, which besides the system's trusts this run's
        certificate."""
        real = ssl.create_default_context

        def context():
            made = real()
            made.load_verify_locations(self.certificate[0])
            return made

        patch = mock.patch.object(self.mirror.ssl, "create_default_context", context)
        patch.start()
        self.addCleanup(patch.stop)

    def stand_in(self, serve, trusted=True):
        """The mirror's address replaced, for this test, by a server that sends `serve` (bytes)
        or does what it says (a function)."""
        if isinstance(serve, bytes):
            data = serve
            serve = lambda connection: connection.sendall(data)  # noqa: E731
        server = Mirror(self.certificate, serve)
        self.addCleanup(server.close)
        self.replace("HOST", "127.0.0.1")
        self.replace("PORT", server.port)
        if trusted:
            self.trust()
        return server

    def check(self, version="0.4.1", commit=COMMIT):
        """One check; whatever it says is a fixed code, and it logged nothing."""
        said = self.mirror.check(version, commit)
        self.assertIn(said, CODES)
        self.assertEqual(self.log.lines, [])
        return said

    def says(self, serve, expected, **asked):
        self.stand_in(serve)
        self.assertEqual(self.check(**asked), expected)


class Confirmed(MirrorCase):
    def test_a_released_version_at_its_own_commit(self):
        body = advertisement(("v0.4.0", OTHER, True), ("v0.4.1", COMMIT, True))
        server = self.stand_in(answer(body))
        self.assertEqual(self.check(), "confirmed")
        self.assertEqual(self.check("0.4.0", OTHER), "confirmed")
        self.assertEqual(len(server.requests), 2)

    def test_a_chunked_answer_as_github_sends_it(self):
        body = advertisement(("v0.4.1", COMMIT, True))
        chunks = b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in (body[:50], body[50:]))
        head = answer(b"").replace(b"Content-Length: 0", b"Transfer-Encoding: chunked")
        self.says(head + chunks + b"0\r\n\r\n", "confirmed")

    def test_the_request_is_anonymous_and_names_only_the_plugin(self):
        server = self.stand_in(answer(advertisement()))
        self.check()
        (request,) = server.requests
        lines = request.split("\r\n")
        self.assertEqual(
            lines[0],
            "GET /c15n/fleet-plugin-hermes.git/info/refs?service=git-upload-pack HTTP/1.1",
        )
        names = [line.split(":")[0] for line in lines[1:] if line]
        self.assertEqual(
            names, ["Host", "User-Agent", "Accept", "Accept-Encoding", "Connection"]
        )
        self.assertIn(f"User-Agent: fleet-plugin-hermes/{self.plugin.__version__}", lines)

    def test_room_for_ten_thousand_releases(self):
        many = [(f"v0.{n // 100}.{n % 100}", COMMIT, True) for n in range(10_000)]
        self.says(answer(advertisement(*many)), "confirmed", version="0.99.99")


class Refused(MirrorCase):
    """The mirror answered well, and the answer is no."""

    def test_another_commit(self):
        body = advertisement(("v0.4.1", OTHER, True))
        self.says(answer(body), "update_tag_mismatch")

    def test_the_tag_objects_own_id_is_not_the_commit(self):
        body = advertisement(("v0.4.1", COMMIT, True))
        self.says(answer(body), "update_tag_mismatch", commit=TAG_OBJECT)

    def test_a_lightweight_tag_even_at_this_commit(self):
        body = advertisement(("v0.4.1", COMMIT, False))
        self.says(answer(body), "update_tag_mismatch")

    def test_no_such_tag(self):
        body = advertisement(("v0.4.0", COMMIT, True))
        self.says(answer(body), "update_tag_missing")

    def test_a_similar_name_is_another_tag(self):
        body = advertisement(
            ("v0.4.10", COMMIT, True), ("v0.4.1-rc1", COMMIT, True), ("v0.4.1" + ".0", COMMIT, True),
            ("0.4.1", COMMIT, True), ("vv0.4.1", COMMIT, True), ("x/v0.4.1", COMMIT, True),
        )
        self.stand_in(answer(body))
        self.assertEqual(self.check("0.4.1"), "update_tag_missing")
        self.assertEqual(self.check("0.4.10"), "confirmed")

    def test_a_branch_of_that_name_is_no_tag(self):
        body = advertisement(first=b"refs/heads/v0.4.1")
        self.says(answer(body), "update_tag_missing")


class NotAsked(MirrorCase):
    """What needs no answer: refused before any connection is made."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(
            self.mirror.transport, "connect", side_effect=AssertionError("connected")
        )
        self.connect = patch.start()
        self.addCleanup(patch.stop)

    def test_below_the_first_version_that_updates_itself(self):
        for version in ("0.0.0", "0.1.0", "0.3.0", "0.3.99", "0.3.4000"):
            with self.subTest(version):
                self.assertEqual(self.check(version), "update_version_too_old")
        self.connect.assert_not_called()

    def test_the_floor_compares_numbers_not_text(self):
        for version in ("0.4.0", "0.10.0", "1.0.0"):
            with self.subTest(version):
                self.connect.reset_mock()
                self.check(version)
                self.connect.assert_called_once()

    def test_a_malformed_version(self):
        for version in (
            None, 4, 0.4, True, b"0.4.1", [], {}, "", "0.4", "0.4.1" + ".0", "v0.4.1", "0.4.1-rc1",
            "0.4.1+x", " 0.4.1", "0.4.1\n", "0.04.1", "0.4.-1", "0.4.\u0661", "0.4." + "9" * 5000,
            "0.4.1/../v0.4.0", "latest",
        ):
            with self.subTest(repr(version)[:40]):
                self.assertEqual(self.check(version), "update_malformed")
        self.connect.assert_not_called()

    def test_a_malformed_commit(self):
        for commit in (
            None, 1, b"a" * 40, [], "", "a" * 39, "a" * 41, "A" * 40, "g" * 40, "a" * 40 + "\n",
            "main", "a" * 64,
        ):
            with self.subTest(repr(commit)[:50]):
                self.assertEqual(self.check(commit=commit), "update_malformed")
        self.connect.assert_not_called()


class NoAnswer(MirrorCase):
    def test_nobody_listens(self):
        with socket.create_server(("127.0.0.1", 0)) as closed:
            port = closed.getsockname()[1]
        self.replace("HOST", "127.0.0.1")
        self.replace("PORT", port)
        self.assertEqual(self.check(), "update_mirror_unreachable")

    def test_an_unknown_host(self):
        failure = socket.gaierror(socket.EAI_NONAME, "x")
        with mock.patch.object(socket, "getaddrinfo", side_effect=failure):
            self.assertEqual(self.check(), "update_mirror_unreachable")

    def test_whatever_else_goes_wrong_is_a_code(self):
        for failure in (MemoryError(), RuntimeError(PLANTED), UnicodeError(PLANTED)):
            with self.subTest(type(failure).__name__):
                with mock.patch.object(self.mirror.transport, "connect", side_effect=failure):
                    self.assertEqual(self.check(), "update_mirror_unreachable")

    def test_an_untrusted_certificate_gets_no_request(self):
        server = self.stand_in(answer(advertisement(("v0.4.1", COMMIT, True))), trusted=False)
        self.assertEqual(self.check(), "update_mirror_unreachable")
        self.assertEqual(server.requests, [])

    def test_a_trusted_certificate_for_another_name_gets_no_request(self):
        server = self.stand_in(answer(advertisement(("v0.4.1", COMMIT, True))))
        self.replace("HOST", "localhost")  # the certificate names 127.0.0.1 only
        self.assertEqual(self.check(), "update_mirror_unreachable")
        self.assertEqual(server.requests, [])

    def test_a_peer_without_tls(self):
        server = self.raw(lambda connection: connection.sendall(answer(advertisement())))
        self.replace("HOST", "127.0.0.1")
        self.replace("PORT", int(server.url.rpartition(":")[2]))
        self.assertEqual(self.check(), "update_mirror_unreachable")

    def test_closed_without_a_word(self):
        self.says(b"", "update_mirror_unreachable")

    def test_a_redirect_is_not_followed(self):
        body = advertisement(("v0.4.1", COMMIT, True))
        for status in (b"301 Moved", b"302 Found", b"307 Temporary", b"308 Permanent"):
            with self.subTest(status):
                other = Mirror(self.certificate, lambda c: c.sendall(answer(body)))
                self.addCleanup(other.close)
                more = b"Location: https://127.0.0.1:%d/\r\n" % other.port
                server = self.stand_in(answer(body, status, more=more))
                self.assertEqual(self.check(), "update_mirror_unreachable")
                self.assertEqual((len(server.requests), other.requests), (1, []))

    def test_another_status_even_with_a_good_list(self):
        body = advertisement(("v0.4.1", COMMIT, True))
        for status in (b"201 Created", b"206 Partial", b"403 No", b"404 No", b"429 Slow", b"503 No"):
            with self.subTest(status):
                self.says(answer(body, status), "update_mirror_unreachable")

    def test_no_proxy_is_used(self):
        self.stand_in(answer(advertisement(("v0.4.1", COMMIT, True))))
        proxies = {"https_proxy": "http://127.0.0.1:9", "ALL_PROXY": "http://127.0.0.1:9"}
        with mock.patch.dict("os.environ", proxies):
            self.assertEqual(self.check(), "confirmed")


class Slow(MirrorCase):
    """One deadline for the whole request: a byte now and then does not extend it."""

    def drips(self, start, piece):
        def serve(connection):
            connection.sendall(start)
            while not server.closing.wait(0.05):
                connection.sendall(piece)

        server = self.stand_in(serve)
        self.replace("TOTAL_SECONDS", 0.8)
        began = time.monotonic()
        self.assertEqual(self.check(), "update_mirror_unreachable")
        self.assertLess(time.monotonic() - began, 3)

    def test_nothing_at_all(self):
        self.drips(b"", b"")

    def test_headers(self):
        self.drips(b"HTTP/1.1 200 OK\r\nX: ", b"y")

    def test_a_body(self):
        self.drips(answer(b"").replace(b"Content-Length: 0", b"Content-Length: 60000"), b"0")

    def test_chunks(self):
        head = answer(b"").replace(b"Content-Length: 0", b"Transfer-Encoding: chunked")
        self.drips(head, b"1\r\n0\r\n")

    def test_the_bound_is_fifteen_seconds(self):
        self.assertEqual(self.mirror.TOTAL_SECONDS, 15.0)


class Unreadable(MirrorCase):
    def test_garbage(self):
        for body in (b"", b"<html>" + PLANTED.encode(), b"\xff\xfe\0", b"[]", b"0000"):
            with self.subTest(body):
                self.says(answer(body), "update_mirror_unreadable")

    def test_a_good_list_of_another_type(self):
        body = advertisement(("v0.4.1", COMMIT, True))
        self.says(answer(body, kind=b"text/html"), "update_mirror_unreadable")

    def test_no_http(self):
        self.says(PLANTED.encode() + b"\r\n\r\n", "update_mirror_unreadable")

    def test_cut_off_anywhere(self):
        """The tag asked for is in what arrived: half a list still confirms nothing."""
        body = advertisement(("v0.4.1", COMMIT, True), ("v0.4.2", OTHER, True))
        whole = answer(body)
        for missing in (1, 4, 5, 30, 66):
            with self.subTest(missing):
                self.says(whole[:-missing], "update_mirror_unreadable")
        head = answer(b"").replace(b"Content-Length: 0", b"Transfer-Encoding: chunked")
        with self.subTest("a chunked answer without its end"):
            self.says(head + b"%x\r\n%s\r\n" % (len(body), body), "update_mirror_unreadable")

    def test_too_large_however_its_length_is_told(self):
        flood = b"0" * (64 * 1024)

        def endless(start, piece=flood):
            def serve(connection):
                connection.sendall(start)
                for _ in range(20 * 1024 * 1024 // len(piece)):
                    connection.sendall(piece)
                    self.sent += len(piece)

            return serve

        chunked = answer(b"").replace(b"Content-Length: 0", b"Transfer-Encoding: chunked")
        ways = {
            "declared": answer(b"").replace(b"Content-Length: 0", b"Content-Length: 20971520"),
            "not declared": answer(b"").replace(b"Content-Length: 0\r\n", b""),
            "an absurd length": answer(b"").replace(b"Length: 0", b"Length: " + b"9" * 18),
            "one huge chunk": chunked + b"ffffffffffff\r\n",
            "a chunk of length -1": chunked + b"-1\r\n",
            "no end of continues": b"",
        }
        for name, start in ways.items():
            with self.subTest(name):
                self.sent = 0
                piece = b"HTTP/1.1 100 Continue\r\n\r\n" * 2000 if not start else flood
                self.says(endless(start, piece), "update_mirror_unreadable")
                # the rest was never taken: what left the server is the limit and its buffers
                self.assertLess(self.sent, 16 * 1024 * 1024)

    def test_the_bound_is_two_mebibytes(self):
        self.assertEqual(self.mirror.MAX_ANSWER_BYTES, 2 * 1024 * 1024)


class SharedList(MirrorCase):
    """Fleet reads the same answers: `tests/unit/integrations/plugin-mirror.test.ts`."""

    def test_the_plugin_reads_each_as_written_down(self):
        cases = json.loads(FIXTURE.read_text("utf-8"))["cases"]
        self.assertGreater(len(cases), 10)
        for case in cases:
            body = case["body"].encode("latin-1")
            with self.subTest(case["name"]):
                if case["tags"] is None:
                    with self.assertRaises(self.mirror._Unreadable):
                        self.mirror.parse_tags(body)
                    continue
                expected = {
                    name: tag["commit"] if tag["annotated"] else None
                    for name, tag in case["tags"].items()
                }
                self.assertEqual(self.mirror.parse_tags(body), expected)

    def test_the_recorded_mirror_answers_a_check(self):
        recorded = json.loads(FIXTURE.read_text("utf-8"))["cases"][0]
        self.stand_in(answer(recorded["body"].encode("latin-1")))
        self.assertEqual(self.check("0.4.0"), "update_tag_missing")
        commit = recorded["tags"]["v0.3.0"]["commit"]
        self.assertEqual(self.check("0.3.0", commit), "update_version_too_old")
        with mock.patch.object(self.mirror, "OLDEST", (0, 3, 0)):
            self.assertEqual(self.check("0.3.0", commit), "confirmed")
            self.assertEqual(self.check("0.3.0"), "update_tag_mismatch")


class Codes(MirrorCase):
    def test_each_is_its_own_and_fits_a_reports_warning(self):
        names = (
            "CONFIRMED", "MALFORMED", "TOO_OLD", "TAG_MISSING", "TAG_MISMATCH", "UNREACHABLE",
            "UNREADABLE",
        )
        said = [getattr(self.mirror, name) for name in names]
        self.assertEqual(set(said), CODES)
        self.assertEqual(len(said), len(CODES))
        for code in said:
            self.assertRegex(code, re.compile(rf"\A{part('contract').CODE.pattern}\Z"))

    def test_the_address_is_the_public_mirror(self):
        self.assertEqual((self.mirror.HOST, self.mirror.PORT), ("github.com", 443))
        source = f"https://{self.mirror.HOST}{self.mirror.PATH.partition('/info/')[0]}"
        # the one Hermes installs from
        self.assertIsNotNone(part("siblings").MIRROR_SOURCE.fullmatch(source))


if __name__ == "__main__":
    unittest.main()
