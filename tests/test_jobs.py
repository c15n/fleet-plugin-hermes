"""What recurring cron jobs do and why they failed (ADR-0074): what a definition and an event hold and
what never, which text is held back, that a script is read only inside its folder, and that none of
it costs a report, a job or the agent. Against jobs Hermes made itself: `ci/`."""

import hashlib
import json
import os
import time
import unittest
from unittest import mock

from tests.support import INSTALL_ID, PluginCase, examples, part

TOKEN = "gh" + "p_" + "a1" * 15
AT = "2026-12-28T11:13:10.714030+01:00"
IN_UTC = "2026-12-28T10:13:10.714030Z"
CRON = {"kind": "cron", "expr": "0 9 * * mon-fri", "display": "weekdays at 9"}


def job(**change):
    """A job with every field `create_job` of Hermes 1.0.8 writes when nothing is chosen."""
    return {
        "id": "2629ae742937", "name": "Tägliche Prüfung", "prompt": "Lies die Seite.",
        "skills": [], "skill": None, "model": None, "provider": None, "base_url": None,
        "script": None, "no_agent": False, "monitor_script": None, "monitor_url": None,
        "monitor_state": None, "context_from": None, "schedule": CRON,
        "schedule_display": "weekdays at 9", "repeat": {"times": None, "completed": 0},
        "enabled": True, "state": "scheduled", "paused_at": None, "paused_reason": None,
        "created_at": AT, "next_run_at": AT, "last_run_at": None, "last_status": None,
        "last_error": None, "last_delivery_error": None, "last_delivery_unverified": None,
        "last_failure": None, "failure_streak": 0, "deliver": "local", "origin": None,
        "enabled_toolsets": None, "workdir": None,
        **change,
    }  # fmt: skip


def failed(text, **change):
    """What Hermes writes after a failed run."""
    return {
        "last_run_at": AT, "last_status": "error", "last_error": text, "failure_streak": 1,
        "last_failure": {"at": AT, "detail": text}, **change,
    }  # fmt: skip


def event_hash(kind, at=IN_UTC, job_id="2629ae742937"):
    return hashlib.sha256(f"{job_id}\n{kind}\n{at}".encode()).hexdigest()


class Jobs(PluginCase):
    def setUp(self):
        super().setUp()
        self.home = self.hermes.profile_home()
        self.path = self.home / "cron" / "jobs.json"
        self.path.parent.mkdir()
        self.scripts = self.home / "scripts"
        self.scripts.mkdir()
        self.contents = part("jobs").Contents()

    def report(self, *jobs, contents=True):
        if jobs:
            self.path.write_text(json.dumps({"jobs": list(jobs)}))
        with self.hermes.scope():
            body = part("inventory").build_report(
                self.profile(), INSTALL_ID, 300, contents=self.contents if contents else None
            )
        part("contract").check_report(body)
        return body

    def one(self, **change):
        """The one job of the report."""
        (found,) = self.report(job(**change))["schedules"]["jobs"]
        return found

    def definition(self, **change):
        found = self.one(**change)
        text = self.contents.texts[found["definition"]]
        self.assertEqual(hashlib.sha256(text).hexdigest(), found["definition"])
        return json.loads(text)

    def events(self, **change):
        """By kind, and each under the hash of its job, kind and time."""
        found = self.one(**change)
        made = {digest: json.loads(self.contents.texts[digest]) for digest in found.get("events", ())}
        for digest, event in made.items():
            self.assertEqual(digest, event_hash(event["kind"], event["at"], event["job"]))
        return {event["kind"]: event for event in made.values()}

    def held(self):
        return b"\n".join(self.contents.texts.values()).decode()


