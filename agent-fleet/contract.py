"""The observation contract v1 as the plugin sends it.

Fleet's schema is the source (`contracts/observe/openapi.json`); this is the plugin's own
check of it, held to Fleet's by the shared examples. Every report passes `check_report` first:
one field holds free text, a cron job's name (ADR-0071), so nothing unforeseen can leave. The
files of a skill Fleet asked for pass `check_skill_content` (ADR-0073). Of what a cron job does and
why it failed the report holds hashes only; the texts pass `check_job_content` (ADR-0074).
"""

import base64
import hashlib
import json
import re
from datetime import datetime

SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
MODEL_ID = re.compile(r"(?!.*//)[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
CODE = re.compile(r"[a-z0-9_]{1,64}")
PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
UUID = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}"
)
DATETIME = re.compile(
    r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]"
    r"(:[0-5][0-9](\.[0-9]+)?)?(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])"
)
ENROLMENT_CODE = re.compile(r"fleetenrol_[A-Za-z0-9_-]{43}")
OBSERVE_TOKEN = re.compile(r"fleetobs_[A-Za-z0-9_-]{43}")

SCHEDULE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_CRON_FIELD = (
    r"(?:[0-9*,/?#LW-]|SUN|MON|TUE|WED|THU|FRI|SAT"
    r"|JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)+"
)
# Letters only as weekdays, months, `L` and `W`: a sentence is no expression.
CRON_EXPRESSION = re.compile(rf"{_CRON_FIELD}(?: {_CRON_FIELD}){{4,6}}")

MAX_SKILLS = 300
MAX_PLUGINS = 100
MAX_CONNECTIONS = 100
MAX_CODES = 32
MAX_COUNT = 100000
MAX_PROFILES = 1000
MAX_BUNDLED_NAMES = 500
MAX_UNOBSERVED = 100
MAX_SCHEDULES = 100
MAX_SCHEDULE_NAME = 80
JOB_EVENT_KINDS = ("run_failed", "delivery_failed", "paused")
MAX_JOB_EVENTS = len(JOB_EVENT_KINDS)  # the last one of each
# In UTC with exactly six decimals: an event's hash is over these very characters.
JOB_EVENT_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z"
)
MAX_FAILURES_IN_A_ROW = 1_000_000
MAX_BODY_BYTES = 64 * 1024
MAX_SKILLS_WANTED = 5
MAX_JOBS_WANTED = 10
MAX_SKILL_FILES = 500
MAX_SKILL_BYTES = 1024 * 1024  # all files of one skill, before any encoding
MAX_PATH_BYTES = 512
MAX_PART_BYTES = 255

DETECTED_BY = ("user_agent", "package_version", "image_provenance", "unknown")
OWN_SOURCES = ("catalog", "git", "local", "unknown")
PLUGIN_SOURCES = ("catalog", "git", "local", "bundled", "unknown")
TREES = ("intact", "modified", "unknown")
TIERS = ("local", "external", "plugin", "hermes", "hub")
# Where the skills lie whose files Fleet may ask for: the agent's own, and Hermes' it changed.
COLLECTED_TIERS = ("local", "hermes")
# What a report names when this plugin sends the files of a skill Fleet asks for (ADR-0073).
SKILL_CONTENTS = "skill_contents"
# … and when it sends what a cron job does and why it failed (ADR-0074).
JOB_CONTENTS = "job_contents"
SKILL_WITHHELD_CODES = (
    "too_large", "unreadable", "name_unsupported",
    "secret_private_key", "secret_token", "secret_assignment", "secret_in_url",
)  # fmt: skip
UNOBSERVED_REASONS = ("plugin_missing", "not_enrolled", "name_unsupported")
TRANSPORTS = ("stdio", "http", "sse", "unknown")
JOB_STATES = ("scheduled", "running", "paused", "finished", "error")

# The warning instead of the block `schedules`: the job file is there and cannot be read.
SCHEDULES_UNREADABLE = "schedules_unreadable"

# What a cron job's name may not hold: control characters, invisible ones, those that turn the
# direction of the text, half a surrogate pair. The same fixed list as Fleet's (`UNSEEN` in
# `src/contract/observe-v1.ts`), not Unicode's categories, which differ between versions of
# Python and Node: Fleet refuses a whole report for one of them.
UNSEEN = (
    (0x00, 0x1F), (0x7F, 0x9F), (0xAD, 0xAD), (0x34F, 0x34F), (0x61C, 0x61C),
    (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F),
    (0x2028, 0x202E), (0x2060, 0x206F), (0x2800, 0x2800), (0x3164, 0x3164),
    (0xD800, 0xDFFF), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF9, 0xFFFB),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)  # fmt: skip

