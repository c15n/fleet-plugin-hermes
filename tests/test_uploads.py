"""What a cron job does and why it failed leaves only when Fleet asked for that very text (ADR-0074):
what is asked for, what is sent, what a refusal means, and that jobs and skills together hold up
neither each other for long nor the next report, an update or Hermes' unloading. The sender's own
rules are tested with the skills (`test_skills.py`); here they hold for the jobs as well.

The reporter, its requests, the job file and the skills are real.
"""

import contextvars
import hashlib
import json
import threading
import time
import unittest
from unittest import mock

from tests.support import PluginCase, examples, part
from tests.test_jobs import AT, TOKEN, event_hash, failed, job

REPORT = "/observe/v1/report"
JOBS = "/observe/v1/job-contents"
SKILLS = "/observe/v1/skill-contents"


class Wanted(unittest.TestCase):
    def test_every_shared_answer_gets_the_listed_number_of_jobs(self):
        uploads, directory, counts = part("uploads"), examples("answers"), []
        for case in json.loads((directory / "cases.json").read_text("utf-8"))["cases"]:
            if case["kind"] != "answer":
                continue
            with self.subTest(case["file"]):
                body = json.loads((directory / case["file"]).read_text("utf-8"))
                counts.append(case["plugin"].get("jobs", 0))
                self.assertEqual(len(uploads.wanted(body, uploads.JOB)), counts[-1])
        self.assertIn(10, counts)

    def test_one_broken_list_costs_only_its_own_kind(self):
        uploads, good = part("uploads"), "a" * 64
        answer = {"skills_wanted": ["../../.env"], "jobs_wanted": [good]}
        self.assertEqual(uploads.wanted(answer, uploads.JOB), [good])
        self.assertEqual(uploads.wanted(answer, uploads.SKILL), [])

    def test_a_text_that_does_not_make_its_hash_never_leaves(self):
        """The shared uploads: what Fleet answers with a 409 is refused here already."""
        contract, seen = part("contract"), set()
        vectors = examples("job-contents") / "uploads.vectors.json"
        for case in json.loads(vectors.read_text("utf-8"))["cases"]:
            body = {"hash": case["hash"], "text": "".join(case["parts"])}
            with self.subTest(case["name"]):
                try:
                    contract.check_job_content(body)
                    named = True
                except contract.ContractError:
                    named = False
                self.assertEqual(named, case["is"] is not None)
                seen.add(case["is"])
        self.assertEqual(seen, {"definition", "event", None})
        text = '{"a":1}'
        digest = hashlib.sha256(text.encode()).hexdigest()
        contract.check_job_content({"hash": digest, "text": text})
        for body in ({"hash": digest}, {"hash": digest, "text": None}, {"hash": "x", "text": text},
                     {"hash": digest, "text": text, "more": 1}, [], None):  # fmt: skip
            with self.assertRaises(contract.ContractError):
                contract.check_job_content(body)


