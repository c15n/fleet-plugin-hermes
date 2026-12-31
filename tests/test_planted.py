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


def planted_jobs(marker):
    """Cron jobs as Hermes keeps them, the marker in everything but their id and times."""
    base = {
        "prompt": f"Tell {marker} what {marker} said today and send it to the usual place",
        "skills": [marker],
        "schedule": {"kind": "cron", "expr": "0 9 * * *", "display": f"daily for {marker}"},
        "schedule_display": f"daily for {marker}",
        "deliver": f"telegram:{marker}",
        "origin": {"platform": "telegram", "chat_id": marker},
        "enabled": True,
        "state": "scheduled",
        "next_run_at": "2026-12-28T09:00:00+01:00",
        "last_run_at": "2026-12-25T09:00:00+01:00",
        "last_status": "error",
        "last_error": f"no route to {marker}",
        "last_delivery_error": f"chat {marker} not found",
        "last_failure": {"at": "2026-12-25T09:00:00+01:00", "detail": marker},
        "monitor_url": f"https://{marker}.example.com/",
        "workdir": f"/home/{marker}",
        "base_url": f"https://{marker}.example.com",
    }
    script = f"/opt/data/scripts/{marker}/report.py"
    return [
        {**base, "id": "named", "name": "Tägliche Übersicht"},
        {**base, "id": "after-the-prompt", "name": base["prompt"][:50].strip()},
        {**base, "id": "after-the-script", "name": script[:50], "prompt": "", "script": script},
        {**base, "id": "after-an-older-prompt", "name": f"{marker} and more words"[:50].ljust(50, "x")},
        {**base, "id": "odd", "name": "Odd", "state": marker, "last_status": f"error: {marker}",
         "last_run_at": marker, "schedule": {"kind": marker, "expr": marker}},
        {**base, "id": f"{marker} {marker}", "name": "Refused"},
        {**base, "id": "off", "name": "Off", "enabled": False, "state": "paused",
         "paused_at": "2026-12-25T09:00:00+01:00", "paused_reason": marker},
    ]  # fmt: skip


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
    # Its folder's name does not fit either, or the report would name that (ADR-0073).
    refused = home / "skills" / f"refused {marker}"
    refused.mkdir(exist_ok=True)
    (refused / "SKILL.md").write_text(f"---\nname: my {marker}\ndescription: x\n---\n")
    plugin = home / "plugins" / "planted-plugin"
    plugin.mkdir(parents=True, exist_ok=True)
    (plugin / "plugin.yaml").write_text(
        f"name: planted-plugin\nversion: 1.0.0\ndescription: {marker}\nauthor: {marker}\n"
    )
    (home / "cron").mkdir(exist_ok=True)
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": planted_jobs(marker)}))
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
            reporter = self.reporter(profile, share_jobs=True)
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
        schedules = fleet.reports()[0].json["schedules"]
        self.assertEqual(
            [(job["id"], job["name"]) for job in schedules["jobs"]],
            [
                ("named", "Tägliche Übersicht"),
                ("after-the-prompt", None),
                ("after-the-script", None),
                ("after-an-older-prompt", None),
                ("odd", "Odd"),
                ("off", "Off"),
            ],
        )
        self.assertEqual(schedules["unlisted_count"], 1)
        # What recurring jobs do is named by its hash alone, and stays in memory (ADR-0074).
        recurring = [job["id"] for job in schedules["jobs"] if "definition" in job]
        self.assertEqual(
            recurring, ["named", "after-the-prompt", "after-the-script", "after-an-older-prompt", "off"]
        )
        self.assertIn(marker, repr(reporter._jobs.texts))
        report = fleet.reports()[0].json["inventory"]
        self.assertEqual([s["name"] for s in report["skills"]["items"]], ["planted"])
        self.assertEqual(report["skills"]["unlisted_count"], 1)
        self.assertEqual([c["name"] for c in report["connections"]], ["local", "planted"])
        self.assertEqual(report["model"], {"provider": "custom", "model": "a/b"})
        self.assertIsNone(report["memory_provider"])
