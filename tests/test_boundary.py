"""What the published plugin may contain (ADR-0003 rule 8, ADR-0050): the standard library,
and Hermes only through its published plugin API and only when called. No environment, no
secrets, no real host, no token.

Two exceptions, for Hermes' version alone (ADR-0051): `NOT_PUBLISHED` and
`HERMES_ATTRIBUTES` name them."""

import ast
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import PLUGIN, ROOT, VENDORED, part

# The one list of what the plugin takes from Hermes: module -> names.
HERMES_IMPORTS = {
    "agent.memory_provider": {"spawn_context_thread"},
    "hermes_cli.config": {"load_config_readonly"},
    "hermes_cli.version_info": {"hermes_user_agent"},
    "hermes_constants": {"get_hermes_home", "get_bundled_skills_dir", "named_profile_is_live"},
    "plugins.plugin_storage": {"plugin_data_dir"},
    "tools.skills_tool": {"find_all_skills", "skill_search_dirs"},
}
# Imports a tested version does not list as published: allowed there, and only those.
NOT_PUBLISHED = {"v0.22.7": {"hermes_cli.version_info:hermes_user_agent"}}
# Imports a tested version does not have; the plugin asks for them and goes on without.
NOT_OFFERED = {}
# What the plugin reads from a Hermes package itself, not from a module of it. No version
# publishes it, and Hermes' own validator does not see it.
HERMES_ATTRIBUTES = {"hermes_cli": {"__version__"}}
PLUGIN_FILES = {
    "__init__.py", "chat_ids.py", "contract.py", "enrol.py", "host.py", "inventory.py", "job_scripts.py",
    "jobs.py", "lease.py", "mirror.py", "plugin.yaml", "reporter.py", "schedules.py", "secret_patterns.py", "siblings.py",
    "skills.py", "state.py", "transport.py", "updater.py", "uploads.py",
}
# The one module that may start a process: Hermes' installer, from the one-shot command
# (ADR-0052) and from the updater (ADR-0060). What the reporter runs without an update is listed
# in REPORTER_PATH: none of it may name that module.
PROCESS_MODULE = "siblings.py"
REPORTER_PATH = (
    "__init__.py", "chat_ids.py", "contract.py", "host.py", "inventory.py", "job_scripts.py", "jobs.py",
    "lease.py", "reporter.py",
    "schedules.py", "secret_patterns.py", "skills.py", "state.py", "transport.py", "uploads.py",
)
# One update from start to end (ADR-0060). Only the reporter imports it, and only its `_update`
# uses it, with what `update_offer` read from a 200 (`ways_to_the_updater`).
UPDATER_MODULE = "updater.py"
REPORTER_MODULE = "reporter.py"
UPDATER_IMPORTS = {
    "os", "time", ".__version__", ".contract", ".lease", ".mirror", ".siblings", ".state",
}
# The plugin's own check of the public mirror (ADR-0060): only the updater imports it, and it
# can do nothing but ask: these are all its imports — no file, no process, no log.
MIRROR_MODULE = "mirror.py"
MIRROR_IMPORTS = {
    "http.client", "re", "ssl", ".__version__", ".contract", ".transport",
}
# Reading the environment or Hermes' secrets, running anything, or building code.
FORBIDDEN_NAMES = {
    "environ", "environb", "getenv", "getenvb", "get_secret", "putenv", "expandvars",
    "eval", "exec", "compile", "__import__", "import_module", "system", "popen", "Popen",
}
FORBIDDEN_MODULES = {"subprocess", "ctypes", "pickle", "marshal", "multiprocessing", "sqlite3"}
# What makes a skill's files ready for Fleet (ADR-0073): only the reporter imports it, and it takes files
# only from the walk that makes their hash.
SKILLS_MODULE = "skills.py"
SKILLS_IMPORTS = {"base64", "hashlib", ".contract", ".inventory", ".secret_patterns"}
# What cron jobs do and why they failed (ADR-0074). These two hold the texts and the scripts, and by
# their imports can neither send nor write nor log them.
JOBS_IMPORTS = {
    "jobs.py": {
        "datetime", "hashlib", "json", "json.decoder", "re", "urllib.parse",
        ".chat_ids", ".contract", ".job_scripts", ".schedules", ".secret_patterns",
    },
    "job_scripts.py": {"os", "stat"},
}
# Who sends both: only the reporter imports it, and only its `_send_asked` lets it send, with what a 200
# to the report just sent asked for (`ways_to_the_uploads`). It cannot make any content itself: it
# knows neither module above, nor any way to a file.
UPLOADS_MODULE = "uploads.py"
UPLOADS_IMPORTS = {"json", "logging", "time", ".PLUGIN_NAME", ".contract", ".transport"}
EXCLUSIVE_KINDS = (
    "MemoryProvider", "register_memory_provider", "CronScheduler", "register_cron_scheduler",
    "ComputerUseProvider", "register_computer_use_provider", "ProviderProfile",
)


