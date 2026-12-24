"""One update from start to end (ADR-0060; the plan, Part C), with the clock passed in: every
row of the plan's table, every rule of who is touched, and what is left when it is killed.

Hermes' installer and the mirror's answer are stand-ins here; what the updater reads and
writes are real files, and the lock is a real one. `test_siblings.py` tests the processes."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tests.support import AGENT_ID, ROOT, TOKEN, FakeHermes, PluginCase, part, running
from tests.test_siblings import SiblingsCase

OLD, NEW, THIRD = "a" * 40, "b" * 40, "c" * 40
VERSIONS = {OLD: "0.4.0", NEW: "0.4.1", THIRD: "0.4.2"}
MIRROR = "https://github.com/c15n/fleet-plugin-hermes.git#agent-fleet"
HERE, ELSEWHERE = str(uuid.UUID(int=1 << 78 | 1 << 63 | 1)), str(uuid.UUID(int=1 << 78 | 1 << 63 | 2))
MINUTE, HOUR, DAY = 60, 3600, 86400


class FakeClock:
    def __init__(self):
        self.shift = 1_800_000_000.0  # what the wall clock is ahead of the running time
        self.now = 1000.0
        self.slept = []
        self.later = []  # (moment, what happens then)

    def wall(self):
        return self.now + self.shift

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        due = [entry for entry in self.later if entry[0] <= self.now]
        self.later = [entry for entry in self.later if entry[0] > self.now]
        for _moment, happens in due:
            happens()

    def after(self, seconds, happens):
        self.later.append((self.now + seconds, happens))


class World:
    """An installation whose Hermes installs what the test says, on real files."""

    def __init__(self, root):
        self.root = Path(root)
        self.clock = FakeClock()
        self.confirmed = "confirmed"
        self.asked, self.installs, self.events = [], [], []
        self.disabled, self.silent, self.failing = set(), set(), set()
        self.signs = []  # (seconds after the hand-over, version, result)
        self.at = lambda stage: None  # called at every stage by its name
        self.wanted = True  # the own profile's setting, as the reporter answers for it
        self.updater = part("updater")
        self.siblings, self.state = part("siblings"), part("state")

    def patches(self):
        return (
            *running(VERSIONS[OLD]),
            mock.patch.object(self.updater.mirror, "check", self.check),
            mock.patch.object(self.siblings, "install", self.install),
            mock.patch.object(self.siblings, "is_enabled", self.is_enabled),
        )

    def home(self, name):
        return self.root if name == "default" else self.root / "profiles" / name

    def put(self, name, commit=OLD, source=MIRROR, deployment=HERE, auto_update=True,
            fleet="https://fleet.example.com"):
        """A profile with the plugin installed, enrolled and reporting since 0.4.0."""
        home = self.home(name)
        data = home / "plugin-data" / "agent-fleet"
        data.mkdir(parents=True, exist_ok=True)
        (home / "profile.yaml").write_text("{}\n")
        self.write(name, commit, source)
        enrolment = self.state.Enrolment(
            fleet, TOKEN, AGENT_ID, str(uuid.uuid4()), name
        )
        self.state.write_json(data / "enrolment.json", enrolment.to_json())
        if deployment is not None:
            self.share(name, deployment, auto_update, enrolment.enrolment_id)
        self.sign(name, "0.4.0", "reported")
        return self.state.Profile(home)

    def share(self, name, deployment, auto_update, enrolment_id):
        kept = {"deployment_id": deployment, "auto_update": auto_update}
        kept |= {"enrolment_id": enrolment_id, "refreshed_at": int(self.clock.wall())}
        self.state.write_json(self.data(name) / "shared.json", kept)

    def keep_fresh(self, *names):
        """What the reporters of running gateways do: say again what still holds."""
        for name in names:
            path = self.data(name) / "shared.json"
            kept = json.loads(path.read_text())
            self.state.write_json(path, {**kept, "refreshed_at": int(self.clock.wall())})

    def data(self, name):
        return self.home(name) / "plugin-data" / "agent-fleet"

    def write(self, name, commit, source=MIRROR):
        plugins = self.home(name) / "plugins"
        (plugins / "agent-fleet").mkdir(parents=True, exist_ok=True)
        version = VERSIONS.get(commit, "0.4.0")
        (plugins / "agent-fleet" / "plugin.yaml").write_text(f"name: x\nversion: {version}\n")
        record = {"agent-fleet": {"source": source, "revision": commit}}
        self.state.write_json(plugins / ".install-metadata.json", record)

    def commit(self, name="default"):
        return self.siblings.source_of(self.home(name))[1]

    def sign(self, name, version, result):
        """What a reporter of `version` writes after its report."""
        self.state.write_json(
            self.data(name) / "state.json",
            {"plugin_version": version, "result": result, "result_at": f"t{self.clock.now}"},
        )

    def memory(self):
        return json.loads((self.data("default") / "update.json").read_text())

    def memory_code(self):
        path = self.data("default") / "update.json"
        return json.loads(path.read_text())["code"] if path.exists() else None

    # ---- the stand-ins -------------------------------------------------------------------

    def check(self, version, commit):
        self.at("mirror")
        self.asked.append((version, commit))
        return self.confirmed

    def is_enabled(self, root, name):
        assert root == self.root
        if name in self.silent:
            return None
        return name not in self.disabled

    def install(self, root, name, source, revision, update):
        assert (root, source, update) == (self.root, MIRROR, True)
        self.at(f"install {name} {VERSIONS[revision]}")
        self.installs.append((name, revision))
        self.events.append(("install", name, revision))
        if name in self.failing or (name, revision) in self.failing:
            return "failed"
        self.write(name, revision)
        self.at(f"installed {name} {VERSIONS[revision]}")
        return "ok"

    def hand_over(self):
        self.events.append(("hand over",))
        for seconds, version, result in self.signs:
            self.clock.after(
                seconds,
                lambda version=version, result=result: self.sign("default", version, result),
            )
        self.at("handed over")

    def run(self, version="0.4.1", commit=NEW, name="default"):
        profile = self.state.Profile(self.home(name))
        return self.updater.Updater(
            profile, self.hand_over, lambda: self.wanted, self.clock
        ).run(version, commit)


class UpdaterCase(PluginCase):
    def setUp(self):
        super().setUp()
        self.world = World(self.hermes.root)
        self.world.put("default")
        for patch in self.world.patches():
            patch.start()
            self.addCleanup(patch.stop)

    def untouched(self, name="default"):
        self.assertEqual(self.world.installs, [])
        self.assertEqual(self.world.commit(name), OLD)


class Outcomes(UpdaterCase):
    """The plan's table, Part C, step 4."""

    def test_fleet_accepts_a_report_of_the_new_version(self):
        for result in ("reported", "sleeping"):
            with self.subTest(result):
                self.world.write("default", OLD)
                self.world.clock.now += DAY
                self.world.signs = [(40, "0.4.1", result)]
                self.assertEqual(self.world.run(), "updated")
                self.assertEqual(self.world.commit(), NEW)
                self.assertEqual(self.world.memory()["failures"], 0)
                self.assertLess(sum(self.world.clock.slept), 100)
                self.world.clock.slept.clear()

    def test_no_sign_within_three_minutes_puts_the_old_commit_back(self):
        self.assertEqual(self.world.run(), "update_did_not_start")
        self.assertEqual(self.world.installs, [("default", NEW), ("default", OLD)])
        self.assertEqual(self.world.commit(), OLD)
        self.assertEqual(sum(self.world.clock.slept), 3 * MINUTE)

    def test_a_refused_or_withheld_report_puts_the_old_commit_back(self):
        refused = (
            "report_refused", "agent_mismatch", "unauthorized", "revoked", "status_403",
            "status_404", "status_422", "report_invalid", "url_invalid",
        )
        for result in refused:
            with self.subTest(result):
                self.world.write("default", OLD)
                self.world.installs.clear()
                self.world.clock.now += DAY
                self.world.signs = [(40, "0.4.1", result)]
                self.assertEqual(self.world.run(), "update_report_refused")
                self.assertEqual(self.world.installs, [("default", NEW), ("default", OLD)])

    def test_while_fleet_is_away_it_waits_and_then_takes_the_first_verdict(self):
        away = (
            "timeout", "unreachable", "host_unknown", "certificate_untrusted", "tls_failed",
            "status_429", "status_500", "status_503", "status_302", "answer_invalid",
            "answer_too_large", "answer_not_from_fleet", "a_code_of_a_later_version",
        )
        for result in away:
            for last, code, commit in (
                ("reported", "updated", NEW),
                ("report_refused", "update_report_refused", OLD),
            ):
                with self.subTest(result=result, last=last):
                    self.world.write("default", OLD)
                    self.world.clock.now += DAY
                    self.world.signs = [(60, "0.4.1", result), (29 * MINUTE, "0.4.1", last)]
                    self.assertEqual(self.world.run(), code)
                    self.assertEqual(self.world.commit(), commit)

    def test_after_thirty_minutes_without_a_verdict_the_new_version_stays(self):
        self.world.put("alpha")
        self.world.signs = [(60, "0.4.1", "timeout"), (31 * MINUTE, "0.4.1", "reported")]
        self.world.clock.after(29 * MINUTE, lambda: self.world.keep_fresh("default", "alpha"))
        self.assertEqual(self.world.run(), "update_unconfirmed")
        self.assertEqual(self.world.installs, [("default", NEW)])  # no neighbour either
        self.assertEqual(sum(self.world.clock.slept), 30 * MINUTE)
        self.assertEqual(self.world.memory()["code"], "update_unconfirmed")
        self.assertTrue(self.lock_is_free())

    def lock_is_free(self):
        lease = part("lease").Lease(self.world.data("default") / "update.lock")
        try:
            return lease.acquire() and not lease.in_memory
        finally:
            lease.release()

    def test_only_an_entry_of_the_target_written_after_the_hand_over_is_the_sign(self):
        # The entry of an earlier visit of the same version, then the old version's own.
        for version, result in (("0.4.1", "reported"), ("0.4.0", "reported")):
            with self.subTest(version):
                self.world.clock.now += 2 * DAY
                self.world.write("default", OLD)
                self.world.sign("default", version, result)
                self.world.signs = [(50, "0.4.0", "reported")]
                self.assertEqual(self.world.run(), "update_did_not_start")
        # Touched, but not written anew: still not.
        self.world.clock.now += 2 * DAY
        self.world.sign("default", "0.4.1", "reported")
        path = self.world.data("default") / "state.json"
        self.world.signs = []
        self.world.at = lambda stage: (
            self.world.clock.after(30, lambda: os.utime(path)) if stage == "handed over" else None
        )
        self.assertEqual(self.world.run(), "update_did_not_start")

    def test_a_sign_written_in_the_moment_of_the_hand_over_counts(self):
        self.world.at = lambda stage: (
            self.world.sign("default", "0.4.1", "reported") if stage == "handed over" else None
        )
        self.assertEqual(self.world.run(), "updated")

    def test_a_damaged_or_missing_state_file_is_no_sign(self):
        path = self.world.data("default") / "state.json"
        for happens in (lambda: path.write_text("{"), path.unlink, lambda: path.write_text("[]")):
            self.world.clock.now += 2 * DAY
            self.world.sign("default", "0.4.0", "reported")
            self.world.clock.after(30, happens)
            self.assertEqual(self.world.run(), "update_did_not_start")

    def test_the_updater_itself_never_writes_the_state_file(self):
        path = self.world.data("default") / "state.json"
        before = (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)
        self.world.run()
        self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino))
        self.assertEqual([p.name for p in path.parent.glob("*.tmp")], [])


