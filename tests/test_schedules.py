"""The cron jobs in the report (ADR-0071): what is picked, that a name made from a prompt or a
script stays here, that a file which cannot be read says so and costs nothing else, and that
jobs never push a skill out of the report. That nothing planted leaves: test_planted.py; the
same against jobs Hermes made itself: `ci/`."""

import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.support import INSTALL_ID, PluginCase, part


def ago(**since):
    return (datetime.now(timezone.utc) - timedelta(**since)).isoformat()


def job(**change):
    """A job with the fields Hermes 0.22.7, 0.23.3 and 1.0.8 write for a new one."""
    return {
        "id": "2629ae742937",
        "name": "Tägliche Prüfung",
        "prompt": "Look at the backups.",
        "script": None,
        "schedule": {"kind": "interval", "minutes": 30, "display": "every 30m"},
        "enabled": True,
        "state": "scheduled",
        "paused_at": None,
        "next_run_at": "2026-12-28T09:00:00.180557+01:00",
        "last_run_at": "2026-12-25T09:00:00+01:00",
        "last_status": "ok",
        "fire_claim": None,
        **change,
    }


class Schedules(PluginCase):
    def setUp(self):
        super().setUp()
        self.home = self.hermes.profile_home()
        self.path = self.home / "cron" / "jobs.json"

    def write(self, value):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(value if isinstance(value, str) else json.dumps(value))

    def report(self):
        with self.hermes.scope():
            body = part("inventory").build_report(self.profile(), INSTALL_ID, 300)
        part("contract").check_report(body)
        return body

    def one(self, **change):
        """The one job of the report."""
        self.write({"jobs": [job(**change)]})
        found = self.report()["schedules"]
        self.assertEqual((len(found["jobs"]), found["unlisted_count"]), (1, 0))
        return found["jobs"][0]


class Fields(Schedules):
    def test_a_job_as_hermes_keeps_it(self):
        self.assertEqual(
            self.one(),
            {
                "id": "2629ae742937",
                "name": "Tägliche Prüfung",
                "schedule": {"kind": "interval", "minutes": 30},
                "state": "scheduled",
                "next_run_at": "2026-12-28T09:00:00.180557+01:00",
                "last_run_at": "2026-12-25T09:00:00+01:00",
                "last_result": "ok",
            },
        )

    def test_schedules(self):
        for given, expected in (
            ({"kind": "cron", "expr": "0  9 * * mon-fri", "display": "weekdays"},
             {"kind": "cron", "expression": "0 9 * * MON-FRI"}),
            ({"kind": "once", "run_at": "2026-12-25T20:14:31+00:00"},
             {"kind": "once", "at": "2026-12-25T20:14:31+00:00"}),
            ({"kind": "cron", "expr": "every day in the early morning please"}, None),
            ({"kind": "cron"}, None),
            ({"kind": "interval", "minutes": True}, None),
            ({"kind": "once", "run_at": "soon"}, None),
            ({"kind": "moon"}, None),
            ("every 30m", None),
            (None, None),
        ):  # fmt: skip
            with self.subTest(given):
                self.assertEqual(self.one(schedule=given)["schedule"], expected)

    def test_states(self):
        for change, expected in (
            ({}, "scheduled"),
            ({"enabled": False, "state": "paused", "paused_at": ago(days=1)}, "paused"),
            ({"paused_at": ago(days=1)}, "paused"),  # Hermes fires no half-paused job
            ({"enabled": False}, "paused"),
            ({"enabled": False, "state": "completed"}, "finished"),
            ({"state": "error"}, "error"),
            ({"fire_claim": {"at": ago(minutes=1), "by": "x"}}, "running"),
            ({"run_claim": {"at": ago(minutes=4), "by": "x"}}, "running"),
            ({"fire_claim": {"at": ago(minutes=6), "by": "x"}}, "scheduled"),  # it died
            ({"fire_claim": {"at": ago(hours=-2), "by": "x"}}, "scheduled"),
            ({"fire_claim": {"at": None}}, "scheduled"),
        ):
            with self.subTest(change):
                found = self.one(**change)
                self.assertEqual(found["state"], expected)
                self.assertEqual(found["next_run_at"] is not None, expected == "scheduled")

    def test_a_time_without_an_offset_is_the_machines(self):
        found = self.one(last_run_at="2026-12-25T09:00:00")["last_run_at"]
        self.assertEqual(
            datetime.fromisoformat(found), datetime(2026, 12, 25, 9).astimezone()
        )

    def test_a_result_is_a_code_or_nothing(self):
        for given, expected in (
            ("blocked_config", "blocked_config"), ("something_new", "something_new"),
            ("Error: no route", None), ({"a": 1}, None), (None, None),
        ):  # fmt: skip
            with self.subTest(given):
                self.assertEqual(self.one(last_status=given)["last_result"], expected)