def violations(path):
    """What a source file does that the boundary forbids, as `(line, what)`."""
    starts_processes = path.name == PROCESS_MODULE
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    top_level = {id(node) for node in ast.walk(tree)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            top_level -= {id(inner) for inner in ast.walk(node)}
    found = []
    read = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.attr in HERMES_ATTRIBUTES.get(node.value.id, ())
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in HERMES_ATTRIBUTES and id(node) not in read:
            found.append((node.lineno, f"another use of {node.id}"))
        modules = []
        if isinstance(node, ast.Import):
            modules = [(alias.name, None) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            modules = [(node.module, alias.name) for alias in node.names]
        for module, name in modules:
            if module.split(".")[0] in sys.stdlib_module_names:
                if module.split(".")[0] in FORBIDDEN_MODULES and not (
                    starts_processes and module == "subprocess"
                ):
                    found.append((node.lineno, f"module {module}"))
            elif module not in HERMES_IMPORTS or (
                name is not None and name not in HERMES_IMPORTS[module]
            ):
                found.append((node.lineno, f"import {module}:{name}"))
            elif id(node) in top_level:
                found.append((node.lineno, f"hermes at module level {module}"))
        name = None
        if isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Name):
            name = node.id
        # `subprocess.run` ends only the child on a timeout, not what the child started.
        starts = starts_processes and ast.unparse(node) == "subprocess.Popen"
        if name in FORBIDDEN_NAMES and not _is_regex_compile(node) and not starts:
            found.append((node.lineno, f"name {name}"))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"\b(environb?|getenvb?|get_secret)\b", node.value):
                found.append((node.lineno, "name in a string"))
    return found


def imported(path):
    """Every module a source file imports, at any depth; the plugin's own as `.name`."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level:
            names = [node.module] if node.module else [alias.name for alias in node.names]
            found |= {f".{name}" for name in names}
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module)
    return found


def late_imports(path):
    """The lines where a function of the file imports a module of the plugin."""
    return [
        inner.lineno
        for node in ast.walk(ast.parse(path.read_text("utf-8"), filename=str(path)))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for inner in ast.walk(node)
        if isinstance(inner, ast.ImportFrom) and inner.level
    ]


def importers(directory, module):
    """The files below `directory` that import the plugin's `module`, or name it at all."""
    name = module.removesuffix(".py")
    return {
        path.name
        for path in directory.rglob("*.py")
        if path.name != module
        and (
            f".{name}" in imported(path)
            or re.search(rf"\b{name}\s*\.\s*(check|Updater)\b", path.read_text("utf-8"))
        )
    }


def ways_to_the_updater(path):
    """Every way in the reporter's source to the updater but the one ADR-0060 allows, as
    `(line, what)`: `_held_cycle` passes `_report`'s offer to `_update`, when there is one; that offer
    is `update_offer` of the answer, below the test for a 200; `_update` runs the updater once."""
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    inside = {}
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef):
            for node in ast.walk(function):
                inside[id(node)] = function.name  # the innermost: ast.walk goes outside in
    found, seen = [], []

    def expect(node, what, where, allowed):
        seen.append(what)
        if not (inside.get(id(node)) == where and allowed):
            found.append((node.lineno, what))

    guards = {
        id(statement): ast.unparse(node.test)
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        for statement in node.body
    }
    for node in ast.walk(tree):
        text = ast.unparse(node) if isinstance(node, (ast.stmt, ast.expr)) else ""
        if isinstance(node, ast.Name) and node.id == "updater":
            if inside.get(id(node)) != "_update":
                found.append((node.lineno, "updater"))
        elif isinstance(node, ast.Call) and text.startswith("updater."):
            if text.endswith(".run(*offer)"):
                wanted = (
                    "updater.Updater(self._profile, self.hand_over, self._may_update).run(*offer)"
                )
                expect(node, "run", "_update", text == wanted)
        elif isinstance(node, ast.Attribute) and node.attr == "_update":
            seen.append("_update")
        elif isinstance(node, ast.Expr) and text == "self._update(offer)":
            expect(node, "call", "_held_cycle", guards.get(id(node)) == "offer is not None")
        elif isinstance(node, ast.Assign) and "offer" in map(ast.unparse, node.targets):
            values = {"_held_cycle": "self._report(", "_report": "update_offer(answer.body)"}
            start = values.get(inside.get(id(node)))
            right = start is not None and ast.unparse(node.value).startswith(start)
            if right and start.startswith("update_offer"):
                right = guards.get(id(node)) == "answer.status == 200 and answer.body is not None"
            expect(node, "offer", inside.get(id(node)), right)
        elif isinstance(node, ast.Return) and inside.get(id(node)) == "_report":
            if text not in ("return None", "return offer"):
                found.append((node.lineno, text))
    if sorted(seen) != ["_update", "call", "offer", "offer", "run"]:
        found.append((0, f"not one of each: {sorted(seen)}"))
    return found


