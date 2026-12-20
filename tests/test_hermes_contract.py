"""The plugin against each tested Hermes version, read from that version's own files
(`tests/hermes/`): every function it calls exists there and takes what the plugin passes.
`ci/` checks the same on the running images."""

import ast
import hashlib
import re
import unittest

from tests.support import PLUGIN, VENDORED, part
from tests.test_boundary import HERMES_IMPORTS, NOT_OFFERED

# SHA-256 of every file, as `shasum -a 256` prints it.
PINS = {
    "v0.22.5": """
821556e6336796450ab852d375117b48a4887e71d255794fd6318d99982a5ab6  LICENSE
870ad9935a62968636d6a14d160c0269dfbefd8091ab3cb71be78b30bef6360f  hermes_constants.py
ac81dcf489c698891f0edebfe26845a75c50d2bde77ec3be8d7938a85c79f1fc  memory_provider.py
6a4ab05b8621ec1cd66a5abbe30fa32ed5bddddea95903036da01f0af1af94ce  package_init.py
97a396933dab9e8f3a2d3bf1d437881c5d2677cd2c0e993f05c681d489a7c758  plugin_storage.py
0ab7e1a646086f4bc6625141b7aafea28767d61d47cf71ccfc20ce6d03077ad9  plugin_validate_private_imports.py
a1ae6586cb5d968cb1fb6a499960c6a75e078f355ef328b5c906f73ec64aff20  plugins.py
f75e1047efba2640daefa2f03b897db12ac74890792621151ed9fbfd974176b8  skills_tool.py
2a422bbd2b32691d871b4fe550cd687be0bbb49989a76fedda8c00432d4944a9  version_info.py
""",
    "v0.23.3": """
821556e6336796450ab852d375117b48a4887e71d255794fd6318d99982a5ab6  LICENSE
310bc95c63a9d2263e4a115232fc39d436be6c1ff9db0a6a2c67e6c926024517  hermes_constants.py
46f7073c312fcfdbc9538bdc280b7b180410755a7b0de896d7c2f83410850f05  memory_provider.py
84ec30d1281754a1a1e6fbe1897d08d080c23cb3e625306613498735e680dc4e  plugin_api.json
97a396933dab9e8f3a2d3bf1d437881c5d2677cd2c0e993f05c681d489a7c758  plugin_storage.py
2984a4def458cb1ac4b6f6406861f4dd905a00e4bb11000f3383ffca9136c25f  plugins_context.py
492d1cc49f0f3e982aed98c8538d455988c06b376fb4560f473f6c1f602c3154  skills_tool.py
0dfc8448704eaaf4843db5f907bc1fb7db7aa83194d72ce03d74f4a456822f76  version_info.py
""",
    "v1.0.6": """
15557f5853f3906298ffc1da1b977def39b65bd7f7c63d6cc3d5161ea5c505e3  LICENSE
6b40952176fdd1c1651f7a4564d02fb0325bb1236e988fe2dfd88a7baa7ea494  hermes_constants.py
f4b6dbc73668f0740d134ed461c82e86f4e316828df3a3f9e6a5ca4483223059  hermes_scope.py
effce67f2350385c96f6a6cd301bc78b778900ee5b716d688bbad9d6cd5465e5  memory_provider.py
b8d68e6381734e0a8f6aae07c0400a0a49c74d6044aed78bf874eb40051c755f  plugin_api.json
beba10c0610c1bc98f4ab69c55393a44a2e317ad97f99dae5fef7d59d009c1af  plugin_storage.py
f9bccf3345d2c83f8e995f7b1816edb1068b4d1df55a5b1ff56419847f91dbdc  plugins_context.py
0ea5d3c709b4e8baf0f49bc8370ee8bd7fd145c47e443771e3125cefcdeb115f  skills_tool.py
cf9153bf1b94a761640fd20eef6050afec78c1aa5efe0453a47537adc386e816  version_info.py
""",
}
FILES = {
    "agent.memory_provider": "memory_provider.py",
    "hermes_cli.version_info": "version_info.py",
    "hermes_constants": "hermes_constants.py",
    "plugins.plugin_storage": "plugin_storage.py",
    "tools.skills_tool": "skills_tool.py",
}
# hermes_cli.config is 180 kB of mostly unrelated code and not kept here; `ci/` checks
# load_config_readonly on the running images.
NOT_KEPT = {"hermes_cli.config"}


# Where `ctx`'s class lies: a file of its own since 0.23.
CONTEXT_FILES = ("plugins_context.py", "plugins.py")


def functions(path, class_name=None):
    body = ast.parse(path.read_text("utf-8")).body
    if class_name is not None:
        (found,) = [n for n in body if isinstance(n, ast.ClassDef) and n.name == class_name]
        body = found.body
    return {n.name: n for n in body if isinstance(n, ast.FunctionDef)}


def accepts(function, positional, keywords, method=False):
    """Whether a call with that many positional and those keyword arguments binds."""
    arguments = function.args
    names = [a.arg for a in arguments.posonlyargs + arguments.args][1 if method else 0 :]
    if positional > len(names) and arguments.vararg is None:
        return False
    only = [a.arg for a in arguments.kwonlyargs]
    if arguments.kwarg is None and not set(keywords) <= set(names[positional:]) | set(only):
        return False
    required = names[: len(names) - len(arguments.defaults)] if arguments.defaults else names
    needed = set(required[positional:]) | {
        name for name, default in zip(only, arguments.kw_defaults) if default is None
    }
    return needed <= set(keywords)


