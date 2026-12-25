"""From Fleet's answer to an update and back into a report (ADR-0060; the plan, C3): which
answers lead to the updater, what a report says about updates, and what the reporter leaves for
the installation's other profiles.

The reporter, its requests and its files are real; `test_updater.py` tests the updater itself."""

import json
import os
import time
import unittest
import uuid
from unittest import mock

from tests.support import FakeContext, PluginCase, examples, part, running
from tests.test_updater import MIRROR, NEW, OLD, VERSIONS, World

DEPLOYMENT = "3f2b8c1e-7d4a-4e6b-9c05-1a2b3c4d5e6f"
OTHER_DEPLOYMENT = "9d2b8c1e-7d4a-4e6b-9c05-1a2b3c4d5e6f"
OFFER = {
    "deployment_id": DEPLOYMENT,
    "next": {"action": "update", "version": "0.4.1", "commit": NEW},
}
KNOWN = {"deployment_id": DEPLOYMENT}
MINUTE = 60


class WiringCase(PluginCase):
    """The default profile, enrolled, with the plugin installed from the mirror. Time is this
    file's: `self.now` seconds on both clocks the reporter reads."""

    def setUp(self):
        super().setUp()
        scope = self.hermes.scope()
        scope.__enter__()
        self.addCleanup(scope.__exit__)
        self.now = 0.0
        module = part("reporter")
        clock = mock.Mock(monotonic=lambda: 1000 + self.now, time=lambda: 1_800_000_000 + self.now)
        for patcher in (*running(VERSIONS[OLD]), mock.patch.object(module, "time", clock)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = self.fleet()
        self.server.body = KNOWN
        self.here = self.enrolled(self.server.url)
        self.installed(OLD)
        self.auto_update = True
        self.updates = []  # what the stand-in for the updater was asked
        self.outcome = lambda updater: "update_waiting"

    # ---- helpers ---------------------------------------------------------------------------

    def installed(self, commit, source=MIRROR, version=None):
        plugins = self.here.home / "plugins"
        (plugins / "agent-fleet").mkdir(parents=True, exist_ok=True)
        version = version or part("reporter").__version__
        (plugins / "agent-fleet/plugin.yaml").write_text(f"name: agent-fleet\nversion: {version}\n")
        record = {"agent-fleet": {"source": source, "revision": commit}}
        part("state").write_json(plugins / ".install-metadata.json", record)

    def recorded(self):
        """Every update the reporter begins is written down here instead."""
        case = self

        class Recorder:
            def __init__(self, profile, hand_over, may_update):
                self.profile, self.hand_over, self.may_update = profile, hand_over, may_update

            def run(self, version, commit):
                case.updates.append((version, commit))
                return case.outcome(self)

        patcher = mock.patch.object(part("updater"), "Updater", Recorder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def new_reporter(self, profile=None):
        """As after a restart: the one before gives up its lease."""
        for reporter in getattr(self, "made", []):
            self._release(reporter)
        reporter = part("reporter").Reporter(
            profile or self.here, lambda: (True, 5, self.auto_update)
        )
        self.addCleanup(self._release, reporter)
        self.made = [reporter]
        return reporter

    def reported(self, reporter, body=None):
        """One more report, due now. Its update codes."""
        if body is not None:
            self.server.body = body
        before = len(self.server.reports())
        self.now += 5 * MINUTE
        reporter.cycle()
        (request,) = self.server.reports()[before:]
        codes = [w["code"] for w in request.json["warnings"]]
        return [c for c in codes if "update" in c]

    def remembered(self, code, commit=NEW, profile="default"):
        kept = {"code": code, "commit": commit, "profile": profile, "version": "0.4.1"}
        kept |= {"failures": 1, "wait": 300, "since": [1.0, 1.0], "blocked": {}}
        part("state").write_json(self.here.root_data_dir / "update.json", kept)

    def shared(self, profile=None):
        path = (profile or self.here).data_dir / "shared.json"
        return json.loads(path.read_text()) if path.exists() else None

    def load_shared(self):
        """What another profile takes from it: the deployment's id, once Fleet's address with it
        is right, and whether it may be updated."""
        where, allowed = part("state").load_shared(self.here, 1_800_000_000 + self.now)
        if where is not None:
            self.assertEqual(where[0], self.server.url)
        return where and where[1], allowed


class Answers(WiringCase):
    def setUp(self):
        super().setUp()
        self.recorded()

    def test_every_shared_answer_gets_the_plugins_listed_verdict(self):
        """By `plugin`, not by `valid`: an answer of an older Fleet still works."""
        directory = examples("answers")
        cases = json.loads((directory / "cases.json").read_text("utf-8"))["cases"]
        present = {p.name for p in directory.glob("*.json")} - {"cases.json"}
        self.assertEqual({case["file"] for case in cases}, present)
        seen = set()
        for case in cases:
            with self.subTest(case["file"]):
                body = json.loads((directory / case["file"]).read_text("utf-8"))
                self.server.status = 200 if case["kind"] == "answer" else 401
                self.server.body = body
                self.updates.clear()
                self.here = self.enrolled(self.server.url)
                self.new_reporter().cycle()
                kept, wanted = self.kept(self.here), case["plugin"]
                seen.add(wanted["next"])
                offer = []
                if wanted["next"] == "update":
                    offer = [(body["next"]["version"], body["next"]["commit"])]
                self.assertEqual(self.updates, offer)
                result = {"sleep": "sleeping", "stop": "revoked"}.get(wanted["next"], "reported")
                if case["kind"] == "refusal" and wanted["next"] == "none":
                    result = "unauthorized"
                self.assertEqual(kept["result"], result)
                self.assertEqual(self.shared() is not None, wanted["deployment_known"])
        self.assertEqual(seen, {"none", "sleep", "stop", "update"})

    def test_what_is_almost_an_update_is_none(self):
        good = OFFER["next"]
        reporter = self.new_reporter()
        for change in (
            {"version": "0.4.1\n"}, {"version": "0.4"}, {"version": "0.4." + "1" * 64},
            {"version": 4}, {"version": None}, {"version": ["0.4.1"]}, {"commit": NEW + "\n"},
            {"commit": "main"}, {"commit": [NEW]}, {"commit": None}, {"action": "Update"},
            {"action": ["update"]}, {"action": None},
        ):
            with self.subTest(change):
                self.reported(reporter, {**KNOWN, "next": {**good, **change}})
        for found in ([good], "update", True, {"update": good}):
            with self.subTest(found):
                self.reported(reporter, {**KNOWN, "next": found})
        self.reported(reporter, {**KNOWN, "update": good})
        self.assertEqual(self.updates, [])
        self.reported(reporter, {**KNOWN, "next": {**good, "source": "https://x", "a": 1}})
        self.assertEqual(self.updates, [("0.4.1", NEW)])  # and nothing but these two is passed

    def test_only_a_200_with_an_object_leads_to_an_update(self):
        for status in (201, 202, 400, 401, 403, 409, 429, 500):
            with self.subTest(status):
                self.server.status, self.server.body = status, OFFER
                self.here = self.enrolled(self.server.url)
                self.new_reporter().cycle()
        self.server.status, self.server.body = 200, json.dumps([OFFER]).encode()
        self.here = self.enrolled(self.server.url)
        self.new_reporter().cycle()
        self.assertEqual(self.updates, [])

    def test_an_older_fleet_without_the_deployments_id(self):
        reporter = self.new_reporter()
        self.assertEqual(self.reported(reporter, {}), [])
        self.assertIsNone(self.shared())
        self.assertEqual(self.kept(self.here)["result"], "reported")
        self.reported(reporter, KNOWN)
        self.assertEqual(self.load_shared(), (DEPLOYMENT, True))
        self.reported(reporter, {})  # Fleet was rolled back: no longer known
        self.assertEqual(self.load_shared(), (None, False))
        self.reported(reporter, {"next": OFFER["next"]})  # the own profile needs no id
        self.assertEqual(self.updates, [("0.4.1", NEW)])

    def test_the_report_with_the_offer_counts_before_the_update_begins(self):
        seen = []

        def look(updater):
            seen.append((self.kept(self.here)["result"], self.load_shared()))
            return "update_waiting"

        def fail(updater):
            look(updater)
            raise RuntimeError

        def hand_over(updater):
            look(updater)
            updater.hand_over()
            return "update_unconfirmed"

        for outcome in (look, fail, hand_over):
            with self.subTest(outcome.__name__):
                self.here = self.enrolled(self.server.url)
                self.outcome, self.server.body = outcome, OFFER
                reporter = self.new_reporter()
                before = len(self.server.reports())
                try:
                    reporter.cycle()
                except RuntimeError:
                    pass  # `run` writes such a thing down and goes on
                for _ in range(4):  # within the interval: it is not sent again
                    self.now += MINUTE
                    reporter.cycle()
                self.assertEqual(len(self.server.reports()) - before, 1)
                self.assertEqual(self.kept(self.here)["result"], "reported")
        self.assertEqual(seen, [("reported", (DEPLOYMENT, True))] * 3)

    def test_a_reporter_that_was_unloaded_meanwhile_begins_nothing(self):
        reporter = self.new_reporter()
        self.server.body = OFFER
        self.server.before = lambda _request: reporter.stop()
        reporter.cycle()
        self.assertEqual((len(self.server.reports()), self.updates), (1, []))


class SwitchedOff(WiringCase):
    def setUp(self):
        super().setUp()
        self.recorded()

    def test_no_update_and_every_report_says_so(self):
        self.auto_update = False
        reporter = self.new_reporter()
        for _ in range(3):
            self.assertEqual(self.reported(reporter, OFFER), ["auto_update_off"])
        self.assertEqual(self.updates, [])
        self.auto_update = True
        self.assertEqual(self.reported(reporter), [])
        self.assertEqual(len(self.updates), 1)

    def test_switched_off_while_the_report_is_on_its_way(self):
        def off(_request):
            self.auto_update = False

        self.server.before = off
        self.reported(self.new_reporter(), OFFER)
        self.assertEqual(self.updates, [])

    def test_the_updater_can_ask_the_setting_again(self):
        said = []

        def outcome(updater):
            said.append(updater.may_update())
            self.auto_update = False
            said.append(updater.may_update())
            self.auto_update = True
            self.made[0].stop()  # unloaded: this copy is no longer the one Hermes runs
            said.append(updater.may_update())
            return "update_overtaken"

        self.outcome = outcome
        self.reported(self.new_reporter(), OFFER)
        self.assertEqual(said, [True, False, False])

    def test_only_true_or_nothing_is_on(self):
        settings = part("host").settings
        for given, on in (
            ({}, True), ({"auto_update": True}, True), ({"auto_update": False}, False),
            ({"auto_update": "false"}, False), ({"auto_update": "true"}, False),
            ({"auto_update": 0}, False), ({"auto_update": 1}, False),
            ({"auto_update": None}, False), ({"auto_update": []}, False),
        ):
            with self.subTest(given):
                entry = {"agent-fleet": {"settings": given}}
                self.hermes.config[str(self.hermes.root)] = {"plugins": {"entries": entry}}
                self.assertEqual(settings(FakeContext(self.hermes)), (True, 5, on))


class CannotUpdate(WiringCase):
    def test_a_copy_not_installed_from_the_mirror_says_so_in_every_report(self):
        for source, commit, code in (
            ("file:///srv/repo#agent-fleet", OLD, "update_other_source"),
            ("/srv/checkout/agent-fleet", OLD, "update_other_source"),
            ("https://github.com/someone/fleet-plugin-hermes.git", OLD, "update_other_source"),
            (MIRROR + "/", OLD, "update_other_source"),
            (None, OLD, "update_other_source"),
            (MIRROR, None, "update_previous_unknown"),
            (MIRROR, "v0.4.0", "update_previous_unknown"),
            (MIRROR, OLD, None),
            ("https://github.com/c15n/fleet-plugin-hermes", OLD, None),
        ):
            with self.subTest(source=source, commit=commit):
                self.installed(commit, source)
                reporter = self.new_reporter()
                wanted = [] if code is None else [code]
                self.assertEqual([self.reported(reporter) for _ in range(2)], [wanted] * 2)
                # The updater itself comes to the same word, or would go on.
                found, _commit = part("updater").Updater(self.here, None, None)._start("0.4.1", NEW)
                self.assertEqual(found, code)
        (self.here.home / "plugins/.install-metadata.json").unlink()
        self.assertEqual(self.reported(self.new_reporter()), ["update_other_source"])


class Failures(WiringCase):
    def setUp(self):
        super().setUp()
        self.recorded()

    def test_every_code_is_a_failure_to_report_or_named_here_as_none(self):
        codes = set()
        for module in (part("updater"), part("mirror")):
            for name, value in vars(module).items():
                if name.isupper() and isinstance(value, str) and value.startswith("update"):
                    if not value.endswith((".json", ".lock")):
                        codes.add(value)
        quiet = {
            "updated", "update_busy", "update_waiting", "update_current",
            "update_neighbour_failed",
        }
        failures = part("contract").UPDATE_FAILURES
        self.assertEqual(codes, failures | quiet)
        self.assertFalse(failures & quiet)

    def test_what_an_update_without_a_hand_over_came_to_is_in_the_next_report(self):
        reporter = self.new_reporter()
        for code in sorted(part("contract").UPDATE_FAILURES):
            with self.subTest(code):
                self.outcome = lambda _updater, code=code: code
                self.reported(reporter, OFFER)
                self.assertEqual(self.reported(reporter), [code])

    def test_busy_waiting_and_current_are_never_sent_and_only_current_clears(self):
        reporter = self.new_reporter()
        for code in ("update_busy", "update_waiting", "update_current", "update_neighbour_failed"):
            self.outcome = lambda _updater, code=code: code
            self.reported(reporter, OFFER)
            self.assertEqual(self.reported(reporter), [])
        self.outcome = lambda _updater: "update_disabled"
        self.reported(reporter)
        for code, sent in (
            ("update_waiting", ["update_disabled"]), ("update_busy", ["update_disabled"]),
            ("update_current", ["update_disabled"]), ("update_waiting", []),
        ):
            self.outcome = lambda _updater, code=code: code
            self.assertEqual(self.reported(reporter), sent)

    def test_without_an_offer_a_failure_nobody_remembers_is_over(self):
        self.outcome = lambda _updater: "update_hermes_no_answer"
        reporter = self.new_reporter()
        self.reported(reporter, OFFER)
        self.assertEqual(self.reported(reporter, KNOWN), ["update_hermes_no_answer"])
        self.assertEqual(self.reported(reporter), [])

    def test_the_next_version_reads_the_failure_from_the_installations_memory(self):
        for code in ("update_did_not_start", "update_mirror_unreachable", "update_interrupted"):
            with self.subTest(code):
                self.remembered(code)  # about NEW, and OLD is installed
                reporter = self.new_reporter()
                self.assertEqual([self.reported(reporter) for _ in range(3)], [[code]] * 3)
        self.remembered("updated")
        self.assertEqual(self.reported(reporter), [])  # a later success clears it

    def test_a_code_about_the_commit_that_reports_now_is_sent_until_fleet_accepts(self):
        for code in ("update_unconfirmed", "update_report_refused", "update_put_back_failed"):
            with self.subTest(code):
                (self.here.data_dir / "state.json").unlink(missing_ok=True)
                self.installed(NEW)
                self.remembered(code)
                reporter = self.new_reporter()
                self.server.status = 503
                self.assertEqual(self.reported(reporter), [code])
                self.server.status = 200
                self.now += 60 * MINUTE
                self.assertEqual(self.reported(reporter), [code])  # this one is accepted
                self.assertEqual(self.reported(reporter), [])
                self.assertEqual(self.reported(self.new_reporter()), [])  # nor after a restart
                self.server.status = 503
                self.assertEqual(self.reported(self.new_reporter()), [])  # nor later
                self.server.status = 200
                self.installed(OLD)  # that commit is gone again: the failure stands
                self.now += 60 * MINUTE
                self.assertEqual(self.reported(self.new_reporter()), [code])

    def test_old_code_over_new_files_has_not_been_accepted_as_the_new_commit(self):
        self.hermes.config[str(self.hermes.root)] = {"plugins": {"enabled": ["agent-fleet"]}}
        reporter = self.new_reporter()
        self.reported(reporter)
        self.installed(NEW, version="0.4.1")  # replaced, and Hermes did not reload
        self.remembered("update_unconfirmed")
        reporter.cycle()  # gives the lease away; it reports again once nobody took it
        self.assertEqual(
            [self.reported(reporter) for _ in range(2)], [["update_unconfirmed"]] * 2
        )

    def test_an_update_still_under_way_is_not_called_interrupted(self):
        """The new version's first report is the sign the old one waits for; the memory then
        still holds what was written before the install."""
        self.installed(NEW)
        self.remembered("update_interrupted")
        self.assertEqual(self.reported(self.new_reporter()), [])

    def test_the_failure_of_another_profile_or_an_unknown_one_is_not_ours(self):
        for change in (
            {"profile": "alpha"}, {"profile": None}, {"code": "a_word_of_somebody"},
            {"code": "update_busy"}, {"code": ["update_did_not_start"]}, {"commit": "main"},
            {"code": "update_neighbour_failed"}, {"code": "auto_update_off"},
        ):
            with self.subTest(change):
                self.remembered("update_did_not_start")
                path = self.here.root_data_dir / "update.json"
                path.write_text(json.dumps({**json.loads(path.read_text()), **change}))
                self.assertEqual(self.reported(self.new_reporter()), [])
        for damage in ("", "{", "[]", "null"):
            path.write_text(damage)
            self.assertEqual(self.reported(self.new_reporter()), [])

    def test_a_named_profile_reads_its_own_failure_beside_the_lock(self):
        alpha = self.enrolled(self.server.url, "alpha")
        plugins = alpha.home / "plugins"
        (plugins / "agent-fleet").mkdir(parents=True)
        record = {"agent-fleet": {"source": MIRROR, "revision": OLD}}
        part("state").write_json(plugins / ".install-metadata.json", record)
        self.remembered("update_did_not_start", profile="alpha")
        with self.hermes.scope("alpha"):
            self.assertEqual(self.reported(self.new_reporter(alpha)), ["update_did_not_start"])
        self.assertEqual(self.reported(self.new_reporter()), [])

    def test_a_repeated_offer_does_not_fill_the_log(self):
        reporter = self.new_reporter()
        for code in ("update_disabled",) * 3 + ("update_waiting",) * 3:
            self.outcome = lambda _updater, code=code: code
            self.reported(reporter, OFFER)
        self.assertEqual(
            self.log.lines, ["agent-fleet: reported", "agent-fleet: update_disabled"]
        )


class Repeated(WiringCase):
    """The same offer with every report, with the real updater."""

    def test_while_it_waits_or_is_done_nothing_is_asked_and_nothing_started(self):
        siblings, mirror = part("siblings"), part("mirror")
        self.server.body = {**OFFER, "next": {**OFFER["next"], "version": self.version()}}
        now = [time.time(), time.monotonic()]
        for label, commit, blocked, wait, says in (
            ("a wait after a failure", OLD, {}, 300, "update_mirror_unreachable"),
            ("a commit that did not start", OLD, {NEW: now}, 0, "update_did_not_start"),
            ("installed already", NEW, {}, 0, None),
        ):
            with self.subTest(label):
                self.installed(commit)
                self.remembered(says or "updated")
                path = self.here.root_data_dir / "update.json"
                kept = {**json.loads(path.read_text()), "since": now, "wait": wait}
                path.write_text(json.dumps({**kept, "blocked": blocked}))
                before = path.read_bytes()
                reporter = self.new_reporter()
                refuse = AssertionError("it cost something")
                with (
                    mock.patch.object(siblings, "_run", side_effect=refuse) as ran,
                    mock.patch.object(siblings.subprocess, "Popen", side_effect=refuse) as started,
                    mock.patch.object(mirror, "read_tags", side_effect=refuse) as asked,
                ):
                    said = [self.reported(reporter) for _ in range(5)]
                self.assertEqual([m.call_count for m in (ran, started, asked)], [0, 0, 0])
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(said, [[says] if says else []] * 5)

    def version(self):
        return part("reporter").__version__


class Shared(WiringCase):
    def setUp(self):
        super().setUp()
        self.recorded()

    def path(self):
        return self.here.data_dir / "shared.json"

    def test_it_is_written_again_only_every_ten_minutes(self):
        reporter = self.new_reporter()
        writes, last = [], None
        for minute in range(61):
            self.now = minute * MINUTE
            reporter.cycle()
            found = self.path().stat().st_ino, self.path().stat().st_mtime_ns
            if found != last:
                writes.append(minute)
            last = found
            self.assertEqual(self.load_shared(), (DEPLOYMENT, True))
        self.assertEqual(writes, [0, 10, 20, 30, 40, 50, 60])
        self.assertGreater(len(self.server.reports()), 10)

    def test_a_changed_setting_is_there_in_the_next_cycle_also_while_it_waits(self):
        sleep = {**KNOWN, "next": {"action": "sleep", "seconds": 86400}}
        for label, status, body in (("awake", 200, KNOWN), ("asleep", 200, sleep), ("away", 503, {})):
            with self.subTest(label):
                self.auto_update = True
                self.here = self.enrolled(self.server.url)
                self.server.status, self.server.body = 200, KNOWN
                reporter = self.new_reporter()
                reporter.cycle()
                self.server.status, self.server.body = status, body
                self.now += 5 * MINUTE
                reporter.cycle()
                sent = len(self.server.reports())
                for auto_update in (False, True, False):
                    self.auto_update = auto_update
                    self.now += MINUTE
                    reporter.cycle()
                    self.assertEqual(self.load_shared(), (DEPLOYMENT, auto_update))
                self.assertEqual(len(self.server.reports()), sent)  # no report was needed
                self.now += 60 * MINUTE  # and it is kept fresh
                reporter.cycle()
                self.assertEqual(self.load_shared(), (DEPLOYMENT, False))

    def test_a_restart_during_a_sleep_keeps_the_deployment_and_the_setting(self):
        self.server.body = {**KNOWN, "next": {"action": "sleep", "seconds": 86400}}
        self.new_reporter().cycle()
        self.now += 3 * 60 * MINUTE
        self.assertEqual(self.load_shared(), (None, False))  # nobody kept it fresh meanwhile
        self.auto_update = False
        self.new_reporter().cycle()
        self.assertEqual(len(self.server.reports()), 1)
        self.assertEqual(self.load_shared(), (DEPLOYMENT, False))

    def test_a_deployment_fleet_moved_the_agent_to(self):
        reporter = self.new_reporter()
        self.reported(reporter)
        self.reported(reporter, {"deployment_id": OTHER_DEPLOYMENT.upper()})
        self.assertEqual(self.load_shared(), (OTHER_DEPLOYMENT, True))

    def test_who_does_not_report_any_more_is_no_longer_known(self):
        enabled = [True]
        settings = lambda: (enabled[0], 5, True)  # noqa: E731
        self.reported(self.new_reporter())
        self.new_reporter()._stop.set()
        reporter = part("reporter").Reporter(self.here, settings)
        self.addCleanup(self._release, reporter)
        enabled[0] = False
        reporter.cycle()
        self.assertIsNone(self.shared())
        enabled[0] = True
        reporter.cycle()
        self.assertIsNotNone(self.shared())
        self.server.status, self.server.body = 401, {"error": "x", "next": {"action": "stop"}}
        self.now += 5 * MINUTE
        reporter.cycle()
        self.assertEqual(self.kept(self.here)["result"], "revoked")
        self.assertIsNone(self.shared())

    def test_another_enrolment_knows_no_deployment_until_fleet_names_it(self):
        reporter = self.new_reporter()
        self.reported(reporter)
        self.here = self.enrolled(self.server.url)
        self.assertEqual(self.load_shared(), (None, False))
        self.server.status = 503
        self.now += MINUTE
        reporter.cycle()
        self.assertIsNone(self.shared())
        self.server.status = 200
        self.now += 60 * MINUTE
        reporter.cycle()
        self.assertEqual(self.load_shared(), (DEPLOYMENT, True))

    def test_what_cannot_be_written_is_taken_away(self):
        reporter = self.new_reporter()
        self.reported(reporter)
        real = part("state").write_json

        def full(path, value):
            if os.path.basename(path) == "shared.json":
                raise OSError
            real(path, value)

        self.auto_update = False
        with mock.patch.object(part("state"), "write_json", full):
            self.reported(reporter)
        self.assertIsNone(self.shared())
        self.assertEqual(self.kept(self.here)["result"], "reported")

    def test_a_damaged_file_or_one_from_the_future_is_written_anew(self):
        reporter = self.new_reporter()
        self.reported(reporter)
        good = self.shared()
        self.path().write_text(json.dumps({**good, "refreshed_at": good["refreshed_at"] + 3600}))
        self.assertEqual(self.load_shared(), (None, False))
        self.now += MINUTE
        reporter.cycle()
        self.assertEqual(self.load_shared(), (DEPLOYMENT, True))
        for damage in (b"", b"{", b"[]", b"\xff"):
            self.path().write_bytes(damage)
            self.assertEqual(self.load_shared(), (None, False))
            self.reported(reporter)  # the next answer names the deployment again
            self.assertEqual(self.load_shared(), (DEPLOYMENT, True))

    def test_how_old_it_may_be(self):
        self.reported(self.new_reporter())
        good, now = self.shared(), 1_800_000_000 + self.now
        for moment, known in (
            (now, True), (now - 1800, True), (now - 1801, False), (now + 1, False), (0, False),
            (None, False), (True, False), (str(now), False), ([now], False), (float("nan"), False),
            (float("inf"), False), (float("-inf"), False), (10**400, False), (-(10**400), False),
        ):
            with self.subTest(str(moment)[:20]):
                self.path().write_text(json.dumps({**good, "refreshed_at": moment}))
                self.assertEqual(self.load_shared()[0] is not None, known)

    def test_the_enrolments_end_takes_it_away(self):
        self.reported(self.new_reporter())
        with mock.patch("builtins.print"):
            part("enrol").unenrol(self.here)
        self.assertIsNone(self.shared())


class WholePath(PluginCase):
    """The real reporter and the real updater together, twice: the old version in this thread,
    the new one whenever the updater looks. Hermes' installer and the mirror are stand-ins."""

    def setUp(self):
        super().setUp()
        scope = self.hermes.scope()
        scope.__enter__()
        self.addCleanup(scope.__exit__)
        self.server = self.fleet()
        self.world = World(self.hermes.root)
        for patch in (
            *self.world.patches(),
            mock.patch.object(self.world.updater, "Clock", lambda: self.world.clock),
            mock.patch.object(
                part("reporter"),
                "time",
                mock.Mock(time=self.world.clock.wall, monotonic=self.world.clock.monotonic),
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("alpha", "default"):
            profile = self.enrolled(self.server.url, name)
            self.world.write(name, OLD)
        self.here = profile
        enrolment = part("state").load_enrolment(self.world.home("alpha") / "plugin-data/agent-fleet")
        self.world.share("alpha", DEPLOYMENT, True, enrolment.enrolment_id)
        self.lines = []  # (version that reported, its update codes)
        self.hermes.config[str(self.hermes.root)] = {"plugins": {"enabled": ["agent-fleet"]}}

        def note(request):
            body = request.json
            codes = [w["code"] for w in body["warnings"] if "update" in w["code"]]
            self.lines.append((body["agent"]["plugin"]["version"], codes))

        self.server.before = note

    def starts(self, version, seconds=35):
        """Hermes has reloaded: a reporter of `version` runs its first cycle after a while."""

        def cycle():
            with mock.patch.object(part("reporter"), "__version__", version), mock.patch.object(
                part("inventory"), "__version__", version
            ):
                self.next = self.reporter(self.here)
                self.next.cycle()

        self.world.clock.after(seconds, cycle)

    def test_success(self):
        self.server.body = OFFER
        old = self.reporter(self.here)
        real = old.hand_over
        old.hand_over = lambda: (real(), self.starts("0.4.1"))
        old.cycle()
        self.assertEqual(self.world.memory()["code"], "updated")
        self.assertEqual(self.world.installs, [("default", NEW), ("alpha", NEW)])
        self.assertEqual(self.lines, [("0.4.0", []), ("0.4.1", [])])
        self.assertTrue(self.next._lease.held)
        self.assertFalse(old._lease.held)
        old._sent_at = None
        old.cycle()
        self.assertEqual(len(self.lines), 2)
        kept = self.kept(self.here)
        self.assertEqual((kept["plugin_version"], kept["accepted_commit"]), ("0.4.1", NEW))

    def test_a_refused_report_is_put_back_and_the_old_version_says_why(self):
        self.server.body = OFFER
        old = self.reporter(self.here)
        real = old.hand_over

        def refuse():
            real()
            self.server.status = 400
            self.starts("0.4.1")

        old.hand_over = refuse
        old.cycle()
        self.assertEqual(self.world.installs, [("default", NEW), ("default", OLD)])
        self.next._lease.release()  # unloaded by Hermes
        self.server.status, self.server.body = 200, KNOWN
        again = self.reporter(self.here)
        again.cycle()
        self.assertEqual(
            self.lines,
            [("0.4.0", []), ("0.4.1", []), ("0.4.0", ["update_report_refused"])],
        )
        self.assertEqual(self.world.commit("alpha"), OLD)

    # ---- nobody left to report -----------------------------------------------------------

    def minutes(self, reporter, count):
        """The cycles of `reporter`'s thread, until it ends. How many minutes it lived."""
        for minute in range(count):
            if reporter._stop.is_set():
                return minute
            self.world.clock.now += MINUTE
            reporter.cycle()
        return count

    def test_put_back_but_never_reloaded_the_old_thread_reports_again(self):
        """Hermes writes its record first and asks for the reload last: it may never come."""
        self.server.body = OFFER
        old = self.reporter(self.here)
        old.cycle()
        self.assertEqual(self.world.commit(), OLD)
        self.assertEqual(self.minutes(old, 5), 5)
        self.assertEqual(self.lines, [("0.4.0", [])])  # a reloaded one would go first
        self.minutes(old, 25)
        self.assertGreater(len(self.lines), 4)
        self.assertEqual(set(map(str, self.lines[1:])), {"('0.4.0', ['update_did_not_start'])"})
        self.assertFalse(old._lease.held)  # between its cycles: one loaded later gets it
        self.assertEqual(self.kept(self.here)["result"], "reported")

    def test_a_reporter_hermes_loads_later_takes_over_and_the_old_thread_ends(self):
        self.server.body = OFFER
        old = self.reporter(self.here)
        old.cycle()
        self.minutes(old, 10)
        later = self.reporter(self.here)
        later.cycle()
        self.assertTrue(later._lease.held)
        sent = len(self.lines)
        self.assertEqual(self.minutes(old, 100), 61)
        self.assertTrue(old._stop.is_set())
        self.assertEqual(len(self.lines), sent)

    def test_one_that_only_passes_by_does_not_end_the_old_thread(self):
        self.server.body = OFFER
        old = self.reporter(self.here)
        old.cycle()
        self.server.body = KNOWN
        for _ in range(3):  # less than an hour each, more than one together
            passing = part("lease").Lease(self.here.data_dir / "lease.lock")
            self.assertTrue(passing.acquire())
            self.assertEqual(self.minutes(old, 40), 40)
            passing.release()
            self.minutes(old, 1)
        sent = len(self.lines)
        self.assertEqual(self.minutes(old, 15), 15)
        self.assertGreater(len(self.lines), sent)

    def test_a_refused_version_that_stays_loaded_gives_way_to_the_old_thread(self):
        """Its report was refused, the old version was put back, and the reload did not come."""
        self.server.body = OFFER
        old = self.reporter(self.here)
        real = old.hand_over

        def hand_over():
            real()
            self.starts("0.4.1")

        old.hand_over = hand_over
        known = self.server.before

        def refuse_the_new_one(request):
            known(request)
            self.server.status = 400 if self.lines[-1][0] == "0.4.1" else 200

        self.server.before = refuse_the_new_one
        old.cycle()
        self.assertEqual(self.world.commit(), OLD)
        self.assertTrue(self.next._lease.held)
        self.server.body = KNOWN
        for _ in range(20):
            with mock.patch.object(part("reporter"), "__version__", "0.4.1"), mock.patch.object(
                part("inventory"), "__version__", "0.4.1"
            ):
                self.next.cycle()
            self.minutes(old, 1)
        accepted = [line for line in self.lines[1:] if line[0] == "0.4.0"]
        self.assertGreaterEqual(len(accepted), 2)
        self.assertEqual(accepted[0], ("0.4.0", ["update_report_refused"]))

    def test_a_version_that_loads_and_then_fails_every_cycle_gives_way_too(self):
        """It never reports, so it has no failure of a report either."""
        broken = self.reporter(self.here)
        with mock.patch.object(part("reporter"), "__version__", "0.4.1"):
            with mock.patch.object(part("inventory"), "build_report", side_effect=RuntimeError):
                self.world.write("default", NEW)
                with self.assertRaises(RuntimeError):
                    broken.cycle()
                self.assertTrue(broken._lease.held)
                self.world.write("default", OLD)  # put back, and never reloaded
                broken.cycle()
        self.assertFalse(broken._lease.held)

    def test_a_holder_gives_way_once_its_files_are_replaced(self):
        """At its next cycle, whether Fleet accepts its reports or not (ADR-0067)."""
        for status in (200, 400):
            with self.subTest(status):
                self.world.write("default", OLD)
                self.server.status = 200
                reporter = self.reporter(self.here)
                reporter.cycle()
                self.server.status = status
                self.minutes(reporter, 6)
                self.assertTrue(reporter._lease.held)  # it is the installed version: it goes on
                sent = len(self.lines)
                self.world.write("default", NEW)
                self.minutes(reporter, 1)
                self.assertFalse(reporter._lease.held)
                self.assertEqual(len(self.lines), sent)
                self._release(reporter)

    def test_a_holder_whose_files_were_replaced_gives_way_also_when_disabled(self):
        """It reports no more then, but must not keep the lease from the installed version."""
        reporter = self.reporter(self.here)
        reporter.cycle()
        self.assertTrue(reporter._lease.held)
        self.hermes.config[str(self.hermes.root)]["plugins"]["disabled"] = ["agent-fleet"]
        self.world.write("default", NEW)
        sent = len(self.lines)
        self.minutes(reporter, 20)
        self.assertFalse(reporter._lease.held)
        self.assertEqual(len(self.lines), sent)

    def test_the_installed_version_keeps_the_lease_while_fleet_is_away(self):
        reporter = self.reporter(self.here)
        self.server.status = 503
        self.minutes(reporter, 1)
        self.assertTrue(reporter._lease.held)
        with mock.patch.object(part("lease").Lease, "release") as released:
            self.minutes(reporter, 20)
        released.assert_not_called()

    def test_an_outdated_reporter_does_not_report_for_a_disabled_plugin(self):
        self.world.write("default", NEW)
        plugins = self.hermes.config[str(self.hermes.root)]["plugins"]
        plugins["disabled"] = ["agent-fleet"]
        old = self.reporter(self.here)
        self.minutes(old, 20)
        self.assertEqual(self.lines, [])
        plugins["disabled"] = []
        self.minutes(old, 10)
        self.assertGreater(len(self.lines), 0)

    def test_a_manifest_that_names_no_version_makes_nobody_outdated(self):
        path = self.here.home / "plugins/agent-fleet/plugin.yaml"
        for text in ("", "name: agent-fleet\n", "version: nonsense\n", "version: 0.4.0-rc1\n"):
            with self.subTest(text):
                path.write_text(text)
                sent = len(self.lines)
                reporter = self.reporter(self.here)
                reporter.cycle()
                self.assertEqual(len(self.lines), sent + 1)
                self.assertTrue(reporter._lease.held)
                self._release(reporter)

    def test_after_a_reload_the_old_thread_only_looks_and_ends(self):
        self.server.body = OFFER
        old = self.reporter(self.here)
        old.cycle()
        self.server.body = KNOWN
        self.reporter(self.here).cycle()  # reloaded 30 seconds later, as usual
        self.assertEqual(self.minutes(old, 100), 61)
        self.assertEqual(self.lines, [("0.4.0", []), ("0.4.0", ["update_did_not_start"])])

    def test_what_could_not_be_put_back_is_reported_by_the_old_thread(self):
        self.server.body = OFFER
        self.world.failing.add(("default", OLD))
        old = self.reporter(self.here)
        old.cycle()
        self.assertEqual(self.world.memory()["code"], "update_put_back_failed")
        self.assertEqual(self.world.commit(), NEW)
        self.server.body = KNOWN
        self.minutes(old, 10)
        self.assertEqual(self.lines[1:], [("0.4.0", ["update_put_back_failed"])])

    def test_a_plugin_disabled_or_removed_meanwhile_is_not_reported_for(self):
        settings = self.hermes.config[str(self.hermes.root)]["plugins"]
        for change in (
            lambda: settings.update(disabled=["agent-fleet"]),
            lambda: settings.update(disabled=[], enabled=[]),
            lambda: (self.world.home("default") / "plugins/agent-fleet/plugin.yaml").unlink(),
        ):
            settings.update(disabled=[], enabled=["agent-fleet"])
            self.world.write("default", OLD)
            self.world.clock.now += 2 * 24 * 60 * MINUTE
            self.server.body = OFFER
            old = self.reporter(self.here)
            old.cycle()
            self.assertEqual(self.world.memory()["code"], "update_did_not_start")
            sent = len(self.lines)
            change()
            self.minutes(old, 30)
            self.assertEqual(len(self.lines), sent)
            self._release(old)

    def test_after_success_or_somebody_elses_hand_the_old_thread_is_over(self):
        for code in ("updated", "update_unconfirmed", "update_neighbour_failed", "update_overtaken"):
            with self.subTest(code):

                def run(updater, _version, _commit, code=code):
                    updater._hand_over()
                    return code

                self.world.clock.now += 60 * MINUTE
                self.server.body = OFFER
                old = self.reporter(self.here)
                with mock.patch.object(part("updater").Updater, "run", run):
                    old.cycle()
                self.assertEqual(self.minutes(old, 10), 0)

    # ---- another process with the old code -----------------------------------------------

    def test_another_process_with_the_old_code_leaves_the_new_version_its_start(self):
        """`hermes dashboard` may have loaded the plugin as well. Its reporter looks every minute
        too, and may look before the new version's first cycle."""
        for first in (5, 34, 50):
            with self.subTest(first):
                self.world.clock.now += 24 * 60 * MINUTE
                self.world.keep_fresh("alpha")
                for name in ("default", "alpha"):
                    self.world.write(name, OLD)
                self.server.body = OFFER
                self.lines.clear()
                old, other = self.reporter(self.here), self.reporter(self.here)
                real = old.hand_over

                def hand_over(first=first, other=other, real=real):
                    real()
                    for minute in range(3):
                        self.world.clock.after(first + minute * MINUTE, other.cycle)
                    self.starts("0.4.1")

                old.hand_over = hand_over
                old.cycle()
                self.assertEqual(self.world.memory()["code"], "updated")
                self.assertEqual(self.lines, [("0.4.0", []), ("0.4.1", [])])
                self.assertEqual(self.world.commit("alpha"), NEW)
                self.world.clock.later.clear()
                for reporter in (old, other, self.next):
                    self._release(reporter)

    def test_outdated_code_reports_when_nobody_else_does_and_gives_way_again(self):
        """Files replaced and never reloaded: silence would be worse than an old version."""
        self.world.write("default", NEW)
        old = self.reporter(self.here)
        self.assertEqual(self.minutes(old, 5), 5)
        self.assertEqual(self.lines, [])
        self.minutes(old, 10)
        self.assertGreaterEqual(len(self.lines), 2)
        self.assertFalse(old._lease.held)
        holder = part("lease").Lease(self.here.data_dir / "lease.lock")
        self.assertTrue(holder.acquire())
        sent = len(self.lines)
        self.minutes(old, 10)
        holder.release()  # the head start counts anew
        self.minutes(old, 4)
        self.assertEqual(len(self.lines), sent)
        self.minutes(old, 5)
        self.assertGreater(len(self.lines), sent)

    # ---- a process Hermes does not reload holds the lease (ADR-0067) -----------------------

    def cycle_as(self, reporter, version, name):
        """One cycle of a reporter whose process loaded `version`, in its profile's scope."""
        with self.hermes.scope(name), mock.patch.object(
            part("reporter"), "__version__", version
        ), mock.patch.object(part("inventory"), "__version__", version):
            reporter.cycle()

    def side_by_side(self, name, minutes, *reporters):
        """The minutes of several processes: `(second of the minute, reporter, version)` each.
        `{version: the seconds after which it held the lease at the end of its cycle}`."""
        held = {version: [] for _second, _reporter, version in reporters}
        began = self.world.clock.now
        for minute in range(minutes):
            for second, reporter, version in sorted(reporters, key=lambda entry: entry[0]):
                self.world.clock.now = began + minute * MINUTE + second
                self.cycle_as(reporter, version, name)
                if reporter._lease.held:
                    held[version].append(minute * MINUTE + second)
        self.world.clock.now = began + minutes * MINUTE
        return held

    def test_a_neighbour_whose_lease_an_unreloaded_process_holds_follows_the_update(self):
        """A dashboard behind a login holds alpha's lease; default leads the update."""
        alpha = part("state").Profile(self.world.home("alpha"))
        self.hermes.config[str(alpha.home)] = {"plugins": {"enabled": ["agent-fleet"]}}
        # When in its minute each one looks. The new version's first look comes 30 s after Hermes
        # loaded it.
        for old_at, new_at in ((0, 30), (29, 30), (31, 30), (59, 30), (20, 59)):
            with self.subTest(old=old_at, new=new_at):
                self.world.clock.now += 24 * 60 * MINUTE
                for name in ("default", "alpha"):
                    self.world.write(name, OLD)
                self.server.body = {"deployment_id": DEPLOYMENT}
                dashboard = self.reporter(alpha)
                self.cycle_as(dashboard, "0.4.0", "alpha")
                self.assertTrue(dashboard._lease.held)
                self.server.body = OFFER
                leader = self.reporter(self.here)
                real = leader.hand_over
                leader.hand_over = lambda real=real: (real(), self.starts("0.4.1"))
                leader.cycle()
                self.assertEqual(self.world.memory()["code"], "updated")
                self.assertEqual(self.world.commit("alpha"), NEW)
                self.assertTrue(dashboard._lease.held)  # nobody told it
                self.server.body = {"deployment_id": DEPLOYMENT}
                sent = len(self.lines)
                gateway = self.reporter(alpha)
                held = self.side_by_side(
                    "alpha", 20, (old_at, dashboard, "0.4.0"), (new_at, gateway, "0.4.1")
                )
                self.assertEqual(held["0.4.0"], [])
                self.assertLessEqual(held["0.4.1"][0], 2 * MINUTE)
                self.assertEqual(len(held["0.4.1"]), 20 - held["0.4.1"][0] // MINUTE)  # and keeps it
                self.assertEqual({version for version, _codes in self.lines[sent:]}, {"0.4.1"})
                for reporter in (dashboard, gateway, leader, self.next):
                    self._release(reporter)

    def test_a_holder_that_gave_way_reports_again_when_nobody_took_the_lease(self):
        reporter = self.reporter(self.here)
        self.minutes(reporter, 7)
        self.assertTrue(reporter._lease.held)
        self.world.write("default", NEW)
        sent = len(self.lines)
        self.minutes(reporter, 5)  # it gives way in the first of them
        self.assertEqual(len(self.lines), sent)
        self.assertFalse(reporter._lease.held)
        self.minutes(reporter, 1)
        self.assertEqual(self.lines[sent:], [("0.4.0", [])])
        self.minutes(reporter, 10)
        self.assertEqual(self.lines[sent:], [("0.4.0", [])] * 3)  # as often as ever
        self.assertFalse(reporter._lease.held)  # and free between its cycles

    def test_when_a_version_is_put_back_the_matching_code_takes_over_again(self):
        old, new = self.reporter(self.here), self.reporter(self.here)
        both = ((0, old, "0.4.0"), (30, new, "0.4.1"))
        self.cycle_as(old, "0.4.0", "default")
        for commit, version, other in ((NEW, "0.4.1", "0.4.0"), (OLD, "0.4.0", "0.4.1")) * 2:
            self.world.write("default", commit)
            sent = len(self.lines)
            held = self.side_by_side("default", 12, *both)
            self.assertEqual(held[other], [])
            self.assertLessEqual(held[version][0], 2 * MINUTE)
            self.assertEqual({v for v, _codes in self.lines[sent:]}, {version})

    def test_the_head_start_counts_anew_each_time_a_holder_gives_way(self):
        """Once a stand-in, then the installed version again, then replaced once more."""
        reporter = self.reporter(self.here)
        self.world.write("default", NEW)
        self.minutes(reporter, 10)
        self.world.write("default", OLD)
        self.minutes(reporter, 10)
        self.assertTrue(reporter._lease.held)
        self.world.write("default", NEW)
        sent = len(self.lines)
        self.minutes(reporter, 5)
        self.assertEqual(len(self.lines), sent)
        self.minutes(reporter, 1)
        self.assertEqual(len(self.lines), sent + 1)


if __name__ == "__main__":
    unittest.main()