def ways_to_the_uploads(path):
    """What the reporter's source does with a skill's files and a cron job's texts but the one way
    ADR-0073 and ADR-0074 allow, as a list of what is missing or too much."""
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    nothing = "self._jobs_wanted, self._skills_wanted, self._places = [], [], {}"
    allowed = {
        "__init__": {
            "self._job_sender = uploads.Sender(uploads.JOB, self._may_send_jobs, stopped, backoff_seconds)",
            "self._skill_sender = uploads.Sender("
            "uploads.SKILL, self._may_send_skills, stopped, backoff_seconds)",
            nothing,
            "self._jobs = jobs.Contents()",
        },
        "cycle": {"self._jobs.forget()"},
        "_held_cycle": {"self._send_asked(directory, enrolment)"},
        "_send_asked": {
            "began, end = time.monotonic(), uploads.round_end()",
            "answer = self._job_sender.send("
            "enrolment, self._jobs_wanted, self._jobs.content, USER_AGENT, end)",
            "answer = self._skill_sender.send("
            "enrolment, self._skills_wanted, self._skill_content, USER_AGENT, end)",
            nothing,
        },
        "_skill_content": {"return skills.content(self._places.get(digest), digest)"},
        "_recall": {
            "self._job_sender.forget()", "self._skill_sender.forget()", "self._jobs.forget()",
        },
        "_token_refused": {"self._jobs.forget()"},
        "_report": {
            nothing,
            "contents = self._jobs if self._share_jobs() else None",
            "self._jobs.forget()",
            "self._skills_wanted = uploads.wanted(answer.body, uploads.SKILL)",
            "self._places = skills.offered(body, places)",
            "self._jobs_wanted = uploads.wanted(answer.body, uploads.JOB)",
        },
    }  # fmt: skip
    # As this Python writes them: versions differ in the brackets of a tuple.
    allowed = {
        name: {ast.unparse(ast.parse(text)) for text in texts}
        if name != "_skill_content" else texts
        for name, texts in allowed.items()
    }  # fmt: skip
    after_a_200 = "answer.status == 200 and answer.body is not None"
    names = re.compile(
        r"\b(?:skills|uploads|jobs)\.|_sender\b|self\._(?:jobs|jobs_wanted|skills_wanted|places)\b"
        r"|_send_asked\(|_skill_content\b"
    )
    found, seen = [], set()
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        guarded = {
            id(inner)
            for node in ast.walk(function)
            if isinstance(node, ast.If) and ast.unparse(node.test) == after_a_200
            for statement in node.body
            for inner in ast.walk(statement)
        }
        for node in ast.walk(function):
            if not isinstance(node, (ast.Assign, ast.Expr, ast.Return, ast.AugAssign)):
                continue
            text = ast.unparse(node)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                continue  # a docstring
            if not names.search(text):
                continue
            if text not in allowed.get(function.name, ()):
                found.append((node.lineno, text))
            elif re.search(r"= (skills|uploads)\.", text) and function.name == "_report" and (
                id(node) not in guarded
            ):
                found.append((node.lineno, f"not after a 200: {text}"))
            seen.add((function.name, text))
    wanted = {(name, text) for name, texts in allowed.items() for text in texts}
    return found + sorted(wanted - seen)


