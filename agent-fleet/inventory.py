"""What the agent is and has, copied field by field.

Each part is read by its own function; one that fails leaves its part empty and adds the
warning `inventory_partial`. Nothing of a Hermes structure is passed on: every value is
picked by name, checked against the contract's pattern and left out when it does not fit.

Never read: the environment, `.env` files, secrets, sessions, memories, SOUL.md, a
connection's command, address, headers or environment, a skill's or plugin's description. What is
picked of a cron job, and what never is: `schedules.py`. A skill's files are read for their hash;
when they leave: `skills.py`.
"""

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

from . import PLUGIN_NAME, __version__, contract, schedules, state

# The Hermes versions this plugin is tested on: TESTED_FROM <= version < TESTED_BELOW.
TESTED_FROM = (0, 22, 7)
TESTED_BELOW = (1, 1, 0)
# Hermes reads an MCP server's `disabled` from this version on; before, only `enabled`.
MCP_DISABLED_FROM = (0, 23, 2)

IMAGE_PROVENANCE = "/etc/hermes/image-provenance.json"
TREE_FILE = "TREE.sha256"

MAX_WALKED = 20000  # directories looked at below one skill root
MAX_HASHED_FILES = 500  # files of one skill
MAX_HASHED_BYTES = 8 * 1024 * 1024
MAX_PLUGIN_DIRS = 500

_MANIFEST_VERSION = re.compile(
    r"^version:[ \t]*[\"']?([0-9]+\.[0-9]+\.[0-9]+)[\"']?[ \t]*(?:#.*)?$", re.MULTILINE
)
_MANIFESTS = ("plugin.yaml", "plugin.yml", "plugin.json")

# Hermes' keys of plugins that left its core, which it still reads as the plugin they became
# (`hermes_cli/left_core_migration.py`, `LEFT_CORE`, 0.22.5 on). Not part of its plugin API:
# copied here, by name only (ADR-0053).
LEGACY_PLUGIN_KEYS = {"observability/langfuse": "langfuse"}

# Hermes' own records in a profile's skills directory (`tools/skills_sync.py`,
# `tools/skills_hub.py`): what it bundled, and what came from a skills hub.
BUNDLED_MANIFEST = Path(".bundled_manifest")
HUB_LOCK = Path(".hub") / "lock.json"


class Notes:
    """The capabilities and warnings of one report."""

    def __init__(self):
        self.capabilities = set()
        self.warnings = set()

    def read(self, capability, reader, fallback):
        """`reader()`, or `fallback` and a warning when Hermes does not offer it."""
        try:
            value = reader()
        except Exception:  # one missing surface never costs the report
            self.warnings.add("inventory_partial")
            return fallback
        self.capabilities.add(capability)
        return value

    def fitting(self, pattern, value, limit=None):
        """The value if it fits the contract, else None and a warning."""
        if value is None or value == "":
            return None
        if contract.matches(pattern, value, limit):
            return value
        self.warnings.add("inventory_name_refused")
        return None


def config():
    """Hermes' merged configuration of this profile. Read only: it is Hermes' own copy."""
    from hermes_cli.config import load_config_readonly

    value = load_config_readonly()
    if not isinstance(value, dict):
        raise TypeError
    return value


def _section(parent, key):
    value = parent.get(key)
    return value if isinstance(value, dict) else {}


# ---- the framework -----------------------------------------------------------------------


def _release(text):
    if not contract.matches(contract.SEMVER, text, 64) or text == "0.0.0":
        return None  # Hermes' images carry 0.0.0 where the version was never filled in
    return text


def _by_user_agent():
    from hermes_cli.version_info import hermes_user_agent

    return hermes_user_agent().rpartition("/")[2]


def _by_package_version():
    """Hermes 0.22.5 has no `hermes_user_agent`. No version publishes this attribute
    (ADR-0051), so it only answers where the published ways do not."""
    import hermes_cli.config

    return hermes_cli.__version__


def _by_image_provenance():
    return (state.read_json(IMAGE_PROVENANCE) or {}).get("version")