# What no path of a skill's file may hold: Fleet's list (`REFUSED_CHARACTERS` in
# `src/domain/skill-content.ts`), another one than a name's.
REFUSED_IN_PATHS = (
    (0x0000, 0x001F), (0x007F, 0x009F), (0x00AD, 0x00AD), (0x0600, 0x0605), (0x061C, 0x061C),
    (0x06DD, 0x06DD), (0x070F, 0x070F), (0x0890, 0x0891), (0x08E2, 0x08E2), (0x180E, 0x180E),
    (0x200B, 0x200F), (0x2028, 0x202E), (0x2060, 0x206F), (0xD800, 0xDFFF), (0xFEFF, 0xFEFF),
    (0xFFF9, 0xFFFB), (0x110BD, 0x110BD), (0x110CD, 0x110CD), (0x13430, 0x1343F),
    (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)  # fmt: skip

# What a report's `warnings` say about updates (ADR-0060), besides what else they may hold.
# The setting `auto_update` is off: Fleet need not offer one.
AUTO_UPDATE_OFF = "auto_update_off"
# The two reasons why this copy of the plugin can never update itself as it is installed.
UPDATE_OTHER_SOURCE = "update_other_source"
UPDATE_PREVIOUS_UNKNOWN = "update_previous_unknown"
UPDATE_INTERRUPTED = "update_interrupted"
# The failures of `updater.py` and `mirror.py`: nothing else is ever sent as one. Not here:
# what is no failure (busy, waiting, current) and a neighbour's failure, which is no fact
# about this agent; the neighbour reports for itself.
UPDATE_FAILURES = frozenset(
    {
        UPDATE_OTHER_SOURCE,
        UPDATE_PREVIOUS_UNKNOWN,
        UPDATE_INTERRUPTED,
        "update_malformed",
        "update_version_too_old",
        "update_tag_missing",
        "update_tag_mismatch",
        "update_mirror_unreachable",
        "update_mirror_unreadable",
        "update_not_loaded",
        "update_disabled",
        "update_hermes_no_answer",
        "update_lock_unavailable",
        "update_memory_unusable",
        "update_state_not_writable",
        "update_install_failed",
        "update_did_not_start",
        "update_report_refused",
        "update_unconfirmed",
        "update_overtaken",
        "update_put_back_failed",
    }
)


class ContractError(Exception):
    """A value the contract does not allow: where and which rule, never the value."""

    def __init__(self, path, rule):
        super().__init__(f"{path}: {rule}")
        self.path = path
        self.rule = rule


def matches(pattern, value, limit=None):
    """Whether `value` is a string that is the pattern from its first to its last character."""
    if not isinstance(value, str) or (limit is not None and len(value) > limit):
        return False
    return pattern.fullmatch(value) is not None


def unseen(character):
    return any(low <= ord(character) <= high for low, high in UNSEEN)


def is_skill_path(path):
    """Whether Fleet takes a file's path: relative, inside the skill, nothing hidden, nothing
    that reads differently on another system or in a page."""
    if not isinstance(path, str) or "\\" in path or ":" in path:
        return False
    if any(low <= ord(c) <= high for c in path for low, high in REFUSED_IN_PATHS):
        return False  # half a surrogate pair among them, so that it can be encoded
    if len(path.encode("utf-8")) > MAX_PATH_BYTES:
        return False
    parts = path.split("/")
    return "__pycache__" not in parts[:-1] and all(
        part != "" and not part.startswith(".") and len(part.encode("utf-8")) <= MAX_PART_BYTES
        for part in parts
    )


def _object(value, path):
    if not isinstance(value, dict):
        raise ContractError(path, "object")
    return value


def _field(parent, key, path):
    if key not in parent:
        raise ContractError(f"{path}.{key}", "required")
    return parent[key]


def _text(parent, key, path, pattern, limit=None, nullable=False):
    value = _field(parent, key, path)
    if value is None and nullable:
        return
    if not matches(pattern, value, limit):
        raise ContractError(f"{path}.{key}", "pattern")


def _choice(parent, key, path, choices):
    if _field(parent, key, path) not in choices:
        raise ContractError(f"{path}.{key}", "enum")


def _integer(parent, key, path, low, high):
    value = _field(parent, key, path)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ContractError(f"{path}.{key}", "integer")


def _boolean(parent, key, path):
    if not isinstance(_field(parent, key, path), bool):
        raise ContractError(f"{path}.{key}", "boolean")


def _items(parent, key, path, limit):
    value = _field(parent, key, path)
    if not isinstance(value, list) or len(value) > limit:
        raise ContractError(f"{path}.{key}", "list")
    return [(item, f"{path}.{key}.{index}") for index, item in enumerate(value)]


def _framework(parent, path):
    framework = _object(_field(parent, "framework", path), f"{path}.framework")
    _choice(framework, "name", f"{path}.framework", ("hermes",))
    _text(framework, "version", f"{path}.framework", SEMVER, 64, nullable=True)
    return framework


def check_enrolment(body):
    """Raise ContractError unless `body` is a valid enrolment request."""
    body = _object(body, "body")
    code = _field(body, "code", "body")
    if not isinstance(code, str) or len(code) > 256:
        raise ContractError("body.code", "string")
    _text(body, "native_key", "body", SLUG, 63)
    _text(body, "install_id", "body", UUID)
    _framework(body, "body")
    plugin = _object(_field(body, "plugin", "body"), "body.plugin")
    _text(plugin, "name", "body.plugin", SLUG, 63)
    _text(plugin, "version", "body.plugin", SEMVER, 64)


def check_report(body):
    """Raise ContractError unless `body` is a valid report `observation: 1`."""
    body = _object(body, "body")
    observation = _field(body, "observation", "body")
    if isinstance(observation, bool) or observation != 1:
        raise ContractError("body.observation", "literal")
    _text(body, "sent_at", "body", DATETIME)
    _integer(body, "report_interval_seconds", "body", 60, 3600)

    agent = _object(_field(body, "agent", "body"), "body.agent")
    _text(agent, "native_key", "body.agent", SLUG, 63)
    framework = _framework(agent, "body.agent")
    _choice(framework, "detected_by", "body.agent.framework", DETECTED_BY)
    plugin = _object(_field(agent, "plugin", "body.agent"), "body.agent.plugin")
    _text(plugin, "name", "body.agent.plugin", SLUG, 63)
    _text(plugin, "version", "body.agent.plugin", SEMVER, 64)
    _text(plugin, "revision", "body.agent.plugin", COMMIT, nullable=True)
    _choice(plugin, "source", "body.agent.plugin", OWN_SOURCES)
    _choice(plugin, "tree", "body.agent.plugin", TREES)

    deployment = _object(_field(body, "deployment", "body"), "body.deployment")
    _text(deployment, "install_id", "body.deployment", UUID)
    _boolean(deployment, "root_profile", "body.deployment")
    _integer(deployment, "profile_count", "body.deployment", 0, MAX_PROFILES)
    if "unobserved" in deployment:
        for item, at in _items(deployment, "unobserved", "body.deployment", MAX_UNOBSERVED):
            profile = _object(item, at)
            _text(profile, "name", at, PROFILE_NAME)
            _choice(profile, "reason", at, UNOBSERVED_REASONS)

    _check_inventory(_object(_field(body, "inventory", "body"), "body.inventory"))
    if "schedules" in body:
        schedules = _object(body["schedules"], "body.schedules")
        _integer(schedules, "unlisted_count", "body.schedules", 0, MAX_COUNT)
        for item, path in _items(schedules, "jobs", "body.schedules", MAX_SCHEDULES):
            check_scheduled_job(item, path)

    for item, path in _items(body, "capabilities", "body", MAX_CODES):
        if not matches(CODE, item):
            raise ContractError(path, "pattern")
    for item, path in _items(body, "warnings", "body", MAX_CODES):
        _text(_object(item, path), "code", path, CODE)


def check_skill_content(body):
    """Raise ContractError unless `body` is one skill's files, or why they are held back."""
    body = _object(body, "body")
    _text(body, "hash", "body", SHA256)
    if "files" not in body:
        _choice(body, "withheld", "body", SKILL_WITHHELD_CODES)
        return
    files = _items(body, "files", "body", MAX_SKILL_FILES)
    if not files:
        raise ContractError("body.files", "list")
    for item, path in files:
        file = _object(item, path)
        if not is_skill_path(_field(file, "path", path)):
            raise ContractError(f"{path}.path", "path")
        _boolean(file, "executable", path)
        content = _field(file, "content", path)
        try:
            data = base64.b64decode(content, validate=True)
        except (TypeError, ValueError):
            raise ContractError(f"{path}.content", "base64") from None
        if len(data) > MAX_SKILL_BYTES or base64.b64encode(data).decode("ascii") != content:
            raise ContractError(f"{path}.content", "base64")


def check_job_content(body):
    """Raise ContractError unless `body` is a text of a cron job that makes its hash, as Fleet reckons
    it: a definition by all of its text, an event by its job, kind and time."""
    body = _object(body, "body")
    _text(body, "hash", "body", SHA256)
    text = _field(body, "text", "body")
    if not isinstance(text, str) or set(body) != {"hash", "text"}:
        raise ContractError("body.text", "string")
    if _sha256(text) == body["hash"]:
        return
    try:
        event = _object(json.loads(text), "event")
        _text(event, "job", "event", SCHEDULE_ID)
        _choice(event, "kind", "event", JOB_EVENT_KINDS)
        _text(event, "at", "event", JOB_EVENT_TIME)
        datetime.fromisoformat(event["at"])  # a day there is
    except (ContractError, ValueError, TypeError, RecursionError):
        raise ContractError("body.text", "hash") from None
    if _sha256("\n".join((event["job"], event["kind"], event["at"]))) != body["hash"]:
        raise ContractError("body.text", "hash")


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def check_scheduled_job(job, path):
    """Raise ContractError unless `job` is one of `schedules.jobs` (ADR-0071, ADR-0074)."""
    job = _object(job, path)
    _text(job, "id", path, SCHEDULE_ID)
    name = _field(job, "name", path)
    if name is not None and not (
        isinstance(name, str)
        and 1 <= len(name) <= MAX_SCHEDULE_NAME
        and name.strip()
        and not any(unseen(character) for character in name)
    ):
        raise ContractError(f"{path}.name", "name")
    if _field(job, "schedule", path) is not None:
        check_schedule(job["schedule"], f"{path}.schedule")
    _choice(job, "state", path, JOB_STATES)
    _text(job, "next_run_at", path, DATETIME, nullable=True)
    _text(job, "last_run_at", path, DATETIME, nullable=True)
    _text(job, "last_result", path, CODE, nullable=True)
    if "definition" in job:
        _text(job, "definition", path, SHA256)
    if "events" in job:
        for item, at in _items(job, "events", path, MAX_JOB_EVENTS):
            if not matches(SHA256, item):
                raise ContractError(at, "pattern")
    if "failures_in_a_row" in job:
        _integer(job, "failures_in_a_row", path, 0, MAX_FAILURES_IN_A_ROW)


def check_schedule(schedule, path):
    kind = _field(_object(schedule, path), "kind", path)
    if kind == "cron":
        _text(schedule, "expression", path, CRON_EXPRESSION, 128)
    elif kind == "interval":
        _integer(schedule, "minutes", path, 1, 5_256_000)
    elif kind == "once":
        _text(schedule, "at", path, DATETIME)
    else:
        raise ContractError(f"{path}.kind", "enum")


def _check_inventory(inventory):
    path = "body.inventory"
    skills = _object(_field(inventory, "skills", path), f"{path}.skills")
    _integer(skills, "bundled_count", f"{path}.skills", 0, MAX_COUNT)
    _integer(skills, "unlisted_count", f"{path}.skills", 0, MAX_COUNT)
    for item, at in _items(skills, "items", f"{path}.skills", MAX_SKILLS):
        skill = _object(item, at)
        _text(skill, "name", at, NAME)
        _text(skill, "category", at, NAME, nullable=True)
        _choice(skill, "tier", at, TIERS)
        _text(skill, "hash", at, SHA256, nullable=True)
    if "bundled_names" in skills:
        for item, at in _items(skills, "bundled_names", f"{path}.skills", MAX_BUNDLED_NAMES):
            if not matches(NAME, item):
                raise ContractError(at, "pattern")
    for item, at in _items(inventory, "plugins", path, MAX_PLUGINS):
        plugin = _object(item, at)
        _text(plugin, "name", at, NAME)
        _text(plugin, "version", at, SEMVER, 64, nullable=True)
        _boolean(plugin, "enabled", at)
        _choice(plugin, "source", at, PLUGIN_SOURCES)
        _text(plugin, "revision", at, COMMIT, nullable=True)
    for item, at in _items(inventory, "connections", path, MAX_CONNECTIONS):
        connection = _object(item, at)
        _text(connection, "name", at, NAME)
        _choice(connection, "transport", at, TRANSPORTS)
        _boolean(connection, "enabled", at)
    model = _object(_field(inventory, "model", path), f"{path}.model")
    _text(model, "provider", f"{path}.model", PROVIDER_ID, nullable=True)
    _text(model, "model", f"{path}.model", MODEL_ID, nullable=True)
    _text(inventory, "memory_provider", path, NAME, nullable=True)
