"""The one-shot setup (ADR-0052): `hermes agent-fleet enrol <url> --all-profiles`, against a
stand-in `hermes` that installs by copying and writes down every argument it got."""

import json
import os
import shutil
import stat
import sys
import tempfile
import textwrap
from pathlib import Path
from unittest import mock

from tests.support import CODE, PLUGIN, TOKEN, part
from tests.test_enrol import CommandCase

COMMIT = "0123456789abcdef0123456789abcdef01234567"

FAKE_HERMES = textwrap.dedent(
    '''\
    #!{python}
    """A stand-in for Hermes' `plugins install`, with its arguments written down."""
    import json, os, shutil, sys, time
    from pathlib import Path

    here = Path(__file__).resolve().parent
    settings = json.loads((here / "settings.json").read_text())
    (here / "environment.json").write_text(json.dumps(dict(os.environ)))
    with open(here / "calls.log", "a") as log:
        log.write(json.dumps(sys.argv[1:]) + "\\n")
    words = sys.argv[1:]
    name, rest = words[1], words[2:]
    if rest[:2] != ["plugins", "install"]:
        sys.exit(2)
    source, revision = rest[2], rest[rest.index("--ref") + 1]
    mode = settings.get("modes", {{}}).get(name, "ok")
    if mode == "hang":
        time.sleep(60)
    if mode == "fail":
        sys.exit(1)
    root = Path(settings["root"])
    home = root if name == "default" else root / "profiles" / name
    target = home / "plugins" / "agent-fleet"
    if target.exists() and "--force" not in rest:
        sys.exit(1)
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(source, target)
    if mode == "wrong_version":
        (target / "plugin.yaml").write_text("name: agent-fleet\\nversion: 0.0.1\\n")
    record = home / "plugins" / ".install-metadata.json"
    found = json.loads(record.read_text()) if record.exists() else {{}}
    found["agent-fleet"] = {{"source": source, "revision": revision}}
    record.write_text(json.dumps(found))
    '''
)