class Before(UpdaterCase):
    """What must hold before anything is installed."""

    def test_only_the_one_word_of_the_mirror_check_goes_on(self):
        mirror = part("mirror")
        codes = [
            getattr(mirror, name)
            for name in ("TAG_MISSING", "TAG_MISMATCH", "UNREACHABLE", "UNREADABLE", "TOO_OLD")
        ]
        for code in [*codes, "CONFIRMED", True, "yes"]:
            with self.subTest(code):
                self.world.clock.now += DAY
                self.world.confirmed = code
                self.assertEqual(self.world.run(), code)
                self.untouched()
        self.assertNotIn(("hand over",), self.world.events)

    def test_what_is_not_a_version_and_a_commit_starts_nothing(self):
        for version, commit in (
            ("0.4", NEW), (None, NEW), ("0.4.1", NEW.upper()), ("0.4.1", "main"),
            ("0.4.1", ["x"]), ("0.4.1 --force", NEW),
        ):
            with self.subTest(version=version, commit=commit):
                self.assertEqual(self.world.run(version, commit), "update_malformed")
        self.assertEqual(self.world.asked, [])
        self.assertFalse((self.world.data("default") / "update.json").exists())

    def test_without_the_mirror_as_source_or_a_known_commit_nothing_starts(self):
        for source, commit, code in (
            ("/srv/checkout/agent-fleet", OLD, "update_other_source"),
            ("file:///srv/repo#agent-fleet", OLD, "update_other_source"),
            ("https://github.com/someone/else.git", OLD, "update_other_source"),
            (None, OLD, "update_other_source"),
            (MIRROR, "main", "update_previous_unknown"),
            (MIRROR, None, "update_previous_unknown"),
        ):
            with self.subTest(source=source, commit=commit):
                self.world.write("default", commit, source)
                self.assertEqual(self.world.run(), code)
        (self.world.root / "plugins/.install-metadata.json").unlink()
        self.assertEqual(self.world.run(), "update_other_source")
        self.assertEqual((self.world.installs, self.world.asked), ([], []))

    def test_an_installed_target_is_not_installed_again(self):
        self.world.write("default", NEW)
        self.assertEqual(self.world.run(), "update_not_loaded")
        with mock.patch.object(self.world.updater, "__version__", "0.4.1"):
            self.assertEqual(self.world.run(), "update_current")
        self.assertEqual(self.world.installs, [])

    def test_a_profile_where_it_is_disabled_or_unknown_starts_nothing(self):
        self.world.disabled.add("default")
        self.assertEqual(self.world.run(), "update_disabled")
        self.world.disabled.clear()
        self.world.silent.add("default")
        self.assertEqual(self.world.run(), "update_hermes_no_answer")
        self.untouched()

    def test_a_plugin_disabled_while_the_mirror_is_asked_stays_disabled(self):
        self.world.at = lambda stage: (
            self.world.disabled.add("default") if stage == "mirror" else None
        )
        self.assertEqual(self.world.run(), "update_overtaken")
        self.untouched()
        self.assertEqual(self.world.memory()["code"], "update_overtaken")

    def test_an_update_switched_off_while_the_mirror_is_asked_does_not_begin(self):
        def off(stage):
            self.world.wanted = self.world.wanted and stage != "mirror"

        self.world.at = off
        self.assertEqual(self.world.run(), "update_overtaken")
        self.untouched()

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_an_unwritable_data_directory_starts_nothing(self):
        self.world.put("alpha")
        directory = self.world.data("alpha")
        directory.chmod(0o500)
        self.addCleanup(directory.chmod, 0o700)
        self.assertEqual(self.world.run(name="alpha"), "update_state_not_writable")
        self.untouched("alpha")
        self.assertFalse((self.world.data("default") / "update.json").exists())

    def test_without_a_lock_file_nothing_starts(self):
        (self.world.data("default") / "update.lock").symlink_to("/nowhere/at/all")
        self.assertEqual(self.world.run(), "update_lock_unavailable")
        self.assertEqual(self.world.run(), "update_lock_unavailable")  # and none is held
        self.untouched()

    def test_a_failed_install_changes_nothing_and_hands_nothing_over(self):
        self.world.failing.add("default")
        self.assertEqual(self.world.run(), "update_install_failed")
        self.assertEqual(self.world.events, [("install", "default", NEW)])
        self.assertEqual(self.world.commit(), OLD)

    def test_the_commit_read_afterwards_counts_and_not_the_installers_word(self):
        world = self.world
        world.signs = [(40, "0.4.1", "reported")]

        def says_failed_but_did(*arguments):
            World.install(world, *arguments)
            return "timed_out"

        with mock.patch.object(world.siblings, "install", says_failed_but_did):
            self.assertEqual(world.run(), "updated")
        world.write("default", OLD)
        world.clock.now += DAY
        with mock.patch.object(world.siblings, "install", lambda *_arguments: "ok"):
            self.assertEqual(world.run(), "update_install_failed")