class UploadCase(PluginCase):
    """The default profile, enrolled, with jobs and skills. Fleet answers each report with
    `self.ask(report)` and an upload with `self.answers[path]`."""

    def setUp(self):
        super().setUp()
        scope = self.hermes.scope()
        self.home = scope.__enter__()
        self.addCleanup(scope.__exit__)
        self.path = self.home / "cron" / "jobs.json"
        self.path.parent.mkdir()
        self.server = self.fleet()
        self.here = self.enrolled(self.server.url)
        self.settings, self.shared = (True, 5, True), True
        self.ask = self.everything
        self.answers = {JOBS: (200, {"result": "stored"}), SKILLS: (200, {"result": "stored"})}
        self.on = lambda request: None
        self.server.before = self.before
        self.later = 0.0  # seconds the uploads' clock is ahead
        clock = mock.Mock(monotonic=lambda: time.monotonic() + self.later)
        patcher = mock.patch.object(part("uploads"), "time", clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.made = part("reporter").Reporter(
            self.here, lambda: self.settings, None, lambda: True, lambda: self.shared
        )
        self.addCleanup(self._release, self.made)

    @staticmethod
    def hashes(report):
        found = []
        for one in report["schedules"]["jobs"]:
            found += [*([one["definition"]] if "definition" in one else []), *one.get("events", ())]
        return found

    def everything(self, report):
        """All of both kinds the report names, as many as Fleet may ask for."""
        skills = [item["hash"] for item in report["inventory"]["skills"]["items"]]
        asked = {"jobs_wanted": self.hashes(report)[:10], "skills_wanted": skills[:5]}
        return {key: value for key, value in asked.items() if value}

    def before(self, request):
        self.on(request)
        self.server.headers = {}
        if request.path == REPORT:
            self.server.status, self.server.body = 200, self.ask(request.json)
        else:
            self.server.status, self.server.body = self.answers[request.path]

    def write(self, *jobs):
        self.path.write_text(json.dumps({"jobs": list(jobs)}))

    def report(self):
        """One more report, due now; the uploads that followed it."""
        before = len(self.server.requests)
        self.made._sent_at = None
        self.made.cycle()
        return [r for r in self.server.requests[before:] if r.path != REPORT]

    def sent(self, path=JOBS):
        return [r for r in self.report() if r.path == path]


class Sent(UploadCase):
    def test_exactly_the_texts_that_were_asked_for(self):
        marker, once = "MARKER-NOT-ASKED", "MARKER-ONCE"
        self.write(
            job(prompt="Say hello, Käse", **failed("exit 1\nlooking")),
            job(id="b2", prompt=marker, **failed(marker)),
            job(id="c3", prompt=once, schedule={"kind": "once", "run_at": AT}, **failed(once)),
            job(id="d4", prompt=once, repeat={"times": 1, "completed": 0}, **failed(once)),
        )
        self.ask = lambda report: {"jobs_wanted": self.hashes(report)[:2]}
        definition, event = self.report()
        self.assertEqual([definition.path, event.path], [JOBS, JOBS])
        for request in (definition, event):
            self.assertEqual(set(request.json), {"hash", "text"})
            self.assertTrue(request.headers["Authorization"].startswith("Bearer fleetobs_"))
        self.assertEqual(definition.json["hash"], hashlib.sha256(definition.json["text"].encode()).hexdigest())
        self.assertEqual(json.loads(definition.json["text"])["prompt"], "Say hello, Käse")
        self.assertEqual(event.json["hash"], event_hash("run_failed"))
        self.assertEqual(json.loads(event.json["text"])["text"], "exit 1\nlooking")
        everything = b"".join(r.body for r in self.server.requests) + "\n".join(self.log.lines).encode()
        for path in self.here.data_dir.iterdir():
            everything += path.read_bytes()
        for never in (marker, once):
            self.assertNotIn(never.encode(), everything)
        self.assertNotIn(b"looking", "\n".join(self.log.lines).encode())
        self.assertNotIn(b"\\u", definition.body)

    def test_nothing_without_a_whole_question_about_this_report(self):
        self.write(job(**failed("x")))
        self.report()
        earlier = self.hashes(self.server.reports()[0].json)[0]  # of a definition that changes now
        self.write(job(prompt="Another", **failed("x")))
        unknown = hashlib.sha256(b"something else").hexdigest()
        for what, answer in (
            ("not asked", {}),
            ("a hash the report did not name", {"jobs_wanted": [unknown]}),
            ("one an earlier report named", {"jobs_wanted": [earlier]}),
            ("a job's id", {"jobs_wanted": ["2629ae742937"]}),
            ("one entry of another form", {"jobs_wanted": [event_hash("run_failed"), "x"]}),
            ("too many", {"jobs_wanted": [event_hash("run_failed"), *(f"{n:x}" * 64 for n in range(10))]}),
            ("as a skill", {"skills_wanted": [event_hash("run_failed")]}),
            ("beside sleep", {"jobs_wanted": [event_hash("run_failed")], "next": {"action": "sleep", "seconds": 60}}),
            ("beside anything", {"jobs_wanted": [event_hash("run_failed")], "next": None}),
        ):  # fmt: skip
            self.ask = lambda _report, answer=answer: answer
            with self.subTest(what):
                self.made._memory = {}
                self.assertEqual(self.report(), [])
        self.made._memory = {}
        self.ask = lambda _report: {"jobs_wanted": [unknown, event_hash("run_failed")]}
        self.assertEqual(len(self.report()), 1)  # the anchor: the known one of the two

    def test_nothing_after_another_status(self):
        self.write(job())
        for status in (201, 400, 401, 404, 500):
            self.server.before = lambda request, status=status: (
                self.before(request), setattr(self.server, "status", status),
            )  # fmt: skip
            self.made._memory = {}
            with self.subTest(status):
                self.assertEqual(self.report(), [])

    def test_what_is_sent_is_what_was_reported(self):
        """Hermes writes the job file while the report is under way, and between two uploads."""
        self.write(job(prompt="First", **failed("first failure")))

        def overwritten(_request):
            self.write(job(prompt="Second", **failed("second failure")))

        self.on = overwritten
        texts = [json.loads(r.json["text"]) for r in self.report()]
        self.assertEqual([t.get("prompt", t.get("text")) for t in texts], ["First", "first failure"])

    def test_the_setting_counts_at_the_last_moment(self):
        self.write(job(**failed("x")))
        self.on = lambda request: setattr(self, "shared", False)  # after the report was made
        self.assertEqual(self.report(), [])
        self.assertIn("job_contents", self.server.reports()[0].json["capabilities"])
        self.shared = True
        self.on = lambda request: request.path == JOBS and setattr(self, "shared", False)
        self.assertEqual(len(self.report()), 1)  # between two uploads
        # Off: no capability, no hash, and a Fleet that asks all the same gets nothing.
        self.on = lambda request: None
        known = [event_hash("run_failed")]
        self.ask = lambda _report: {"jobs_wanted": known}
        self.assertEqual(self.report(), [])
        last = self.server.reports()[-1].json
        self.assertNotIn("job_contents", last["capabilities"])
        self.assertEqual(self.hashes(last), [])
        self.assertEqual(self.made._jobs.texts, {})
        # The plugin as a whole switched off meanwhile.
        self.shared, self.ask = True, self.everything
        self.on = lambda request: setattr(self, "settings", (False, 5, True))
        self.assertEqual(self.report(), [])

    def test_share_skills_and_share_jobs_are_two_settings(self):
        self.write(job())
        self.add_skill(self.home, "mine")
        self.shared = False
        self.assertEqual([r.path for r in self.report()], [SKILLS])
        self.shared, self.made._share_skills = True, lambda: False
        self.assertEqual([r.path for r in self.report()], [JOBS])

    def test_a_secret_and_a_chat_never_leave(self):
        (self.home / "scripts").mkdir()
        (self.home / "scripts/leak.py").write_text(f"echo {TOKEN}; exit 1")
        self.write(job(
            script="leak.py", deliver="telegram:-1001234567890", **failed(f"401 for {TOKEN}"),
            last_delivery_error="no route (target telegram:-1001234567890:55)",
        ))  # fmt: skip
        self.assertEqual(len(self.report()), 3)
        everything = b"".join(r.body for r in self.server.requests)
        self.assertNotIn(TOKEN.encode(), everything)
        self.assertNotIn(b"1001234567890", everything)
        self.assertEqual(everything.count(b"secret_token"), 2)


class Refused(UploadCase):
    """No answer of Fleet's makes a loop or a storm."""

    def setUp(self):
        super().setUp()
        self.write(job(**failed("x")), job(id="b2", prompt="Second"))

    def test_a_final_refusal_is_not_repeated(self):
        for answer in ((400, {}), (413, {"error": "payload_too_large"}), (409, {"error": "job_hash_mismatch"})):
            with self.subTest(answer):
                self.made._job_sender.forget()
                self.answers[JOBS] = answer
                self.assertEqual(len(self.report()), 3)  # it holds for one text, not for the others
                for _ in range(3):
                    self.later += 2 * 24 * 3600
                    self.assertEqual(self.report(), [])  # though Fleet asks again

    def test_a_text_nobody_wants_is_asked_and_sent_once_a_report(self):
        self.answers[JOBS] = (409, {"error": "job_not_wanted"})
        for _ in range(3):
            self.assertEqual(len(self.report()), 3)
        self.assertNotIn("refused", "\n".join(self.log.lines))

    def test_a_temporary_refusal_waits_longer_each_time(self):
        for answer in ((409, {"error": "jobs_busy"}), (429, {"error": "rate_limited"}), (503, b"<html>"),
                       (404, b"404 page not found")):  # fmt: skip
            self.made._job_sender.forget()
            self.answers[JOBS] = answer
            for minutes in (5, 10, 20, 40, 50, 50):
                with self.subTest(answer=answer[0], minutes=minutes):
                    self.assertEqual(len(self.report()), 1)  # the round ends with the first
                    self.later += minutes * 60 - 5
                    self.assertEqual(self.report(), [])
                    self.assertEqual(self.kept(self.here)["result"], "reported")
                    self.later += 11 * 60
        self.answers[JOBS] = (200, {"result": "withheld"})
        self.later += 24 * 3600
        self.assertEqual(len(self.report()), 3)

    def test_a_429_may_name_the_wait(self):
        self.answers[JOBS] = (429, {"error": "rate_limited"})

        def before(request):
            self.before(request)
            if request.path == JOBS:
                self.server.headers = {"Retry-After": "7200"}

        self.server.before = before
        self.assertEqual(len(self.report()), 1)
        self.later += 7000
        self.assertEqual(self.report(), [])
        self.later += 300
        self.assertEqual(len(self.report()), 1)

    def test_a_401_ends_everything_for_a_day(self):
        self.add_skill(self.home, "mine")
        self.answers[JOBS] = (401, {"error": "unauthorized"})
        self.assertEqual([r.path for r in self.report()], [JOBS])  # no skill with that token either
        self.assertGreaterEqual(self.kept(self.here)["wait"], 24 * 3600)
        self.assertEqual(self.made._jobs.texts, {})
        before = len(self.server.requests)
        self.report()
        self.assertEqual(len(self.server.requests), before)
        self.made._memory = {}
        self.answers[JOBS] = (401, {"error": "unauthorized", "next": {"action": "stop"}})
        self.assertEqual(len(self.report()), 1)
        self.assertEqual(self.kept(self.here)["stopped"], "revoked")

    def test_each_kind_waits_for_itself(self):
        self.add_skill(self.home, "mine")
        for failing, other in ((JOBS, SKILLS), (SKILLS, JOBS)):
            self.answers = {failing: (503, {}), other: (200, {"result": "stored"})}
            first, second = ([r.path for r in self.report()] for _ in range(2))
            with self.subTest(failing):
                self.assertEqual(first.count(failing), 1)
                self.assertNotIn(failing, second)
                for paths in (first, second):
                    self.assertEqual(paths.count(other), {JOBS: 3, SKILLS: 1}[other])
            self.later += 24 * 3600
        self.assertIn("agent-fleet: job_upload_status_503", self.log.lines)
        self.assertIn("agent-fleet: skill_upload_status_503", self.log.lines)


class Guest(UploadCase):
    """Uploads never hold up the agent, the next report, an update or Hermes' unloading."""

    def hanging(self, *paths):
        release = threading.Event()
        self.addCleanup(release.set)
        self.on = lambda request: request.path in paths and release.wait(20)

    def test_both_kinds_share_one_round(self):
        self.write(*(job(id=f"j{n}", prompt=f"{n}") for n in range(10)))
        for n in range(5):
            self.add_skill(self.home, f"skill-{n}", body=str(n))
        # Every upload takes 10 seconds: at 50 there are less than 15 left.
        self.on = lambda request: request.path != REPORT and setattr(self, "later", self.later + 10)
        self.assertEqual([r.path for r in self.report()], [JOBS] * 5)
        self.on = lambda request: request.path != REPORT and setattr(self, "later", self.later + 4)
        self.assertEqual([r.path for r in self.report()], [JOBS] * 10 + [SKILLS] * 2)

    def test_a_hanging_fleet_costs_one_round_for_both(self):
        self.write(job())
        self.add_skill(self.home, "mine")
        self.hanging(JOBS, SKILLS)
        with (
            mock.patch.object(part("uploads"), "ROUND_SECONDS", 1.0),
            mock.patch.object(part("uploads"), "LEAST_SECONDS", 0.2),
        ):
            began = time.monotonic()
            self.assertEqual([r.path for r in self.report()], [JOBS])
            self.assertLess(time.monotonic() - began, 3)
            self.assertEqual([r.path for r in self.report()], [SKILLS])  # the jobs wait now
            self.assertEqual(self.report(), [])  # and the skills
        self.assertEqual(len(self.server.reports()), 3)
        self.assertEqual(self.kept(self.here)["result"], "reported")

    def test_the_time_of_a_round_comes_from_the_pause(self):
        """The next cycle comes when it would have come without uploads, at the shortest interval too."""
        reporter, uploads = part("reporter"), part("uploads")
        self.assertLessEqual(uploads.ROUND_SECONDS, reporter.CYCLE_SECONDS)
        waits = []

        def wait(seconds):
            waits.append(seconds)
            return len(waits) > 4

        takes = iter((0.0, 20.0, 60.0, 75.0))
        self.made._stop = mock.Mock(wait=wait, is_set=lambda: False)

        def cycle():
            self.made._sending = next(takes)

        with mock.patch.object(self.made, "cycle", cycle):
            self.made.run()
        self.assertEqual(waits, [reporter.FIRST_DELAY_SECONDS, 60.0, 40.0, 0, 0])

    def test_a_cycle_counts_what_its_uploads_took_and_only_that(self):
        self.write(job())
        self.on = lambda request: request.path == JOBS and time.sleep(0.4)
        self.report()
        self.assertGreaterEqual(self.made._sending, 0.4)
        self.made.cycle()  # nothing is due
        self.assertEqual(self.made._sending, 0.0)
        with mock.patch.object(self.made._job_sender, "send", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.report()
        self.assertEqual(self.made._jobs_wanted, [])

    def test_an_offered_update_goes_first(self):
        self.write(job())
        offer = {"action": "update", "version": "9.9.9", "commit": "c" * 40}
        self.ask = lambda report: {**self.everything(report), "next": offer}
        with mock.patch.object(self.made, "_update") as update:
            self.assertEqual(self.report(), [])
        update.assert_called_once_with(("9.9.9", "c" * 40))

    def test_unloading_ends_an_upload_that_waits_and_begins_no_other(self):
        self.write(job(**failed("x")))
        self.add_skill(self.home, "mine")
        arrived, done = threading.Event(), threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        self.on = lambda request: request.path == JOBS and (arrived.set(), release.wait(20))
        context = contextvars.copy_context()
        threading.Thread(target=lambda: (context.run(self.made.cycle), done.set()), daemon=True).start()
        self.assertTrue(arrived.wait(10))
        began = time.monotonic()
        self.made.stop()
        self.assertTrue(done.wait(5))
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual([r.path for r in self.server.requests], [REPORT, JOBS])
        self.assertNotIn("upload", "\n".join(self.log.lines))

    def test_the_largest_text_fits_an_upload(self):
        """64 KiB of the characters JSON makes longest, in every place a definition has for them."""
        (self.home / "scripts").mkdir()
        (self.home / "scripts/a.py").write_text('"' * 65536)
        self.write(job(prompt="\x01" * 65536, script="a.py", monitor_script="a.py"))
        uploads = self.sent()
        for request in uploads:
            self.assertLessEqual(len(request.body), 2 * 1024 * 1024)
        named = self.hashes(self.server.reports()[0].json)
        self.assertEqual(len(uploads), len(named))


if __name__ == "__main__":
    unittest.main()
