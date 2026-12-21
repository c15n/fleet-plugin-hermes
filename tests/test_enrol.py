"""Enrolment by both ways: the Hermes command and the script that needs no Hermes."""

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

from tests.support import (
    AGENT_ID,
    CODE,
    OTHER_TOKEN,
    PLUGIN,
    TOKEN,
    FakeContext,
    PluginCase,
    part,
)


class Terminal(io.StringIO):
    def isatty(self):
        return True


class CommandCase(PluginCase):
    """`hermes agent-fleet …` through the parser Hermes builds: the helpers."""

    def hermes_command(self, *words, stdin=CODE + "\n", name="default"):
        context = FakeContext(self.hermes)
        out, err = io.StringIO(), io.StringIO()
        status = 0
        with self.hermes.scope(name):
            self.plugin.register(context)
            setup, handler = context.commands["agent-fleet"]
            parser = argparse.ArgumentParser(prog="hermes")
            command = parser.add_subparsers(dest="command").add_parser("agent-fleet")
            setup(command)
            command.set_defaults(func=handler)
            given = stdin if isinstance(stdin, io.StringIO) else io.StringIO(stdin)
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
                mock.patch.object(sys, "stdin", given),
            ):
                try:
                    arguments = parser.parse_args(["agent-fleet", *words])
                    arguments.func(arguments)
                except SystemExit as ended:
                    status = ended.code or 0
        [callback() for callback in context.unload]
        self.output = out.getvalue() + err.getvalue()
        self.assert_nothing_secret(self.output)
        return status

    def assert_nothing_secret(self, output):
        for secret in (CODE, TOKEN, OTHER_TOKEN):
            self.assertNotIn(secret, output)
            self.assertNotIn(secret, "\n".join(self.log.lines))

    def enrolment(self, name="default"):
        path = self.profile(name).data_dir / "enrolment.json"
        return json.loads(path.read_text()) if path.exists() else None


