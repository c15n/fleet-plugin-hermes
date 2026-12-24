"""Never harm the host agent (ADR-0048): the plugin is a guest in the agent's process. Each
rule of it is a test here; the same rules run end to end on real Hermes in `ci/`."""

import errno
import os
import subprocess
import sys
import textwrap
import threading
import time
import tracemalloc
import unittest
import uuid
from unittest import mock

from tests.support import (
    AGENT_ID,
    HERMES_MODULES,
    OTHER_TOKEN,
    PLUGIN,
    TOKEN,
    FakeContext,
    PluginCase,
    load_plugin,
    part,
)


def reporters():
    return [t for t in threading.enumerate() if t.name == "agent-fleet-reporter"]


def wait_until(condition, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class Register(PluginCase):
    def register(self, name="default"):
        context = FakeContext(self.hermes)
        with self.hermes.scope(name):
            self.plugin.register(context)
        self.addCleanup(lambda: [callback() for callback in context.unload])
        return context

    def quick(self, first=0.0, cycle=0.02):
        reporter = part("reporter")
        for name, value in (("FIRST_DELAY_SECONDS", first), ("CYCLE_SECONDS", cycle)):
            patcher = mock.patch.object(reporter, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_returns_at_once_and_touches_neither_disk_nor_network(self):
        part("host")  # the import itself is Hermes' load time, not register()'s
        before = sorted(p for p in self.directory.rglob("*"))
        with mock.patch("socket.socket", side_effect=AssertionError("network")):
            began = time.monotonic()
            self.register()
            took = time.monotonic() - began
        self.assertLess(took, 0.1)
        self.assertEqual(sorted(p for p in self.directory.rglob("*")), before)
        self.assertEqual(len(reporters()), 1)

    def test_every_hermes_import_failing_returns_normally(self):
        class Broken:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in {m.split(".")[0] for m in HERMES_MODULES}:
                    raise ImportError("broken")

        for name in HERMES_MODULES:
            sys.modules.pop(name, None)
        with mock.patch.object(sys, "meta_path", [Broken(), *sys.meta_path]):
            plugin = load_plugin()
            part("host")
            began = time.monotonic()
            plugin.register(FakeContext(self.hermes))
            self.assertLess(time.monotonic() - began, 0.1)
        self.assertEqual(reporters(), [])
        self.assertEqual(self.log.lines, ["agent-fleet: not started (ImportError)"])

    def test_each_hermes_call_failing_never_raises_into_hermes(self):
        for method in ("get_config", "register_cli_command", "on_unload"):
            with self.subTest(method):
                context = FakeContext(self.hermes)
                setattr(context, method, mock.Mock(side_effect=RuntimeError("no")))
                with self.hermes.scope():
                    self.plugin.register(context)
                [callback() for callback in context.unload]
                self.assertTrue(wait_until(lambda: not reporters()))

    def test_the_thread_is_a_daemon(self):
        self.register()
        self.assertTrue(all(thread.daemon for thread in reporters()))

    def test_unload_ends_the_thread_at_once(self):
        context = self.register()
        began = time.monotonic()
        [callback() for callback in context.unload]
        self.assertLess(time.monotonic() - began, 0.05)
        self.assertTrue(wait_until(lambda: not reporters(), 2))

    def test_each_profile_reports_as_itself_with_its_own_token(self):
        """One process, three profiles, as in a multiplexed gateway."""
        self.quick()
        fleet = self.fleet()
        tokens = {"default": TOKEN, "alpha": OTHER_TOKEN, "beta": "fleetobs_" + "v" * 43}
        for name, token in tokens.items():
            home = self.enrolled(fleet.url, name, token).home
            self.add_skill(home, f"only-{name}")
        for name in tokens:
            self.register(name)
        self.assertTrue(wait_until(lambda: len(fleet.reports()) >= 3))
        time.sleep(0.2)  # several cycles: nothing changed, so nothing more is sent
        seen = {}
        for request in fleet.reports():
            body = request.json
            key = body["agent"]["native_key"]
            self.assertNotIn(key, seen)
            seen[key] = (request.headers["Authorization"], body)
        self.assertEqual(set(seen), set(tokens))
        for name, (authorization, body) in seen.items():
            self.assertEqual(authorization, f"Bearer {tokens[name]}")
            names = [s["name"] for s in body["inventory"]["skills"]["items"]]
            self.assertEqual(names, [f"only-{name}"])
            self.assertEqual(body["deployment"]["root_profile"], name == "default")
            self.assertEqual(body["deployment"]["profile_count"], 3)

    def test_registered_twice_one_reporter_reports(self):
        self.quick()
        fleet = self.fleet()
        self.enrolled(fleet.url)
        self.register()
        self.register()
        self.assertTrue(wait_until(lambda: fleet.reports()))
        time.sleep(0.3)
        self.assertEqual(len(fleet.reports()), 1)

    def test_after_a_reload_the_new_reporter_takes_over(self):
        """The old thread may hold the lease a moment longer: the new one asks again."""
        self.quick()
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        old = self.register()
        self.assertTrue(wait_until(lambda: fleet.reports()))
        self.register()
        time.sleep(0.1)
        [callback() for callback in old.unload]
        self.assertTrue(wait_until(lambda: len(reporters()) == 1))
        self.add_skill(profile.home, "after-reload")
        self.assertTrue(
            wait_until(
                lambda: any(b"after-reload" in r.body for r in fleet.reports()),
            )
        )

    def test_a_cycle_that_always_fails_never_ends_the_loop_and_logs_once(self):
        self.quick()
        calls = []

        def broken(_self):
            calls.append(1)
            raise RuntimeError("secret detail")

        with mock.patch.object(part("reporter").Reporter, "cycle", broken):
            self.register()
            self.assertTrue(wait_until(lambda: len(calls) > 5))
        self.assertEqual(self.log.lines, ["agent-fleet: cycle_failed_RuntimeError"])

    def test_switched_off_it_stays_silent(self):
        self.quick()
        fleet = self.fleet()
        self.enrolled(fleet.url)
        self.hermes.config[str(self.hermes.root)] = {
            "plugins": {"entries": {"agent-fleet": {"settings": {"enabled": False}}}}
        }
        self.register()
        self.assertTrue(wait_until(lambda: self.log.lines))
        time.sleep(0.1)
        self.assertEqual(fleet.requests, [])
        self.assertEqual(self.log.lines, ["agent-fleet: disabled"])


class Cycle(PluginCase):
    """One cycle at a time, without the thread."""

    def setUp(self):
        super().setUp()
        self.scope = self.hermes.scope()
        self.scope.__enter__()
        self.addCleanup(self.scope.__exit__)

    def test_reports_when_due_and_when_something_changed(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        reporter.cycle()
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 1)
        self.add_skill(profile.home, "new-skill")
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 2)
        reporter._sent_at -= 5 * 60
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 3)
        self.assertEqual(self.kept(profile)["result"], "reported")

    def test_no_enrolment_no_request_until_there_is_one(self):
        fleet = self.fleet()
        profile = self.profile()
        reporter = self.reporter(profile)
        reporter.cycle()
        self.assertEqual(self.log.lines, ["agent-fleet: not_enrolled"])
        self.enrolled(fleet.url)
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 1)

    def test_fleet_away_waits_five_to_sixty_minutes(self):
        fleet = self.fleet()
        fleet.status = 500
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        waits = []
        for _ in range(8):
            reporter.cycle()
            reporter.cycle()  # within the wait: nothing is sent
            waits.append(reporter._memory["retry_at"] - time.time())
            reporter._memory["retry_at"] = time.time() - 1
        self.assertEqual(len(fleet.reports()), 8)
        for wait, low, high in zip(waits, (5, 10, 20, 40, 60, 60), (6, 12, 24, 48, 60, 60)):
            self.assertGreaterEqual(wait, low * 60 - 2)
            self.assertLessEqual(wait, high * 60 + 2)
        self.assertEqual(self.log.lines, ["agent-fleet: status_500"])

    def test_retry_after_counts_within_the_bounds(self):
        backoff = part("reporter").backoff_seconds
        self.assertEqual(backoff(1, 1), 300)
        self.assertEqual(backoff(1, 900), 900)
        self.assertEqual(backoff(1, 7200), 7200)  # Fleet may ask for more than an hour …
        self.assertEqual(backoff(1, 10**8), 86400)  # … up to a day (ADR-0053)
        fleet = self.fleet()
        fleet.status, fleet.headers = 429, {"Retry-After": "900"}
        reporter = self.reporter(self.enrolled(fleet.url))
        reporter.cycle()
        self.assertAlmostEqual(reporter._memory["retry_at"] - time.time(), 900, delta=5)

    def test_the_wait_survives_a_restart_but_not_a_moved_clock(self):
        fleet = self.fleet()
        fleet.status = 503
        profile = self.enrolled(fleet.url)
        self.reporter(profile).cycle()
        first = fleet.reports()
        reporter = self.reporter(profile)
        self._release_all()
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), len(first))
        kept = self.kept(profile)
        kept["retry_at"] = time.time() + 10**7
        part("state").write_json(profile.data_dir / "state.json", kept)
        self._release_all()
        self.reporter(profile).cycle()
        self.assertEqual(len(fleet.reports()), len(first) + 1)

    _reporters = ()

    def _release_all(self):
        """Frees the lease the previous reporter of this test still holds."""
        for reporter in self._reporters:
            if reporter._lease is not None:
                reporter._lease.release()

    def reporter(self, profile, **options):
        made = super().reporter(profile, **options)
        self._reporters = (*self._reporters, made)
        return made

    def test_a_revoked_token_stops_until_a_new_enrolment(self):
        fleet = self.fleet()
        fleet.status = 401
        fleet.body = {"error": "unauthorized", "next": {"action": "stop"}}
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        for _ in range(4):
            reporter.cycle()
            self.add_skill(profile.home, f"s{len(fleet.requests)}")
        self.assertEqual(len(fleet.reports()), 1)
        self.assertEqual(self.log.lines, ["agent-fleet: revoked"])
        self._release_all()
        self.reporter(profile).cycle()  # a restart does not try the dead token again
        self.assertEqual(len(fleet.reports()), 1)
        self._release_all()
        fleet.status, fleet.body = 200, None
        self.enrolled(fleet.url, token=OTHER_TOKEN)
        reporter.cycle()
        self.assertEqual(fleet.reports()[-1].headers["Authorization"], f"Bearer {OTHER_TOKEN}")

    def test_a_plain_401_is_asked_again_once_a_day(self):
        """A token unknown after a rollback or a restore may be valid again (ADR-0053, Q3)."""
        fleet = self.fleet()
        fleet.status, fleet.body = 401, {"error": "unauthorized"}
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        reporter.cycle()
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 1)
        self.assertEqual(self.kept(profile)["result"], "unauthorized")
        wait = reporter._memory["retry_at"] - time.time()
        self.assertGreaterEqual(wait, 86400 - 5)
        self.assertLessEqual(wait, 86400 * 1.1 + 5)
        self.assertNotIn("stopped", reporter._memory)
        reporter._memory["retry_at"] = time.time() - 1
        fleet.status, fleet.body = 200, None
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 2)
        self.assertEqual(self.kept(profile)["result"], "reported")

    def test_a_refused_report_is_retried_never_stopped(self):
        """0.2.0 stopped here; one slip in Fleet would have silenced every agent (ADR-0053)."""
        for status, body, code in (
            (400, None, "report_refused"),
            (404, {"error": "not_found"}, "status_404"),
            (404, b"404 page not found\n", "answer_not_from_fleet"),
            (409, None, "agent_mismatch"),
            (413, None, "report_refused"),
        ):
            with self.subTest(status=status, body=body):
                fleet = self.fleet()
                fleet.status, fleet.body = status, body
                profile = self.enrolled(fleet.url)
                self._release_all()
                reporter = self.reporter(profile)
                reporter.cycle()
                reporter.cycle()  # within the backoff: nothing is sent
                self.assertEqual(len(fleet.reports()), 1)
                self.assertEqual(self.kept(profile)["result"], code)
                self.assertNotIn("stopped", self.kept(profile))
                wait = reporter._memory["retry_at"] - time.time()
                self.assertGreaterEqual(wait, 5 * 60 - 2)
                self.assertLessEqual(wait, 6 * 60 + 2)
                reporter._memory["retry_at"] = time.time() - 1
                fleet.status, fleet.body = 200, None
                reporter.cycle()
                self.assertEqual(len(fleet.reports()), 2)
                self.assertEqual(self.kept(profile)["result"], "reported")

    def test_only_a_404_without_fleets_error_body_is_not_from_fleet(self):
        """ADR-0064: what the updater reads as no verdict on a release, and nothing beside it."""
        reporter, updater = part("reporter"), part("updater")
        for body in ({"error": "not_found"}, {"error": ""}, {"error": "x", "more": 1}):
            with self.subTest(body):
                code = reporter.refusal(part("transport").Answer(404, body, None))
                self.assertEqual(code, "status_404")
                self.assertIs(updater.verdict(code), False)
        for body in (None, {}, {"message": "x"}, {"error": None}, {"error": 404}, {"error": ["x"]}):
            with self.subTest(body):
                code = reporter.refusal(part("transport").Answer(404, body, None))
                self.assertEqual(code, "answer_not_from_fleet")
                self.assertIsNone(updater.verdict(code))
        for status in (400, 402, 403, 405, 408, 409, 410, 413, 415, 418, 421, 422, 451, 499):
            for body in (None, {}, {"error": "x"}):
                with self.subTest(status=status, body=body):
                    code = reporter.refusal(part("transport").Answer(status, body, None))
                    self.assertIs(updater.verdict(code), False)

    def test_fleet_says_sleep_and_the_plugin_waits_that_long(self):
        fleet = self.fleet()
        fleet.body = {"next": {"action": "sleep", "seconds": 86400}}
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        reporter.cycle()
        self.add_skill(profile.home, "changed-meanwhile")
        reporter.cycle()  # a change does not wake it
        self.assertEqual(len(fleet.reports()), 1)
        self.assertEqual(self.kept(profile)["result"], "sleeping")
        wait = reporter._memory["retry_at"] - time.time()
        self.assertGreaterEqual(wait, 86400 - 5)
        self.assertLessEqual(wait, 86400 * 1.1 + 5)
        self._release_all()
        self.reporter(profile).cycle()  # a restart keeps the sleep
        self.assertEqual(len(fleet.reports()), 1)
        fleet.body = None
        self._release_all()
        reporter._memory["retry_at"] = time.time() - 1
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 2)
        self.assertEqual(self.kept(profile)["result"], "reported")

    def test_a_moved_clock_never_extends_a_sleep(self):
        fleet = self.fleet()
        fleet.body = {"next": {"action": "sleep", "seconds": 600}}
        profile = self.enrolled(fleet.url)
        self.reporter(profile).cycle()
        kept = self.kept(profile)
        kept["retry_at"] = time.time() + 10 * 86400  # the clock moved back ten days
        part("state").write_json(profile.data_dir / "state.json", kept)
        fleet.body = None
        self._release_all()
        self.reporter(profile).cycle()
        self.assertEqual(len(fleet.reports()), 2)

    def test_a_sleep_outside_the_bounds_or_an_unknown_action_is_ignored(self):
        for answer in (
            {"next": {"action": "sleep", "seconds": 5}},
            {"next": {"action": "sleep", "seconds": 10**9}},
            {"next": {"action": "sleep", "seconds": "86400"}},
            {"next": {"action": "sleep", "seconds": True}},
            {"next": {"action": "dance", "seconds": 600}},
            {"next": "sleep"},
            {"next": {"action": "stop"}},  # stop belongs to a 401 only
        ):
            with self.subTest(answer=answer):
                fleet = self.fleet()
                fleet.body = answer
                profile = self.enrolled(fleet.url)
                self._release_all()
                reporter = self.reporter(profile)
                reporter.cycle()
                self.assertEqual(self.kept(profile)["result"], "reported")
                self.assertNotIn("retry_at", reporter._memory)
                self.assertNotIn("stopped", reporter._memory)

    def test_a_new_plugin_version_asks_at_once(self):
        fleet = self.fleet()
        fleet.body = {"next": {"action": "sleep", "seconds": 86400}}
        profile = self.enrolled(fleet.url)
        self.reporter(profile).cycle()
        fleet.body = None
        self._release_all()
        with mock.patch.object(part("reporter"), "__version__", "9.9.9"):
            self.reporter(profile).cycle()
        self.assertEqual(len(fleet.reports()), 2)

    def test_a_copied_enrolment_is_not_used(self):
        """`hermes profile create --clone-all` copies plugin-data: the clone must not report
        with its source's token (ADR-0053)."""
        fleet = self.fleet()
        source = self.enrolled(fleet.url, name="default")
        state = part("state")
        clone = self.profile("clone")
        clone.data_dir.mkdir(parents=True, exist_ok=True)
        enrolment = state.Enrolment(fleet.url, TOKEN, AGENT_ID, str(uuid.uuid4()), "default")
        state.write_json(clone.data_dir / state.ENROLMENT_FILE, enrolment.to_json())
        with self.hermes.scope("clone"):
            self.reporter(clone).cycle()
        self.assertEqual(fleet.reports(), [])
        self.assertIn("agent-fleet: enrolment_of_another_profile", self.log.lines)
        self.assertIsNone(state.load_enrolment(clone.data_dir, "clone"))
        self.assertIsNotNone(state.load_enrolment(source.data_dir, "default"))

    def test_an_answer_that_is_not_fleets_is_a_failure(self):
        fleet = self.fleet()
        fleet.body = b"<html>a captive portal</html>"
        profile = self.enrolled(fleet.url)
        self.reporter(profile).cycle()
        self.assertEqual(self.kept(profile)["result"], "answer_invalid")

    def test_damaged_files_are_nothing_worse_than_missing(self):
        fleet = self.fleet()
        for name in ("state.json", "enrolment.json", "install_id"):
            for damage in (b"", b"{", b"[]", b"\xff" * 100, b"[" * 60000, b"x" * 200000):
                with self.subTest(name=name, damage=damage[:4]):
                    profile = self.enrolled(fleet.url)
                    (profile.data_dir / name).write_bytes(damage)
                    before = len(fleet.reports())
                    self._release_all()
                    self.reporter(profile).cycle()
                    sent = len(fleet.reports()) - before
                    self.assertEqual(sent, 1 if name == "state.json" else 0)

    def test_hostile_state_values_are_ignored(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        enrolment_id = part("state").load_enrolment(profile.data_dir).enrolment_id
        for value in ("x", -1, True, [], {"a": 1}, float("1e308")):
            with self.subTest(value):
                part("state").write_json(
                    profile.data_dir / "state.json",
                    {"enrolment_id": enrolment_id, "failures": value, "retry_at": value}
                    | {"stopped": [value], "plugin_version": value},
                )
                before = len(fleet.reports())
                self._release_all()
                self.reporter(profile).cycle()
                self.assertEqual(len(fleet.reports()) - before, 1)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root writes anywhere")
    def test_a_read_only_data_dir_still_reports_and_says_so(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        profile.data_dir.chmod(0o500)
        self.addCleanup(profile.data_dir.chmod, 0o700)
        reporter = self.reporter(profile)
        reporter.cycle()
        self.assertIn({"code": "state_not_writable"}, fleet.reports()[0].json["warnings"])
        second = self.reporter(profile)  # no lock file either: the process' own set guards
        second.cycle()
        reporter.cycle()
        self.assertEqual(len(fleet.reports()), 1)

    def test_a_full_disk_still_reports_and_says_so_next_time(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(part("state").os, "write", side_effect=full):
            reporter.cycle()
            self.add_skill(profile.home, "another")
            reporter.cycle()
        self.assertEqual(len(fleet.reports()), 2)
        self.assertIn({"code": "state_not_writable"}, fleet.reports()[1].json["warnings"])
        self.assertEqual([p.name for p in profile.data_dir.glob("*.tmp")], [])

    def test_nothing_secret_is_kept_or_logged(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        reporter = self.reporter(profile)
        for status in (200, 500, 401):
            fleet.status = status
            self.add_skill(profile.home, f"skill-{status}")
            reporter._memory.pop("retry_at", None)
            reporter.cycle()
            self.assertNotIn(TOKEN, (profile.data_dir / "state.json").read_text())
        self.assertEqual(len(fleet.reports()), 3)
        self.assertNotIn(TOKEN, "\n".join(self.log.lines))
        self.assertNotIn(fleet.url, "\n".join(self.log.lines))
        self.assertEqual((profile.data_dir / "enrolment.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((profile.data_dir / "state.json").stat().st_mode & 0o777, 0o600)

    def test_a_report_outside_the_contract_is_withheld(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        inventory = part("inventory")
        real = inventory.build_report

        def careless(*arguments):
            body = real(*arguments)
            body["inventory"]["memory_provider"] = "what the user said"
            return body

        with mock.patch.object(inventory, "build_report", careless):
            self.reporter(profile).cycle()
        self.assertEqual(fleet.requests, [])
        self.assertIn("body.inventory.memory_provider", self.log.lines[0])
        self.assertNotIn("what the user said", "\n".join(self.log.lines))

    def test_ten_thousand_skills_stay_within_the_bounds(self):
        profile = self.enrolled("http://127.0.0.1:9")
        skills = profile.home / "skills"
        for index in range(10000):
            skill = skills / f"skill-{index:05d}-with-a-rather-long-name-to-fill-the-report"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("Text.\n")
        inventory, contract = part("inventory"), part("contract")
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        body = inventory.build_report(profile, "7c9e6679-7425-40de-944b-e07fc1f90ae7", 300)
        _now, peak = tracemalloc.get_traced_memory()
        contract.check_report(body)
        self.assertLessEqual(len(inventory.encode(body)), contract.MAX_BODY_BYTES)
        found = body["inventory"]["skills"]
        self.assertEqual(len(found["items"]) + found["unlisted_count"], 10000)
        self.assertLessEqual(len(found["items"]), contract.MAX_SKILLS)
        self.assertIn({"code": "inventory_truncated"}, body["warnings"])
        self.assertLess(peak, 64 * 1024 * 1024)


class Processes(PluginCase):
    def test_one_lease_across_two_processes(self):
        path = self.directory / "lease.lock"
        holder = textwrap.dedent(
            f"""
            import importlib.util, sys
            spec = importlib.util.spec_from_file_location("lease", {str(PLUGIN / "lease.py")!r})
            lease = importlib.util.module_from_spec(spec); spec.loader.exec_module(lease)
            held = lease.Lease({str(path)!r}); print(held.acquire(), flush=True)
            sys.stdin.readline()
            """
        )
        with subprocess.Popen(
            [sys.executable, "-c", holder], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as process:
            self.assertEqual(process.stdout.readline(), "True\n")
            lease = part("lease").Lease(path)
            began = time.monotonic()
            self.assertFalse(lease.acquire())
            self.assertLess(time.monotonic() - began, 0.1)
            process.communicate("\n", timeout=10)
        self.assertTrue(lease.acquire())  # the kernel freed it with its holder
        lease.release()


class Settings(unittest.TestCase):
    def test_the_interval_is_one_to_sixty_minutes(self):
        minutes = part("reporter").interval_minutes
        cases = ((5, 5), (0, 1), (-3, 1), (61, 60), (2.9, 2), ("7", 5), (None, 5), (True, 5))
        for value, expected in (*cases, (float("nan"), 5), (float("inf"), 60)):
            with self.subTest(value):
                self.assertEqual(minutes(value), expected)


if __name__ == "__main__":
    unittest.main()
