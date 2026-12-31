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
    "v0.22.7": """
821556e6336796450ab852d375117b48a4887e71d255794fd6318d99982a5ab6  LICENSE
74d849629c176703d48f9aa43a245fd8819545ac908c805e347db7d691976510  hermes_constants.py
ac81dcf489c698891f0edebfe26845a75c50d2bde77ec3be8d7938a85c79f1fc  memory_provider.py
6a4ab05b8621ec1cd66a5abbe30fa32ed5bddddea95903036da01f0af1af94ce  package_init.py
97a396933dab9e8f3a2d3bf1d437881c5d2677cd2c0e993f05c681d489a7c758  plugin_storage.py
65677d506ed3643d685bab60cccd94db867898b744e6abc1e12025f014895ca1  plugin_validate_private_imports.py
0da0ebe88da76f4a73d77fcc6942ef549154abbc573d52d74c1608bcb61efce4  plugins.py
0b6fbd304a6fff74c3e1afee3e959985b2205dc1926c7474ca5cc7a8bd8ea107  skills_tool.py
c9063a4a9b0ae7dd7027bf58955f3890b0ac671caa9be5fbd3f5bce02bcea0da  version_info.py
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
    "v1.0.8": """
15557f5853f3906298ffc1da1b977def39b65bd7f7c63d6cc3d5161ea5c505e3  LICENSE
f3ba08baaca60aa0ad28afb6248ea91a3b6ccb8420b054ffa8e41f17093faa67  hermes_constants.py
f4b6dbc73668f0740d134ed461c82e86f4e316828df3a3f9e6a5ca4483223059  hermes_scope.py
5383b2b4775d88f31cbed87aa60c2e1809ec26e51a54ec63a3138b64ba63ba6c  memory_provider.py
f034be56d26edf3f84960962e1f42918db6b1fd2f10620c11d0f21aa21fca7dd  plugin_api.json
beba10c0610c1bc98f4ab69c55393a44a2e317ad97f99dae5fef7d59d009c1af  plugin_storage.py
e6a1ee1a354ba8179b1fc108521e9cbf5847b7e659377d84c2c139db7a2e65bf  plugins_context.py
7f25b3e334b306ba6d639df8b7ed77b47fee69f353d99e09082ff85f6fada6a9  skills_tool.py
0ced1089e12bbf1fab2ead57b17906befb8e9bc0d9b4d9b99943e5fbf7f3cbab  version_info.py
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
            said = "{product}/{get_version_info().base_version}"
            agent = functions(directory / "version_info.py")["hermes_user_agent"]
            self.assertIn(said, ast.unparse(agent))
            if (directory / "package_init.py").exists():  # the way asked next (ADR-0051)
                package = ast.unparse(functions(directory / "package_init.py")["__getattr__"])
                self.assertIn("name != '__version__'", package)
                self.assertIn("get('baseVersion')", package)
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