class Command(CommandCase):
    """`hermes agent-fleet …` through the parser Hermes builds."""

    def test_enrols_with_the_code_from_standard_input(self):
        fleet = self.fleet()
        self.assertEqual(self.hermes_command("enrol", fleet.url, name="alpha"), 0)
        (request,) = fleet.requests
        self.assertEqual(request.path, "/observe/v1/enrol")
        self.assertNotIn("Authorization", request.headers)
        body = request.json
        self.assertEqual(body["code"], CODE)
        self.assertEqual(body["native_key"], "alpha")
        self.assertEqual(body["framework"], {"name": "hermes", "version": "0.23.3"})
        self.assertEqual(body["plugin"], {"name": "agent-fleet", "version": self.plugin.__version__})
        root_id = (self.profile().data_dir / "install_id").read_text().strip()
        self.assertEqual(body["install_id"], root_id)
        kept = self.enrolment("alpha")
        self.assertEqual((kept["token"], kept["agent_id"]), (TOKEN, AGENT_ID))
        self.assertEqual(kept["fleet_url"], fleet.url)
        self.assertNotIn(CODE, json.dumps(kept))
        mode = (self.profile("alpha").data_dir / "enrolment.json").stat().st_mode
        self.assertEqual(mode & 0o777, 0o600)
        self.assertEqual(list(self.hermes.root.rglob("*.tmp")), [])

    def test_asks_without_echo_at_a_terminal(self):
        fleet = self.fleet()
        with mock.patch("getpass.getpass", return_value=CODE) as asked:
            self.assertEqual(self.hermes_command("enrol", fleet.url, stdin=Terminal()), 0)
        asked.assert_called_once()
        self.assertEqual(fleet.requests[0].json["code"], CODE)

    def test_a_code_on_the_command_line_is_refused_and_never_printed(self):
        fleet = self.fleet()
        for words in (
            ("enrol", fleet.url, CODE),
            ("enrol", CODE, fleet.url),
            ("enrol", fleet.url, "--code", CODE),
            ("enrol", fleet.url, f"--code={CODE}"),
            ("enrol", "--code", CODE, fleet.url),
            ("enrol", CODE),
            (CODE,),
            ("status", CODE),
            ("enrol", f"{fleet.url}/{CODE}"),
        ):
            with self.subTest(len(words)):
                self.assertEqual(self.hermes_command(*words), 1)
                self.assertIn("code_in_arguments", self.output)
        self.assertEqual(fleet.requests, [])
        self.assertIsNone(self.enrolment())

    def test_an_unknown_argument_is_not_printed_back(self):
        for words in (("enrol", "a", "b"), ("nonsense-secret",), ("enrol", "--nonsense-secret"), ()):
            with self.subTest(words):
                self.assertEqual(self.hermes_command(*words), 2)
                self.assertIn("usage:", self.output)
                self.assertNotIn("nonsense-secret", self.output)
        self.assertEqual(self.hermes_command("enrol", "--help"), 0)

    def test_refused_before_any_request(self):
        fleet = self.fleet()
        cases = (
            ("address_invalid", ("enrol", "http://fleet.example.com"), {}),
            ("code_malformed", ("enrol", fleet.url), {"stdin": "fleetenrol_short\n"}),
            ("code_malformed", ("enrol", fleet.url), {"stdin": ""}),
            ("profile_name_unsupported", ("enrol", fleet.url), {"name": "under_score"}),
        )
        for code, words, options in cases:
            with self.subTest(code):
                self.assertEqual(self.hermes_command(*words, **options), 1)
                self.assertIn(code, self.output)
        self.assertEqual(fleet.requests, [])
        self.assertEqual(list(self.hermes.root.rglob("enrolment.json*")), [])

    def test_no_code_is_spent_on_a_token_that_cannot_be_kept(self):
        fleet = self.fleet()
        full = OSError(28, "No space left on device")
        with mock.patch.object(part("state").os, "write", side_effect=full):
            self.assertEqual(self.hermes_command("enrol", fleet.url), 1)
        self.assertIn("data_dir_not_writable", self.output)
        self.assertEqual(fleet.requests, [])
        self.assertEqual(list(self.hermes.root.rglob("*.tmp")), [])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root writes anywhere")
    def test_a_read_only_data_dir_refuses_before_any_request(self):
        fleet = self.fleet()
        directory = self.profile().data_dir
        directory.mkdir(parents=True)
        directory.chmod(0o500)
        self.addCleanup(directory.chmod, 0o700)
        self.assertEqual(self.hermes_command("enrol", fleet.url), 1)
        self.assertIn("data_dir_not_writable", self.output)
        self.assertEqual(fleet.requests, [])

    def test_root_does_not_leave_files_the_agent_cannot_read(self):
        fleet = self.fleet()
        enrol = part("enrol")
        with (
            mock.patch.object(enrol.os, "geteuid", return_value=0, create=True),
            mock.patch.object(enrol, "_owner", return_value=10000),
        ):
            self.assertEqual(self.hermes_command("enrol", fleet.url), 1)
        self.assertIn("wrong_user", self.output)
        self.assertEqual(fleet.requests, [])

    def test_fleets_refusal_and_failures(self):
        fleet = self.fleet()
        for status, body, code in (
            (401, {"error": "unauthorized"}, "enrolment_refused"),
            (500, {}, "status_500"),
            (200, {}, "answer_invalid"),
            (200, {"agent_id": AGENT_ID, "token": "short"}, "answer_invalid"),
            (200, b"<html>", "answer_invalid"),
        ):
            fleet.status, fleet.body = status, body
            with self.subTest(code):
                self.assertEqual(self.hermes_command("enrol", fleet.url), 1)
                self.assertIn(code, self.output)
                self.assertIsNone(self.enrolment())
        self.assertEqual(list(self.hermes.root.rglob("*.tmp")), [])

    def test_enrolling_again_needs_replace(self):
        fleet = self.fleet()
        self.assertEqual(self.hermes_command("enrol", fleet.url), 0)
        first = self.enrolment()
        self.assertEqual(self.hermes_command("enrol", fleet.url), 1)
        self.assertIn("already_enrolled", self.output)
        self.assertEqual(len(fleet.requests), 1)
        fleet.status, fleet.body = 401, {}
        self.assertEqual(self.hermes_command("enrol", "--replace", fleet.url), 1)
        self.assertEqual(self.enrolment(), first)  # a refused code costs nothing
        fleet.status, fleet.body = 200, {"agent_id": AGENT_ID, "token": OTHER_TOKEN}
        self.assertEqual(self.hermes_command("enrol", fleet.url, "--replace"), 0)
        second = self.enrolment()
        self.assertEqual(second["token"], OTHER_TOKEN)
        self.assertNotEqual(second["enrolment_id"], first["enrolment_id"])

    def test_status_and_unenrol(self):
        fleet = self.fleet()
        self.assertEqual(self.hermes_command("status"), 0)
        self.assertEqual(self.output, "default: not enrolled.\n")
        profile = self.enrolled(fleet.url)
        self.assertEqual(self.hermes_command("status"), 0)
        self.assertIn("Only a running gateway reports", self.output)
        with self.hermes.scope():
            reporter = self.reporter(profile)
            reporter.cycle()
        self.assertEqual(self.hermes_command("status"), 0)
        self.assertRegex(self.output, r"Last result: reported at 20\d\d-")
        self.assertNotIn(fleet.url, self.output)
        self.assertEqual(self.hermes_command("unenrol"), 0)
        self.assertIsNone(self.enrolment())
        self.assertEqual(self.hermes_command("unenrol"), 0)
        self.assertTrue((profile.root_data_dir / "install_id").exists())