class FailureMemory(UpdaterCase):
    def fail(self):
        self.world.confirmed = "update_mirror_unreachable"
        return self.world.run()

    def test_five_ten_twenty_forty_then_sixty_minutes(self):
        for minutes in (5, 10, 20, 40, 60, 60, 60):
            self.assertEqual(self.fail(), "update_mirror_unreachable")
            asked = len(self.world.asked)
            self.world.clock.now += minutes * MINUTE - 1
            self.assertEqual(self.fail(), "update_waiting")
            self.assertEqual(len(self.world.asked), asked)
            self.world.clock.now += 1
        self.assertEqual(self.fail(), "update_mirror_unreachable")

    def test_it_counts_for_the_whole_installation(self):
        self.world.put("alpha")
        self.fail()
        self.assertEqual(self.world.run(name="alpha"), "update_waiting")
        self.assertEqual(self.world.run("0.4.2", THIRD, name="alpha"), "update_waiting")
        self.assertFalse((self.world.data("alpha") / "update.json").exists())

    def test_a_success_forgets_the_failures_and_two_updates_are_ten_minutes_apart(self):
        self.fail()
        self.world.clock.now += 5 * MINUTE
        self.world.confirmed = "confirmed"
        self.world.signs = [(40, "0.4.1", "reported")]
        self.assertEqual(self.world.run(), "updated")
        self.assertEqual(self.world.memory()["failures"], 0)
        self.world.signs = [(40, "0.4.2", "reported")]
        self.world.clock.now += 10 * MINUTE - 1
        self.assertEqual(self.world.run("0.4.2", THIRD), "update_waiting")
        self.world.clock.now += 1
        self.assertEqual(self.world.run("0.4.2", THIRD), "updated")

    def test_an_install_that_failed_first_keeps_the_ten_minutes_too(self):
        self.world.failing.add("default")
        self.world.run()
        self.world.clock.now += 5 * MINUTE
        self.assertEqual(self.world.run(), "update_waiting")
        self.world.clock.now += 5 * MINUTE
        self.assertEqual(self.world.run(), "update_install_failed")

    def test_a_commit_that_did_not_start_waits_a_day_another_does_not(self):
        self.assertEqual(self.world.run(), "update_did_not_start")
        self.world.clock.now += HOUR
        self.assertEqual(self.world.run(), "update_waiting")
        self.world.signs = [(40, "0.4.2", "reported")]
        self.assertEqual(self.world.run("0.4.2", THIRD), "updated")
        self.world.clock.now += 22 * HOUR
        self.assertEqual(self.world.run(), "update_waiting")
        self.world.clock.now += HOUR
        self.assertEqual(self.world.run(), "update_did_not_start")

    def test_a_refused_report_does_not_block_its_commit_for_a_day(self):
        self.world.signs = [(40, "0.4.1", "report_refused")]
        self.world.run()
        self.assertEqual(self.world.memory()["blocked"], {})

    def test_a_clock_that_moved_never_makes_a_wait_longer(self):
        for shift in (-DAY * 400, -HOUR, -30, 0, 30, DAY * 400):
            with self.subTest(shift):
                self.world.clock.now += 2 * DAY
                self.assertEqual(self.fail(), "update_mirror_unreachable")
                wait = self.world.memory()["wait"]
                self.world.clock.now += 10
                self.world.clock.shift += shift
                self.world.clock.now += wait - 10
                self.assertNotEqual(self.fail(), "update_waiting")

    def test_a_restart_of_the_machine_ends_no_wait_early_and_makes_none_longer(self):
        self.world.clock.now = 9 * DAY
        self.fail()
        moment = self.world.clock.wall()
        self.world.clock.now = 5.0  # up for five seconds, the wall clock is right
        self.world.clock.shift = moment + MINUTE - 5
        self.assertEqual(self.fail(), "update_waiting")
        self.world.clock.now += 4 * MINUTE
        self.assertEqual(self.fail(), "update_mirror_unreachable")

    def test_a_restart_and_a_clock_set_back_together_end_the_wait(self):
        self.world.clock.now = 9 * DAY
        self.fail()
        self.world.clock.now = 5.0
        self.world.clock.shift -= DAY
        self.assertEqual(self.fail(), "update_mirror_unreachable")

    def test_a_blocked_commit_is_free_after_a_day_whatever_the_clock_did(self):
        self.world.run()
        self.world.clock.shift -= 3 * HOUR
        self.world.clock.now += DAY
        self.assertEqual(self.world.run(), "update_did_not_start")

    def test_a_damaged_memory_starts_no_update(self):
        good = {"failures": 1, "wait": 300, "since": [1.0, 1.0], "blocked": {}}
        path = self.world.data("default") / "update.json"
        damaged = [
            b"", b"{", b"[]", b"null", b"\xff", b"{}" + b" " * 70000,
            *(
                json.dumps({**good, key: value}).encode()
                for key, value in (
                    ("failures", -1), ("failures", True), ("failures", "1"), ("failures", None),
                    ("wait", -1), ("wait", "5"), ("wait", float("nan")), ("wait", float("inf")),
                    ("since", None), ("since", [1.0]), ("since", [1.0, "x"]), ("since", 5),
                    ("blocked", []), ("blocked", {"main": [1.0, 1.0]}), ("blocked", {NEW: 1.0}),
                )
            ),
        ]
        for data in damaged:
            with self.subTest(data[:60]):
                path.write_bytes(data)
                self.assertEqual(self.world.run(), "update_memory_unusable")
                self.assertEqual(path.read_bytes(), data)
        path.unlink()
        path.symlink_to(self.world.data("default") / "state.json")
        self.assertEqual(self.world.run(), "update_memory_unusable")
        path.unlink()
        path.write_text(json.dumps({**good, "a_later_field": 1}))
        self.world.signs = [(40, "0.4.1", "reported")]
        self.assertEqual(self.world.run(), "updated")

    def test_a_memory_that_cannot_be_written_starts_no_update(self):
        real = self.world.state.write_json

        def refuse(path, value):
            if Path(path).name == "update.json":
                raise OSError
            real(path, value)

        with mock.patch.object(self.world.state, "write_json", refuse):
            self.assertEqual(self.world.run(), "update_memory_unusable")
        self.untouched()
        self.assertEqual(self.world.asked, [])

    def test_it_remembers_a_bounded_number_of_commits(self):
        memory = self.world.updater.Memory(self.world.data("default") / "update.json", self.world.clock)
        for number in range(60):
            self.world.clock.now += 1
            memory.keep("update_did_not_start", 1, True, {}, f"{number:040x}")
        kept = self.world.memory()["blocked"]
        self.assertEqual(sorted(kept), [f"{number:040x}" for number in range(10, 60)])

    def test_it_says_who_tried_what_for_the_next_version_to_report(self):
        self.world.put("alpha")
        self.world.run(name="alpha")
        kept = self.world.memory()
        self.assertEqual(
            (kept["code"], kept["profile"], kept["version"], kept["commit"]),
            ("update_did_not_start", "alpha", "0.4.1", NEW),
        )


