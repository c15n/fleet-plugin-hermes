"""A skill's files leave only when Fleet asked for that very skill (ADR-0063, ADR-0073): what is
asked for, what is read, what is held back, and what a refusal means for the next round.

The reporter, its requests and the files are real; the shared vectors hold the rules to Fleet's.
"""

import base64
import contextvars
import hashlib
import json
import os
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tests.support import FakeContext, PluginCase, examples, make_certificate, part

DEPLOYMENT = "3f2b8c1e-7d4a-4e6b-9c05-1a2b3c4d5e6f"
UPLOADS = "/observe/v1/skill-contents"
REPORT = "/observe/v1/report"
MADE_UP_TOKEN = "gh" + "p_" + "a1" * 15


def vectors(name):
    return json.loads((examples("skill-contents") / f"{name}.vectors.json").read_text("utf-8"))


def expanded(path):
    """A path of the vectors: text, or an object that repeats one."""
    if isinstance(path, str):
        return path
    return path["text"] * path["repeat"] + path.get("then", "")


class SharedVectors(unittest.TestCase):
    def test_paths(self):
        accepts = part("contract").is_skill_path
        listed = vectors("paths")
        self.assertGreater(len(listed["refused"]), 30)
        for verdict in ("accepted", "refused"):
            for path in map(expanded, listed[verdict]):
                with self.subTest(verdict, path=path[:40]):
                    self.assertEqual(accepts(path), verdict == "accepted")

    def test_uploads(self):
        contract = part("contract")
        for case in vectors("uploads")["cases"]:
            with self.subTest(case["name"]):
                try:
                    contract.check_skill_content(case["body"])
                    valid = True
                except contract.ContractError:
                    valid = False
                self.assertEqual(valid, case["valid"])

    def test_secrets(self):
        find = part("secret_patterns").find_secret
        cases = vectors("secrets")["cases"]
        self.assertGreater(len(cases), 50)
        for case in cases:
            with self.subTest(case["name"]):
                data = "".join(case["parts"]).encode(case.get("encoding", "utf-8"))
                self.assertEqual(find(data), case["code"])
                self.assertEqual(find(b"a\n" + data + b"\nb"), case["code"])

    def test_the_hash_is_made_of_what_is_sent(self):
        inventory = part("inventory")
        for case in vectors("hash")["cases"]:
            with self.subTest(case["name"]), tempfile.TemporaryDirectory() as made:
                for file in case["files"]:
                    data = base64.b64decode(file["base64"]) if "base64" in file else file["text"].encode()
                    for n in range(file.get("count", 1)):
                        target = Path(made) / file["path"].replace("{n}", str(n))
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(data)
                self.assertEqual(inventory.directory_hash(made), case["hash"])
                if case["hash"] is None:
                    continue
                again = hashlib.sha256()
                for path, data, _executable in inventory.visible_files(made):
                    inventory.add_file(again, path, data)
                self.assertEqual(again.hexdigest(), case["hash"])

    def test_the_search_for_secrets_takes_linear_time(self):
        """It runs in the agent's process. The hostile texts of Fleet's own test, 1 MiB each. Measured
        in CPU time: on a busy machine the wall clock counts the waiting, too."""
        find, size = part("secret_patterns").find_secret, 1024 * 1024
        for unit in (
            b"a", b"token", b"token ", b"token: ", b"://a:", b"-eyJ", b".eyJaaaaaaaa", b"curl ",
            b"curl -u ", b"-----BEGIN ", b"Basic aaaa", b"123456789:", b"password|", b"|token",
            b"_", b"sk-", b"?token=", b"${", b"token=${", b"\n|", b"api_key=`", b"a\0",
        ):  # fmt: skip
            text = (unit * (size // len(unit) + 1))[:size]
            with self.subTest(unit):
                began = time.thread_time()
                find(text)
                self.assertLess(time.thread_time() - began, 5)


class Wanted(unittest.TestCase):
    def test_every_shared_answer_gets_the_listed_number_of_skills(self):
        directory, counts = examples("answers"), []
        for case in json.loads((directory / "cases.json").read_text("utf-8"))["cases"]:
            if case["kind"] != "answer":
                continue
            with self.subTest(case["file"]):
                body = json.loads((directory / case["file"]).read_text("utf-8"))
                counts.append(case["plugin"].get("skills", 0))
                uploads = part("uploads")
                self.assertEqual(len(uploads.wanted(body, uploads.SKILL)), counts[-1])
        self.assertIn(2, counts)

    def test_a_list_that_is_not_whole_asks_for_nothing(self):
        uploads, good = part("uploads"), "a" * 64

        def wanted(answer):
            return uploads.wanted(answer, uploads.SKILL)

        self.assertEqual(wanted({"skills_wanted": [good, good]}), [good])
        for answer in (
            None, [], {}, {"skills_wanted": good}, {"skills_wanted": []}, {"skills_wanted": {good: 1}},
            {"skills_wanted": [good, None]}, {"skills_wanted": [good, "../../.env"]},
            {"skills_wanted": [good + "\n"]}, {"skills_wanted": [good.upper()]},
            {"skills_wanted": [good], "next": None}, {"skills_wanted": [good], "next": {}},
        ):  # fmt: skip
            with self.subTest(answer):
                self.assertEqual(wanted(answer), [])


class SkillsCase(PluginCase):
    """The default profile, enrolled. Fleet answers each report with `self.ask(hashes of the
    report)` and each upload with `self.answer`."""

    def setUp(self):
        super().setUp()
        scope = self.hermes.scope()
        self.home = scope.__enter__()
        self.addCleanup(scope.__exit__)
        self.server = self.fleet()
        self.here = self.enrolled(self.server.url)
        self.shared = True
        self.ask = lambda hashes: list(hashes.values())
        self.answer = (200, {"result": "stored"})
        self.on_upload = lambda request: None
        self.on_report = lambda request: None
        self.server.before = self.before
        self.later = 0.0  # seconds the uploads' clock is ahead
        clock = mock.Mock(monotonic=lambda: time.monotonic() + self.later)
        patcher = mock.patch.object(part("uploads"), "time", clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.made = part("reporter").Reporter(
            self.here, lambda: (True, 5, True), None, lambda: self.shared
        )
        self.addCleanup(self._release, self.made)

    def before(self, request):
        self.server.headers = {}
        if request.path == UPLOADS:
            self.on_upload(request)
            self.server.status, self.server.body = self.answer
            return
        self.on_report(request)
        items = request.json["inventory"]["skills"]["items"]
        asked = self.ask({item["name"]: item["hash"] for item in items})
        self.server.status, self.server.body = 200, {"deployment_id": DEPLOYMENT}
        if asked:
            self.server.body["skills_wanted"] = asked

    def report(self):
        """One more report, due now, and the uploads that followed it."""
        before = len(self.server.requests)
        self.made._sent_at = None
        self.made.cycle()
        return [r for r in self.server.requests[before:] if r.path == UPLOADS]

    def files(self, request):
        return {f["path"]: base64.b64decode(f["content"]) for f in request.json["files"]}


class Sent(SkillsCase):
    def test_exactly_the_visible_files_of_the_skill_that_was_asked_for(self):
        marker = f"FLEET-MARKER-{uuid.uuid4().hex}"
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text(marker)
        skill = self.add_skill(self.home, "asked", body="Hello, Käse")
        (skill / "scripts").mkdir()
        (skill / "scripts/run.py").write_bytes(b"#!/bin/sh\n\xff\x00")
        (skill / "scripts/run.py").chmod(0o755)
        (skill / "leer.txt").write_bytes(b"")
        # What must stay: hidden, linked, compiled, a pipe, and everything outside the folder.
        (skill / ".env").write_text(marker)
        (skill / ".git").mkdir()
        (skill / ".git/config").write_text(marker)
        (skill / "scripts/__pycache__").mkdir()
        (skill / "scripts/__pycache__/run.pyc").write_text(marker)
        (skill / "link.txt").symlink_to(outside / "secret.txt")
        (skill / "linked").symlink_to(outside)
        os.mkfifo(skill / "pipe")
        self.add_skill(self.home, "not-asked", body=marker)
        (self.home / ".env").write_text(marker)
        (self.home / "SOUL.md").write_text(marker)
        (self.home / "memories").mkdir()
        (self.home / "memories/MEMORY.md").write_text(marker)
        with sqlite3.connect(self.home / "state.db") as sessions:
            sessions.execute("create table messages (content text)")
            sessions.execute("insert into messages values (?)", (marker,))
        sessions.close()
        self.ask = lambda hashes: [hashes["asked"]]
        (upload,) = self.report()
        self.assertEqual(
            self.files(upload),
            {
                "SKILL.md": (skill / "SKILL.md").read_bytes(),
                "leer.txt": b"",
                "scripts/run.py": b"#!/bin/sh\n\xff\x00",
            },
        )
        self.assertEqual(
            {f["path"]: f["executable"] for f in upload.json["files"]},
            {"SKILL.md": False, "leer.txt": False, "scripts/run.py": True},
        )
        self.assertEqual(set(upload.json), {"hash", "files"})
        self.assertTrue(all(set(f) == {"path", "executable", "content"} for f in upload.json["files"]))
        sent = b"".join(r.body + repr(r.headers).encode() for r in self.server.requests)
        sent += b"".join(data for data in self.files(upload).values())
        self.assertNotIn(marker.encode(), sent)
        self.assertNotIn(base64.b64encode(marker.encode())[:24], sent)
        self.assertIn("skill_contents", self.server.reports()[0].json["capabilities"])

    def test_nothing_without_a_whole_question_about_a_skill_of_this_report(self):
        self.add_skill(self.home, "mine")
        unknown = hashlib.sha256(b"something else").hexdigest()
        for what, ask in (
            ("not asked", lambda hashes: []),
            ("a hash the report did not name", lambda hashes: [unknown]),
            ("a name", lambda hashes: ["mine"]),
            ("a path", lambda hashes: ["../../.env"]),
            ("one entry of another form", lambda hashes: [hashes["mine"], "x"]),
            ("too many", lambda hashes: [hashes["mine"], *(f"{n}" * 64 for n in range(5))]),
        ):
            self.ask = ask
            with self.subTest(what):
                self.assertEqual(self.report(), [])
        self.ask = lambda hashes: [unknown, hashes["mine"]]
        self.assertEqual(len(self.report()), 1)  # the anchor: the known one of the two

    def test_nothing_beside_next_or_with_another_status(self):
        self.add_skill(self.home, "mine")
        original = self.server.before

        def also(change):
            def before(request):
                original(request)
                change()

            self.server.before = before

        also(lambda: self.server.body.update(next={"action": "sleep", "seconds": 60}))
        self.assertEqual(self.report(), [])
        for status in (201, 400, 401, 500):
            also(lambda status=status: setattr(self.server, "status", status))
            self.made._memory = {}
            with self.subTest(status):
                self.assertEqual(self.report(), [])

    def test_only_what_the_agent_wrote_or_changed(self):
        """Not a hub's, a plugin's or another directory's skill, even when Fleet asks for it."""
        home = self.home
        for name in ("own", "from-hub", "changed"):
            self.add_skill(home, name, body=name)
        (home / "skills/.hub").mkdir()
        (home / "skills/.hub/lock.json").write_text(json.dumps({"installed": {"from-hub": {}}}))
        (home / "skills/.bundled_manifest").write_text("changed:1\n")
        elsewhere, plugins = self.directory / "shared", home / "plugins/some/skills"
        for root, name in ((elsewhere, "external"), (plugins, "of-a-plugin")):
            (root / name).mkdir(parents=True)
            (root / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n{name}")
        tools = sys.modules["tools.skills_tool"]
        tools.skill_search_dirs = lambda: (
            [(1, home / "skills"), (2, elsewhere), (3, plugins)], home / "skills",
        )  # fmt: skip
        names = ("own", "from-hub", "changed", "external", "of-a-plugin")
        tools.find_all_skills = lambda: [{"name": name, "category": None} for name in names]
        self.assertEqual(
            {self.files(u)["SKILL.md"].splitlines()[-1] for u in self.report()}, {b"own", b"changed"}
        )
        items = self.server.reports()[0].json["inventory"]["skills"]["items"]
        self.assertEqual(
            {i["name"]: i["tier"] for i in items},
            dict(zip(names, ("local", "hub", "hermes", "external", "plugin"))),
        )
        self.assertTrue(all(i["hash"] for i in items))  # the anchor: Fleet asked for all five

    def test_nothing_when_a_file_changed_since_the_report(self):
        skill = self.add_skill(self.home, "moving")
        secret = self.home / "secret.txt"
        secret.write_text("the new content")

        def replaced_by_a_link():
            os.unlink(skill / "SKILL.md")
            (skill / "SKILL.md").symlink_to(secret)

        for change in (
            lambda: (skill / "SKILL.md").write_text("---\nname: moving\n---\nOther"),
            lambda: (skill / "new.txt").write_text("more"),
            replaced_by_a_link,
        ):
            self.on_report = lambda _request, change=change: change()
            self.assertEqual(self.report(), [])

    def test_share_skills_keeps_everything_in(self):
        self.add_skill(self.home, "mine")
        self.shared = False
        self.assertEqual(self.report(), [])
        self.assertNotIn("skill_contents", self.server.reports()[0].json["capabilities"])
        # switched off between the report and the upload, and between two uploads
        self.shared = True
        self.on_report = lambda _request: setattr(self, "shared", False)
        self.assertEqual(self.report(), [])
        self.on_report = lambda _request: None
        self.shared = True
        self.add_skill(self.home, "second", body="another")
        self.on_upload = lambda _request: setattr(self, "shared", False)
        self.assertEqual(len(self.report()), 1)

    def test_only_true_shares(self):
        context = FakeContext(self.hermes)
        share = part("host").share_skills
        self.assertIs(share(context), True)
        for value, expected in ((True, True), (False, False), ("false", False), (None, False),
                                ("true", False), (1, False)):  # fmt: skip
            entry = {"agent-fleet": {"settings": {"share_skills": value}}}
            self.hermes.settings()["plugins"] = {"entries": entry}
            with self.subTest(value):
                self.assertIs(share(context), expected)
        self.assertEqual(self.reporter(self.here)._share_skills(), False)  # nobody said so

    def test_the_largest_skill_stays_below_fleets_limit(self):
        skill = self.home / "skills/large"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: large\n---\n")
        quoted = '"' * 200
        deep = skill / quoted / quoted
        deep.mkdir(parents=True)
        for n in range(498):
            (deep / f"{n:03}{chr(34) * 100}").write_bytes(b"")
        rest = 1024 * 1024 - (skill / "SKILL.md").stat().st_size
        (skill / "data.bin").write_bytes(b"\xff" * rest)
        (upload,) = self.report()
        self.assertEqual(len(upload.json["files"]), 500)
        self.assertLess(len(upload.body), 2 * 1024 * 1024)
        self.assertNotIn(b"\\u", part("uploads").encode({"path": "Käse"}))
        with open(skill / "data.bin", "ab") as file:
            file.write(b"x")
        (upload,) = self.report()
        self.assertEqual(set(upload.json), {"hash", "withheld"})
        self.assertEqual(upload.json["withheld"], "too_large")


class HeldBack(SkillsCase):
    def code(self):
        (upload,) = self.report()
        self.assertEqual(set(upload.json), {"hash", "withheld"})
        return upload.json["withheld"]

    def test_a_secret_sends_only_its_kind(self):
        skill = self.add_skill(self.home, "leaky", body=f"Use {MADE_UP_TOKEN} here")
        self.assertEqual(self.code(), "secret_token")
        (skill / "SKILL.md").write_text("---\nname: leaky\n---\nx")
        (skill / f"{MADE_UP_TOKEN}.txt").write_text("x")
        self.assertEqual(self.code(), "secret_token")
        (skill / f"{MADE_UP_TOKEN}.txt").unlink()
        (skill / "a.txt").write_text("**Passwort:** " + "hunter" + "22x")
        self.assertEqual(self.code(), "secret_assignment")
        everything = b"".join(r.body for r in self.server.requests) + "\n".join(self.log.lines).encode()
        for path in self.here.data_dir.glob("*"):
            everything += path.read_bytes()
        for planted in (MADE_UP_TOKEN, "hunter" + "22x", "leaky.txt"):
            self.assertNotIn(planted.encode(), everything)

    def test_a_path_fleet_refuses(self):
        skill = self.add_skill(self.home, "odd")
        for name in ("a:b", "a\nb", "a\u202eb", "a\\b"):
            (skill / name).write_text("x")
            with self.subTest(name):
                self.assertEqual(self.code(), "name_unsupported")
            (skill / name).unlink()
        self.assertEqual(len(self.files(self.report()[0])), 1)

    def test_a_skill_file_that_is_a_link(self):
        skill = self.home / "skills/linked"
        skill.mkdir(parents=True)
        (self.home / "elsewhere.md").write_text("---\nname: linked\n---\nELSEWHERE")
        (skill / "SKILL.md").symlink_to(self.home / "elsewhere.md")
        (skill / "a.txt").write_text("x")
        self.assertEqual(self.code(), "unreadable")
        self.assertNotIn(b"ELSEWHERE", self.server.requests[-1].body)

    def test_the_skills_directory_itself_is_no_skill(self):
        (self.home / "skills").mkdir()
        (self.home / "skills/SKILL.md").write_text("---\nname: everything\n---\n")
        self.add_skill(self.home, "from-hub")
        self.ask = lambda hashes: [hashes["everything"]]
        self.assertEqual(self.code(), "unreadable")


class Refused(SkillsCase):
    """What an answer to an upload means, in the operator's three groups, and a 401."""

    def setUp(self):
        super().setUp()
        self.skill = self.add_skill(self.home, "mine")

    def test_a_final_refusal_of_these_files_is_not_repeated(self):
        for answer in (
            (400, {"error": "invalid_request"}),
            (413, {"error": "payload_too_large"}),
            (409, {"error": "skill_hash_mismatch"}),
        ):
            with self.subTest(answer):
                (self.skill / "SKILL.md").write_text(f"---\nname: mine\n---\n{answer}")
                self.answer = answer
                self.assertEqual(len(self.report()), 1)
                self.later += 2 * 24 * 3600
                self.assertEqual(self.report(), [])  # though Fleet asks again
        # it held for that content only, and did not stop the round for others
        self.add_skill(self.home, "second", body="another")
        (self.skill / "SKILL.md").write_text("---\nname: mine\n---\nnew")
        self.assertEqual(len(self.report()), 2)
        self.assertEqual(self.report(), [])
        # a new start of the plugin tries once more
        self.made._skill_sender.forget()
        self.assertEqual(len(self.report()), 2)

    def test_a_temporary_refusal_waits_and_is_sent_again(self):
        self.add_skill(self.home, "second", body="another")
        for answer in (
            (409, {"error": "skills_busy"}),
            (429, {"error": "rate_limited"}),
            (500, {"error": "internal"}),
            (502, b"<html>"),
            (404, b"404 page not found"),
        ):
            with self.subTest(answer):
                self.answer = answer
                self.assertEqual(len(self.report()), 1)  # the round ends with the first
                self.later += 4 * 60
                self.assertEqual(self.report(), [])  # it waits; the reports go on
                self.assertEqual(self.kept(self.here)["result"], "reported")
                self.later += 3 * 60
                self.answer = (200, {"result": "stored"})
                self.assertEqual(len(self.report()), 2)
        self.assertEqual(self.made._skill_sender._refused, set())

    def test_the_waits_grow_and_fleet_may_name_one(self):
        self.answer = (503, {})
        for minutes in (5, 10, 20, 40, 50, 50):
            self.assertEqual(len(self.report()), 1)
            self.later += minutes * 60 - 5
            self.assertEqual(self.report(), [])
            self.later += 11 * 60
        self.made._skill_sender.forget()
        original = self.server.before

        def before(request):
            original(request)
            if request.path == UPLOADS:
                self.server.headers = {"Retry-After": "7200"}

        self.server.before = before
        self.assertEqual(len(self.report()), 1)
        self.later += 7000
        self.assertEqual(self.report(), [])
        self.later += 300
        self.assertEqual(len(self.report()), 1)

    def test_no_connection_is_temporary_too(self):
        failure = part("transport").TransportError
        original, tried = part("transport").post, []

        def post(origin, path, *words, **more):
            if path != UPLOADS:
                return original(origin, path, *words, **more)
            tried.append(path)
            raise failure("unreachable")

        with mock.patch.object(part("transport"), "post", post):
            self.report()
            self.report()
        self.assertEqual(len(tried), 1)
        self.assertIn("agent-fleet: skill_upload_unreachable", self.log.lines)
        self.later += 7 * 60
        self.assertEqual(len(self.report()), 1)

    def test_a_skill_not_wanted_is_dropped_and_sent_when_asked_again(self):
        self.add_skill(self.home, "second", body="another")
        self.answer = (409, {"error": "skill_not_wanted"})
        self.assertEqual(len(self.report()), 2)  # neither ends the round …
        self.assertEqual(len(self.report()), 2)  # … nor waits, nor bars the content
        self.ask = lambda hashes: []
        self.assertEqual(self.report(), [])

    def test_a_401_is_what_it_is_for_a_report(self):
        self.add_skill(self.home, "second", body="another")
        self.answer = (401, {"error": "unauthorized"})
        self.assertEqual(len(self.report()), 1)
        kept = self.kept(self.here)
        self.assertEqual(kept["result"], "unauthorized")
        self.assertGreaterEqual(kept["wait"], 24 * 3600)
        before = len(self.server.requests)
        self.report()
        self.assertEqual(len(self.server.requests), before)  # no report either, for a day
        self.made._memory = {}
        self.answer = (401, {"error": "unauthorized", "next": {"action": "stop"}})
        self.assertEqual(len(self.report()), 1)
        self.assertEqual(self.kept(self.here)["stopped"], "revoked")
        self.assertFalse((self.here.data_dir / "shared.json").exists())


class Guest(SkillsCase):
    """An upload never holds up the agent, the next report or Hermes' unloading."""

    def test_an_upload_nobody_answers_ends_with_its_round(self):
        self.add_skill(self.home, "mine")
        release = threading.Event()
        self.addCleanup(release.set)
        self.on_upload = lambda _request: release.wait(10)
        with (
            mock.patch.object(part("uploads"), "ROUND_SECONDS", 0.6),
            mock.patch.object(part("uploads"), "LEAST_SECONDS", 0.1),
        ):
            began = time.monotonic()
            self.assertEqual(len(self.report()), 1)
            self.assertLess(time.monotonic() - began, 3)
        self.assertIn("agent-fleet: skill_upload_timeout", self.log.lines)
        self.assertEqual(self.kept(self.here)["result"], "reported")
        self.assertEqual(self.report(), [])
        self.assertEqual(len(self.server.reports()), 2)

    def test_a_round_begins_no_upload_it_has_no_time_for(self):
        for name in ("a", "b", "c"):
            self.add_skill(self.home, name, body=name)
        self.on_upload = lambda _request: setattr(self, "later", self.later + 25)
        self.assertEqual(len(self.report()), 2)
        self.assertEqual(self.made._skill_sender._failures, 0)

    def test_unloading_ends_an_upload_that_waits(self):
        self.add_skill(self.home, "mine")
        release, arrived = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.on_upload = lambda _request: (arrived.set(), release.wait(20))
        done = threading.Event()
        context = contextvars.copy_context()

        def run():
            context.run(self.made.cycle)
            done.set()

        threading.Thread(target=run, daemon=True).start()
        self.assertTrue(arrived.wait(10))
        began = time.monotonic()
        self.made.stop()
        self.assertTrue(done.wait(5))
        self.assertLess(time.monotonic() - began, 3)
        self.assertNotIn("skill_upload", "\n".join(self.log.lines))

    def test_a_peer_that_takes_nothing_or_little_ends_in_time(self):
        """Also over TLS, where every record would otherwise get the whole time anew."""
        transport = part("transport")
        data = b"x" * (8 * 1024 * 1024)

        def nothing(connection):
            time.sleep(4)

        def slowly(connection):  # every piece gets through soon, the whole would take minutes
            while connection.recv(16 * 1024):
                time.sleep(0.05)

        with tempfile.TemporaryDirectory() as directory:
            certificate = make_certificate(directory)
            serving = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            serving.load_cert_chain(*certificate)
            trusting = ssl.create_default_context(cafile=certificate[0])

            def over_tls(serve):
                def secured(connection):
                    with serving.wrap_socket(connection, server_side=True) as inside:
                        serve(inside)

                return secured

            for serve, scheme in (
                (nothing, "http:"), (slowly, "http:"),
                (over_tls(nothing), "https:"), (over_tls(slowly), "https:"),
            ):  # fmt: skip
                url = self.raw(serve).url.replace("http:", scheme)
                for stopped in (None, lambda: False):
                    with (
                        self.subTest(scheme, stopped=stopped is not None),
                        mock.patch.object(transport.ssl, "create_default_context", lambda: trusting),
                    ):
                        began = time.monotonic()
                        with self.assertRaises(transport.TransportError) as caught:
                            transport.post(url, UPLOADS, data, "x", None, 1.5, stopped)
                        self.assertEqual(caught.exception.code, "timeout")
                        self.assertLess(time.monotonic() - began, 3)

    def test_a_large_body_arrives_whole_over_tls(self):
        transport = part("transport")
        data = json.dumps({"a": "xyz" * 500_000}).encode()
        with tempfile.TemporaryDirectory() as directory:
            certificate = make_certificate(directory)
            trusting = ssl.create_default_context(cafile=certificate[0])
            fleet = self.fleet(certificate)
            with mock.patch.object(transport.ssl, "create_default_context", lambda: trusting):
                answer = transport.post(fleet.url, UPLOADS, data, "x", None, 20, lambda: False)
        self.assertEqual(answer.status, 200)
        self.assertEqual(fleet.requests[0].body, data)


if __name__ == "__main__":
    unittest.main()