def framework(ask_hermes=True):
    """`{name, version, detected_by}`; version None when nothing names one. Whatever this
    Hermes offers is asked in turn; its version decides nothing here."""
    ways = [("image_provenance", _by_image_provenance)]
    if ask_hermes:
        ways[:0] = [("user_agent", _by_user_agent), ("package_version", _by_package_version)]
    for detected_by, ask in ways:
        try:
            version = _release(ask())
        except Exception:  # a missing surface never costs the report
            continue
        if version is not None:
            return {"name": "hermes", "version": version, "detected_by": detected_by}
    return {"name": "hermes", "version": None, "detected_by": "unknown"}


def _parts(version):
    return tuple(int(part) for part in version.split("."))


def version_warning(version):
    if version is None:
        return "framework_version_unknown"
    if TESTED_FROM <= _parts(version) < TESTED_BELOW:
        return None
    return "framework_version_unsupported"


# ---- skills ------------------------------------------------------------------------------


def _skill_roots():
    from tools.skills_tool import skill_search_dirs

    roots, local = skill_search_dirs()
    return [Path(directory) for _tier, directory in roots], Path(local)


def _skill_dirs(root):
    """Directories below `root` holding a SKILL.md, sorted, hidden ones left out."""
    walked = 0
    for directory, children, files in os.walk(root):
        walked += 1
        if walked > MAX_WALKED:
            return
        children[:] = sorted(c for c in children if not c.startswith(".") and c != "__pycache__")
        if "SKILL.md" in files:
            yield Path(directory)


def _declared_name(skill_dir):
    """The `name:` of the skill's front matter, only to find the skill Hermes lists."""
    data = _head(skill_dir / "SKILL.md", 4096)
    if not data.startswith("---"):
        return None
    for line in data.partition("\n")[2].split("\n"):
        if line.startswith("---"):
            break
        if line.startswith("name:"):
            return line[5:].strip().strip("\"'") or None
    return None


def _open_file(path, follow=True):
    """A regular file opened for reading, or None. Never waits, as a pipe would."""
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | (0 if follow else os.O_NOFOLLOW)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        return None
    return os.fdopen(descriptor, "rb")


def _head(path, size):
    file = _open_file(path)
    if file is None:
        return ""
    try:
        with file:
            return file.read(size).decode("utf-8", "replace")
    except OSError:
        return ""


class SkillTooLarge(Exception):
    """More files or bytes than a hash is made of."""


def visible_files(directory):
    """`(path, bytes, executable)` of each file of a skill, in the order of its hash. Hidden files
    and links are left out: a skill may keep a `.env`, or point at one. What makes the hash and
    what leaves (`skills.py`) both come from here."""
    files = size = 0
    for parent, children, names in os.walk(directory):
        children[:] = sorted(c for c in children if not c.startswith(".") and c != "__pycache__")
        for name in sorted(n for n in names if not n.startswith(".")):
            path = os.path.join(parent, name)
            file = _open_file(path, follow=False)
            if file is None:
                continue
            with file:
                files += 1
                found = os.fstat(file.fileno())
                size += found.st_size
                if files > MAX_HASHED_FILES or size > MAX_HASHED_BYTES:
                    raise SkillTooLarge
                data = file.read(MAX_HASHED_BYTES + 1)
            relative = os.path.relpath(path, directory).replace(os.sep, "/")
            yield relative, data, bool(found.st_mode & stat.S_IXUSR)


def add_file(digest, path, data):
    content = hashlib.sha256(data).hexdigest()
    digest.update(f"{path}\n{content}\n".encode("utf-8", "surrogateescape"))


def directory_hash(directory):
    """SHA-256 over the directory's visible files (path and content); None when it is too large
    or cannot be read."""
    digest = hashlib.sha256()
    try:
        for path, data, _executable in visible_files(directory):
            add_file(digest, path, data)
    except (OSError, SkillTooLarge):
        return None
    return digest.hexdigest()


def _bundled_root():
    import hermes_constants

    beside_hermes = Path(hermes_constants.__file__).resolve().parent / "skills"
    return Path(hermes_constants.get_bundled_skills_dir(beside_hermes))


class _Located:
    def __init__(self, directory, relative, tier):
        self.directory = directory
        self.relative = relative
        self.tier = tier


