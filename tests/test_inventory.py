"""What a report says, read through the Hermes functions the plugin may call."""

import hashlib
import json
import os
import shutil
import threading
import time
import unittest
from unittest import mock

from tests.support import INSTALL_ID, PLUGIN, PluginCase, load_plugin, part

SHA = "0123456789abcdef0123456789abcdef01234567"


class Report(PluginCase):
    def build(self, name="default"):
        with self.hermes.scope(name):
            body = part("inventory").build_report(self.profile(name), INSTALL_ID, 300)
        part("contract").check_report(body)
        return body

    def configure(self, value, name="default"):
        self.hermes.config[str(self.hermes.profile_home(name))] = value

    def codes(self, body):
        return [warning["code"] for warning in body["warnings"]]

    def test_an_empty_profile_is_a_valid_report(self):
        body = self.build()
        self.assertEqual(body["agent"]["native_key"], "default")
        self.assertEqual(
            body["agent"]["framework"],
            {"name": "hermes", "version": "0.23.3", "detected_by": "user_agent"},
        )
        self.assertEqual(body["deployment"]["profile_count"], 1)
        self.assertEqual(body["warnings"], [])
        self.assertEqual(
            body["capabilities"],
            ["config", "framework_version", "mcp_config", "plugins", "skills_catalog"],
        )

    def test_hermes_without_any_of_its_functions_is_a_partial_report(self):
        import sys

        for name in ("hermes_cli.config", "hermes_cli.version_info", "tools.skills_tool"):
            for attribute in list(vars(sys.modules[name])):
                if not attribute.startswith("__"):
                    delattr(sys.modules[name], attribute)
        with mock.patch.object(part("inventory"), "IMAGE_PROVENANCE", "/nonexistent"):
            body = self.build()
        self.assertEqual(self.codes(body), ["framework_version_unknown", "inventory_partial"])
        self.assertNotIn("skills_catalog", body["capabilities"])

    def without_user_agent(self):
        """Hermes 0.22.5: the module is there, the function is not."""
        import sys

        del sys.modules["hermes_cli.version_info"].hermes_user_agent

    def framework(self):
        body = self.build()
        found = body["agent"]["framework"]
        said = "framework_version_unknown" in self.codes(body)
        self.assertEqual(said, found["version"] is None)
        self.assertEqual("framework_version" in body["capabilities"], not said)
        return found["version"], found["detected_by"]

    def test_the_version_from_the_package_when_there_is_no_user_agent(self):
        self.without_user_agent()
        self.hermes.package_version = "0.22.5"
        self.assertEqual(self.framework(), ("0.22.5", "package_version"))

    def test_the_user_agent_is_asked_first(self):
        self.hermes.package_version = "0.22.5"
        self.assertEqual(self.framework(), ("0.23.3", "user_agent"))

    def test_the_package_answers_when_the_user_agent_holds_no_version(self):
        self.hermes.package_version = "0.22.7"
        for version in ("unknown", "0.0.0", "1.0", "0.23.3; rm"):
            self.hermes.version = version
            with self.subTest(version):
                self.assertEqual(self.framework(), ("0.22.7", "package_version"))

    def test_a_package_without_a_usable_version_leaves_it_to_the_image(self):
        self.without_user_agent()
        marker = self.directory / "image-provenance.json"
        with mock.patch.object(part("inventory"), "IMAGE_PROVENANCE", str(marker)):
            for value in (None, "0.0.0", "", "v0.22.5", "0.22.5 (local)", 22, OSError("x")):
                self.hermes.package_version = value
                with self.subTest(repr(value)):
                    marker.write_text(json.dumps({"version": "0.22.9"}))
                    self.assertEqual(self.framework(), ("0.22.9", "image_provenance"))
                    marker.write_text(json.dumps({"version": "0.0.0"}))
                    self.assertEqual(self.framework(), (None, "unknown"))

    def test_the_version_from_the_image_when_hermes_cannot_say(self):
        self.hermes.version = "unknown"
        marker = self.directory / "image-provenance.json"
        with mock.patch.object(part("inventory"), "IMAGE_PROVENANCE", str(marker)):
            marker.write_text(json.dumps({"version": "1.0.6"}))
            self.assertEqual(
                self.build()["agent"]["framework"],
                {"name": "hermes", "version": "1.0.6", "detected_by": "image_provenance"},
            )
            # Hermes' published images carry this placeholder: it is no version
            marker.write_text(json.dumps({"version": "0.0.0"}))
            body = self.build()
        self.assertIsNone(body["agent"]["framework"]["version"])
        self.assertIn("framework_version_unknown", self.codes(body))

    def test_a_version_outside_the_tested_range_is_said(self):
        for version, supported in (
            ("0.22.4", False), ("0.22.5", True), ("0.22.7", True), ("0.23.2", True),
            ("0.23.3", True), ("0.30.0", True), ("1.0.6", True),
            ("1.0.99", True), ("1.1.0", False), ("2.0.0", False),
        ):
            self.hermes.version = version
            with self.subTest(version):
                said = "framework_version_unsupported" in self.codes(self.build())
                self.assertEqual(said, not supported)

    def test_skills_with_category_tier_and_hash(self):
        home = self.hermes.profile_home()
        self.add_skill(home, "release-notes")
        self.add_skill(home, "writing/essay", name="long-essay")
        skills = self.build()["inventory"]["skills"]
        self.assertEqual(
            [(s["name"], s["category"], s["tier"]) for s in skills["items"]],
            [("long-essay", "writing", "local"), ("release-notes", None, "local")],
        )
        first = skills["items"][0]["hash"]
        self.assertRegex(first, "^[0-9a-f]{64}$")
        (home / "skills/writing/essay/extra.txt").write_text("more")
        self.assertNotEqual(self.build()["inventory"]["skills"]["items"][0]["hash"], first)

    def test_hermes_own_untouched_skills_are_counted_not_listed(self):
        home = self.hermes.profile_home()
        for path in ("media/image", "media/video"):
            self.add_skill(home, path)
            shutil.copytree(home / "skills" / path, self.hermes.install / "skills" / path)
        (home / "skills/media/video/SKILL.md").write_text("---\nname: video\n---\nEdited.")
        skills = self.build()["inventory"]["skills"]
        self.assertEqual(skills["bundled_count"], 1)
        self.assertEqual([s["name"] for s in skills["items"]], ["video"])

    def test_a_name_outside_the_pattern_is_counted_and_never_sent(self):
        self.add_skill(self.hermes.profile_home(), "ok", name="tell me about my password")
        body = self.build()
        self.assertEqual(body["inventory"]["skills"]["unlisted_count"], 1)
        self.assertEqual(body["inventory"]["skills"]["items"], [])
        self.assertIn("inventory_name_refused", self.codes(body))
        self.assertNotIn("password", json.dumps(body))

    def test_a_huge_skill_has_no_hash(self):
        skill = self.add_skill(self.hermes.profile_home(), "big")
        with open(skill / "blob", "wb") as file:
            file.truncate(9 * 1024 * 1024)
        self.assertIsNone(self.build()["inventory"]["skills"]["items"][0]["hash"])

    def test_a_skills_hash_reads_no_hidden_file_and_follows_no_link(self):
        home = self.hermes.profile_home()
        skill = self.add_skill(home, "careful")
        digest = part("inventory").directory_hash
        before = digest(skill)
        (home / ".env").write_text("KEY=value\n")
        (skill / ".env").write_text("KEY=value\n")
        (skill / "link.txt").symlink_to(home / ".env")
        (skill / "linked").symlink_to(home)
        self.assertEqual(digest(skill), before)

    def test_a_pipe_in_place_of_a_file_does_not_block(self):
        home = self.hermes.profile_home()
        for path in ("skills/pipe/SKILL.md", "plugins/pipe/plugin.yaml"):
            (home / path).parent.mkdir(parents=True)
            os.mkfifo(home / path)
        done = threading.Event()

        def read():
            inventory = part("inventory")
            inventory._declared_name(home / "skills/pipe")
            inventory.directory_hash(home / "skills/pipe")
            inventory._plugin_version(home / "plugins/pipe")
            done.set()

        threading.Thread(target=read, daemon=True).start()
        self.assertTrue(done.wait(5))

    def test_a_hostile_front_matter_is_read_in_no_time(self):
        skill = self.hermes.profile_home() / "skills" / "slow"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\n" + "name: a" + " " * 4000 + "b\n" * 20)
        began = time.perf_counter()
        for _ in range(100):
            part("inventory")._declared_name(skill)
        self.assertLess(time.perf_counter() - began, 0.5)

    def install(self, home, path, manifest):
        directory = home / "plugins" / path
        directory.mkdir(parents=True)
        (directory / "plugin.yaml").write_text(manifest)

    def test_plugins_from_hermes_install_record_and_config(self):
        home = self.hermes.profile_home()
        self.install(home, "from-git", 'name: from-git\nversion: "1.2.3"  # v\n')
        self.install(home, "from-catalog", "version: 2.0.0\n")
        self.install(home, "from-file", "version: 1\n")
        self.install(home, "by-hand", "name: by-hand\n")
        self.install(home, "image_gen/painter", "version: 0.1.0\n")
        (home / "plugins/.install-metadata.json").write_text(
            json.dumps(
                {
                    "from-git": {"source": "https://github.com/a/b", "revision": SHA.upper()},
                    "from-catalog": {"source": "x", "revision": SHA, "catalog": {"name": "c"}},
                    "from-file": {"source": "file:///srv/plugin", "revision": "short"},
                }
            )
        )
        (self.hermes.install / "plugins/disk-cleanup").mkdir()
        self.configure(
            {
                "plugins": {
                    "enabled": ["from-git", "from-file", "image_gen/painter", "disk-cleanup", "gone"],
                    "disabled": ["from-file"],
                }
            }
        )
        self.assertEqual(
            [tuple(p.values()) for p in self.build()["inventory"]["plugins"]],
            [
                ("by-hand", None, False, "local", None),
                ("disk-cleanup", None, True, "bundled", None),
                ("from-catalog", "2.0.0", False, "catalog", SHA),
                ("from-file", None, False, "local", None),
                ("from-git", "1.2.3", True, "git", SHA),
                ("gone", None, True, "unknown", None),
                ("painter", "0.1.0", True, "local", None),
            ],
        )

    def test_disabled_switches_a_connection_off_only_where_hermes_reads_it(self):
        servers = {
            "by-disabled": {"command": "x", "disabled": True},
            "by-enabled": {"command": "x", "enabled": False},
            "both": {"command": "x", "enabled": False, "disabled": False},
            "on": {"command": "x", "disabled": False},
        }
        self.configure({"mcp_servers": servers})
        with mock.patch.object(part("inventory"), "IMAGE_PROVENANCE", "/nonexistent"):
            for version, on in (
                ("0.22.5", True), ("0.23.1", True), ("0.23.2", False), ("1.0.6", False),
                ("unknown", False),  # Hermes cannot say: as the versions since 0.23.2 do
            ):
                self.hermes.version = version
                with self.subTest(version):
                    found = self.build()["inventory"]["connections"]
                    switches = {c["name"]: c["enabled"] for c in found}
                    self.assertEqual(
                        switches,
                        {"by-disabled": on, "by-enabled": False, "both": False, "on": True},
                    )

    def test_connections_by_name_transport_and_switch_only(self):
        self.configure(
            {
                "mcp_servers": {
                    "brain": {"url": "https://brain.example.com/mcp", "headers": {"A": "b"}},
                    "events": {"url": "https://e.example.com", "transport": "sse"},
                    "files": {"command": "npx", "args": ["x"], "enabled": "false"},
                    "legacy": {"command": "x", "disabled": True},
                    "odd": {},
                    "not a name": {"command": "x"},
                    "no-mapping": "text",
                }
            }
        )
        body = self.build()
        self.assertEqual(
            [tuple(c.values()) for c in body["inventory"]["connections"]],
            [
                ("brain", "http", True),
                ("events", "sse", True),
                ("files", "stdio", False),
                ("legacy", "stdio", False),
                ("odd", "unknown", True),
            ],
        )
        self.assertIn("inventory_name_refused", self.codes(body))
        self.assertNotIn("example.com", json.dumps(body))

    def test_model_and_memory_provider(self):
        cases = (
            ({"provider": "openrouter", "default": "a/b:c"}, {"provider": "openrouter", "model": "a/b:c"}),
            ("plain-model", {"provider": None, "model": "plain-model"}),
            ({"provider": "Custom X", "default": "https://h.example.com/m"}, {"provider": None, "model": None}),
            (None, {"provider": None, "model": None}),
            ([1], {"provider": None, "model": None}),
        )
        for value, expected in cases:
            with self.subTest(value):
                self.configure({"model": value, "memory": {"provider": "brain"}})
                inventory = self.build()["inventory"]
                self.assertEqual(inventory["model"], expected)
                self.assertEqual(inventory["memory_provider"], "brain")

    def test_a_config_of_the_wrong_shape_costs_nothing_but_its_parts(self):
        for value in ({"plugins": [], "mcp_servers": "x", "model": 3, "memory": []}, {"plugins": {"enabled": 5}}):
            with self.subTest(value):
                self.configure(value)
                self.assertEqual(self.build()["inventory"]["connections"], [])

    def test_host_isolation_is_said(self):
        self.configure({"plugins": {"isolation": "host"}})
        self.assertIn("isolation_host_unsupported", self.codes(self.build()))

    def test_a_named_profile_knows_its_place(self):
        self.hermes.profile_home("beta")
        body = self.build("alpha")
        self.assertEqual(body["agent"]["native_key"], "alpha")
        self.assertEqual(
            body["deployment"],
            {"install_id": INSTALL_ID, "root_profile": False, "profile_count": 3},
        )

    def test_hermes_configuration_is_not_changed(self):
        value = {"plugins": {"enabled": ["a"]}, "mcp_servers": {"b": {"command": "x"}}}
        self.configure(value)
        before = json.dumps(value)
        self.build()
        self.assertEqual(json.dumps(value), before)