class AllProfiles(CommandCase):
    def setUp(self):
        super().setUp()
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.bin = Path(made.name)
        self.settings = {"root": str(self.hermes.root), "modes": {}}
        fake = self.bin / "hermes"
        fake.write_text(FAKE_HERMES.format(python=sys.executable))
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        siblings = part("siblings")
        patches = (
            mock.patch.object(siblings, "INSTALL_SECONDS", 3),
            mock.patch.object(siblings, "hermes_command", lambda: str(fake)),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        # The running profile has the plugin, installed from a local copy of this tree.
        self.source = self.bin / "agent-fleet-source"
        shutil.copytree(PLUGIN, self.source, ignore=shutil.ignore_patterns("__pycache__"))
        self.put_plugin("default")

    def put_plugin(self, name, version=None, source=None):
        home = self.hermes.profile_home(name)
        target = home / "plugins" / "agent-fleet"
        shutil.copytree(self.source, target)
        if version is not None:
            text = (target / "plugin.yaml").read_text()
            current = part("inventory")._plugin_version(target)
            (target / "plugin.yaml").write_text(text.replace(current, version))
        record = home / "plugins" / ".install-metadata.json"
        record.write_text(
            json.dumps({"agent-fleet": {"source": source or str(self.source), "revision": COMMIT}})
        )
        return home

    def run_all(self, fleet, *more, stdin=CODE + "\n"):
        (self.bin / "settings.json").write_text(json.dumps(self.settings))
        return self.hermes_command("enrol", fleet.url, "--all-profiles", *more, stdin=stdin)

    def calls(self):
        log = self.bin / "calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def line(self, start):
        return next(line for line in self.output.splitlines() if line.startswith(start))

    def test_installs_where_missing_then_enrols_every_profile_with_one_code(self):
        fleet = self.fleet()
        self.hermes.profile_home("c15n-home")
        self.assertEqual(self.run_all(fleet), 0)
        self.assertEqual(self.line("Found"), "Found 2 profiles: default, c15n-home.")
        self.assertEqual(self.line("Installed"), "Installed: c15n-home.")
        self.assertEqual(self.line("Enrolled"), "Enrolled: default, c15n-home.")
        self.assertEqual(self.line("Not enrolled"), "Not enrolled: none.")
        (call,) = self.calls()
        self.assertEqual(
            call,
            ["-p", "c15n-home", "plugins", "install", str(self.source), "--ref", COMMIT, "--enable"],
        )
        keys = [r.json["native_key"] for r in fleet.requests]
        self.assertEqual(keys, ["default", "c15n-home"])
        self.assertTrue(all(r.json["code"] == CODE for r in fleet.requests))
        for name in ("default", "c15n-home"):
            kept = json.loads((self.profile(name).data_dir / "enrolment.json").read_text())
            self.assertEqual(kept["native_key"], name)

    def test_the_installer_gets_a_fixed_environment_never_the_callers(self):
        fleet = self.fleet()
        self.hermes.profile_home("alpha")
        planted = {"FOO_SECRET": "planted-" + "x" * 16, "OPENROUTER_API_KEY": "sk-planted"}
        with mock.patch.dict(os.environ, planted):
            self.assertEqual(self.run_all(fleet), 0)
        child = json.loads((self.bin / "environment.json").read_text())
        names = sorted(child)  # names only in a failure message, never the caller's values
        self.assertNotIn("FOO_SECRET", names)
        self.assertNotIn("OPENROUTER_API_KEY", names)
        self.assertFalse(any("planted" in v for v in child.values()))
        # ADR-0020's allowlist, nothing more (macOS adds its own text-encoding variable)
        allowed = {"PATH", "HOME", "HERMES_HOME", "LANG", "LC_ALL", "TZ"}
        self.assertLessEqual(set(names) - {"__CF_USER_TEXT_ENCODING"}, allowed)
        self.assertEqual(child["HERMES_HOME"], str(self.hermes.root))
        # Hermes' own directory leads the path: the installer finds the Python it runs on
        self.assertEqual(
            child["PATH"].split(":")[0], str(Path(part("siblings").hermes_command()).parent)
        )
        (call,) = self.calls()
        self.assertEqual(call[:2], ["-p", "alpha"])

    def test_the_code_is_asked_once_after_the_installs_and_never_given_to_a_process(self):
        fleet = self.fleet()
        for name in ("alpha", "beta"):
            self.hermes.profile_home(name)
        self.run_all(fleet)
        everything = json.dumps(self.calls()) + (self.bin / "settings.json").read_text()
        self.assertNotIn(CODE, everything)
        self.assertNotIn(TOKEN, everything)
        self.assertEqual(len(fleet.requests), 3)

    def test_a_second_run_asks_for_nothing_and_changes_nothing(self):
        fleet = self.fleet()
        self.hermes.profile_home("c15n-home")
        self.assertEqual(self.run_all(fleet), 0)
        before = len(fleet.requests)
        self.assertEqual(self.run_all(fleet, stdin=""), 0)  # no code to read: none is asked
        self.assertEqual(len(fleet.requests), before)
        self.assertEqual(self.line("Already enrolled"), "Already enrolled: default, c15n-home.")
        self.assertEqual(self.line("Installed"), "Installed: none.")
        self.assertEqual(len(self.calls()), 1)

    def test_an_older_plugin_from_the_same_source_is_updated(self):
        fleet = self.fleet()
        self.put_plugin("older", version="0.0.9")
        self.assertEqual(self.run_all(fleet), 0)
        self.assertEqual(self.line("Updated"), "Updated: older.")
        (call,) = self.calls()
        self.assertIn("--force", call)

    def test_a_newer_or_foreign_plugin_is_left_alone(self):
        fleet = self.fleet()
        self.put_plugin("newer", version="99.0.0")
        self.put_plugin("foreign", source="https://github.com/someone/else.git")
        self.assertEqual(self.run_all(fleet), 1)
        self.assertEqual(self.calls(), [])
        self.assertEqual(
            self.line("Not enrolled"),
            "Not enrolled: foreign (agent-fleet from another source); newer (a newer agent-fleet).",
        )
        self.assertEqual(self.line("Enrolled"), "Enrolled: default.")

    def test_a_name_with_an_underscore_and_another_users_profile_are_left_out(self):
        fleet = self.fleet()
        self.hermes.profile_home("my_profile")
        self.hermes.profile_home("theirs")
        real_stat = os.stat

        def owned(path, *args, **kwargs):
            found = real_stat(path, *args, **kwargs)
            if str(path).endswith("/profiles/theirs"):
                return os.stat_result((found.st_mode, *found[1:4], found.st_uid + 1, *found[5:]))
            return found

        with mock.patch.object(part("siblings").os, "stat", owned):
            self.assertEqual(self.run_all(fleet), 1)
        self.assertEqual(self.calls(), [])
        self.assertIn("my_profile (a name Fleet does not accept)", self.output)
        self.assertIn("theirs (owned by another user)", self.output)

    def test_an_install_that_fails_hangs_or_installs_something_else_costs_no_code(self):
        fleet = self.fleet()
        for name, mode in (("fails", "fail"), ("hangs", "hang"), ("odd", "wrong_version")):
            self.hermes.profile_home(name)
            self.settings["modes"][name] = mode
        self.assertEqual(self.run_all(fleet), 1)
        self.assertIn("fails (Hermes could not install the plugin)", self.output)
        self.assertIn("hangs (Hermes' install did not finish in time)", self.output)
        self.assertIn("odd (Hermes could not install the plugin)", self.output)
        self.assertEqual([r.json["native_key"] for r in fleet.requests], ["default"])

    def test_without_an_install_record_nothing_is_installed(self):
        fleet = self.fleet()
        (self.hermes.root / "plugins/.install-metadata.json").unlink()
        self.hermes.profile_home("alpha")
        self.assertEqual(self.run_all(fleet), 1)
        self.assertEqual(self.calls(), [])
        self.assertIn("alpha (this plugin's install record names no source", self.output)

    def test_only_the_mirror_or_an_absolute_local_path_is_a_source(self):
        siblings = part("siblings")
        home = self.hermes.root
        for source, usable in (
            ("https://github.com/c15n/fleet-plugin-hermes.git#agent-fleet", True),
            ("https://github.com/c15n/fleet-plugin-hermes", True),
            ("https://github.com/c15n/fleet-plugin-hermes.git#other", False),
            ("https://evil.example.com/c15n/fleet-plugin-hermes.git", False),
            ("--upload-pack=touch /tmp/x", False),
            ("relative/path", False),
            ("/abs/../escape", False),
            ("file:///srv/repo#agent-fleet", True),
            ("/srv/checkout/agent-fleet", True),
            ("file://host/srv/repo", False),
            ("/srv/repo with space", False),
            ("/srv/repo;touch x", False),
            ("/srv/repo#other", False),
        ):
            with self.subTest(source=source):
                (home / "plugins/.install-metadata.json").write_text(
                    json.dumps({"agent-fleet": {"source": source, "revision": COMMIT}})
                )
                found, _ = siblings.source_of(home)
                self.assertEqual(found == source, usable)
        (home / "plugins/.install-metadata.json").write_text(
            json.dumps({"agent-fleet": {"source": str(self.source), "revision": "main"}})
        )
        self.assertEqual(siblings.source_of(home), (str(self.source), None))

    def test_a_code_no_profile_could_use_is_blamed(self):
        fleet = self.fleet()
        for name in ("alpha", "beta"):
            self.hermes.profile_home(name)
        fleet.status, fleet.body = 401, {"error": "unauthorized"}
        self.assertEqual(self.run_all(fleet), 1)
        # Fleet's 401 is constant: one refusal says nothing about the code, so every profile
        # is tried; only when none could use it is the code named (PR #59 review, L1).
        self.assertEqual(len(fleet.requests), 3)
        self.assertEqual(self.line("Enrolled"), "Enrolled: none.")
        for name in ("default", "alpha", "beta"):
            self.assertIn(f"{name} (Fleet refused the code)", self.output)

    def test_one_profile_refused_does_not_stop_the_others(self):
        fleet = self.fleet()
        for name in ("main", "second"):
            self.hermes.profile_home(name)

        def refuse_default(request):
            # e.g. Fleet still holds a live token for this native key
            refused = request.json["native_key"] == "default"
            fleet.status, fleet.body = (401, {"error": "unauthorized"}) if refused else (200, None)

        fleet.before = refuse_default
        self.assertEqual(self.run_all(fleet), 1)
        self.assertEqual(
            [r.json["native_key"] for r in fleet.requests], ["default", "main", "second"]
        )
        self.assertTrue(all(r.json["code"] == CODE for r in fleet.requests))
        self.assertEqual(self.line("Enrolled"), "Enrolled: main, second.")
        self.assertIn("default (Fleet refused this profile", self.output)
        self.assertNotIn("refused the code", self.output)

    def test_a_name_hermes_allows_but_fleet_cannot_read_is_named_as_skipped(self):
        fleet = self.fleet()
        # Hermes' own test of a live profile decides; a name outside PROFILE_NAME is shown
        # escaped, never dropped from the summary.
        for name in ("Upper", "bad\x1bname"):
            self.hermes.profile_home(name)
        self.assertEqual(self.run_all(fleet), 1)
        self.assertEqual(self.calls(), [])
        self.assertIn("Upper (a name Fleet does not accept)", self.output)
        self.assertIn("bad\\x1bname (a name Fleet does not accept)", self.output)
        self.assertNotIn("\x1b", self.output)
        self.assertEqual(self.line("Enrolled"), "Enrolled: default.")

    def test_fleets_limit_half_way_ends_the_enrolments(self):
        fleet = self.fleet()
        for name in ("alpha", "beta"):
            self.hermes.profile_home(name)
        answered = []

        def limit(request):
            answered.append(request)
            if len(answered) == 2:
                fleet.status, fleet.headers = 429, {"Retry-After": "900"}

        fleet.before = limit
        self.assertEqual(self.run_all(fleet), 1)
        self.assertEqual(len(fleet.requests), 2)
        self.assertIn("Enrolled: default.", self.output)
        self.assertIn("alpha (Fleet's limit was reached", self.output)
        self.assertIn("beta (Fleet's limit was reached", self.output)

    def test_a_refused_enrolment_is_replaced(self):
        fleet = self.fleet()
        self.assertEqual(self.run_all(fleet), 0)
        part("state").write_json(
            self.profile("default").data_dir / "state.json", {"stopped": "revoked"}
        )
        before = len(fleet.requests)
        self.assertEqual(self.run_all(fleet), 0)
        self.assertEqual(len(fleet.requests), before + 1)

    def test_the_script_without_hermes_refuses_and_names_the_commands(self):
        fleet = self.fleet()
        self.hermes.profile_home("c15n-home")
        enrol = part("enrol")
        with mock.patch("sys.stdout", new_callable=__import__("io").StringIO) as out:
            status = enrol.run([fleet.url, "--all-profiles"], self.profile("default"), False)
        self.assertEqual(status, 1)
        text = out.getvalue()
        self.assertIn("all_profiles_needs_hermes", text)
        self.assertIn("profiles/c15n-home/plugins/agent-fleet/enrol.py", text)
        self.assertEqual(fleet.requests, [])

    def test_replace_and_all_profiles_together_are_refused(self):
        fleet = self.fleet()
        self.assertEqual(self.run_all(fleet, "--replace"), 2)
        self.assertEqual(fleet.requests, [])
