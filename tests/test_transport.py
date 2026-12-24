"""One bounded request: whatever Fleet or the network does, `post` ends in time with an
answer or a constant code."""

import socket
import tempfile
import time
import unittest
from unittest import mock

from tests.support import TOKEN, PluginCase, make_certificate, part


class Address(unittest.TestCase):
    def test_only_an_https_origin_is_an_address(self):
        normalize = part("transport").normalize_url
        with mock.patch.object(part("transport"), "ALLOW_LOOPBACK_HTTP", False):
            self.assertEqual(normalize("https://fleet.example.com"), "https://fleet.example.com")
            self.assertEqual(normalize("https://Fleet.example.com/"), "https://fleet.example.com")
            self.assertEqual(
                normalize("https://fleet.example.com:8443"), "https://fleet.example.com:8443"
            )
            for refused in (
                "http://fleet.example.com",
                "http://127.0.0.1:3000",
                "http://localhost",
                "fleet.example.com",
                "https://",
                "https://user:pw@fleet.example.com",
                "https://@fleet.example.com",
                "https://fleet.example.com/path",
                "https://fleet.example.com?x=1",
                "https://fleet.example.com?",
                "https://fleet.example.com#x",
                "https://fleet.example.com:99999",
                "https://fleet.example.com\\@evil.example.org",
                "https://fleet.example.com\r\nX: y",
                " https://fleet.example.com",
                "https://flёet.example.com",
                "file:///etc/hosts",
                "https://" + "a" * 600,
                "",
                None,
            ):
                with self.subTest(refused):
                    self.assertIsNone(normalize(refused))

    def test_plain_http_needs_the_tests_constant_and_this_machine(self):
        transport = part("transport")
        with mock.patch.object(transport, "ALLOW_LOOPBACK_HTTP", True):
            self.assertEqual(transport.normalize_url("http://127.0.0.1:1"), "http://127.0.0.1:1")
            self.assertIsNone(transport.normalize_url("http://fleet.example.com"))