class Definitions(Jobs):
    def test_every_field(self):
        (self.scripts / "look.py").write_text("#!/bin/sh\necho looking; exit 1\n")
        (self.scripts / "sub").mkdir()
        (self.scripts / "sub" / "watch.py").write_text("print(1)\n")
        found = self.definition(
            prompt='Lies die Seite.\nSag "fertig".', skills=["invoices"], skill="invoices",
            timezone="Europe/Berlin", grace_minutes=0, jitter_seconds=90, catch_up=False,
            repeat={"times": 5, "completed": 2}, model="anthropic/claude-sonnet-4.5",
            provider="openrouter", base_url="https://anna:pw@api.example.com:8443/v1?x=1",
            reasoning_effort="high", enabled_toolsets=["web", "file"], no_agent=True,
            script="look.py", monitor_script=str(self.scripts / "sub" / "watch.py"),
            monitor_url="https://status.example.com/@page?key=1", interpreter="/opt/venv/bin/python",
            workdir="/opt/data/work", context_from=["b777e663b338"], attach_to_session=False,
            wrap_response=True, deliver="telegram:-1001234567890:55, telegram:4711,Bot-Chat:anna",
            failure_deliver="email:anna@example.com",
        )  # fmt: skip
        self.assertEqual(
            found,
            {
                "name": "Tägliche Prüfung",
                "prompt": 'Lies die Seite.\nSag "fertig".',
                "skills": ["invoices"],
                "schedule": {"kind": "cron", "expression": "0 9 * * MON-FRI"},
                "timezone": "Europe/Berlin",
                "grace_minutes": 0,
                "jitter_seconds": 90,
                "catch_up": False,
                "repeats": 5,
                "model": "anthropic/claude-sonnet-4.5",
                "provider": "openrouter",
                "model_host": "api.example.com:8443",
                "reasoning_effort": "high",
                "toolsets": ["web", "file"],
                "no_agent": True,
                "script": {"name": "look.py", "content": "#!/bin/sh\necho looking; exit 1\n"},
                "monitor_script": {"name": "sub/watch.py", "content": "print(1)\n"},
                "monitor_host": "status.example.com",
                "interpreter": "/opt/venv/bin/python",
                "workdir": "/opt/data/work",
                "context_from": ["b777e663b338"],
                "attach_to_session": False,
                "wrap_response": True,
                "delivery": ["telegram", "bot-chat"],
                "failure_delivery": ["email"],
            },
        )

    def test_the_text_never_changes_by_itself(self):
        """A plugin that writes it differently makes a new version of every job in Fleet."""
        self.assertEqual(
            self.one()["definition"],
            hashlib.sha256(
                '{"name":"Tägliche Prüfung","prompt":"Lies die Seite.","schedule":{"kind":"cron",'
                '"expression":"0 9 * * MON-FRI"},"delivery":["local"]}'.encode()
            ).hexdigest(),
        )

    def test_what_makes_no_version(self):
        before = self.one(deliver="telegram:-1001234567890", origin={"chat_id": "1"})["definition"]
        for change in (
            {"deliver": "telegram:-1009999999999:7"},
            {"origin": {"platform": "telegram", "chat_id": "2", "chat_name": "Anna"}},
            {"schedule": {**CRON, "expr": "0  9 * * MON-FRI", "display": "typed otherwise"}},
            {"schedule_display": "typed otherwise"},
            {"jitter_seconds": 0}, {"jitter_seconds": None}, {"jitter_seconds": -1}, {"jitter_seconds": True},
            {"repeat": {"times": None, "completed": 200}},
            {"next_run_at": "2027-01-01T09:00:00+01:00", "created_at": None},
            {"last_run_at": AT, "last_status": "ok", "monitor_state": {"last_output_hash": "x"}},
            {"fire_claim": {"at": AT, "by": "x"}, "pending_slot": AT},
            {"enabled": False, "state": "paused", "paused_at": AT, "paused_reason": "later"},
            {"manual_run_prompt": "only this once", "a_later_field": 1},
            failed("no route"),
        ):
            with self.subTest(change):
                found = self.one(**{"deliver": "telegram:-1001234567890", **change})
                self.assertEqual(found["definition"], before)

    def test_a_delay_counts_only_where_hermes_uses_it(self):
        interval = {"kind": "interval", "minutes": 30}
        self.assertNotIn("jitter_seconds", self.definition(schedule=interval, jitter_seconds=90))
        self.assertEqual(self.definition(jitter_seconds=90)["jitter_seconds"], 90)

    def test_what_makes_one(self):
        (self.scripts / "a.py").write_text("echo a\n")
        seen = {self.one()["definition"]}
        for change in (
            {"name": "Anders"}, {"prompt": "Anders"}, {"skills": ["a"]}, {"skills": ["a", "b"]},
            {"schedule": {"kind": "interval", "minutes": 30}}, {"timezone": "Asia/Tokyo"},
            {"grace_minutes": 0}, {"grace_minutes": 5}, {"jitter_seconds": 1}, {"jitter_seconds": 90},
            {"catch_up": True}, {"catch_up": False},
            {"repeat": {"times": 2}}, {"model": "a/b"}, {"provider": "openrouter"},
            {"base_url": "http://127.0.0.1:1"}, {"script": "a.py"}, {"no_agent": True},
            {"monitor_script": "a.py"}, {"monitor_url": "https://example.com"},
            {"interpreter": "/x"}, {"workdir": "/x"}, {"context_from": ["b"]},
            {"attach_to_session": True}, {"wrap_response": False}, {"reasoning_effort": "low"},
            {"enabled_toolsets": []}, {"enabled_toolsets": ["web"]}, {"deliver": "telegram"},
            {"failure_deliver": "local"},
        ):  # fmt: skip
            with self.subTest(change):
                found = self.one(**change)["definition"]
                self.assertNotIn(found, seen)
                seen.add(found)
        (self.scripts / "a.py").write_text("echo b\n")
        self.assertNotIn(self.one(script="a.py")["definition"], seen)

    def test_nothing_of_a_job_that_runs_once(self):
        for change in (
            {"schedule": {"kind": "once", "run_at": AT}, "repeat": {"times": 1, "completed": 0}},
            {"schedule": {"kind": "once", "run_at": AT}, "repeat": None},
            {"repeat": {"times": 1, "completed": 0}},  # "remind me at 9", as a recurring job
            {"repeat": 1}, {"repeat": "once"}, {"repeat": {"times": "1"}}, {"repeat": {"times": True}},
            {"repeat": {"times": 1.0}}, {"repeat": ["x"]},
            {"schedule": {"kind": "cron", "expr": "every day at nine, SECRET"}},
            {"schedule": "every 30m"}, {"schedule": None},
        ):  # fmt: skip
            with self.subTest(change):
                found = self.one(
                    prompt="SECRET", script="SECRET.py", **{**failed("SECRET"), "paused_reason": "SECRET"},
                    paused_at=AT, **change,
                )  # fmt: skip
                self.assertFalse({"definition", "events", "failures_in_a_row"} & set(found))
                self.assertEqual(self.contents.texts, {})
                self.assertNotIn(b"SECRET", repr(vars(self.contents)).encode())

    def test_a_blank_is_not_set(self):
        blank = {
            key: "  "
            for key in ("prompt", "script", "monitor_script", "model", "provider", "timezone", "workdir")
        }
        self.assertEqual(self.definition(**blank), self.definition(prompt=None))
        self.assertEqual(set(self.definition(**blank)), {"name", "schedule", "delivery"})

    def test_repeats_as_hermes_counts_them(self):
        for repeat in (None, {}, {"times": None}, {"times": 0}, {"times": -1}):
            with self.subTest(repeat):
                self.assertNotIn("repeats", self.definition(repeat=repeat))
        self.assertEqual(self.definition(repeat={"times": 2**80})["repeats"], 2**53 - 1)

    def test_an_odd_value_costs_only_its_own_text(self):
        found = self.definition(
            prompt=7, skills=[3, "a", None, "x" * 3000], model={"a": 1}, workdir="/x\0y",
            enabled_toolsets=["t"] * 101, timezone=5, grace_minutes="soon", catch_up="yes",
            jitter_seconds="late",
            context_from=["../x", 7, "ok"], deliver={"a": 1}, base_url=7, interpreter="\ud83c",
            monitor_url="not an address", script=["a"], provider="  ",
        )  # fmt: skip
        unreadable = {"withheld": "unreadable"}
        self.assertEqual(
            found,
            {
                "name": "Tägliche Prüfung",
                "prompt": unreadable,
                "skills": [unreadable, "a", {"withheld": "too_large"}],
                "schedule": {"kind": "cron", "expression": "0 9 * * MON-FRI"},
                "timezone": unreadable,
                "model": unreadable,
                "model_host": unreadable,
                "toolsets": [{"withheld": "too_large"}],
                "script": {"name": unreadable, "content": unreadable},
                "monitor_host": unreadable,
                "interpreter": {"withheld": "not_text"},
                "workdir": {"withheld": "not_text"},
                "context_from": ["ok"],
            },
        )

    def test_a_prompt_is_whole_or_held_back_with_its_hash(self):
        for prompt, code in (
            ("ü" * 32 * 1024, None),
            ("ü" * 32 * 1024 + "x", "too_large"),
            ("a\0b", "not_text"),
            ("a\ud83cb", "not_text"),
        ):
            with self.subTest(prompt[:3], code=code):
                found = self.definition(prompt=prompt)["prompt"]
                digest = hashlib.sha256(prompt.encode("utf-8", "surrogatepass")).hexdigest()
                self.assertEqual(found, prompt if code is None else {"withheld": code, "hash": digest})

    def test_of_an_address_only_the_host(self):
        for address, host in (
            ("https://example.com/v1/x?token=abc#d", "example.com"),
            ("http://[::1]:8080/v1", "[::1]:8080"),
            ("localhost:11434/v1", "localhost:11434"),
            ("https://anna:p@ss@example.com/x", "example.com"),
            ("https://example.com/@anna/feed", "example.com"),
            # A password with a `/` in it: what stands before it is no host.
            ("https://anna:12/34@example.com", None),
            ("https://secret/34@example.com", None),
            ("https://anna:12#/@example.com", None),
            ("https://anna:12?/@example.com", None),
            ("https://anna:12/@example.com", None),
            ("https://anna:pw", None),
            ("https://a b/", None),
            ("https://", None),
            ("https://[::1", None),
            ("https://prüfung/", None),
        ):
            with self.subTest(address):
                expected = {"withheld": "unreadable"} if host is None else host
                self.assertEqual(self.definition(base_url=address)["model_host"], expected)
                self.assertEqual(self.definition(monitor_url=address)["monitor_host"], expected)

    def test_a_delivery_never_names_a_chat(self):
        for given, expected in (
            ("telegram:-1001234567890", ["telegram"]),
            ("telegram:Anna, Ben", ["telegram", "other"]),
            ("origin,all", ["origin", "all"]),
            (["discord:" + "1234" * 5, "slack:C0123ABCDEF"], ["discord", "slack"]),
            ("room:7f3a", ["room"]), ("inbox", ["inbox"]),
            ("C0123ABCDEF", ["other"]), ("4915112345678", ["other"]), ("anna", ["other"]),
            (" , ", None), ("", None), (None, None), ([], None), ([7], None),
        ):  # fmt: skip
            with self.subTest(given):
                self.assertEqual(self.definition(deliver=given).get("delivery"), expected)

    def test_a_name_hermes_made_from_the_prompt_is_not_repeated(self):
        """The cut may leave a piece of a secret that no pattern knows any more."""
        prompt = f"Tell everybody that our token is now {TOKEN} please"
        found = self.definition(prompt=prompt, name=prompt[:50].strip())
        self.assertNotIn("name", found)
        self.assertEqual(found["prompt"]["withheld"], "secret_token")
        self.assertNotIn(TOKEN[:8], self.held())


