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
            ["config", "framework_version", "mcp_config", "plugins", "profiles", "skills_catalog"],
        )
        self.assertEqual(body["deployment"]["unobserved"], [])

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
            ("0.22.5", False), ("0.22.6", False), ("0.22.7", True), ("0.23.2", True),
            ("0.23.3", True), ("0.30.0", True), ("1.0.6", True), ("1.0.8", True),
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
        self.add_skill(
            self.hermes.profile_home(), "my password", name="tell me about my password"
        )
        body = self.build()
        self.assertEqual(body["inventory"]["skills"]["unlisted_count"], 1)
        self.assertEqual(body["inventory"]["skills"]["items"], [])
        self.assertIn("inventory_name_refused", self.codes(body))
        self.assertNotIn("password", json.dumps(body))

    def test_a_name_that_does_not_fit_gives_way_to_its_folders(self):
        """Way A (ADR-0073): the folder's name, never the odd one."""
        self.add_skill(self.hermes.profile_home(), "invoices", name="Rechnungen prüfen")
        body = self.build()
        skills = body["inventory"]["skills"]
        self.assertEqual([(s["name"], s["tier"]) for s in skills["items"]], [("invoices", "local")])
        self.assertRegex(skills["items"][0]["hash"], "^[0-9a-f]{64}$")
        self.assertEqual(skills["unlisted_count"], 0)
        self.assertNotIn("inventory_name_refused", self.codes(body))
        self.assertNotIn("Rechnungen", json.dumps(body, ensure_ascii=False))

    def test_a_skills_own_name_comes_before_anothers_folder(self):
        """Folder `x` calls itself `z`, folder `y` calls itself `x`: `x` is what lies in `y`."""
        home = self.hermes.profile_home()
        of_x = self.add_skill(home, "x", name="z", body="z's text")
        of_y = self.add_skill(home, "y", name="x", body="x's text")
        found = {s["name"]: s["hash"] for s in self.build()["inventory"]["skills"]["items"]}
        digest = part("inventory").directory_hash
        self.assertEqual(found, {"x": digest(of_y), "z": digest(of_x)})

    def test_a_folders_name_another_listed_skill_has_is_only_counted(self):
        home = self.hermes.profile_home()
        self.add_skill(home, "work/taken", name="Schön eins")
        self.add_skill(home, "other", name="taken")  # its own name, listed whatever the order
        self.add_skill(home, "a/twice", name="Schön zwei")
        self.add_skill(home, "b/twice", name="Schön drei")
        self.add_skill(home, "media/video", name="video")  # Hermes' own, untouched
        shutil.copytree(home / "skills/media/video", self.hermes.install / "skills/media/video")
        self.add_skill(home, "own/video", name="Mein Video")
        for _ in range(2):  # the same one every time
            skills = self.build()["inventory"]["skills"]
            self.assertEqual(
                [(s["name"], s["category"]) for s in skills["items"]],
                [("taken", None), ("twice", "a")],
            )
            self.assertEqual(skills["unlisted_count"], 3)
            self.assertEqual(skills["bundled_names"], ["video"])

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
                ("0.22.5", True), ("0.23.1", True), ("0.23.2", False), ("1.0.6", False), ("1.0.8", False),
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