class HermesContract(unittest.TestCase):
    def each(self):
        for tag in PINS:
            with self.subTest(tag):
                yield VENDORED / tag

    def test_the_files_are_the_tested_versions_unchanged(self):
        self.assertEqual({p.name for p in VENDORED.iterdir() if p.is_dir()}, set(PINS))
        for directory in self.each():
            found = [
                f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}"
                for p in sorted(directory.iterdir())
            ]
            self.assertEqual(found, PINS[directory.name].split("\n")[1:-1])
            self.assertIn("Nous Research", (directory / "LICENSE").read_text("utf-8"))

    def test_every_imported_function_exists(self):
        self.assertEqual(set(HERMES_IMPORTS), set(FILES) | NOT_KEPT)
        for directory in self.each():
            for module, file in FILES.items():
                defined = functions(directory / file)
                missing = {name for name in HERMES_IMPORTS[module] if name not in defined}
                expected = NOT_OFFERED.get(directory.name, set())
                self.assertEqual(
                    missing, {e.partition(":")[2] for e in expected if e.startswith(f"{module}:")}
                )

    def test_the_functions_take_what_the_plugin_passes(self):
        calls = {
            ("memory_provider.py", "spawn_context_thread"): (1, {"name", "daemon"}),
            ("plugin_storage.py", "plugin_data_dir"): (1, set()),
            ("version_info.py", "hermes_user_agent"): (0, set()),
            ("hermes_constants.py", "get_hermes_home"): (0, set()),
            ("hermes_constants.py", "get_bundled_skills_dir"): (1, set()),
            ("skills_tool.py", "find_all_skills"): (0, set()),
            ("skills_tool.py", "skill_search_dirs"): (0, set()),
        }
        for directory in self.each():
            for (file, name), (positional, keywords) in calls.items():
                if name not in functions(directory / file):
                    continue  # the test above says which those may be
                with self.subTest(name):
                    function = functions(directory / file)[name]
                    self.assertTrue(accepts(function, positional, keywords))

    def test_the_context_has_every_method_the_plugin_calls(self):
        calls = {"get_config": 2, "register_cli_command": 5, "on_unload": 1}
        text = (PLUGIN / "host.py").read_text("utf-8")
        self.assertEqual(set(re.findall(r"\bctx\.(\w+)", text)), set(calls))
        for directory in self.each():
            (file,) = [f for f in CONTEXT_FILES if (directory / f).exists()]
            context = functions(directory / file, "PluginContext")
            for name, positional in calls.items():
                with self.subTest(name):
                    self.assertTrue(accepts(context[name], positional, set(), method=True))

    def test_what_the_plugin_relies_on_in_their_answers(self):
        for directory in self.each():
            agent = functions(directory / "version_info.py").get("hermes_user_agent")
            if agent is None:  # then the package itself must name its version
                package = ast.unparse(functions(directory / "package_init.py")["__getattr__"])
                self.assertIn("name != '__version__'", package)
                self.assertIn("get('baseVersion')", package)
            else:
                said = "{product}/{get_version_info().base_version}"
                self.assertIn(said, ast.unparse(agent))
            rows = ast.unparse(functions(directory / "skills_tool.py")["find_all_skills"])
            for key in ("'name'", "'category'"):
                self.assertIn(key, rows)
            data_dir = ast.unparse(functions(directory / "plugin_storage.py")["plugin_data_dir"])
            self.assertIn("get_hermes_home() / 'plugin-data'", data_dir)
            spawn = ast.unparse(functions(directory / "memory_provider.py")["spawn_context_thread"])
            self.assertIn("ctx_bound(target)", spawn)

    def test_the_checker_refuses_a_changed_signature(self):
        function = ast.parse("def f(a, b, *, c, d=1): pass").body[0]
        self.assertTrue(accepts(function, 2, {"c"}))
        self.assertFalse(accepts(function, 2, set()))
        self.assertFalse(accepts(function, 1, {"c"}))
        self.assertFalse(accepts(function, 3, {"c"}))
        self.assertFalse(accepts(function, 2, {"c", "e"}))


class Manifest(unittest.TestCase):
    def setUp(self):
        self.text = (PLUGIN / "plugin.yaml").read_text("utf-8")

    def value(self, key):
        (found,) = re.findall(rf'^{key}: "?([^"\n]*)"?$', self.text, re.MULTILINE)
        return found

    def test_the_manifest_the_code_and_the_floor_agree(self):
        plugin = part("inventory")
        self.assertEqual(self.value("name"), "agent-fleet")
        self.assertEqual(self.value("kind"), "standalone")
        self.assertEqual(self.value("version"), plugin.__version__)
        floor = ".".join(str(number) for number in plugin.TESTED_FROM)
        self.assertEqual(self.value("requires_hermes"), f">={floor}")  # a floor only

    def test_the_tested_range_holds_every_tested_version(self):
        for tag in PINS:
            self.assertIsNone(part("inventory").version_warning(tag.removeprefix("v")), tag)


if __name__ == "__main__":
    unittest.main()