class PuttingBack(UpdaterCase):
    def test_github_away_then_back(self):
        self.world.failing.add(("default", OLD))
        self.world.clock.after(2 * HOUR, self.world.failing.clear)
        self.assertEqual(self.world.run(), "update_did_not_start")
        self.assertEqual(self.world.commit(), OLD)
        self.assertGreater(len(self.world.installs), 5)

    def test_it_gives_up_after_six_hours_with_a_code_of_its_own(self):
        self.world.failing.add(("default", OLD))
        self.assertEqual(self.world.run(), "update_put_back_failed")
        self.assertEqual(self.world.commit(), NEW)
        waited = sum(self.world.clock.slept) - 3 * MINUTE
        self.assertLessEqual(waited, 6 * HOUR)
        self.assertGreater(waited, 5 * HOUR)
        self.assertEqual(self.world.memory()["code"], "update_put_back_failed")
        self.assertIn(NEW, self.world.memory()["blocked"])

    def test_the_failure_is_remembered_before_the_old_version_is_put_back(self):
        seen = []

        def look(stage):
            if stage == "install default 0.4.0":
                seen.append((self.world.memory()["code"], list(self.world.memory()["blocked"])))

        self.world.at = look
        self.world.run()
        self.assertEqual(seen, [("update_did_not_start", [NEW])])

    def test_what_somebody_else_did_meanwhile_stands(self):
        world = self.world
        for happens, commit in (
            (lambda: world.write("default", THIRD), THIRD),
            (lambda: world.write("default", NEW, "/srv/checkout"), NEW),
            (lambda: world.disabled.add("default"), NEW),
            (lambda: shutil.rmtree(world.root / "plugins"), None),
        ):
            with self.subTest(commit):
                world.clock.now += 2 * DAY
                world.disabled.clear()
                world.installs.clear()
                world.write("default", OLD)
                world.clock.after(60, happens)
                self.assertEqual(world.run(), "update_overtaken")
                self.assertEqual(world.installs, [("default", NEW)])
                self.assertEqual(world.commit(), commit)

    def test_an_error_while_putting_back_is_one_more_failed_try(self):
        real, failed = self.world.is_enabled, []

        def broken(root, name):
            if self.world.memory_code() == "update_did_not_start" and len(failed) < 3:
                failed.append(1)
                raise RuntimeError
            return real(root, name)

        with mock.patch.object(self.world.siblings, "is_enabled", broken):
            self.assertEqual(self.world.run(), "update_did_not_start")
        self.assertEqual((len(failed), self.world.commit()), (3, OLD))

    def test_while_hermes_says_nothing_it_does_not_switch_anything_on(self):
        self.world.clock.after(60, lambda: self.world.silent.add("default"))
        self.world.clock.after(HOUR, self.world.silent.clear)
        self.assertEqual(self.world.run(), "update_did_not_start")
        self.assertGreater(self.world.clock.now, HOUR)