class Names(Schedules):
    PROMPT = "Summarise the mails of today for Anna and send them to the family chat"

    def test_a_name_hermes_made_stays_here(self):
        script = "/opt/data/scripts/private/backup.py"
        for change in (
            {"prompt": self.PROMPT, "name": self.PROMPT[:50].strip()},
            {"prompt": "Look at the backups.", "name": "Look at the backups."},
            {"prompt": "Two\n  lines", "name": "Two\n  lines"},
            {"prompt": "", "script": script, "name": script},
            {"prompt": "", "script": "ok.py", "name": "ok.py"},
            # The prompt or the script was changed since: only the look of the name tells.
            {"prompt": "Another one", "name": self.PROMPT[:50].strip()},
            {"prompt": "Another one", "name": "x" * 49},
            {"prompt": "", "script": "new.py", "name": script},
            {"prompt": "", "script": "new.py", "name": "private/backup.py"},
        ):
            with self.subTest(change):
                self.assertIsNone(self.one(**change)["name"])

    def test_paths_and_addresses_are_no_names(self):
        for name in (
            "https://example.com/x", "see ftp://host", "www.example.com", "example.com/x?key=1",
            "~/notes", "./run", "../run", "run /etc/passwd", "C:\\Users\\anna", "\\\\host\\share",
            "(/opt/data/x)", '"/etc/passwd"', "file:/etc/passwd", "run=/opt/x", "me@host:/srv/x",
            "localhost:8080/x", "example.com?key=abc", "telegram:-1001234567890",
        ):  # fmt: skip
            with self.subTest(name):
                self.assertIsNone(self.one(name=name)["name"])

    def test_names_people_give_stay(self):
        for name in (
            "CI/CD", "Backup / Restore", "Bericht 24/7", "Mails: 9 Uhr", "v1.2", "Look",
            "Um 09:30", "Mo/Mi/Fr", "Läuft alles?", "Anna & Ben (24/7)", "Rechnung 2026/12",
            "Prüfung 🎉", "日次レポート", "Herz ❤️", "x" * 48, "x" * 51,
        ):  # fmt: skip
            with self.subTest(name):
                self.assertEqual(self.one(name=name)["name"], name)

    def test_what_nobody_sees_is_taken_out(self):
        self.assertEqual(self.one(name=" Back\u202eup\n of\tall \u200b")["name"], "Backup of all")
        self.assertEqual(self.one(name="Half \ud83c")["name"], "Half")
        for blank in ("\u3164", "\u2800 \u200b", "", None, 7):
            with self.subTest(blank):
                self.assertIsNone(self.one(name=blank)["name"])
        self.assertEqual(self.one(name="ü" * 300)["name"], "ü" * 80)


