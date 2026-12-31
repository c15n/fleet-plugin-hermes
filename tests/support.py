"""What the tests share: the plugin loaded as Hermes loads it, stand-ins for the Hermes
modules it calls, a profile on disk, and a local Fleet that answers what a test tells it to.

Standard library only, like the plugin.
"""

import contextvars
import importlib
import importlib.util
import json
import logging
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "agent-fleet"
VENDORED = ROOT / "tests" / "hermes"
PACKAGE = "hermes_plugins.agent_fleet"

CODE = "fleetenrol_" + "c" * 43
TOKEN = "fleetobs_" + "t" * 43
OTHER_TOKEN = "fleetobs_" + "u" * 43
AGENT_ID = "5b0c3a9e-2f1d-4c7b-9a64-0d8e7f6a5b4c"
INSTALL_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def examples(kind="examples"):
    """The contract's shared examples, or Fleet's `answers`: in Fleet's repository beside this
    folder, in the public mirror inside it."""
    for base in (ROOT.parent, ROOT):
        found = base / "contracts" / "observe" / "v1" / kind
        if found.is_dir():
            return found
    raise FileNotFoundError(f"contracts/observe/v1/{kind}")


def load_plugin(directory=PLUGIN, name=PACKAGE):
    """A fresh import, the way Hermes' loader does it: by file, as a package of its own."""
    for loaded in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
        del sys.modules[loaded]
    sys.modules.setdefault("hermes_plugins", types.ModuleType("hermes_plugins")).__path__ = []
    spec = importlib.util.spec_from_file_location(
        name, directory / "__init__.py", submodule_search_locations=[str(directory)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def part(name):
    """A module of the loaded plugin: `part("transport")`."""
    if PACKAGE not in sys.modules:
        load_plugin()
    return importlib.import_module(f"{PACKAGE}.{name}")


def running(version):
    """Patches that make the loaded plugin `version`: a test about an update from one version to
    another must not depend on what the release under test is called."""
    # All of them, also those no test has imported yet: each keeps a copy of its own.
    modules = [part(path.stem) for path in sorted(PLUGIN.glob("*.py")) if path.stem != "__init__"]
    holders = [m for m in (sys.modules[PACKAGE], *modules) if hasattr(m, "__version__")]
    return tuple(mock.patch.object(module, "__version__", version) for module in holders)


# ---- Hermes ------------------------------------------------------------------------------

_home = contextvars.ContextVar("fake_hermes_home", default=None)

HERMES_MODULES = (
    "agent",
    "agent.memory_provider",
    "hermes_cli",
    "hermes_cli.config",
    "hermes_cli.version_info",
    "hermes_constants",
    "plugins",
    "plugins.plugin_storage",
    "tools",
    "tools.skills_tool",
)


class FakeHermes:
    """The published functions the plugin calls, over profiles in a temporary directory.

    The home is a context variable as in Hermes, so a thread started without its spawner's
    context sees no home at all here: that mistake fails a test."""

    def __init__(self, root):
        self.root = Path(root)
        self.version = "0.23.3"
        self.package_version = None  # `hermes_cli.__version__`; an exception is raised
        self.config = {}
        self.install = self.root.parent / "hermes-install"
        (self.install / "skills").mkdir(parents=True)
        (self.install / "plugins").mkdir()
        self.root.mkdir(parents=True, exist_ok=True)

    def home(self):
        found = _home.get()
        if found is None:
            raise RuntimeError("no profile scope")
        return found

    def profile_home(self, name="default"):
        home = self.root if name == "default" else self.root / "profiles" / name
        home.mkdir(parents=True, exist_ok=True)
        if name != "default" and not (home / "profile.yaml").exists():
            (home / "profile.yaml").write_text("{}\n")  # what makes Hermes list it
        return home

    def scope(self, name="default"):
        return _Scope(self.profile_home(name))

    def settings(self):
        return self.config.setdefault(str(self.home()), {})

    def modules(self):
        found = {name: types.ModuleType(name) for name in HERMES_MODULES}
        for name in ("agent", "hermes_cli", "plugins", "tools"):
            found[name].__path__ = []

        def package_attribute(name):
            """Hermes serves `__version__` this way, reading its install stamp."""
            if name != "__version__" or self.package_version is None:
                raise AttributeError(name)
            if isinstance(self.package_version, Exception):
                raise self.package_version
            return self.package_version

        found["hermes_cli"].__getattr__ = package_attribute

        def spawn_context_thread(target, *, name, daemon=True, args=(), kwargs=None):
            context = contextvars.copy_context()
            return threading.Thread(
                target=lambda *a, **k: context.run(target, *a, **k),
                args=args,
                kwargs=kwargs,
                name=name,
                daemon=daemon,
            )

        def plugin_data_dir(name):
            path = self.home() / "plugin-data" / name
            path.mkdir(parents=True, exist_ok=True)
            return path

        def find_all_skills(*, skip_disabled=False):
            rows = []
            for skill in sorted((self.home() / "skills").glob("**/SKILL.md")):
                inside = skill.relative_to(self.home() / "skills").parts
                text = skill.read_text("utf-8")
                name = skill.parent.name
                for line in text.splitlines():
                    if line.startswith("name:"):
                        name = line[5:].strip()
                        break
                rows.append(
                    {
                        "name": name,
                        "description": text,
                        "category": inside[0] if len(inside) >= 3 else None,
                    }
                )
            return rows

        found["agent.memory_provider"].spawn_context_thread = spawn_context_thread
        found["plugins.plugin_storage"].plugin_data_dir = plugin_data_dir
        found["hermes_constants"].get_hermes_home = self.home

        def named_profile_is_live(profile_home):
            """As Hermes 0.22.5 to 1.0.8: a directory with an identity file, not deleted."""
            home = Path(profile_home)
            markers = ("config.yaml", ".env", "SOUL.md", "profile.yaml", "auth.json", "state.db")
            deleted = home.parent / ".deleted" / home.name
            return (
                home.is_dir()
                and any((home / m).is_file() or (home / m).is_symlink() for m in markers)
                and not deleted.exists()
            )

        found["hermes_constants"].named_profile_is_live = named_profile_is_live
        found["hermes_constants"].get_bundled_skills_dir = lambda default=None: default
        found["hermes_constants"].__file__ = str(self.install / "hermes_constants.py")
        found["hermes_cli.config"].load_config_readonly = self.settings
        found["hermes_cli.version_info"].hermes_user_agent = (
            lambda product="hermes-cli": f"{product}/{self.version}"
        )
        found["tools.skills_tool"].find_all_skills = find_all_skills
        found["tools.skills_tool"].skill_search_dirs = lambda: (
            [(1, self.home() / "skills")],
            self.home() / "skills",
        )
        return found


class _Scope:
    def __init__(self, home):
        self._home = home

    def __enter__(self):
        self._token = _home.set(self._home)
        return self._home

    def __exit__(self, *_error):
        _home.reset(self._token)


class FakeContext:
    """The `ctx` of `register(ctx)`: only what the plugin may use, so anything else fails."""

    def __init__(self, hermes):
        self._hermes = hermes
        self.commands = {}
        self.unload = []

    def get_config(self, key, default=None):
        plugins = self._hermes.settings().get("plugins", {})
        entry = plugins.get("entries", {}).get("agent-fleet", {})
        return entry.get("settings", {}).get(key, default)

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, description=""):
        self.commands[name] = (setup_fn, handler_fn)

    def on_unload(self, callback):
        self.unload.append(callback)


# ---- Fleet -------------------------------------------------------------------------------


class Request:
    def __init__(self, path, headers, body):
        self.path = path
        self.headers = headers
        self.body = body

    @property
    def json(self):
        return json.loads(self.body)


class FakeFleet:
    """Fleet's two observation routes on 127.0.0.1."""

    def __init__(self, certificate=None):
        self.requests = []
        self.arrived = threading.Condition()
        self.status = 200
        self.body = None
        self.headers = {}
        self.before = None  # called with the request before it is answered
        fleet = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                request = Request(self.path, dict(self.headers.items()), self.rfile.read(length))
                with fleet.arrived:
                    fleet.requests.append(request)
                    fleet.arrived.notify_all()
                if fleet.before is not None:
                    fleet.before(request)
                body = fleet.body
                if body is None:
                    if self.path.endswith("/enrol"):
                        body = {"agent_id": AGENT_ID, "token": TOKEN}
                    else:
                        body = {}
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                try:
                    self.send_response(fleet.status)
                    for name, value in fleet.headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, *_args):
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_args):
                pass  # a refused TLS handshake is what a test wants

        self._server = Server(("127.0.0.1", 0), Handler)
        self.scheme = "http"
        if certificate is not None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*certificate)
            self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
            self.scheme = "https"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._thread.start()

    @property
    def url(self):
        return f"{self.scheme}://127.0.0.1:{self._server.server_address[1]}"

    def reports(self):
        return [r for r in self.requests if r.path == "/observe/v1/report"]

    def wait(self, count, seconds=10):
        with self.arrived:
            return self.arrived.wait_for(lambda: len(self.requests) >= count, seconds)

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