def published_api(tag):
    """The plugin API a Hermes version publishes: its `plugin_api.json`, or before 0.23.1 the
    list its validator carries (`_PUBLIC`)."""
    listing = tag / "plugin_api.json"
    if listing.exists():
        groups = json.loads(listing.read_text("utf-8"))["groups"]
        return {entry for group in groups for entry in group["entries"]}
    body = ast.parse((tag / "plugin_validate_private_imports.py").read_text("utf-8")).body
    (value,) = [
        node.value
        for node in body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "_PUBLIC"
    ]
    return ast.literal_eval(value.args[0])  # frozenset({...})


def _is_regex_compile(node):
    return isinstance(node, ast.Attribute) and ast.unparse(node) == "re.compile"


class Imports(unittest.TestCase):
    def test_the_plugin_stays_inside(self):
        sources = sorted(PLUGIN.rglob("*.py"))
        self.assertGreater(len(sources), 5)
        for path in sources:
            with self.subTest(path.name):
                self.assertEqual(violations(path), [])

    def test_only_the_one_module_starts_a_process_and_the_reporter_never_names_it(self):
        for path in sorted(PLUGIN.rglob("*.py")):
            text = path.read_text("utf-8")
            with self.subTest(path.name):
                if path.name != PROCESS_MODULE:
                    self.assertNotRegex(text, r"\bsubprocess\b")
                if path.name in REPORTER_PATH:
                    self.assertNotRegex(text, r"\bsiblings\b")
        # enrol.py imports it inside the command's function, never when it is loaded
        tree = ast.parse((PLUGIN / "enrol.py").read_text("utf-8"))
        top = [
            node
            for node in tree.body
            if isinstance(node, (ast.Import, ast.ImportFrom))
            and any(alias.name == "siblings" for alias in node.names)
        ]
        self.assertEqual(top, [])
        # siblings.py runs no shell, closes the child's input and gives it a fixed environment
        text = (PLUGIN / PROCESS_MODULE).read_text("utf-8")
        self.assertNotIn("shell=True", text)
        self.assertIn("stdin=subprocess.DEVNULL", text)
        self.assertIn("env=child_environment(", text)
        self.assertIn("start_new_session=True", text)
        self.assertEqual(len(re.findall(r"subprocess\.(Popen|run|call|check_\w+)\(", text)), 1)

    def test_a_valid_update_is_the_reporters_only_way_to_the_updater(self):
        self.assertEqual(importers(PLUGIN, UPDATER_MODULE), {REPORTER_MODULE})
        self.assertEqual(ways_to_the_updater(PLUGIN / REPORTER_MODULE), [])

    def test_every_other_way_from_the_reporter_to_the_updater_is_found(self):
        text = (PLUGIN / REPORTER_MODULE).read_text("utf-8")
        offer = "            offer = update_offer(answer.body)\n"
        call = "                self._update(offer)\n"
        for old, new in (
            (offer, "            offer = answer.body['next'].values()\n"),
            (offer, offer + "            offer = ('0.4.1', 'main')\n"),
            (call, call + "            self._update(('0.4.1', 'main'))\n"),
            ("            if offer is not None:\n", "            if True:\n"),
            ("answer.status == 200 and answer.body is not None", "answer.body is not None"),
            ("                return\n            while True:", "                updater.Updater(1, 2).run(3, 4)\n            while True:"),
            (".run(*offer)", ".run('0.4.1', 'main')"),
            ("            return offer\n", "            return answer.body\n"),
        ):
            with self.subTest(new.strip()), tempfile.TemporaryDirectory() as made:
                self.assertEqual(text.count(old), 1, old)
                planted = Path(made) / REPORTER_MODULE
                planted.write_text(text.replace(old, new))
                self.assertNotEqual(ways_to_the_updater(planted), [])

    def test_a_200_is_the_only_way_to_what_fleet_asks_for(self):
        for module, allowed in ((SKILLS_MODULE, SKILLS_IMPORTS), (UPLOADS_MODULE, UPLOADS_IMPORTS)):
            self.assertEqual(imported(PLUGIN / module), allowed)
            users = {p.name for p in PLUGIN.rglob("*.py") if f".{module[:-3]}" in imported(p)}
            self.assertEqual(users, {REPORTER_MODULE})
            text = (PLUGIN / module).read_text("utf-8")
            self.assertNotRegex(text, r"\b(open|read_bytes|read_text|scandir|walk)\(")
        self.assertEqual(ways_to_the_uploads(PLUGIN / REPORTER_MODULE), [])
        self.assertEqual((PLUGIN / SKILLS_MODULE).read_text("utf-8").count("inventory.visible_files("), 1)
        text = (PLUGIN / UPLOADS_MODULE).read_text("utf-8")
        self.assertEqual(text.count("transport.post("), 1)
        # Directly before it: the settings as they are now, and whether Hermes still runs this copy.
        self.assertRegex(
            text,
            r"if self\._stopped\(\) or not self\._allowed\(\):\n +return None\n +try:\n"
            r" +answer = transport\.post\(",
        )
        # Nobody else names the addresses the contents go to.
        for address in ("SKILL_CONTENTS_PATH", "JOB_CONTENTS_PATH"):
            named = {p.name for p in PLUGIN.rglob("*.py") if address in p.read_text("utf-8")}
            self.assertEqual(named, {UPLOADS_MODULE, "transport.py"})

    def test_every_other_way_from_the_reporter_to_an_upload_is_found(self):
        text = (PLUGIN / REPORTER_MODULE).read_text("utf-8")
        for old, new in (
            ("uploads.wanted(answer.body, uploads.SKILL)", "list(places)"),
            ("uploads.wanted(answer.body, uploads.JOB)", "list(self._jobs.texts)"),
            ("skills.offered(body, places)", "places"),
            ("enrolment, self._skills_wanted, self._skill_content,",
             "enrolment, list(self._places), self._skill_content,"),
            ("enrolment, self._jobs_wanted, self._jobs.content,",
             "enrolment, list(self._jobs.texts), self._jobs.content,"),
            ("self._jobs if self._share_jobs() else None", "self._jobs"),
            ("answer.status == 200 and answer.body is not None", "answer.body is not None"),
            ("self._skill_sender.forget()", "self._skill_sender.send(enrolment, [], None, USER_AGENT, 0)"),
            ("self._job_sender.forget()", "self._job_sender.send(enrolment, [], None, USER_AGENT, 0)"),
        ):
            with self.subTest(new), tempfile.TemporaryDirectory() as made:
                self.assertEqual(text.count(old), 1, old)
                planted = Path(made) / REPORTER_MODULE
                planted.write_text(text.replace(old, new))
                self.assertNotEqual(ways_to_the_uploads(planted), [])

    def test_what_cron_jobs_do_has_one_way_out(self):
        for name, allowed in JOBS_IMPORTS.items():
            self.assertEqual(imported(PLUGIN / name), allowed)
            text = (PLUGIN / name).read_text("utf-8")
            self.assertNotRegex(text, r"\bprint\(|\.write\w*\(|\blogg(er|ing)\b|O_(WRONLY|RDWR|CREAT)")
        users = {p.name for p in PLUGIN.rglob("*.py") if ".job_scripts" in imported(p)}
        self.assertEqual(users, {"jobs.py"})
        users = {p.name for p in PLUGIN.rglob("*.py") if ".jobs" in imported(p)}
        self.assertEqual(users, {REPORTER_MODULE})
        for path in PLUGIN.rglob("*.py"):
            text = path.read_text("utf-8")
            with self.subTest(path.name):
                if path.name != "jobs.py":
                    self.assertNotRegex(text, r"\.texts\b")
                # Fleet asks whoever names it: a report does so only while it holds the texts.
                self.assertEqual(len(re.findall(r"[\"']job_contents[\"']", text)), path.name == "contract.py")
                self.assertEqual("JOB_CONTENTS)" in text, path.name == "inventory.py")
        self.assertIn(
            "    if contents is not None:\n        notes.capabilities.add(contract.JOB_CONTENTS)\n",
            (PLUGIN / "inventory.py").read_text("utf-8"),
        )

    def test_only_the_updater_reaches_the_mirror_check_and_the_installer(self):
        self.assertEqual(imported(PLUGIN / UPDATER_MODULE), UPDATER_IMPORTS)
        self.assertEqual(importers(PLUGIN, MIRROR_MODULE), {UPDATER_MODULE})
        self.assertEqual(imported(PLUGIN / MIRROR_MODULE), MIRROR_IMPORTS)
        text = (PLUGIN / MIRROR_MODULE).read_text("utf-8")
        self.assertNotRegex(text, r"\b(open|print|logger|logging)\b")
        for path in PLUGIN.rglob("*.py"):  # who may start the installer at all
            self.assertEqual(
                ".siblings" in imported(path), path.name in ("enrol.py", UPDATER_MODULE), path.name
            )

    def test_an_update_installs_only_from_the_address_the_check_asks(self):
        mirror, siblings = part("mirror"), part("siblings")
        repository = f"https://{mirror.HOST}{mirror.PATH.partition('/info/refs?')[0]}"
        self.assertEqual(siblings.MIRROR_INSTALL, f"{repository}#agent-fleet")
        self.assertIsNotNone(siblings.MIRROR_SOURCE.fullmatch(siblings.MIRROR_INSTALL))
        text = (PLUGIN / UPDATER_MODULE).read_text("utf-8")
        (call,) = re.findall(r"siblings\.install\(.*\)", text)
        self.assertEqual(call, "siblings.install(self._root, name, siblings.MIRROR_INSTALL, commit, True)")

    def test_what_an_update_runs_on_is_loaded_before_it_begins(self):
        """An import inside a function would bring the new version's module into the old code:
        the reporter's too, whose thread the updater runs in."""
        reached, waiting = set(), [REPORTER_MODULE]
        while waiting:
            name = waiting.pop()
            if name in reached or not (PLUGIN / name).exists():
                continue
            reached.add(name)
            waiting += [f"{m[1:]}.py" for m in imported(PLUGIN / name) if m.startswith(".")]
            self.assertEqual(late_imports(PLUGIN / name), [], name)
        self.assertLessEqual({"updater.py", "siblings.py", "inventory.py", "mirror.py"}, reached)
        with tempfile.TemporaryDirectory() as made:
            planted = Path(made) / "updater.py"
            planted.write_text("from . import a\ndef f():\n    from . import state\n")
            self.assertEqual(late_imports(planted), [3])

    def test_a_planted_import_of_the_mirror_check_or_the_updater_is_found(self):
        ways = (
            "from . import {0}\n", "from . import state, {0} as m\n",
            "from .{0} import x\n", "def f():\n    from . import {0}\n",
        )
        named = (
            (MIRROR_MODULE, "def f(package):\n    package.mirror.check('0.4.0', '')\n"),
            (UPDATER_MODULE, "def f(package):\n    package.updater.Updater(1, 2)\n"),
        )
        for module, use in named:
            for source in [way.format(module.removesuffix(".py")) for way in ways] + [use]:
                with self.subTest(source), tempfile.TemporaryDirectory() as made:
                    (Path(made) / "reporter.py").write_text(source)
                    self.assertEqual(importers(Path(made), module), {"reporter.py"})

    def test_the_planted_violation_is_found(self):
        """The rule above is a test, not a hope: a process started anywhere else is red."""
        with tempfile.TemporaryDirectory() as made:
            planted = Path(made) / "reporter.py"
            planted.write_text("import subprocess\n")
            self.assertEqual(violations(planted), [(1, "module subprocess")])
            allowed = Path(made) / PROCESS_MODULE
            allowed.write_text("import subprocess\nsubprocess.Popen\n")
            self.assertEqual(violations(allowed), [])
            planted.write_text("def f(s):\n    s.Popen\n")
            self.assertEqual(violations(planted), [(2, "name Popen")])

    def test_the_list_holds_nothing_the_plugin_does_not_use(self):
        text = "\n".join(p.read_text("utf-8") for p in PLUGIN.rglob("*.py"))
        for module, names in HERMES_IMPORTS.items():
            for name in names:
                with self.subTest(f"{module}:{name}"):
                    self.assertRegex(text, rf"(import|hermes_constants\.)\s*[\w, ]*\b{name}\b")

    def test_every_hermes_import_is_in_each_tested_versions_published_api(self):
        tags = sorted(p for p in VENDORED.iterdir() if p.is_dir())
        self.assertEqual([p.name for p in tags], ["v0.22.7", "v0.23.3", "v1.0.8"])
        for tag in tags:
            published = published_api(tag)
            private = {
                f"{module}:{name}"
                for module, names in HERMES_IMPORTS.items()
                for name in names
                if module not in published and f"{module}:{name}" not in published
            }
            with self.subTest(tag.name):
                self.assertEqual(private, NOT_PUBLISHED.get(tag.name, set()))

    def test_the_checker_sees_each_kind_of_violation(self):
        samples = {
            "import yaml\n": "import yaml:None",
            "def f():\n    import requests\n": "import requests:None",
            "from hermes_constants import get_hermes_home\n": "hermes at module level hermes_constants",
            "def f():\n    from hermes_cli.config import save_config\n": "import hermes_cli.config:save_config",
            "def f():\n    from agent.secret_scope import get_secret\n": "import agent.secret_scope:get_secret",
            "import os\nos.environ['X']\n": "name environ",
            "import os\nos.getenv('X')\n": "name getenv",
            "import os\ngetattr(os, 'environ')\n": "name in a string",
            "import subprocess\n": "module subprocess",
            "def f():\n    import hermes_cli.config\n    hermes_cli.__file__\n": "another use of hermes_cli",
            "def f():\n    import hermes_cli.config\n    vars(hermes_cli)\n": "another use of hermes_cli",
            "def f():\n    from hermes_cli import __version__\n": "import hermes_cli:__version__",
            "eval('1')\n": "name eval",
            "import importlib\nimportlib.import_module('x')\n": "name import_module",
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.py"
            for source, expected in samples.items():
                with self.subTest(expected):
                    path.write_text(source)
                    self.assertIn(expected, [what for _line, what in violations(path)])


class Tree(unittest.TestCase):
    def test_the_plugin_holds_exactly_its_files(self):
        found = {p.name for p in PLUGIN.iterdir() if p.name != "__pycache__"}
        self.assertEqual(found - {"TREE.sha256"}, PLUGIN_FILES)  # the list comes with a release

    def test_no_marker_of_an_exclusive_plugin_kind(self):
        """Hermes reads these words in the source and would load the plugin as another kind."""
        for path in PLUGIN.rglob("*.py"):
            for word in EXCLUSIVE_KINDS:
                with self.subTest(path=path.name, word=word):
                    self.assertNotIn(word, path.read_text("utf-8"))


HOST = re.compile(
    r"\b((?:[a-z0-9-]+\.)+(?:com|org|net|de|io|dev|app|ai|eu|cloud|co|me|so|xyz|tech|sh))\b",
    re.IGNORECASE,
)
URL_HOST = re.compile(r"\b[a-z][a-z0-9+.-]*://([^/\s:\"'<>`)\\,?#]+)", re.IGNORECASE)
PLACEHOLDER = re.compile(r"(^|[.@])(example\.(com|org|net)|github\.com)$|^(127\.0\.0\.1|localhost)$")
ADDRESS = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
SECRET_SHAPES = [
    re.compile(r"\bfleet(obs|enrol|agent)?_[A-Za-z0-9_-]{43}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
    re.compile(r"\b(ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def published_texts():
    """Everything the public repository will hold of ours; Hermes' own files are Hermes'."""
    for path in sorted([*PLUGIN.rglob("*"), *(ROOT / "tests").rglob("*"), *ROOT.glob("*")]):
        relative = path.relative_to(ROOT)
        if path.is_file() and "__pycache__" not in relative.parts and "hermes" not in relative.parts:
            yield relative.as_posix(), path.read_text("utf-8")


def foreign(text):
    hosts = [h for h in URL_HOST.findall(text) if "{" not in h and "." in h]
    found = [h for h in HOST.findall(text) + hosts if not PLACEHOLDER.search(h)]
    return found + [a for a in ADDRESS.findall(text) if a != "127.0.0.1"]


class Published(unittest.TestCase):
    def test_no_real_host_and_no_address(self):
        texts = dict(published_texts())
        self.assertIn("agent-fleet/enrol.py", texts)
        self.assertIn("README.md", texts)
        for name, text in texts.items():
            with self.subTest(name):
                self.assertEqual(foreign(text), [])

    def test_nothing_shaped_like_a_credential(self):
        for name, text in published_texts():
            for shape in SECRET_SHAPES:
                with self.subTest(name=name, shape=shape.pattern):
                    self.assertIsNone(shape.search(text))

    def test_the_checks_would_see_one(self):
        self.assertTrue(foreign("see https://" + "fleet.acme.example" + "/x"))
        self.assertTrue(foreign("at 10.0" + ".0.7"))
        samples = (
            "fleetobs_" + "a" * 43, "Bearer " + "A" * 30, "ghp_" + "b" * 30, "sk-" + "c" * 30,
            "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
        )
        for shape, sample in zip(SECRET_SHAPES, samples):
            self.assertIsNotNone(shape.search(sample), shape.pattern)


if __name__ == "__main__":
    unittest.main()