class Secrets(Jobs):
    def test_only_the_text_concerned_is_held_back(self):
        (self.scripts / "a.py").write_text(f"curl {TOKEN}\n")
        (self.scripts / "b.py").write_text("echo b\n")
        found = self.definition(
            name=f"Use {TOKEN}", prompt=f"use {TOKEN}", script="a.py", monitor_script="b.py",
            skills=["ok", TOKEN], workdir=f"/x/{TOKEN}", base_url=f"https://{TOKEN}.example.com",
            context_from=[TOKEN, "b777e663b338"],
        )  # fmt: skip
        code = {"withheld": "secret_token"}
        self.assertEqual(found["name"], code)
        self.assertEqual(
            found["prompt"], {**code, "hash": hashlib.sha256(f"use {TOKEN}".encode()).hexdigest()}
        )
        self.assertEqual(found["script"]["name"], "a.py")
        self.assertEqual(found["script"]["content"]["withheld"], "secret_token")
        self.assertEqual(found["monitor_script"], {"name": "b.py", "content": "echo b\n"})
        self.assertEqual(found["skills"], ["ok", code])
        self.assertEqual((found["workdir"], found["model_host"]), (code, code))
        self.assertEqual(found["context_from"], ["b777e663b338"])
        self.assertEqual(found["schedule"]["expression"], "0 9 * * MON-FRI")
        self.assertNotIn(TOKEN, self.held())

    def test_a_name_is_searched_before_it_is_cut(self):
        name = "x" * 66 + " " + TOKEN
        self.assertEqual(self.definition(name=name)["name"], {"withheld": "secret_token"})

    def test_what_hermes_has_already_replaced_is_none(self):
        prompt = "see https://***:***@example.com/x"
        self.assertEqual(self.definition(prompt=prompt)["prompt"], prompt)
        text = "POST https://***:***@example.com/x failed for ghp_aa...aaaa"
        self.assertEqual(self.events(**failed(text))["run_failed"]["text"], text)

    def test_the_search_is_fleets_own(self):
        """Fleet refuses the whole of a text in which its own check finds something: the shared
        vectors hold the two together."""
        jobs = part("jobs")
        cases = json.loads((examples("job-contents") / "uploads.vectors.json").read_text("utf-8"))["cases"]
        seen = set()
        for case in cases:
            text = "".join(case["parts"])
            try:
                json.loads(text)
            except ValueError:
                continue
            searched = {"definition": jobs.secret_in, "event": jobs.refused_event}.get(case["is"])
            if searched is None:
                continue
            code = case["code"] if (case["code"] or "").startswith(("secret_", "chat_id")) else None
            with self.subTest(case["name"]):
                self.assertEqual(searched(text), code)
                seen.add(code)
        self.assertLessEqual({None, "secret_token", "secret_assignment", "chat_id"}, seen)

    def test_no_piece_of_a_secret_stays_in_a_name(self):
        """Neither here nor in the report's own field: the name is searched as it is shown, uncut."""
        for name in (
            " " * 2048 + "x" * 66 + " " + TOKEN,
            "x" * 66 + " " + TOKEN[:20] + "\u200b" + TOKEN[20:],
        ):
            with self.subTest(name[-60:]):
                found = self.one(name=name)
                self.assertIsNone(found["name"])
                self.assertNotIn(TOKEN[:8], self.held())

    def test_a_secret_over_a_line_break_is_found_as_fleet_finds_it(self):
        prompt = "the pass" + "word:\nSommer" + "2026!"
        self.assertEqual(self.definition(prompt=prompt)["prompt"]["withheld"], "secret_assignment")