def _records(local):
    """Names Hermes' own records give the profile's skills: `(bundled, hub)`. Names only;
    a record that cannot be read gives nothing (ADR-0053)."""
    bundled = set()
    data = state.read_bytes(local / BUNDLED_MANIFEST, 1024 * 1024)
    for line in (data or b"").decode("utf-8", "replace").splitlines():
        name = line.partition(":")[0].strip()
        if name:
            bundled.add(name)
    hub = set()
    installed = (state.read_json(local / HUB_LOCK, 1024 * 1024) or {}).get("installed")
    if isinstance(installed, dict):
        for name, entry in installed.items():
            if isinstance(name, str):
                hub.add(name)
            path = entry.get("install_path") if isinstance(entry, dict) else None
            if isinstance(path, str) and path.strip("/"):
                hub.add(path.rstrip("/").rpartition("/")[2])
    return bundled, hub


def _locate_skills(roots, local, home):
    """Where each listed skill lies, by category and name; the first root wins, as in Hermes. The
    name a skill gives itself comes before every folder's: that is the one Hermes lists, and
    another skill's folder may be called the same."""
    found, folders = {}, []
    for root in roots:
        if root == local:
            tier = "local"
        else:
            tier = "plugin" if (home / "plugins") in root.parents else "external"
        for directory in _skill_dirs(root):
            relative = directory.relative_to(root)
            category = relative.parts[0] if len(relative.parts) >= 2 else None
            located = _Located(directory, relative, tier)
            found.setdefault((category, _declared_name(directory)), located)
            folders += (((category, name), located) for name in (directory.name, relative.as_posix()))
    for key, located in folders:  # where Hermes read no name, or this module another one
        found.setdefault(key, located)
    return found


def _reported_name(name, place, taken):
    """The skill's name; where the report cannot carry it, its folder's, unless another listed
    skill has that (ADR-0073); else None, and the skill is only counted."""
    if contract.matches(contract.NAME, name):
        return name
    folder = place.directory.name if place is not None and place.relative.parts else None
    return folder if contract.matches(contract.NAME, folder) and folder not in taken else None


def skills(home, notes, places=None):
    """The block `skills`. `places` gains, by hash, where each skill lies whose files Fleet may
    ask for."""
    from tools.skills_tool import find_all_skills

    roots, local = _skill_roots()
    located = _locate_skills(roots, local, home)
    try:
        bundled = _bundled_root()
    except Exception:
        bundled = None
        notes.warnings.add("bundled_skills_unavailable")
    try:
        hermes_named, hub_named = _records(local)
    except Exception:
        hermes_named, hub_named = set(), set()
    rows, items, bundled_count, bundled_names, unlisted = [], [], 0, set(), 0
    for row in find_all_skills():
        name, category = row.get("name"), row.get("category")
        place = located.get((category, name))
        digest = None
        if place is not None:
            digest = directory_hash(place.directory)
            if bundled is not None and digest is not None:
                original = bundled / place.relative
                if original.is_dir() and directory_hash(original) == digest:
                    bundled_count += 1
                    if contract.matches(contract.NAME, name):
                        bundled_names.add(name)
                    continue
        rows.append((name, category, place, digest))
    taken = bundled_names | {row[0] for row in rows if contract.matches(contract.NAME, row[0])}
    # In the order of their folders, so that of two with one folder's name always the same is listed.
    rows.sort(key=lambda row: row[2].relative.as_posix() if row[2] is not None else "")
    for declared, category, place, digest in rows:
        name = _reported_name(declared, place, taken)
        if name is None:
            notes.fitting(contract.NAME, declared)  # for its warning
            unlisted += 1
            continue
        taken.add(name)
        tier = place.tier if place is not None else "local"
        if tier == "local":
            folder = place.directory.name if place is not None else None
            if {name, declared, folder} & hermes_named:
                tier = "hermes"
            elif {name, declared, folder} & hub_named:
                tier = "hub"
        if places is not None and digest is not None and tier in contract.COLLECTED_TIERS:
            places.setdefault(digest, place)
        items.append(
            {
                "name": name,
                "category": notes.fitting(contract.NAME, category),
                "tier": tier,
                "hash": digest,
            }
        )
    items.sort(key=lambda item: (item["name"], item["category"] or "", item["tier"]))
    if len(items) > contract.MAX_SKILLS:
        notes.warnings.add("inventory_truncated")
        unlisted += len(items) - contract.MAX_SKILLS
        items = items[: contract.MAX_SKILLS]
    return {
        "bundled_count": min(bundled_count, contract.MAX_COUNT),
        "unlisted_count": min(unlisted, contract.MAX_COUNT),
        "items": items,
        "bundled_names": sorted(bundled_names)[: contract.MAX_BUNDLED_NAMES],
    }


