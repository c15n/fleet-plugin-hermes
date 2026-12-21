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

from tests.support import PLUGIN, ROOT, VENDORED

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
NOT_PUBLISHED = {"v0.22.5": {"hermes_cli.version_info:hermes_user_agent"}}
# Imports a tested version does not have; the plugin asks for them and goes on without.
NOT_OFFERED = {"v0.22.5": {"hermes_cli.version_info:hermes_user_agent"}}
# What the plugin reads from a Hermes package itself, not from a module of it. No version
# publishes it, and Hermes' own validator does not see it.
HERMES_ATTRIBUTES = {"hermes_cli": {"__version__"}}
PLUGIN_FILES = {
    "__init__.py", "contract.py", "enrol.py", "host.py", "inventory.py", "lease.py",
    "plugin.yaml", "reporter.py", "siblings.py", "state.py", "transport.py",
}
# The one module that may start a process: Hermes' installer, from the one-shot command
# only (ADR-0052). Everything the reporter runs is listed in REPORTER_PATH.
PROCESS_MODULE = "siblings.py"
REPORTER_PATH = (
    "__init__.py", "contract.py", "host.py", "inventory.py", "lease.py", "reporter.py",
    "state.py", "transport.py",
)
# Reading the environment or Hermes' secrets, running anything, or building code.
FORBIDDEN_NAMES = {
    "environ", "environb", "getenv", "getenvb", "get_secret", "putenv", "expandvars",
    "eval", "exec", "compile", "__import__", "import_module", "system", "popen", "Popen",
}
FORBIDDEN_MODULES = {"subprocess", "ctypes", "pickle", "marshal", "multiprocessing", "sqlite3"}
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
        if name in FORBIDDEN_NAMES and not _is_regex_compile(node):
            found.append((node.lineno, f"name {name}"))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"\b(environb?|getenvb?|get_secret)\b", node.value):
                found.append((node.lineno, "name in a string"))
    return found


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

    def test_only_the_one_shot_module_starts_a_process_and_the_reporter_never_reaches_it(self):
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

    def test_the_planted_violation_is_found(self):
        """The rule above is a test, not a hope: a process started anywhere else is red."""
        with tempfile.TemporaryDirectory() as made:
            planted = Path(made) / "reporter.py"
            planted.write_text("import subprocess\n")
            self.assertEqual(violations(planted), [(1, "module subprocess")])
            allowed = Path(made) / PROCESS_MODULE
            allowed.write_text("import subprocess\n")
            self.assertEqual(violations(allowed), [])

    def test_the_list_holds_nothing_the_plugin_does_not_use(self):
        text = "\n".join(p.read_text("utf-8") for p in PLUGIN.rglob("*.py"))
        for module, names in HERMES_IMPORTS.items():
            for name in names:
                with self.subTest(f"{module}:{name}"):
                    self.assertRegex(text, rf"(import|hermes_constants\.)\s*[\w, ]*\b{name}\b")

    def test_every_hermes_import_is_in_each_tested_versions_published_api(self):
        tags = sorted(p for p in VENDORED.iterdir() if p.is_dir())
        self.assertEqual([p.name for p in tags], ["v0.22.5", "v0.23.3", "v1.0.6"])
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