class Events(Jobs):
    def test_a_failed_run(self):
        self.assertEqual(
            self.events(**failed("Script exited with code 1\nstdout:\nlooking", failure_streak=3)),
            {
                "run_failed": {
                    "job": "2629ae742937",
                    "kind": "run_failed",
                    "at": IN_UTC,
                    "result": "error",
                    "failures_in_a_row": 3,
                    "text": "Script exited with code 1\nstdout:\nlooking",
                }
            },
        )
        self.assertEqual(self.one(**failed("x", failure_streak=3))["failures_in_a_row"], 3)

    def test_it_stays_the_same_event_after_a_success_and_when_hermes_rewrites_it(self):
        first = self.one(**failed("raw text"))["events"]
        self.assertEqual(first, [event_hash("run_failed")])
        later = {
            "last_run_at": "2026-12-28T12:00:00+01:00", "last_status": "ok", "last_error": None,
            "failure_streak": 0, "last_failure": {"at": AT, "detail": "rewritten"},
        }  # fmt: skip
        self.assertEqual(self.one(**later)["events"], first)
        event = self.events(**later)["run_failed"]
        self.assertFalse({"result", "failures_in_a_row"} & set(event), "those are the later run's")

    def test_a_failed_delivery(self):
        text = "delivery to telegram:-1001234567890:55 failed: chat not found (chat_id=4711)"
        found = self.events(
            last_run_at=AT, last_status="delivery_failed", last_delivery_error=text
        )["delivery_failed"]  # fmt: skip
        self.assertEqual(
            (found["at"], found["result"], found["text"]),
            (IN_UTC, "delivery_failed", "delivery to telegram:*** failed: chat not found (chat_id=***)"),
        )

    def test_an_old_delivery_error_is_not_told_as_a_new_one(self):
        """Hermes 1.0 leaves it while a later run is silent or its delivery is queued: `last_run_at`
        is then another run's, and every silent run would look like a new failure."""
        for change in (
            {"last_status": "ok", "last_run_silent": True},
            {"last_status": "delivery_queued", "last_run_silent": False},
        ):
            with self.subTest(change):
                found = self.events(last_run_at=AT, last_delivery_error="no route", **change)
                self.assertEqual(found, {})
        for change in (
            {"last_status": "delivery_failed", "last_run_silent": True},
            {"last_status": "error", "last_run_silent": False},
        ):
            with self.subTest(change):
                found = self.events(last_run_at=AT, last_delivery_error="no route", **change)
                self.assertEqual(set(found), {"delivery_failed"})

    def test_a_pause_with_a_reason(self):
        paused = {"enabled": False, "state": "paused", "paused_at": AT}
        found = self.events(**paused, paused_reason=f"key {TOKEN} expired")["paused"]
        self.assertEqual(found["text"], {"withheld": "secret_token"})
        self.assertEqual(self.events(**paused, paused_reason="wait")["paused"]["text"], "wait")
        for reason in (None, ""):
            self.assertEqual(self.events(**paused, paused_reason=reason), {})
        self.assertEqual(self.events(paused_reason="left over"), {})  # no time: it runs again

    def test_all_three_at_once(self):
        found = self.one(
            **failed("a"), last_delivery_error="b", paused_at=AT, paused_reason="c", enabled=False
        )
        self.assertEqual(
            found["events"], [event_hash(k) for k in ("run_failed", "delivery_failed", "paused")]
        )

    def test_a_text_is_searched_whole_then_masked_then_cut(self):
        def shown(text):
            return self.events(**failed(text))["run_failed"]["text"]

        self.assertEqual(shown("ü" * 3000), "ü" * 2000)
        self.assertEqual(shown("x" * 5000 + " " + TOKEN), {"withheld": "secret_token"})
        # The cut falls into the id: whole it is masked, a piece of it would be unknown.
        text = "x" * 1990 + " -1001234567890"
        self.assertEqual(shown(text), "x" * 1990 + " ***")
        self.assertEqual(shown("a\0b"), {"withheld": "not_text"})
        self.assertEqual(shown("a\ud83cb"), {"withheld": "not_text"})
        self.assertEqual(shown(None), {"withheld": "unreadable"})
        self.assertEqual(shown("x" * 256 * 1024), "x" * 2000)
        self.assertEqual(shown("x" * 256 * 1024 + "y"), {"withheld": "too_large"})

    def test_no_shared_chat_id_gets_through_wherever_the_text_is_cut(self):
        listed = json.loads((examples("job-contents") / "chat-ids.vectors.json").read_text("utf-8"))
        jobs = part("jobs")
        for case in listed["cases"]:
            for before in (0, 1970, 1985, 1995):
                with self.subTest(case["name"], before=before):
                    event = self.events(**failed("." * before + " " + case["text"]))["run_failed"]
                    self.assertIsNone(jobs.refused_event(json.dumps(event)))
                    if isinstance(event["text"], str):
                        self.assertLessEqual(len(event["text"]), 2000)

    def test_an_id_that_only_a_removed_line_break_makes_is_held_back(self):
        """Fleet reads a value without its line breaks too, and would keep the event textless."""
        found = self.events(**failed("chat_id=\n4711"))["run_failed"]
        self.assertEqual(found["text"], {"withheld": "chat_id"})

    def test_a_time_nobody_can_read_is_no_event(self):
        for at in (None, "soon", 7, "9999-12-31T23:59:59-10:00"):
            with self.subTest(at):
                self.assertEqual(self.events(last_failure={"at": at, "detail": "x"}), {})
        for odd in ("x", 7, [], {"detail": "x"}):
            with self.subTest(odd):
                self.assertEqual(self.events(last_failure=odd), {})
        early = self.events(last_failure={"at": "0001-02-03T04:05:06+00:00", "detail": "x"})
        self.assertEqual(early["run_failed"]["at"], "0001-02-03T04:05:06.000000Z")