class TheFile(Schedules):
    def unreadable(self):
        body = self.report()
        self.assertNotIn("schedules", body)
        self.assertIn({"code": "schedules_unreadable"}, body["warnings"])
        self.assertEqual(body["agent"]["native_key"], "default")
        return body

    def none(self):
        body = self.report()
        self.assertEqual(body["schedules"], {"jobs": [], "unlisted_count": 0})
        self.assertNotIn({"code": "schedules_unreadable"}, body["warnings"])

    def test_no_file_or_an_empty_list_is_no_cron_jobs(self):
        self.none()
        for text in ("{}", '{"jobs": []}', "[]"):
            with self.subTest(text):
                self.write(text)
                self.none()

    def test_what_cannot_be_read_is_said_without_a_word_of_it(self):
        for text in (
            '{"jobs": [{"name": "SECRET-', "SECRET", '"SECRET"', "7", "null", '{"jobs": "SECRET"}',
            '{"jobs": null}', "[" * 100_000, "", " \n", "\ufeff",
        ):  # fmt: skip
            with self.subTest(text[:20]):
                self.write(text)
                body = self.unreadable()
                self.assertNotIn("SECRET", json.dumps(body))
        self.path.write_bytes(b'{"jobs": ["\xff\xfe"]}')
        self.unreadable()
        self.assertNotIn("SECRET", "\n".join(self.log.lines))

    @unittest.skipIf(os.geteuid() == 0, "root reads every file")
    def test_no_permission(self):
        self.write({"jobs": [job()]})
        self.path.chmod(0)
        self.addCleanup(self.path.chmod, 0o600)
        self.unreadable()
        self.path.chmod(0o600)
        self.path.parent.chmod(0)
        self.addCleanup(self.path.parent.chmod, 0o700)
        self.unreadable()

    def test_too_large_or_no_file_at_all(self):
        self.write('{"jobs": [], "x": "' + "x" * (8 * 1024 * 1024) + '"}')
        self.unreadable()
        self.path.unlink()
        self.path.mkdir()
        self.unreadable()
        self.path.rmdir()
        os.mkfifo(self.path)  # nobody writes: it must not wait
        self.unreadable()

    def test_whatever_is_there_no_descriptor_stays_open(self):
        """The plugin lives in the agent's process: one more at every report ends it in days."""
        self.path.parent.mkdir()

        def directory():
            self.path.mkdir()

        def fifo():
            self.path.rmdir()
            os.mkfifo(self.path)

        def broken():
            self.path.unlink()
            self.write("{")

        def large():
            self.write("x" * (8 * 1024 * 1024 + 1))

        def good():
            self.write({"jobs": [job()]})

        def used():  # the lowest free number: it grows with every one left open
            descriptor = os.open(os.devnull, os.O_RDONLY)
            os.close(descriptor)
            return descriptor

        schedules = part("schedules")
        for make in (directory, fifo, broken, large, good):
            make()
            with self.subTest(make.__name__):
                before = used()
                for _ in range(5):
                    try:
                        schedules.read(self.home)
                    except schedules.Unreadable:
                        pass
                self.assertEqual(used(), before)

    def test_a_linked_file_is_followed_as_hermes_does(self):
        self.write({"jobs": [job()]})
        elsewhere = self.home / "elsewhere.json"
        self.path.rename(elsewhere)
        self.path.symlink_to(elsewhere)
        self.assertEqual(len(self.report()["schedules"]["jobs"]), 1)
        elsewhere.unlink()
        self.none()  # Hermes sees no file there either

    def test_the_shapes_hermes_takes(self):
        for value in ([job()], {"jobs": {"2629ae742937": {**job(), "id": None}}}):
            self.write(value)
            self.assertEqual(self.report()["schedules"]["jobs"][0]["id"], "2629ae742937")
        self.write('\ufeff{"jobs": [{"id": "a", "name": "one\ttab"}]}')
        self.assertEqual(self.report()["schedules"]["jobs"][0]["name"], "one tab")

    def test_one_odd_job_never_costs_the_others(self):
        odd = [7, None, {}, {"id": 7}, {"id": "../x"}, job(id="x" * 65)]
        self.write({"jobs": [*odd, job()]})
        found = self.report()["schedules"]
        self.assertEqual([j["id"] for j in found["jobs"]], ["2629ae742937"])
        self.assertEqual(found["unlisted_count"], len(odd))

    def test_the_file_is_only_read(self):
        self.write({"jobs": [job()]})
        before = self.path.read_bytes(), os.stat(self.path).st_mtime_ns, sorted(os.listdir(self.path.parent))
        self.report()
        after = self.path.read_bytes(), os.stat(self.path).st_mtime_ns, sorted(os.listdir(self.path.parent))
        self.assertEqual(before, after)

    def test_a_run_alone_sends_no_report(self):
        self.write({"jobs": [job()]})
        with self.hermes.scope():
            before = part("inventory").signature(self.profile())
            self.write({"jobs": [job(last_run_at="2026-12-26T09:00:00+01:00")]})
            self.assertEqual(part("inventory").signature(self.profile()), before)