# ---- plugins -----------------------------------------------------------------------------


def _install_record(home):
    return state.read_json(home / "plugins" / ".install-metadata.json", 1024 * 1024) or {}


# The public mirror, as Hermes records it (ADR-0050).
MIRROR_SOURCE = re.compile(
    r"https://github\.com/c15n/fleet-plugin-hermes(?:\.git)?(?:#agent-fleet)?"
)
# Or an absolute local path, plain or as a file URL, optionally with the plugin's folder: a
# checkout the admin installed from (and CI). Whoever can write Hermes' install record can
# change the plugin's own files too, so a local source gives nothing more away.
LOCAL_SOURCE = re.compile(r"(?:file://)?/[A-Za-z0-9._/-]{1,400}(?:#agent-fleet)?")


def source_of(home):
    """`(source, revision)` of agent-fleet in a profile, from Hermes' install record; each
    None where the record does not give one in a form the plugin installs from."""
    record = _install_record(home).get(PLUGIN_NAME)
    if not isinstance(record, dict):
        return None, None
    source, revision = record.get("source"), record.get("revision")
    revision = revision.lower() if isinstance(revision, str) else None
    if not contract.matches(contract.COMMIT, revision):
        revision = None
    if not isinstance(source, str) or len(source) > 512:
        return None, revision
    local = contract.matches(LOCAL_SOURCE, source) and ".." not in source.split("/")
    if not (contract.matches(MIRROR_SOURCE, source) or local):
        source = None
    return source, revision


def update_obstacle(home):
    """Why agent-fleet can not update itself as it is installed here, or None (ADR-0060): an
    update replaces only what came from the mirror, and only a commit it could put back."""
    source, revision = source_of(home)
    if not contract.matches(MIRROR_SOURCE, source):
        return contract.UPDATE_OTHER_SOURCE
    return contract.UPDATE_PREVIOUS_UNKNOWN if revision is None else None


def switched_on():
    """Whether Hermes' configuration of this profile has agent-fleet enabled, for a thread that
    Hermes has unloaded and tells nothing any more."""
    section = _section(config(), "plugins")
    enabled, disabled = _names(section.get("enabled")), _names(section.get("disabled"))
    return PLUGIN_NAME in enabled and PLUGIN_NAME not in disabled


def installed_version(home):
    return _plugin_version(home / "plugins" / PLUGIN_NAME)


def _provenance(record, directory):
    """`(source, revision)` of an installed plugin from Hermes' own install record."""
    if not isinstance(record, dict):
        return ("git" if (directory / ".git").exists() else "local"), None
    revision = record.get("revision")
    revision = revision.lower() if isinstance(revision, str) else None
    if not contract.matches(contract.COMMIT, revision):
        revision = None
    source = record.get("source")
    if isinstance(record.get("catalog"), dict):
        return "catalog", revision
    if isinstance(source, str) and source.startswith(("file:", "/", ".", "~")):
        return "local", revision
    return "git", revision


def _plugin_version(directory):
    for manifest in _MANIFESTS:
        path = directory / manifest
        if not path.is_file():
            continue
        text = _head(path, 64 * 1024)
        if manifest.endswith(".json"):
            try:
                value = json.loads(text)
            except ValueError:
                return None
            version = value.get("version") if isinstance(value, dict) else None
        else:
            match = _MANIFEST_VERSION.search(text)
            version = match.group(1) if match else None
        return version if contract.matches(contract.SEMVER, version, 64) else None
    return None


def _plugin_dirs(plugins):
    """`(key, directory)` of each installed plugin: flat, or one level down in a category."""
    found = []
    if not plugins.is_dir():
        return found
    for entry in sorted(plugins.iterdir())[:MAX_PLUGIN_DIRS]:
        if entry.name.startswith((".", "_")) or not entry.is_dir():
            continue
        if any((entry / manifest).is_file() for manifest in _MANIFESTS):
            found.append((entry.name, entry))
            continue
        for child in sorted(entry.iterdir())[:MAX_PLUGIN_DIRS]:
            if any((child / manifest).is_file() for manifest in _MANIFESTS):
                found.append((f"{entry.name}/{child.name}", child))
    return found