class HandingOver(UpdaterCase):
    def test_the_lease_is_free_only_once_the_new_version_is_installed(self):
        self.world.signs = [(40, "0.4.1", "reported")]
        self.world.put("alpha")
        self.world.run()
        self.assertEqual(
            self.world.events,
            [("install", "default", NEW), ("hand over",), ("install", "alpha", NEW)],
        )

    def test_the_old_reporter_reports_no_more_and_never_writes_its_state_again(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 1)
        reporter.hand_over()
        lease = part("lease").Lease(profile.data_dir / "lease.lock")
        self.addCleanup(lease.release)
        self.assertTrue(lease.acquire())
        path = profile.data_dir / "state.json"
        path.write_text("the new version's sign")
        reporter._sent_at = None
        reporter.cycle()
        reporter._remember(profile.data_dir, "reported")
        reporter._failed(profile.data_dir, "timeout")
        lease.release()
        reporter.cycle()  # not even with the lease free again
        self.assertTrue(lease.acquire())
        self.assertEqual(path.read_text(), "the new version's sign")
        self.assertEqual(len(fleet.reports()), 1)
        with mock.patch.object(part("reporter"), "FIRST_DELAY_SECONDS", 0):
            reporter.run()  # returns at once
        self.assertEqual(path.read_text(), "the new version's sign")