class Post(PluginCase):
    def setUp(self):
        super().setUp()
        self.transport = part("transport")

    def post(self, url, token=TOKEN):
        return self.transport.post(url, "/observe/v1/report", b"{}", "fleet-plugin-hermes/0.1.0", token)

    def code(self, url):
        with self.assertRaises(self.transport.TransportError) as caught:
            self.post(url)
        self.assertNotIn("127.0.0.1", str(caught.exception))
        return caught.exception.code

    def test_sends_the_token_only_as_a_bearer_header(self):
        fleet = self.fleet()
        answer = self.post(fleet.url)
        self.assertEqual((answer.status, answer.body), (200, {}))
        (request,) = fleet.requests
        self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(request.headers["User-Agent"], "fleet-plugin-hermes/0.1.0")
        self.assertEqual(request.headers["Content-Type"], "application/json")

    def test_fleet_refusing_the_connection(self):
        with socket.create_server(("127.0.0.1", 0)) as closed:
            port = closed.getsockname()[1]
        self.assertEqual(self.code(f"http://127.0.0.1:{port}"), "unreachable")

    def test_an_unknown_host(self):
        failure = socket.gaierror(socket.EAI_NONAME, "x")
        with mock.patch.object(self.transport.socket, "getaddrinfo", side_effect=failure):
            self.assertEqual(self.code("https://fleet.example.com"), "host_unknown")

    def test_fleet_accepting_and_never_answering(self):
        server = self.raw(lambda connection: time.sleep(5))
        with mock.patch.object(self.transport, "TOTAL_SECONDS", 0.5):
            began = time.monotonic()
            self.assertEqual(self.code(server.url), "timeout")
            self.assertLess(time.monotonic() - began, 2)

    def test_an_answer_dripping_forever_ends_at_the_deadline(self):
        def drip(connection):
            connection.sendall(b"HTTP/1.1 200 OK\r\n")
            while True:
                connection.sendall(b"X: y\r\n")
                time.sleep(0.05)

        server = self.raw(drip)
        with mock.patch.object(self.transport, "TOTAL_SECONDS", 0.6):
            began = time.monotonic()
            self.assertIn(self.code(server.url), ("timeout", "answer_invalid"))
            self.assertLess(time.monotonic() - began, 2)

    def test_a_body_dripping_forever_ends_at_the_deadline(self):
        def drip(connection):
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n")
            while True:
                connection.sendall(b" ")
                time.sleep(0.05)

        server = self.raw(drip)
        with mock.patch.object(self.transport, "TOTAL_SECONDS", 0.6):
            began = time.monotonic()
            self.assertEqual(self.code(server.url), "timeout")
            self.assertLess(time.monotonic() - began, 2)

    def test_the_bounds_are_five_and_fifteen_seconds(self):
        self.assertEqual((self.transport.CONNECT_SECONDS, self.transport.TOTAL_SECONDS), (5.0, 15.0))

    def test_an_untrusted_certificate_gets_no_request(self):
        with tempfile.TemporaryDirectory() as directory:
            fleet = self.fleet(make_certificate(directory))
            self.assertEqual(self.code(fleet.url), "certificate_untrusted")
            self.assertEqual(fleet.requests, [])

    def test_a_peer_that_does_not_speak_tls(self):
        server = self.raw(lambda connection: connection.sendall(b"hello\r\n" * 10))
        self.assertEqual(self.code(server.url.replace("http:", "https:")), "tls_failed")

    def test_a_redirect_is_not_followed(self):
        other = self.fleet()
        fleet = self.fleet()
        fleet.status, fleet.headers = 307, {"Location": other.url + "/observe/v1/report"}
        self.assertEqual(self.post(fleet.url).status, 307)
        self.assertEqual(other.requests, [])

    def test_no_proxy_is_used(self):
        fleet = self.fleet()
        proxies = {"http_proxy": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}
        with mock.patch.dict("os.environ", proxies):
            self.assertEqual(self.post(fleet.url).status, 200)

    def test_a_ten_mebibyte_answer_is_not_read(self):
        fleet = self.fleet()
        fleet.body = b" " * (10 * 1024 * 1024)
        self.assertEqual(self.code(fleet.url), "answer_too_large")

    def test_what_is_received_counts_and_not_a_length_the_answer_declares(self):
        """A chunk of length -1 makes http.client read to the end of the connection."""
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        for start in (head + b"-1\r\n", b"HTTP/1.1 200 OK\r\n\r\n", b"HTTP/1.1 200 OK\r\nX: "):
            sent = []

            def pour(connection, start=start, sent=sent):
                connection.sendall(start)
                for _ in range(20000):  # 80 MB, if anybody took it
                    connection.sendall(b"{" * 4096)
                    sent.append(4096)

            with self.subTest(start[-20:]):
                began = time.monotonic()
                self.assertIn(self.code(self.raw(pour).url), ("answer_too_large", "answer_invalid"))
                self.assertLess(time.monotonic() - began, 2)
                self.assertLess(sum(sent), 20 * 1024 * 1024)  # the rest is the system's buffers

    def test_the_limit_is_for_everything_and_exact(self):
        head = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n"
        room = self.transport.MAX_ANSWER_BYTES - len(head % 10000)
        for size, fits in ((room, True), (room + 1, False)):
            body = b'{"a": "' + b"x" * (size - 9) + b'"}'
            self.assertEqual(len(body), size)
            server = self.raw(lambda connection, body=body: connection.sendall(head % size + body))
            with self.subTest(size):
                if fits:
                    self.assertEqual(self.post(server.url).status, 200)
                else:
                    self.assertEqual(self.code(server.url), "answer_too_large")

    def test_malformed_answers(self):
        fleet = self.fleet()
        for body in (b"<html>", b"[]", b"\xff\xfe", b"[" * 60000, b""):
            fleet.body = body
            with self.subTest(body[:8]):
                self.assertIsNone(self.post(fleet.url).body)
        server = self.raw(lambda connection: connection.sendall(b"nonsense\r\n\r\n"))
        self.assertIn(self.code(server.url), ("answer_invalid", "unreachable"))

    def test_retry_after_is_read_as_seconds_only(self):
        fleet = self.fleet()
        fleet.status = 429
        for text, expected in (("120", 120), ("-5", None), ("Wed, 21 Oct", None), ("9" * 12, None)):
            fleet.headers = {"Retry-After": text}
            with self.subTest(text):
                self.assertEqual(self.post(fleet.url).retry_after, expected)

    def test_a_token_of_another_form_is_never_sent(self):
        fleet = self.fleet()
        with self.assertRaises(self.transport.TransportError):
            self.post(fleet.url, "x\r\nX-Injected: 1")
        self.assertEqual(fleet.requests, [])


if __name__ == "__main__":
    unittest.main()