def _names(value):
    if not isinstance(value, (list, tuple, set)):
        return set()
    return {item for item in value if isinstance(item, str)}


def _legacy_keys(key):
    """Hermes' old keys that name the plugin `key` (ADR-0053)."""
    bare = key.rpartition("/")[2]
    return {old for old, new in LEGACY_PLUGIN_KEYS.items() if new in (key, bare)}


def plugins(home, settings, notes):
    section = _section(settings, "plugins")
    enabled, disabled = _names(section.get("enabled")), _names(section.get("disabled"))
    # A memory provider is an "exclusive" plugin: Hermes switches it on by `memory.provider`
    # and never lists it in `plugins.enabled` (ADR-0053).
    memory = _section(settings, "memory").get("provider")
    memory = memory if isinstance(memory, str) and memory else None
    records = _install_record(home)
    items, seen = [], set()

    def add(key, directory, source, revision):
        bare = key.rpartition("/")[2]
        seen.update((key, bare, *_legacy_keys(key)))
        name = notes.fitting(contract.NAME, bare)
        if name is None:
            return
        names = {key, bare, *_legacy_keys(key)}
        on = (bool(names & enabled) or memory in (key, bare)) and not names & disabled
        version = _plugin_version(directory) if directory is not None else None
        items.append(
            {"name": name, "version": version, "enabled": on, "source": source, "revision": revision}
        )

    for key, directory in _plugin_dirs(home / "plugins"):
        source, revision = _provenance(records.get(directory.name), directory)
        add(key, directory, source, revision)
    shipped = _shipped_plugins()
    wanted = {LEGACY_PLUGIN_KEYS.get(key, key) for key in enabled}
    if memory is not None and ".." not in memory and "/" not in memory and shipped is not None:
        if (shipped / "memory" / memory).is_dir() and memory not in seen:
            add(f"memory/{memory}", shipped / "memory" / memory, "bundled", None)
    for key in sorted(wanted):
        if key in seen:
            continue
        directory = shipped / key if shipped is not None and ".." not in key else None
        if directory is not None and directory.is_dir():
            add(key, directory, "bundled", None)
        else:
            add(key, None, "unknown", None)
    items.sort(key=lambda item: (item["name"], item["source"]))
    return _capped(items, contract.MAX_PLUGINS, notes)


def _shipped_plugins():
    try:
        import hermes_constants

        return Path(hermes_constants.__file__).resolve().parent / "plugins"
    except Exception:
        return None


def _capped(items, limit, notes):
    if len(items) > limit:
        notes.warnings.add("inventory_truncated")
    return items[:limit]


# ---- connections, model, memory ------------------------------------------------------------


