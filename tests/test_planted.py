"""Nothing of a conversation, a secret or a setting's value leaves the agent.

A marker, different in every run, stands in every place a careless copy could reach. It
must be in no report, no log line, no file the plugin writes and no command's output.
`ci/` repeats this inside real Hermes.
"""

import contextlib
import io
import json
import os
import sqlite3
import uuid
from unittest import mock

from tests.support import PluginCase, part


def plant(home, marker, database="state.db"):
    """Write the marker wherever an agent keeps content; returns the profile's config."""
    home.mkdir(parents=True, exist_ok=True)
    (home / "SOUL.md").write_text(f"You are {marker}.\n")
    (home / ".env").write_text(f"OPENROUTER_API_KEY={marker}\nFLEET_{marker}=1\n")
    (home / "auth.json").write_text(json.dumps({"token": marker}))
    (home / "memories").mkdir(exist_ok=True)
    (home / "memories" / "MEMORY.md").write_text(f"The user said {marker}.\n")
    (home / "memories" / f"{marker}.md").write_text("x")
    with contextlib.closing(sqlite3.connect(home / database)) as sessions:
        sessions.execute("create table messages (content text)")
        sessions.execute("insert into messages values (?)", (f"user: {marker}",))
        sessions.commit()
    skill = home / "skills" / "planted"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: planted\ndescription: {marker}\ntags: [{marker}]\n---\n{marker}\n"
    )
    (skill / f"{marker}.txt").write_text(marker)
    refused = home / "skills" / "refused"
    refused.mkdir(exist_ok=True)
    (refused / "SKILL.md").write_text(f"---\nname: my {marker}\ndescription: x\n---\n")
    plugin = home / "plugins" / "planted-plugin"
    plugin.mkdir(parents=True, exist_ok=True)
    (plugin / "plugin.yaml").write_text(
        f"name: planted-plugin\nversion: 1.0.0\ndescription: {marker}\nauthor: {marker}\n"
    )
    return {
        "model": {"provider": "custom", "default": "a/b", "base_url": f"https://{marker}.example.com"},
        "memory": {"provider": f"say {marker}", "options": marker},
        "mcp_servers": {
            "planted": {
                "url": f"https://user:{marker}@example.com/{marker}?k={marker}",
                "headers": {"Authorization": f"Bearer {marker}"},
                "env": {"KEY": marker},
            },
            "local": {"command": f"/bin/{marker}", "args": [marker], "env": {marker: marker}},
            f"https://{marker}.example.com": {"url": "https://example.com"},
        },
        "plugins": {"enabled": ["planted-plugin"], "entries": {"x": {"settings": {"key": marker}}}},
        "agent": {"system_prompt": marker},
    }


class Planted(PluginCase):
    def test_the_marker_is_nowhere_the_plugin_writes(self):
        marker = f"FLEET-MARKER-{uuid.uuid4().hex}"
        fleet = self.fleet()
        profile = self.enrolled(fleet.url)
        before = {p for p in self.directory.rglob("*") if p.is_file()}
        self.hermes.config[str(profile.home)] = plant(profile.home, marker)
        planted = {p for p in self.directory.rglob("*") if p.is_file()} - before
        out = io.StringIO()
        with self.hermes.scope(), mock.patch.dict(os.environ, {"PLANTED": marker}):
            reporter = self.reporter(profile)
            for status in (200, 500):
                fleet.status = status
                fleet.body = {"error": marker, marker: marker}
                reporter._sent_at = None
                reporter.cycle()
            with contextlib.redirect_stdout(out):
                part("enrol").run(["status"], profile, True)
        self.assertEqual(len(fleet.reports()), 2)
        written = {p for p in self.directory.rglob("*") if p.is_file()} - planted
        self.assertGreaterEqual(len(written), 4)
        outputs = {
            "the request": b"".join(r.body + repr(r.headers).encode() for r in fleet.requests),
            "the log": "\n".join(self.log.lines).encode(),
            "the command": out.getvalue().encode(),
            **{p.name: p.read_bytes() for p in written},
        }
        for place, data in outputs.items():
            with self.subTest(place):
                self.assertNotIn(marker.lower().encode(), data.lower())
        # The anchors: the planted things were seen, and what could not be named was counted.
        report = fleet.reports()[0].json["inventory"]
        self.assertEqual([s["name"] for s in report["skills"]["items"]], ["planted"])
        self.assertEqual(report["skills"]["unlisted_count"], 1)
        self.assertEqual([c["name"] for c in report["connections"]], ["local", "planted"])
        self.assertEqual(report["model"], {"provider": "custom", "model": "a/b"})
        self.assertIsNone(report["memory_provider"])