class Neighbours(UpdaterCase):
    def setUp(self):
        super().setUp()
        self.world.signs = [(40, "0.4.1", "reported")]

    def updated(self):
        return [name for name, _commit in self.world.installs if name != "default"]

    def test_the_others_of_the_same_deployment_follow(self):
        for name in ("alpha", "beta"):
            self.world.put(name)
        self.world.write("beta", THIRD)  # newer: the ring's version counts
        self.assertEqual(self.world.run(), "updated")
        self.assertEqual(self.world.installs, [(n, NEW) for n in ("default", "alpha", "beta")])

    def test_a_named_profile_updates_itself_first_and_then_the_root(self):
        self.world.put("alpha")
        self.world.hand_over = lambda: self.world.clock.after(
            40, lambda: self.world.sign("alpha", "0.4.1", "reported")
        )
        self.assertEqual(self.world.run(name="alpha"), "updated")
        self.assertEqual(self.world.installs, [("alpha", NEW), ("default", NEW)])

    def test_only_after_the_own_profile_succeeded(self):
        self.world.put("alpha")
        for signs in ([], [(40, "0.4.1", "report_refused")], [(40, "0.4.1", "timeout")]):
            self.world.write("default", OLD)
            self.world.clock.now += 2 * DAY
            self.world.keep_fresh("default", "alpha")
            self.world.signs = signs
            self.world.run()
        self.assertEqual(self.updated(), [])
        self.world.write("default", OLD)
        self.world.clock.now += 2 * DAY
        self.world.keep_fresh("default", "alpha")
        self.world.signs = [(40, "0.4.1", "reported")]
        self.assertEqual(self.world.run(), "updated")
        self.assertEqual(self.updated(), ["alpha"])  # it was only waiting for that

    def test_what_a_neighbour_left_too_long_ago_or_in_the_future_counts_as_unknown(self):
        """Its gateway stopped, and its admin may have changed the setting since."""
        world = self.world
        for name, age in (("fresh", 0), ("old", 28 * MINUTE), ("too-old", 30 * MINUTE + 1),
                          ("from-yesterday", DAY), ("future", -HOUR), ("undated", None)):
            world.put(name)
            path = world.data(name) / "shared.json"
            kept = json.loads(path.read_text())
            del kept["refreshed_at"]
            if age is not None:
                kept["refreshed_at"] = int(world.clock.wall()) - age
            world.state.write_json(path, kept)
        self.assertEqual(world.run(), "updated")
        self.assertEqual(self.updated(), ["fresh", "old"])

    def test_every_rule_that_skips_a_neighbour(self):
        world = self.world
        world.put("good")
        world.put("elsewhere", deployment=ELSEWHERE)
        world.put("other-fleet", fleet="https://fleet.example.org")  # the same id, by chance or not
        world.put("unknown", deployment=None)
        world.put("opted-out", auto_update=False)
        world.put("not-a-truth", auto_update="yes")
        world.put("disabled")
        world.disabled.add("disabled")
        world.put("silent")
        world.silent.add("silent")
        world.put("local", source="/srv/checkout/agent-fleet")
        world.put("foreign", source="https://github.com/someone/else.git")
        world.put("no-commit", commit="main")
        world.put("current", commit=NEW)
        world.put("under_score")
        world.put("theirs")
        world.put("re-enrolled")
        world.share("re-enrolled", HERE, True, str(uuid.uuid4()))  # of the enrolment before
        world.put("unenrolled")
        (world.data("unenrolled") / "enrolment.json").unlink()
        world.put("not-installed")
        shutil.rmtree(world.home("not-installed") / "plugins")
        world.put("only-a-record")
        shutil.rmtree(world.home("only-a-record") / "plugins/agent-fleet")
        world.put("deleted")
        (world.root / "profiles/.deleted").mkdir()
        (world.root / "profiles/.deleted/deleted").touch()
        real_stat = os.stat

        def owned(path, *args, **kwargs):
            found = real_stat(path, *args, **kwargs)
            if str(path).endswith("/profiles/theirs"):
                return os.stat_result((found.st_mode, *found[1:4], found.st_uid + 1, *found[5:]))
            return found

        with mock.patch.object(world.siblings.os, "stat", owned):
            self.assertEqual(world.run(), "updated")
        self.assertEqual(self.updated(), ["good"])
        self.assertIn("disabled", world.disabled)
        self.assertEqual(world.commit("disabled"), OLD)

    def test_a_neighbour_switched_off_while_hermes_is_asked_is_left_alone(self):
        self.world.put("alpha")
        real = self.world.is_enabled

        def slowly(root, name):
            if name == "alpha":
                path = self.world.data("alpha") / "shared.json"
                path.write_text(json.dumps({**json.loads(path.read_text()), "auto_update": False}))
            return real(root, name)

        with mock.patch.object(self.world.siblings, "is_enabled", slowly):
            self.assertEqual(self.world.run(), "updated")
        self.assertEqual(self.updated(), [])

    def test_an_own_deployment_that_is_not_known_skips_all(self):
        self.world.put("default", deployment=None)
        (self.world.data("default") / "shared.json").unlink()
        self.world.put("alpha", deployment=None)
        self.assertEqual(self.world.run(), "updated")
        self.assertEqual(self.updated(), [])

    def test_one_that_fails_does_not_stop_the_next_and_leaves_the_own_success(self):
        for name in ("alpha", "beta"):
            self.world.put(name)
        self.world.failing.add("alpha")
        self.assertEqual(self.world.run(), "update_neighbour_failed")
        self.assertEqual(self.world.commit("beta"), NEW)
        self.assertEqual(self.world.commit("alpha"), OLD)
        kept = self.world.memory()
        self.assertEqual((kept["code"], kept["failures"]), ("update_neighbour_failed", 0))