class Room(Schedules):
    def test_jobs_that_run_go_first_and_the_rest_is_counted(self):
        jobs = [job(id=f"off{i}", enabled=False, state="completed") for i in range(90)]
        jobs += [job(id=f"on{i}") for i in range(20)]
        self.write({"jobs": jobs})
        found = self.report()["schedules"]
        self.assertEqual([j["id"] for j in found["jobs"][:20]], [f"on{i}" for i in range(20)])
        self.assertEqual(len(found["jobs"]) + found["unlisted_count"], 110)
        self.assertLessEqual(len(json.dumps(found, separators=(",", ":"))), 32 * 1024)

    def test_they_push_no_skill_out_of_a_full_report(self):
        for index in range(290):
            directory = self.home / "skills" / f"{index:03d}{'n' * 110}"
            directory.mkdir(parents=True)
            (directory / "SKILL.md").write_text("x\n")
        without = self.report()
        self.write({"jobs": [job(id=f"job{i}", name="ü" * 80) for i in range(100)]})
        body = self.report()
        inventory, contract = part("inventory"), part("contract")
        self.assertEqual(body["inventory"], without["inventory"])
        self.assertGreater(len(body["inventory"]["skills"]["items"]), 200)
        self.assertLessEqual(len(inventory.encode(body)), contract.MAX_BODY_BYTES)
        found = body["schedules"]
        self.assertEqual(len(found["jobs"]) + found["unlisted_count"], 100)
        self.assertGreater(found["unlisted_count"], 0)

    def test_a_hostile_file_is_read_in_bounded_time(self):
        many = '{"jobs": [' + ",".join(["{}"] * 2_000_000) + "]}"
        long = json.dumps({"jobs": [job(name="\u200b" * 1_300_000, prompt="x" * 100_000)]})
        for text, unlisted in ((many, 100_000), (long, 0)):
            self.write(text)
            began = time.monotonic()
            self.assertEqual(self.report()["schedules"]["unlisted_count"], unlisted)
            self.assertLess(time.monotonic() - began, 5)


class SameRulesAsFleet(unittest.TestCase):
    def test_the_characters_no_name_may_hold(self):
        """Fleet refuses the whole report for one the plugin left in. In the public mirror there
        is no Fleet to compare with."""
        source = Path(__file__).resolve().parents[2] / "src" / "contract" / "observe-v1.ts"
        if not source.is_file():
            self.skipTest("Fleet's source is not here")
        text = source.read_text("utf-8").split("const UNSEEN", 1)[1].split("];", 1)[0]
        fleet = ranges(text)
        control = [(0x00, 0x1F), (0x7F, 0x9F)]  # Fleet's pattern refuses these
        self.assertGreater(len(fleet), 10)
        self.assertEqual(control + fleet, list(part("contract").UNSEEN))


def ranges(text):
    import re

    return [(int(a, 16), int(b, 16)) for a, b in re.findall(r"\[0x([0-9a-f]+), 0x([0-9a-f]+)\]", text)]


if __name__ == "__main__":
    unittest.main()