class Fit(PluginCase):
    def test_the_last_entries_go_first_and_are_counted(self):
        inventory, contract = part("inventory"), part("contract")
        with self.hermes.scope():
            body = inventory.build_report(self.profile(), INSTALL_ID, 300)
        body["inventory"]["skills"]["items"] = [
            {"name": f"{i:03d}" + "n" * 125, "category": "c" * 128, "tier": "external", "hash": "a" * 64}
            for i in range(300)
        ]
        inventory.fit(body)
        contract.check_report(body)
        skills = body["inventory"]["skills"]
        self.assertLessEqual(len(inventory.encode(body)), contract.MAX_BODY_BYTES)
        self.assertGreater(len(skills["items"]), 100)
        self.assertEqual(len(skills["items"]) + skills["unlisted_count"], 300)
        self.assertEqual(skills["items"][0]["name"][:3], "000")
        self.assertEqual(body["warnings"], [{"code": "inventory_truncated"}])


class OwnTree(PluginCase):
    """The released tree's hash list: a hint for the admin when somebody edited the plugin."""

    def setUp(self):
        super().setUp()
        self.tree = self.hermes.profile_home() / "plugins" / "agent-fleet"
        # A released tree already carries its list; these tests write their own.
        ignored = shutil.ignore_patterns("__pycache__", "TREE.sha256")
        shutil.copytree(PLUGIN, self.tree, ignore=ignored)
        load_plugin(self.tree)

    def seal(self):
        lines = [
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in sorted(self.tree.iterdir())
        ]
        (self.tree / "TREE.sha256").write_text("\n".join(lines) + "\n")

    def own(self):
        return part("inventory").own_plugin(self.hermes.root)

    def test_unknown_without_a_list_then_intact_then_modified(self):
        self.assertEqual(self.own()["tree"], "unknown")
        self.seal()
        self.assertEqual(self.own()["tree"], "intact")
        (self.tree / "extra.py").write_text("")
        self.assertEqual(self.own()["tree"], "modified")
        (self.tree / "extra.py").unlink()
        with open(self.tree / "lease.py", "a") as file:
            file.write("# edited\n")
        self.assertEqual(self.own()["tree"], "modified")
        (self.tree / "TREE.sha256").write_text("nonsense\n")
        self.assertEqual(self.own()["tree"], "unknown")

    @unittest.skipUnless((PLUGIN / "TREE.sha256").exists(), "only a staged tree has the list")
    def test_the_released_list_fits_the_released_files(self):
        self.assertEqual(part("inventory").own_tree(PLUGIN), "intact")

    def test_revision_and_source_from_the_install_record(self):
        record = {"agent-fleet": {"source": "https://github.com/c15n/fleet-plugin-hermes", "revision": SHA}}
        (self.hermes.root / "plugins/.install-metadata.json").write_text(json.dumps(record))
        own = self.own()
        self.assertEqual((own["source"], own["revision"]), ("git", SHA))


if __name__ == "__main__":
    unittest.main()