class Scripts(Jobs):
    def content(self, named):
        return self.definition(script=named)["script"]["content"]

    def refused(self, named, code):
        self.assertEqual(self.content(named), {"withheld": code})
        self.assertNotIn("OUTSIDE", self.held())

    def test_nothing_outside_the_folder(self):
        outside = self.home / "outside.py"
        outside.write_text("OUTSIDE\n")
        (self.home / "scripts-of-another").mkdir()
        (self.home / "scripts-of-another" / "x.py").write_text("OUTSIDE\n")
        (self.scripts / "link.py").symlink_to(outside)
        (self.scripts / "up").symlink_to(self.home)
        (self.scripts / "chain.py").symlink_to(self.scripts / "link.py")
        for named in (
            "../outside.py", str(outside), "link.py", "chain.py", "up/outside.py", "up/scripts/../outside.py",
            "sub/../../outside.py", "../scripts-of-another/x.py", "/etc/passwd", ".", "..", "/",
        ):  # fmt: skip
            with self.subTest(named):
                self.refused(named, "outside")

    def test_a_folder_that_is_a_link_is_outside(self):
        self.scripts.rmdir()
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "x.py").write_text("OUTSIDE\n")
        self.scripts.symlink_to(elsewhere)
        self.refused("x.py", "outside")

    def test_a_link_or_detour_inside_the_folder_is_followed(self):
        (self.scripts / "a.py").write_text("echo a\n")
        (self.scripts / "sub").mkdir()
        (self.scripts / "b.py").symlink_to(self.scripts / "a.py")
        for named in ("a.py", "b.py", "sub/../a.py", "./a.py", str(self.scripts / "a.py")):
            with self.subTest(named):
                found = self.definition(script=named)["script"]
                self.assertEqual(found, {"name": "a.py", "content": "echo a\n"})

    def test_what_is_exchanged_after_the_look_is_not_followed(self):
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "x.py").write_text("OUTSIDE\n")
        scripts = part("job_scripts")
        real = os.path.realpath

        def exchanged(replace):
            def look(path, **options):
                found = real(path, **options)
                if str(path).endswith("x.py"):
                    replace()
                return found

            return look

        def file():
            (self.scripts / "x.py").unlink()
            (self.scripts / "x.py").symlink_to(outside / "x.py")

        def folder():
            (self.scripts / "sub" / "x.py").unlink()
            (self.scripts / "sub").rmdir()
            (self.scripts / "sub").symlink_to(outside)

        for named, replace in (("x.py", file), ("sub/x.py", folder)):
            target = self.scripts / named
            target.parent.mkdir(exist_ok=True)
            target.write_text("echo x\n")
            with self.subTest(named), mock.patch.object(os.path, "realpath", exchanged(replace)):
                with self.assertRaises(scripts.Refused) as caught:
                    scripts.read(self.home, named)
                self.assertEqual(caught.exception.code, "unreadable")

    def test_nothing_but_an_ordinary_file_and_no_waiting(self):
        os.mkfifo(self.scripts / "fifo.py")  # nobody writes: an ordinary open would wait
        (self.scripts / "folder.py").mkdir()
        (self.scripts / "loop.py").symlink_to(self.scripts / "loop.py")
        began = time.monotonic()
        for named, code in (
            ("fifo.py", "unreadable"), ("folder.py", "unreadable"), ("loop.py", "unreadable"),
            ("gone.py", "missing"), ("gone/x.py", "missing"), ("a\0b", "unreadable"),
            ("~/scripts/x.py", "unreadable"), ("x" * 1000, "unreadable"),
        ):  # fmt: skip
            with self.subTest(named[:20]):
                self.refused(named, code)
        self.assertLess(time.monotonic() - began, 5)

    @unittest.skipIf(os.geteuid() == 0, "root reads every file")
    def test_no_permission(self):
        (self.scripts / "x.py").write_text("OUTSIDE\n")
        (self.scripts / "x.py").chmod(0)
        self.refused("x.py", "unreadable")

    def test_too_large_and_no_text(self):
        for data, code, hashed in (
            (b"x" * 64 * 1024, None, False), (b"x" * (64 * 1024 + 1), "too_large", True),
            (b"x" * (1024 * 1024 + 1), "too_large", False), (b"\xff\xfe", "not_text", True),
            (b"a\0b", "not_text", True), (b"", None, False),
        ):  # fmt: skip
            with self.subTest(len(data), code=code):
                (self.scripts / "x.py").write_bytes(data)
                expected = data.decode() if code is None else {"withheld": code}
                if hashed:
                    expected["hash"] = hashlib.sha256(data).hexdigest()
                self.assertEqual(self.content("x.py"), expected)

    def test_no_descriptor_stays_open(self):
        """The plugin lives in the agent's process: one more at every report ends it in days."""
        os.mkfifo(self.scripts / "fifo")
        (self.scripts / "a").mkdir()
        (self.scripts / "a" / "x.py").write_text("x")
        (self.scripts / "big").write_bytes(b"x" * (1024 * 1024 + 1))

        def used():  # the lowest free number: it grows with every one left open
            descriptor = os.open(os.devnull, os.O_RDONLY)
            os.close(descriptor)
            return descriptor

        scripts = part("job_scripts")
        for named in ("fifo", "a", "a/x.py", "a/gone", "a/x.py/y", "gone/x", "big", "../x"):
            with self.subTest(named):
                before = used()
                for _ in range(5):
                    try:
                        scripts.read(self.home, named)
                    except scripts.Refused:
                        pass
                self.assertEqual(used(), before)