class Script(PluginCase):
    """`python3 <home>/plugins/agent-fleet/enrol.py`, in a process without any Hermes."""

    def script(self, *words, name="default", stdin=CODE + "\n", loopback=True, flags=()):
        home = self.hermes.profile_home(name)
        tree = home / "plugins" / "agent-fleet"
        if not tree.exists():
            shutil.copytree(PLUGIN, tree, ignore=shutil.ignore_patterns("__pycache__"))
            if loopback:
                transport = tree / "transport.py"
                text = transport.read_text()
                self.assertIn("ALLOW_LOOPBACK_HTTP = False", text)
                transport.write_text(
                    text.replace("ALLOW_LOOPBACK_HTTP = False", "ALLOW_LOOPBACK_HTTP = True")
                )
        done = subprocess.run(
            [sys.executable, "-W", "error", "-B", *flags, str(tree / "enrol.py"), *words],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=self.directory,
        )
        self.output = done.stdout + done.stderr
        for secret in (CODE, TOKEN):
            self.assertNotIn(secret, self.output)
        self.assertNotIn("Traceback", self.output)
        return done.returncode

    def test_enrols_the_profile_it_is_installed_in(self):
        fleet = self.fleet()
        self.assertEqual(self.script(fleet.url, name="beta"), 0, getattr(self, "output", ""))
        body = fleet.requests[0].json
        self.assertEqual(body["native_key"], "beta")
        kept = json.loads((self.profile("beta").data_dir / "enrolment.json").read_text())
        self.assertEqual(kept["token"], TOKEN)
        self.assertTrue((self.hermes.root / "plugin-data/agent-fleet/install_id").exists())
        self.assertEqual(self.script("status", name="beta"), 0)
        self.assertIn("beta: enrolled.", self.output)
        self.assertEqual(self.script("enrol", "--replace", fleet.url, name="beta"), 0)
        self.assertEqual(self.script("unenrol", name="beta"), 0)

    def test_works_isolated_from_the_callers_python_path(self):
        fleet = self.fleet()
        self.assertEqual(self.script(fleet.url, flags=("-I",)), 0)

    def test_a_code_on_the_command_line_is_refused_and_never_printed(self):
        fleet = self.fleet()
        for words in (
            (fleet.url, CODE),
            (CODE,),
            (fleet.url, "--code", CODE),
            (f"--code={CODE}", fleet.url),
            ("enrol", fleet.url, CODE),
        ):
            with self.subTest(len(words)):
                self.assertEqual(self.script(*words), 1)
                self.assertIn("code_in_arguments", self.output)
        self.assertEqual(fleet.requests, [])

    def test_as_shipped_it_takes_https_only(self):
        fleet = self.fleet()
        self.assertEqual(self.script(fleet.url, loopback=False), 1)
        self.assertIn("address_invalid", self.output)
        self.assertEqual(fleet.requests, [])

    def test_outside_a_plugins_directory_it_refuses(self):
        done = subprocess.run(
            [sys.executable, "-B", str(PLUGIN / "enrol.py"), "https://fleet.example.com"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("not_installed_here", done.stdout)


class InstallId(PluginCase):
    def race(self, create):
        state = part("state")
        for _ in range(20):
            shutil.rmtree(self.hermes.root, ignore_errors=True)
            profiles = [self.profile(name) for name in ("default", "alpha", "beta", "gamma")]
            barrier, found = threading.Barrier(len(profiles)), []

            def ask(profile):
                barrier.wait()
                found.append(state.ensure_install_id(profile))

            with create():
                threads = [threading.Thread(target=ask, args=(p,)) for p in profiles]
                [t.start() for t in threads]
                [t.join() for t in threads]
            self.assertEqual(len(found), 4)
            self.assertEqual(len(set(found)), 1)
            self.assertEqual(str(uuid.UUID(found[0])), found[0])
            self.assertEqual(list(self.hermes.root.rglob("*.tmp")), [])

    def test_profiles_racing_for_it_get_one_value(self):
        self.race(contextlib.nullcontext)

    def test_and_on_a_file_system_without_links(self):
        failure = OSError(95, "Operation not supported")
        self.race(lambda: mock.patch.object(part("state").os, "link", side_effect=failure))

    def test_a_damaged_one_is_never_replaced(self):
        state = part("state")
        profile = self.profile()
        profile.data_dir.mkdir(parents=True)
        (profile.data_dir / "install_id").write_text("not an id")
        with mock.patch.object(time, "sleep"), self.assertRaises(state.StateError) as caught:
            state.ensure_install_id(profile)
        self.assertEqual(caught.exception.code, "install_id_unreadable")
        self.assertEqual((profile.data_dir / "install_id").read_text(), "not an id")


if __name__ == "__main__":
    unittest.main()