class TwoAtOnce(UpdaterCase):
    def test_one_works_and_the_other_says_busy_and_changes_nothing(self):
        world = self.world
        world.put("alpha")
        world.signs = [(40, "0.4.1", "reported")]
        inside, go_on, said = threading.Event(), threading.Event(), []

        def wait(stage):
            if stage == "mirror":
                inside.set()
                go_on.wait(10)

        world.at = wait
        first = threading.Thread(target=lambda: said.append(world.run()))
        first.start()
        self.assertTrue(inside.wait(10))
        before = {p: p.read_bytes() for p in world.root.rglob("*") if p.is_file()}
        self.assertEqual(world.run(name="alpha"), "update_busy")
        self.assertEqual({p: p.read_bytes() for p in world.root.rglob("*") if p.is_file()}, before)
        self.assertEqual(world.installs, [])
        go_on.set()
        first.join(10)
        self.assertEqual(said, ["updated"])


STAGES = {
    # where the updater is killed: (what is installed then, whether its commit is blocked)
    "mirror": (OLD, False),
    "install default 0.4.1": (OLD, False),
    "installed default 0.4.1": (NEW, False),
    "handed over": (NEW, False),
    "waiting": (NEW, False),
    "install default 0.4.0": (NEW, True),
    "installed default 0.4.0": (OLD, True),
    "install alpha 0.4.1": (NEW, False),
    "installed alpha 0.4.1": (NEW, False),
}