class Kept(Jobs):
    """In memory until the next report, and never more than the report names."""

    def test_the_text_is_the_reports_although_hermes_has_overwritten_it(self):
        found = self.one(**failed("the first failure"))
        self.path.write_text(json.dumps({"jobs": [job(prompt="Anders", **failed("the second"))]}))
        text = self.contents.texts[found["events"][0]]
        self.assertEqual(json.loads(text)["text"], "the first failure")
        self.assertEqual(json.loads(self.contents.texts[found["definition"]])["prompt"], "Lies die Seite.")

    def test_only_until_the_next_report(self):
        first = self.one(prompt="FIRST")["definition"]
        self.assertNotIn(first, self.one(prompt="second") and self.contents.texts)
        self.assertNotIn("FIRST", repr(vars(self.contents)))
        self.path.write_text("{")  # no block, so no hash
        self.report()
        self.assertEqual(self.contents.texts, {})

    def test_an_unchanged_text_is_not_searched_again(self):
        (self.scripts / "a.py").write_text(f"echo {TOKEN}\n")
        patterns = part("secret_patterns")
        given = job(script="a.py", prompt=f"use {TOKEN}", **failed("no route"))
        other = job(id="other")
        with mock.patch.object(patterns, "find_secret", side_effect=patterns.find_secret) as search:
            first = self.report(given, other)
            self.assertGreater(search.call_count, 0)
            names = 2 * 2  # the names, which are short, are searched every time
            search.reset_mock()
            second = self.report(given, other)
            self.assertEqual(search.call_count, names)
            self.assertEqual(second["schedules"], first["schedules"])
            search.reset_mock()
            (self.scripts / "a.py").write_text("echo a\n")
            self.report(given, other)
            self.assertGreater(search.call_count, names)

    def test_eight_mebibytes_at_most(self):
        for index in range(100):
            (self.scripts / f"{index}.py").write_text(f"{index:03d}" + "x" * 65000)
            (self.scripts / f"m{index}.py").write_text(f"{index:03d}" + "y" * 65000)
        read = part("job_scripts").read
        with mock.patch.object(part("job_scripts"), "read", side_effect=read) as reads:
            body = self.report(*(job(id=f"j{i}", script=f"{i}.py", monitor_script=f"m{i}.py") for i in range(100)))
        jobs = body["schedules"]["jobs"]
        self.assertEqual(len(jobs), 100)
        named = [found for found in jobs if "definition" in found]
        self.assertEqual(len(named), 8 * 1024 * 1024 // (2 * 65003 + 200))
        self.assertEqual(jobs[: len(named)], named)
        self.assertLessEqual(sum(map(len, self.contents.texts.values())), 8 * 1024 * 1024)
        self.assertEqual(reads.call_count, 2 * (len(named) + 1), "past that no script is read")

    def test_what_no_upload_could_carry_has_no_hash(self):
        """Fleet cannot note that refusal, and would ask for it for ever."""
        lists = {"skills": ["\x01" * 2048] * 100, "enabled_toolsets": ["\x01" * 2048] * 100}
        found = self.one(**lists, **failed("x"))
        self.assertNotIn("definition", found)
        self.assertEqual(found["events"], [event_hash("run_failed")])
        self.assertEqual(list(self.contents.texts), found["events"])

    def test_without_share_jobs_not_even_a_hash(self):
        given = job(prompt="SECRET", **failed("SECRET", failure_streak=2))
        self.report(given)
        (found,) = self.report(given, contents=False)["schedules"]["jobs"]
        self.assertFalse({"definition", "events"} & set(found))
        self.assertEqual(found["failures_in_a_row"], 2)


class NeverAHarm(Jobs):
    def test_whatever_breaks_costs_one_text(self):
        """Not the report, not the job, not the other jobs."""
        jobs, given = part("jobs"), [job(id="a", **failed("x")), job(id="b", **failed("y"))]
        for name in ("_host", "_own_name", "_failed_run", "_shown", "_searched"):
            with self.subTest(name):
                self.contents.forget()
                with mock.patch.object(jobs, name, side_effect=MemoryError):
                    found = self.report(*given)["schedules"]
                self.assertEqual([j["id"] for j in found["jobs"]], ["a", "b"])
                for one in found["jobs"]:
                    self.assertTrue(("definition" in one) != ("events" in one))
                self.assertEqual(found["unlisted_count"], 0)

    def test_the_job_file_and_the_scripts_are_only_read(self):
        (self.scripts / "a.py").write_text("echo a\n")
        self.path.write_text(json.dumps({"jobs": [job(script="a.py", **failed("x"))]}))

        def state():
            return {
                str(p): (p.read_bytes() if p.is_file() else None, p.stat().st_mtime_ns, p.stat().st_mode)
                for p in [self.home, *self.home.rglob("*")]
            }

        before = state()
        self.assertEqual(len(self.report()["schedules"]["jobs"][0]["events"]), 1)
        self.assertEqual(state(), before)

    def test_hashes_make_room_for_jobs_and_no_skill_for_either(self):
        for index in range(290):
            directory = self.home / "skills" / f"{index:03d}{'n' * 60}"
            directory.mkdir(parents=True)
            (directory / "SKILL.md").write_text("x\n")
        given = [
            job(id=f"job{i}", name="ü" * 80, **failed("x"), last_delivery_error="y") for i in range(100)
        ]
        self.path.write_text(json.dumps({"jobs": given}))
        plain, full = self.report(contents=False), self.report()
        self.assertEqual(full["inventory"], plain["inventory"])
        ids = [found["id"] for found in full["schedules"]["jobs"]]
        self.assertEqual(ids, [found["id"] for found in plain["schedules"]["jobs"]])
        self.assertLessEqual(len(part("inventory").encode(full)), 64 * 1024)
        named = {h for found in full["schedules"]["jobs"] for h in found.get("events", ())}
        self.assertEqual({h for h in self.contents.texts if h in named}, named)

    def test_a_block_takes_32_kib_and_gives_the_hashes_to_the_first(self):
        schedules = part("schedules")
        self.path.write_text(json.dumps({"jobs": [job(id=f"job{i}", **failed("x")) for i in range(100)]}))
        found = self.report()["schedules"]
        self.assertEqual((len(found["jobs"]), found["unlisted_count"]), (100, 0))
        size = len(json.dumps(found, separators=(",", ":")))
        self.assertLess(size, 32 * 1024)
        with_hash = ["definition" in one for one in found["jobs"]]
        self.assertEqual(with_hash, sorted(with_hash, reverse=True))
        self.assertGreater(with_hash.count(True), 10)
        # With less room: first hashes go, then numbers, then jobs.
        block = schedules.read(self.home, self.contents)
        seen = []
        for room in range(48, 30_000, 97):
            cut = schedules.within(block, room)
            self.assertLessEqual(len(json.dumps(cut, separators=(",", ":"))) + 14, max(room, 48))
            seen.append((len(cut["jobs"]), sum("definition" in one for one in cut["jobs"])))
        self.assertEqual(sorted(count for count, _hashes in seen), [count for count, _hashes in seen])
        self.assertGreater(seen[-1][1], 0)

    def test_no_field_is_worked_on_before_its_length_is_known(self):
        """`urlsplit` and `realpath` take quadratic time, the first with the whole process waiting."""
        marks = "https://\u2100" + "\u0323\u0301" * 100_000
        for change in (
            {"base_url": marks}, {"monitor_url": marks}, {"script": "a/" * 300_000},
            {"monitor_script": "a/" * 300_000}, {"deliver": "a," * 500_000}, {"deliver": ["a," * 500_000]},
            {"failure_deliver": ["a"] * 500_000}, {"context_from": ["a"] * 500_000},
            {"skills": ["a"] * 500_000}, {"name": "\u200b" * 1_000_000}, {"workdir": "x" * 1_000_000},
        ):  # fmt: skip
            with self.subTest(next(iter(change))):
                began = time.thread_time()
                self.assertIn("definition", self.one(**change))
                self.assertLess(time.thread_time() - began, 1.5)

    def test_hostile_texts_take_bounded_time(self):
        """The search runs in the agent's process. In CPU time: a busy machine makes others wait."""
        for index, unit in enumerate(("curl -u ", "token: ", "://a:", "a@b-", "\x01", '"')):
            (self.scripts / f"{index}.py").write_text((unit * 65536)[: 64 * 1024])
        given = [
            job(id=f"j{i}", script=f"{i % 6}.py", prompt=f"{i}" + "-1" * 30_000, **failed("-1" * 100_000))
            for i in range(12)
        ]
        began = time.thread_time()
        self.report(*given)
        self.assertLess(time.thread_time() - began, 10)
        # The longest error that is looked at: while one pattern runs, a chat of this process waits.
        for unit in ("-1", "a@b-", "+1", "a", "to a:"):
            began = time.thread_time()
            part("jobs")._shown((unit * 256 * 1024)[: 256 * 1024])
            self.assertLess(time.thread_time() - began, 2)


class InTheReporter(Jobs):
    def test_hashes_in_the_report_and_nothing_else_leaves_unasked(self):
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        self.path.write_text(json.dumps({"jobs": [job(prompt="MARKER", **failed("MARKER"))]}))
        reporter = self.reporter(profile, share_jobs=True)
        with self.hermes.scope():
            reporter.cycle()
            (found,) = fleet.reports()[0].json["schedules"]["jobs"]
            self.assertEqual({found["definition"], *found["events"]}, set(reporter._jobs.texts))
            self.assertEqual(len(reporter._jobs.texts), 2)
            self.assertIn("job_contents", fleet.reports()[0].json["capabilities"])
            self.assertEqual([r.path for r in fleet.requests], ["/observe/v1/report"])
            self.assertNotIn(b"MARKER", fleet.requests[0].body)
            self.assertNotIn("MARKER", "\n".join(self.log.lines))
            for path in profile.data_dir.iterdir():
                self.assertNotIn(b"MARKER", path.read_bytes())

    def test_the_setting_is_read_for_every_report(self):
        fleet = self.fleet()
        reporter = self.reporter(self.enrolled(fleet.url), share_jobs=True)
        self.path.write_text(json.dumps({"jobs": [job()]}))
        with self.hermes.scope():
            for shared, count in ((True, 1), (False, 0), (True, 1)):
                reporter._share_jobs = lambda shared=shared: shared
                reporter._sent_at = None
                reporter.cycle()
                self.assertEqual(len(reporter._jobs.texts), count)
                report = fleet.reports()[-1].json
                self.assertEqual("definition" in report["schedules"]["jobs"][0], shared)
                self.assertEqual("job_contents" in report["capabilities"], shared)
            reporter._settings = lambda: (False, 5, True)
            reporter.cycle()
        self.assertEqual(reporter._jobs.texts, {}, "nothing is kept once reporting is off")

    def test_only_true_shares(self):
        host = part("host")
        for value, shared in ((True, True), ("true", False), (1, False), (None, False), (False, False)):
            context = mock.Mock()
            context.get_config = lambda key, default, value=value: value
            self.assertIs(host.share_jobs(context), shared)
        context.get_config = lambda key, default: default
        self.assertIs(host.share_jobs(context), True)


if __name__ == "__main__":
    unittest.main()