def _on(value, default):
    """Hermes' reading of a switch: booleans, numbers and the usual words."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in ("true", "1", "yes", "on"):
            return True
        if word in ("false", "0", "no", "off"):
            return False
    return default


def connections(settings, notes, version):
    reads_disabled = version is None or _parts(version) >= MCP_DISABLED_FROM
    items = []
    for name, server in _section(settings, "mcp_servers").items():
        if not isinstance(server, dict) or notes.fitting(contract.NAME, name) is None:
            continue
        if "url" in server:
            transport = "sse" if server.get("transport") == "sse" else "http"
        else:
            transport = "stdio" if "command" in server else "unknown"
        on = _on(server.get("enabled"), True)
        if reads_disabled and _on(server.get("disabled"), False):
            on = False
        items.append({"name": name, "transport": transport, "enabled": on})
    items.sort(key=lambda item: item["name"])
    return _capped(items, contract.MAX_CONNECTIONS, notes)


def model(settings, notes):
    section = settings.get("model")
    if isinstance(section, str):
        name, provider = section, None
    elif isinstance(section, dict):
        name, provider = section.get("default") or section.get("model"), section.get("provider")
    else:
        name = provider = None
    return {
        "provider": notes.fitting(contract.PROVIDER_ID, provider),
        "model": notes.fitting(contract.MODEL_ID, name),
    }


def memory_provider(settings, notes):
    return notes.fitting(contract.NAME, _section(settings, "memory").get("provider"))


# ---- the plugin itself -------------------------------------------------------------------


def own_tree(directory):
    """Whether the installed files are the released ones. A convenience for the admin, not a
    protection: whoever can change the plugin can change this answer."""
    directory = Path(directory)
    listing = state.read_bytes(directory / TREE_FILE)
    if listing is None:
        return "unknown"
    expected = {}
    for line in listing.decode("utf-8", "replace").splitlines():
        digest, _, name = line.partition("  ")
        if not contract.matches(contract.SHA256, digest) or not name:
            return "unknown"
        expected[name] = digest
    if not expected:
        return "unknown"
    for name, digest in expected.items():
        data = state.read_bytes(directory / name, 1024 * 1024)
        if data is None or hashlib.sha256(data).hexdigest() != digest:
            return "modified"
    for path in directory.glob("**/*.py"):
        relative = path.relative_to(directory)
        if not any(part.startswith(".") for part in relative.parts):
            if relative.as_posix() not in expected:
                return "modified"
    return "intact"


def own_plugin(home):
    directory = Path(__file__).parent
    source, revision = _provenance(_install_record(home).get(PLUGIN_NAME), directory)
    return {
        "name": PLUGIN_NAME,
        "version": __version__,
        "revision": revision,
        "source": source,
        "tree": own_tree(directory),
    }


def named_profiles(root):
    """The installation's live named profiles, sorted: Hermes' own test of a profile
    (`hermes_constants.named_profile_is_live`: an identity file, not deleted)."""
    from hermes_constants import named_profile_is_live

    found = []
    try:
        with os.scandir(root / "profiles") as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                if named_profile_is_live(entry.path):
                    found.append(entry.name)
                if len(found) >= contract.MAX_PROFILES:
                    break
    except OSError:
        pass
    return sorted(found)


def profile_count(root):
    """How many profiles the installation has, the default one included."""
    try:
        named = len(named_profiles(root))
    except Exception:  # an older or changed Hermes: every directory, as 0.2.0 counted
        named = 0
        try:
            with os.scandir(root / "profiles") as entries:
                named = sum(1 for e in entries if not e.name.startswith(".") and e.is_dir())
        except OSError:
            pass
    return min(1 + named, contract.MAX_PROFILES)


def unobserved(root):
    """The live named profiles that do not report, and why (ADR-0052). Sent by the root
    profile only. A name never leaves unless it fits Hermes' own profile-name grammar."""
    found = []
    for name in named_profiles(root):
        if not contract.matches(contract.PROFILE_NAME, name):
            continue
        if not contract.matches(contract.SLUG, name, 63):
            found.append({"name": name, "reason": "name_unsupported"})
            continue
        home = root / "profiles" / name
        installed = home / "plugins" / PLUGIN_NAME
        if not any((installed / manifest).is_file() for manifest in _MANIFESTS):
            found.append({"name": name, "reason": "plugin_missing"})
            continue
        directory = home / "plugin-data" / PLUGIN_NAME
        kept = state.read_json(directory / state.STATE_FILE) or {}
        if state.load_enrolment(directory, name) is None or kept.get("stopped") == "revoked":
            found.append({"name": name, "reason": "not_enrolled"})
        if len(found) >= contract.MAX_UNOBSERVED:
            break
    return found


# ---- the report ----------------------------------------------------------------------------