class RawServer:
    """Accepts and hands every connection to `serve(connection)`; for misbehaving peers."""

    def __init__(self, serve):
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._serve = serve
        self._connections = []
        self.accepted = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self._listener.getsockname()[1]}"

    def _run(self):
        while True:
            try:
                connection, _address = self._listener.accept()
            except OSError:
                return
            self._connections.append(connection)
            self.accepted.set()
            threading.Thread(target=self._guard, args=(connection,), daemon=True).start()

    def _guard(self, connection):
        try:
            self._serve(connection)
        except OSError:
            pass

    def close(self):
        # shutdown wakes a blocked accept on Linux; close alone does not
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()
        self._thread.join(5)
        for connection in self._connections:
            connection.close()


def make_certificate(directory):
    """A self-signed certificate for 127.0.0.1 nobody trusts, made for this run."""
    key, certificate = Path(directory) / "key.pem", Path(directory) / "cert.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]
        + ["-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"]
        + ["-keyout", str(key), "-out", str(certificate)],
        check=True,
        capture_output=True,
    )
    return str(certificate), str(key)


# ---- the test case -----------------------------------------------------------------------


class LogLines(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


class PluginCase(unittest.TestCase):
    """A Hermes installation in a temporary directory, the plugin freshly loaded."""

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix="agent-fleet-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.hermes = FakeHermes(self.directory / "data")
        self._replaced = {name: sys.modules.get(name) for name in HERMES_MODULES}
        sys.modules.update(self.hermes.modules())
        self.addCleanup(self._restore_modules)
        self.plugin = load_plugin()
        part("transport").ALLOW_LOOPBACK_HTTP = True
        self.log = LogLines()
        logger = logging.getLogger(PACKAGE)
        logger.addHandler(self.log)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        self.addCleanup(logger.removeHandler, self.log)

    def _restore_modules(self):
        for name, module in self._replaced.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def fleet(self, certificate=None):
        fleet = FakeFleet(certificate)
        self.addCleanup(fleet.close)
        return fleet

    def raw(self, serve):
        server = RawServer(serve)
        self.addCleanup(server.close)
        return server

    def profile(self, name="default"):
        return part("state").Profile(self.hermes.profile_home(name))

    def enrolled(self, url, name="default", token=TOKEN):
        """The profile with an enrolment on disk, as `enrol` leaves it."""
        state = part("state")
        profile = self.profile(name)
        profile.data_dir.mkdir(parents=True, exist_ok=True)
        profile.root_data_dir.mkdir(parents=True, exist_ok=True)
        (profile.root_data_dir / state.INSTALL_ID_FILE).write_text(INSTALL_ID + "\n")
        enrolment = state.Enrolment(url, token, AGENT_ID, str(uuid.uuid4()))
        state.write_json(profile.data_dir / state.ENROLMENT_FILE, enrolment.to_json())
        return profile

    def reporter(self, profile, enabled=True, minutes=5, auto_update=True, share_jobs=False):
        reporter = part("reporter").Reporter(
            profile, lambda: (enabled, minutes, auto_update), share_jobs=lambda: share_jobs
        )
        self.addCleanup(self._release, reporter)
        return reporter

    @staticmethod
    def _release(reporter):
        reporter.stop()
        if reporter._lease is not None:
            reporter._lease.release()

    def kept(self, profile):
        return json.loads((profile.data_dir / "state.json").read_text())

    def add_skill(self, home, path, name=None, body="Instructions."):
        skill = Path(home) / "skills" / path
        skill.mkdir(parents=True, exist_ok=True)
        head = f"---\nname: {name or skill.name}\ndescription: A skill.\n---\n"
        (skill / "SKILL.md").write_text(head + body)
        return skill