class Origins(Report):
    """What 0.3.0 says about where skills and plugins come from (ADR-0053)."""

    def install(self, home, path, manifest):
        directory = home / "plugins" / path
        directory.mkdir(parents=True)
        (directory / "plugin.yaml").write_text(manifest)

    def test_hermes_records_name_the_tiers_hermes_and_hub(self):
        home = self.hermes.profile_home()
        self.add_skill(home, "media/yuanbao")
        self.add_skill(home, "github-auth")
        self.add_skill(home, "docs/pdf-tools", name="pdf-tools")
        self.add_skill(home, "own-skill")
        (home / "skills/.bundled_manifest").write_text("yuanbao:abc\ngithub-auth:def\n")
        (home / "skills/.hub").mkdir()
        (home / "skills/.hub/lock.json").write_text(
            json.dumps({"installed": {"pdf": {"install_path": "docs/pdf-tools"}}})
        )
        tiers = {s["name"]: s["tier"] for s in self.build()["inventory"]["skills"]["items"]}
        self.assertEqual(
            tiers,
            {"yuanbao": "hermes", "github-auth": "hermes", "pdf-tools": "hub", "own-skill": "local"},
        )

    def test_damaged_records_cost_nothing_but_the_tier(self):
        home = self.hermes.profile_home()
        self.add_skill(home, "own-skill")
        (home / "skills/.bundled_manifest").write_bytes(b"\xff" * 100)
        (home / "skills/.hub").mkdir()
        (home / "skills/.hub/lock.json").write_text('{"installed": [1, 2]}')
        body = self.build()
        self.assertEqual(
            [(s["name"], s["tier"]) for s in body["inventory"]["skills"]["items"]],
            [("own-skill", "local")],
        )
        self.assertNotIn("inventory_partial", self.codes(body))

    def test_bundled_skills_are_named_as_well_as_counted(self):
        home = self.hermes.profile_home()
        for path in ("media/image", "media/video"):
            self.add_skill(home, path)
            shutil.copytree(home / "skills" / path, self.hermes.install / "skills" / path)
        skills = self.build()["inventory"]["skills"]
        self.assertEqual(skills["bundled_count"], 2)
        self.assertEqual(skills["bundled_names"], ["image", "video"])

    def test_a_memory_provider_plugin_is_enabled(self):
        """Brian's `brain`: Hermes switches it on by memory.provider, never plugins.enabled."""
        home = self.hermes.profile_home()
        self.install(home, "brain", "name: brain\nversion: 1.0.0\nkind: exclusive\n")
        self.configure({"memory": {"provider": "brain"}, "plugins": {"enabled": []}})
        plugins = {p["name"]: p["enabled"] for p in self.build()["inventory"]["plugins"]}
        self.assertEqual(plugins, {"brain": True})

    def test_a_shipped_memory_provider_is_listed_once(self):
        (self.hermes.install / "plugins/memory/honcho").mkdir(parents=True)
        self.configure({"memory": {"provider": "honcho"}})
        plugins = [(p["name"], p["enabled"], p["source"]) for p in self.build()["inventory"]["plugins"]]
        self.assertEqual(plugins, [("honcho", True, "bundled")])

    def test_langfuse_once_whatever_its_keys(self):
        """Hermes reads `observability/langfuse` as the `langfuse` plugin that left core."""
        cases = (
            (["langfuse", "observability/langfuse"], True),
            (["observability/langfuse"], True),  # 0.2.0 said off, and listed it twice
            (["langfuse"], True),
            ([], False),
        )
        for enabled, on in cases:
            with self.subTest(enabled=enabled):
                home = self.hermes.profile_home()
                shutil.rmtree(home / "plugins", ignore_errors=True)
                self.install(home, "langfuse", "name: langfuse\nversion: 0.4.0\n")
                self.configure({"plugins": {"enabled": enabled}})
                plugins = [(p["name"], p["enabled"]) for p in self.build()["inventory"]["plugins"]]
                self.assertEqual(plugins, [("langfuse", on)])

    def test_the_old_key_alone_without_the_plugin_is_one_unknown_row(self):
        self.configure({"plugins": {"enabled": ["observability/langfuse"]}})
        plugins = [(p["name"], p["enabled"], p["source"]) for p in self.build()["inventory"]["plugins"]]
        self.assertEqual(plugins, [("langfuse", True, "unknown")])

    def test_a_disabled_old_key_switches_the_plugin_off(self):
        home = self.hermes.profile_home()
        self.install(home, "langfuse", "name: langfuse\n")
        self.configure({"plugins": {"enabled": ["langfuse"], "disabled": ["observability/langfuse"]}})
        self.assertEqual(
            [(p["name"], p["enabled"]) for p in self.build()["inventory"]["plugins"]],
            [("langfuse", False)],
        )


class Profiles(Report):
    """Only live profiles count; the root profile names the ones that do not report
    (ADR-0052)."""

    def plugin_in(self, name):
        home = self.hermes.profile_home(name)
        directory = home / "plugins" / "agent-fleet"
        directory.mkdir(parents=True)
        (directory / "plugin.yaml").write_text("name: agent-fleet\nversion: 0.3.0\n")
        return home

    def test_only_live_profiles_count(self):
        self.hermes.profile_home("alpha")
        (self.hermes.root / "profiles/cache").mkdir(parents=True)  # no identity file
        self.hermes.profile_home("gone")
        (self.hermes.root / "profiles/.deleted").mkdir()
        (self.hermes.root / "profiles/.deleted/gone").write_text("deleted\n")
        body = self.build()
        self.assertEqual(body["deployment"]["profile_count"], 2)
        self.assertEqual(
            body["deployment"]["unobserved"], [{"name": "alpha", "reason": "plugin_missing"}]
        )

    def test_the_root_names_each_sibling_that_does_not_report_and_why(self):
        fleet = self.fleet()
        self.hermes.profile_home("no-plugin")
        self.plugin_in("not-enrolled")
        self.plugin_in("reporting")
        self.enrolled(fleet.url, "reporting")
        revoked = self.plugin_in("revoked-one")
        self.enrolled(fleet.url, "revoked-one")
        part("state").write_json(
            revoked / "plugin-data/agent-fleet/state.json", {"stopped": "revoked"}
        )
        self.hermes.profile_home("my_profile")
        body = self.build()
        self.assertEqual(
            body["deployment"]["unobserved"],
            [
                {"name": "my_profile", "reason": "name_unsupported"},
                {"name": "no-plugin", "reason": "plugin_missing"},
                {"name": "not-enrolled", "reason": "not_enrolled"},
                {"name": "revoked-one", "reason": "not_enrolled"},
            ],
        )
        self.assertNotIn("unobserved", self.build("reporting")["deployment"])

    def test_a_copied_enrolment_counts_as_not_enrolled(self):
        fleet = self.fleet()
        home = self.plugin_in("clone")
        state = part("state")
        (home / "plugin-data/agent-fleet").mkdir(parents=True)
        copied = state.Enrolment(fleet.url, "fleetobs_" + "t" * 43, INSTALL_ID, INSTALL_ID, "default")
        state.write_json(home / "plugin-data/agent-fleet/enrolment.json", copied.to_json())
        self.assertEqual(
            self.build()["deployment"]["unobserved"], [{"name": "clone", "reason": "not_enrolled"}]
        )

    def test_without_hermes_list_of_profiles_it_counts_as_0_2_0_did(self):
        self.hermes.profile_home("alpha")
        (self.hermes.root / "profiles/cache").mkdir(parents=True)
        import sys

        with mock.patch.object(sys.modules["hermes_constants"], "named_profile_is_live", None):
            body = self.build()
        self.assertEqual(body["deployment"]["profile_count"], 3)
        self.assertEqual(body["deployment"]["unobserved"], [])
        self.assertIn("inventory_partial", self.codes(body))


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