def build_report(
    profile, install_id, interval_seconds, extra_warnings=(), places=None, contents=None
):
    """The report `observation: 1`, at most MAX_BODY_BYTES as JSON. `places` (a dict) says that
    this profile shares its skills, and gains where they lie (`skills`). `contents` (`jobs.Contents`)
    says that it shares what its cron jobs do, and gains the texts whose hashes this report names."""
    notes = Notes()
    notes.warnings.update(extra_warnings)
    found = framework()
    if found["version"] is not None:
        notes.capabilities.add("framework_version")
    warning = version_warning(found["version"])
    if warning is not None:
        notes.warnings.add(warning)
    settings = notes.read("config", config, {})
    if places is not None:
        notes.capabilities.add(contract.SKILL_CONTENTS)
    if contents is not None:
        notes.capabilities.add(contract.JOB_CONTENTS)
    if _section(settings, "plugins").get("isolation") == "host":
        notes.warnings.add("isolation_host_unsupported")
    own = own_plugin(profile.home)
    if own["tree"] == "modified":
        notes.warnings.add("plugin_tree_modified")
    no_skills = {"bundled_count": 0, "unlisted_count": 0, "items": []}
    inventory = {
        "skills": notes.read("skills_catalog", lambda: skills(profile.home, notes, places), no_skills),
        "plugins": notes.read("plugins", lambda: plugins(profile.home, settings, notes), []),
        "connections": notes.read(
            "mcp_config", lambda: connections(settings, notes, found["version"]), []
        ),
        "model": model(settings, notes),
        "memory_provider": memory_provider(settings, notes),
    }
    if contents is not None:
        contents.start(profile.home)
    try:
        jobs = schedules.read(profile.home, contents)
    except Exception:  # said as one fixed code: "not reported" would look like an older plugin
        jobs = None
        notes.warnings.add(contract.SCHEDULES_UNREADABLE)
    deployment = {
        "install_id": install_id,
        "root_profile": profile.is_root,
        "profile_count": profile_count(profile.root),
    }
    if profile.is_root:
        deployment["unobserved"] = notes.read(
            "profiles", lambda: unobserved(profile.root), []
        )
    body = {
        "observation": 1,
        "sent_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "report_interval_seconds": interval_seconds,
        "agent": {"native_key": profile.native_key, "framework": found, "plugin": own},
        "deployment": deployment,
        "inventory": inventory,
        "capabilities": sorted(notes.capabilities),
        "warnings": [{"code": code} for code in sorted(notes.warnings)],
    }
    if jobs is None:
        if contents is not None:
            contents.keep(None)
        return fit(body)
    # The jobs take what the rest leaves: a skill that made room for one would look removed.
    fit(body, contract.MAX_BODY_BYTES - schedules.ENVELOPE_BYTES)
    body["schedules"] = schedules.within(jobs, contract.MAX_BODY_BYTES - len(encode(body)))
    if contents is not None:
        contents.keep(body["schedules"])
    return body


def encode(body):
    return json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def fit(body, limit=contract.MAX_BODY_BYTES):
    """The body within `limit` bytes: the last entries of the longest list go first."""
    size = len(encode(body))
    if size <= limit:
        return body
    inventory = body["inventory"]
    lists = [
        inventory["skills"]["items"],
        inventory["plugins"],
        inventory["connections"],
        inventory["skills"].get("bundled_names", []),
    ]
    if {"code": "inventory_truncated"} not in body["warnings"]:
        body["warnings"].append({"code": "inventory_truncated"})
        body["warnings"].sort(key=lambda warning: warning["code"])
    while len(encode(body)) > limit:
        longest = max(lists, key=lambda items: len(encode(items)))
        drop = max(1, len(longest) // 20)
        del longest[-drop:]
        if longest is lists[0]:
            skills_part = inventory["skills"]
            skills_part["unlisted_count"] = min(
                skills_part["unlisted_count"] + drop, contract.MAX_COUNT
            )
    return body


# ---- noticing a change -------------------------------------------------------------------


def signature(profile):
    """A cheap fingerprint of everything a report is made from, by modification times."""
    digest = hashlib.sha256()

    def note(path):
        try:
            found = os.stat(path)
            mark = f"{found.st_mtime_ns}:{found.st_size}:{found.st_ino}"
        except OSError:
            mark = "-"
        digest.update(f"{path}\n{mark}\n".encode("utf-8", "surrogateescape"))

    note(profile.home / "config.yaml")
    note(profile.root / "profiles")
    if profile.is_root:  # what `unobserved` is made from
        try:
            for name in named_profiles(profile.root):
                home = profile.root / "profiles" / name
                note(home / "plugins" / PLUGIN_NAME)
                # Not its state.json: that changes with every report of the sibling.
                note(home / "plugin-data" / PLUGIN_NAME / state.ENROLMENT_FILE)
        except Exception:
            pass
    note(profile.home / "plugins" / ".install-metadata.json")
    for _key, directory in _plugin_dirs(profile.home / "plugins"):
        for manifest in _MANIFESTS:
            note(directory / manifest)
    try:
        roots, _local = _skill_roots()
    except Exception:
        roots = [profile.home / "skills"]
    for root in roots:
        note(root)
        note(root / BUNDLED_MANIFEST)
        note(root / HUB_LOCK)
        for directory in _skill_dirs(root):
            note(directory)
            note(directory / "SKILL.md")
    return digest.hexdigest()