class Killed(UpdaterCase):
    """SIGKILL at each stage, in a process of its own: no code of ours runs afterwards."""

    def test_the_next_start_finds_a_usable_state_and_a_free_lock(self):
        for stage, (installed, blocked) in STAGES.items():
            with self.subTest(stage):
                self.killed(stage, installed, blocked)

    def killed(self, stage, installed, blocked):
        world = self.world
        world.clock = FakeClock()
        world.clock.now = 4980.0  # just before the other process' clock
        for name in ("default", "alpha"):
            world.put(name)
        (world.data("default") / "update.json").unlink(missing_ok=True)
        done = subprocess.run(
            [sys.executable, "-B", "-W", "error", "-m", "tests.test_updater", str(world.root), stage],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual((done.returncode, done.stderr), (-signal.SIGKILL, ""))
        self.assertEqual(world.commit(), installed)
        memory = world.memory()
        self.assertEqual(NEW in memory["blocked"], blocked)
        self.assertEqual(memory["wait"], 5 * MINUTE if stage == "mirror" else 10 * MINUTE)
        self.assertEqual(json.loads((world.data("default") / "state.json").read_text())["result"], "reported")
        # The next start runs what is installed. At once it waits; later it goes on or is done.
        world.clock = FakeClock()
        world.clock.now = memory["since"][1] + 1
        world.signs = [(40, "0.4.1", "reported")]
        with mock.patch.object(world.updater, "__version__", VERSIONS[installed]):
            self.assertEqual(world.run(), "update_waiting")
            world.clock.now += 2 * DAY
            self.assertEqual(world.run(), "updated" if installed == OLD else "update_current")
            self.assertEqual(world.commit(), NEW)


def die_at(root, stage):
    """The other process of `Killed`."""
    # Only Hermes' functions are needed; the installation is the one of the test.
    beside = Path(root).parent / f"killed-{os.getpid()}" / "data"
    sys.modules.update(FakeHermes(beside).modules())
    world = World(root)
    world.clock.now = 4990.0
    for patch in world.patches():
        patch.start()

    def die(now):
        if now == stage:
            os.kill(os.getpid(), signal.SIGKILL)

    world.at = die
    if stage == "waiting":
        world.clock.after(60, lambda: die("waiting"))
    if "alpha" in stage:
        world.signs = [(40, "0.4.1", "reported")]
    world.run()


class ThroughHermes(SiblingsCase):
    """The same path once through the real `siblings.py` and a `hermes` on this machine."""

    def test_an_update_with_the_installers_arguments_and_nothing_else(self):
        trees = {}
        for commit in (OLD, NEW):
            trees[commit] = str(self.bin / VERSIONS[commit])
            shutil.copytree(self.source, trees[commit])
            manifest = Path(trees[commit]) / "plugin.yaml"
            text, count = re.subn(r"(?m)^version: .*$", f"version: {VERSIONS[commit]}", manifest.read_text())
            self.assertEqual(count, 1)
            manifest.write_text(text)
        world = World(self.hermes.root)
        world.put("default")
        world.signs = [(40, "0.4.1", "reported")]
        self.settings["trees"] = trees
        (self.bin / "settings.json").write_text(json.dumps(self.settings))
        for patch in (*running(VERSIONS[OLD]), mock.patch.object(world.updater.mirror, "check", world.check)):
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(world.run(), "updated")
        self.assertEqual(part("siblings").installed_version(self.hermes.root), "0.4.1")
        listing = ["-p", "default", "plugins", "list", "--json", "--no-bundled"]
        install = ["-p", "default", "plugins", "install", MIRROR, "--ref", NEW, "--enable", "--force"]
        self.assertEqual(self.calls(), [listing, listing, install, listing])


if __name__ == "__main__":
    if len(sys.argv) == 3 and " ".join(sys.argv[2:]) in STAGES:
        die_at(sys.argv[1], sys.argv[2])
    else:
        unittest.main()
