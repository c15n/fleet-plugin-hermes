"""What the profile's recurring cron jobs do, and why one failed or was paused (ADR-0074).

Of each job this makes one text of what it does (its definition) and one each of its last failed run,
last failed delivery and last pause, as Fleet's contract takes them. The report names them by their
hash alone. The texts stay here, in memory, until the next report is made: Hermes may have overwritten
them by then. When Fleet asks for one, `uploads.py` sends that very text. Nothing here sends anything,
writes a file or logs.

Never in a text: whatever a successful run said, `origin`, a chat, the schedule as it was typed, an
address beyond its host, and nothing at all of a job that runs once.

Only the text concerned is held back, not its job: a fixed word stands in its place. The search for
secrets is Fleet's own, over the very text that would be sent, because Fleet refuses the whole of a
definition in which it finds one. A text is searched again only when it has changed.
"""

import hashlib
import json
import re
from datetime import timezone
from json.decoder import scanstring
from urllib.parse import urlsplit

from . import chat_ids, contract, job_scripts, schedules, secret_patterns

# All texts of one report together; a job past that carries no hash.
MAX_KEPT_BYTES = 8 * 1024 * 1024
# One upload as Fleet takes it. The one refusal Fleet could not note, and so would ask for ever.
MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_TEXT_BYTES = 64 * 1024  # one prompt or script
MAX_SHORT = 2048  # characters of any other text; Fleet takes 4,096 UTF-16 units
MAX_LISTED = 100  # skills or toolsets of one job
# Of an error or a reason. Hermes 0.22.7 keeps a script's whole output there: it is searched whole
# up to here, which holds the agent's process up for a tenth of a second at the very worst.
MAX_SAID_BYTES = 256 * 1024
MAX_SHOWN = 2000  # characters of it that are kept
MASKED_AGAIN = 5  # times, until a text that was cut names no chat any more

RUN_FAILED = "run_failed"
DELIVERY_FAILED = "delivery_failed"
PAUSED = "paused"

# Where a job delivers: Hermes' own words and its platforms. Anything else is `other`: a name in
# this field may as well be a chat's (`telegram:Anna, Ben`).
PLACES = frozenset(
    "local origin all inbox room bot-chat telegram discord whatsapp whatsapp_cloud slack signal"
    " mattermost matrix email sms bluebubbles imessage teams google_chat irc line ntfy simplex feishu"
    " wecom weixin dingtalk qqbot yuanbao photon buzz raft a2a relay webhook msgraph_webhook"
    " api_server".split()
)
OTHER_PLACE = "other"

_HOST = re.compile(r"[A-Za-z0-9._\[\]:-]{1,262}")
# An `@` past the host: what looks like the host may be half a password. Only `/@name` right in a
# path is an ordinary address, and only where nothing that may be a password stands before it.
_USER_LATER = re.compile(r"[^/]@|[?#][^@]*@")
# Of these a job's definition holds the hash too when they are held back (`_checked`).
_HASHED = ("prompt", "content")
_NEVER_SEARCHED = ("schedule",)  # numbers and words of a fixed grammar


class Contents:
    """The texts behind the hashes of one report. Used by the reporter's thread alone."""

    def __init__(self):
        self.forget()

    def forget(self):
        self.texts = {}  # hash -> the very text, in UTF-8
        self._size = 0
        self._full = False
        self._before, self._made = {}, {}  # what the search made of a text, by what it was made of
        self._home = None

    def start(self, home):
        """A new report begins: the last one's texts are gone."""
        before = self._made
        self.forget()
        self._home, self._before = home, before

    def hashes(self, entry, job):
        """`definition` and `events` of a recurring job for the report, those there are. `entry` is
        Hermes' record, `job` what the report says of it. Neither costs the other."""
        if self._full:
            return {}
        try:
            definition = self._definition(entry, job["schedule"])
        except Exception:
            definition = None
        events = []
        for happened in (_failed_run, _failed_delivery, _pause):
            try:
                event = self._event(job["id"], *happened(entry))
            except Exception:  # there is none, or it cannot be told
                continue
            if event is not None:
                events.append(event)
        made = ([definition] if definition is not None else []) + events
        size = sum(len(text) for _digest, text in made)
        if self._size + size > MAX_KEPT_BYTES:
            self._full = True  # and nothing more is read or searched for this report
            return {}
        self._size += size
        self.texts.update(made)
        found = {} if definition is None else {"definition": definition[0]}
        return {**found, "events": [digest for digest, _text in events]} if events else found

    def keep(self, block):
        """Only the texts this report names are kept: it may have had no room for every hash."""
        jobs = block["jobs"] if block is not None else ()
        named = {job.get("definition") for job in jobs}
        named.update(digest for job in jobs for digest in job.get("events", ()))
        self.texts = {digest: text for digest, text in self.texts.items() if digest in named}
        self._before = {}

    def content(self, digest):
        """The body for Fleet: the very text the newest report was made from. None for a hash that
        report did not name."""
        text = self.texts.get(digest)
        return None if text is None else {"hash": digest, "text": text.decode("utf-8")}

    def _once(self, raw, make):
        """`make()`, or what it gave for the same `raw` text when the last report was made."""
        key = _sha256(raw)
        if key not in self._made:
            self._made[key] = self._before[key] if key in self._before else make()
        return self._made[key]

    # ---- what a job does -----------------------------------------------------------------

    def _definition(self, entry, schedule):
        """`(hash, text)`, or None. The order of the fields is part of the hash: changing it, or
        what a field holds, makes a new version of every job."""
        found = {
            "name": _own_name(entry),
            "prompt": _long(entry.get("prompt")),
            "skills": _several(_skills(entry)) or None,
            "schedule": schedule,
            "timezone": _short(entry.get("timezone")),
            "grace_minutes": _whole(entry.get("grace_minutes"), 0, 24 * 60),
            # Since Hermes 1.0.8: a run starts up to so much later. None and 0 are the same, and it
            # counts for cron expressions alone.
            "jitter_seconds": _whole(entry.get("jitter_seconds"), 1, 24 * 60 * 60)
            if schedule["kind"] == "cron" else None,
            "catch_up": _switch(entry.get("catch_up")),
            "repeats": schedules.repeats(entry),
            "model": _short(entry.get("model")),
            "provider": _short(entry.get("provider")),
            "model_host": _host(entry.get("base_url")),
            "reasoning_effort": _short(entry.get("reasoning_effort")),
            # An empty list is a choice: no tool at all.
            "toolsets": _several(entry.get("enabled_toolsets")),
            "no_agent": True if entry.get("no_agent") else None,
            "script": self._script(entry.get("script")),
            "monitor_script": self._script(entry.get("monitor_script")),
            "monitor_host": _host(entry.get("monitor_url")),
            "interpreter": _short(entry.get("interpreter")),
            "workdir": _short(entry.get("workdir")),
            "context_from": _job_ids(entry.get("context_from")),
            "attach_to_session": _switch(entry.get("attach_to_session")),
            "wrap_response": _switch(entry.get("wrap_response")),
            "delivery": _places(entry.get("deliver")),
            "failure_delivery": _places(entry.get("failure_deliver")),
        }
        found = {key: value for key, value in found.items() if value is not None}
        raw = _json(found)
        text = self._once(raw, lambda: _searched(found, raw))
        return None if text is None else (_sha256(text), text)

    def _script(self, named):
        if named is None or (isinstance(named, str) and not named.strip()):
            return None  # a blank is no script to Hermes either
        if not isinstance(named, str):
            return {"name": _withheld("unreadable"), "content": _withheld("unreadable")}
        if len(named) > MAX_SHORT:  # finding a path takes quadratic time
            return {"name": _withheld("too_large"), "content": _withheld("unreadable")}
        try:
            name, data = job_scripts.read(self._home, named.strip())
        except job_scripts.Refused as refused:
            return {"name": _short(named), "content": _withheld(refused.code)}
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return {"name": _short(name), "content": _withheld("not_text", data)}
        # An empty one is a script too, unlike an empty prompt.
        return {"name": _short(name), "content": _checked(text, data)}

    # ---- what happened to it ---------------------------------------------------------------

    def _event(self, job_id, kind, moment, said, result, count):
        """`(hash, text)`, or None. The hash is over job, kind and time alone: the same failure is
        one event, whatever is said of it later."""
        at = moment.astimezone(timezone.utc).isoformat(timespec="microseconds")
        event = {"job": job_id, "kind": kind, "at": at.replace("+00:00", "Z")}
        more = {"result": result, "failures_in_a_row": count}
        event |= {key: value for key, value in more.items() if value is not None}
        code = _unfit(said)
        if code is not None:
            text = _told({**event, "text": _withheld(code)})
        else:
            raw = _json({**event, "text": said})
            text = self._once(raw, lambda: _told({**event, "text": _shown(said)}))
        return None if text is None else (_sha256(f"{job_id}\n{kind}\n{event['at']}".encode()), text)


# ---- the search ----------------------------------------------------------------------------


def decoded(text):
    """What a JSON text says, for a search, in Fleet's two forms (`decodedTexts` in
    `src/domain/job-content.ts`): every key beside its value, and every string by itself."""
    pairs, alone, at = [], [], 0
    while (start := text.find('"', at)) != -1:
        said, end = scanstring(text, start + 1)
        beside = _BROKEN.sub("", said).strip(_BLANK).replace('"', "'")
        pairs += (_OUTSIDE.sub("", text[at:start]), f'"{beside}" ')
        alone.append(said)
        at = end
    pairs.append(_OUTSIDE.sub("", text[at:]))
    return "".join(pairs), '\n"\n'.join(alone)


_BROKEN = re.compile(r"[\0\t\n\v\f\r]+")
_OUTSIDE = re.compile(r"[ \t\n\r\[\]]+")
# What JavaScript's `trim` takes away.
_BLANK = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def secret_in(text):
    """The kind of secret a JSON text seems to hold, the most serious first, or None."""
    found = {
        secret_patterns.find_secret(said.encode("utf-8", "surrogatepass")) for said in decoded(text)
    }
    return next((code for code in secret_patterns.CODES if code in found), None)


def refused_event(text):
    """The code with which Fleet's own check would refuse an event, or None."""
    code = secret_in(text)
    if code is None and any(chat_ids.mask(said) != said for said in decoded(text)):
        code = "chat_id"
    return code


def _searched(definition, raw):
    """The definition as it may leave, in UTF-8, or None. Most hold no secret: then one search was
    enough, and only otherwise each text is searched for itself."""
    if secret_in(raw.decode("utf-8")) is not None:
        definition = {
            key: value if key in _NEVER_SEARCHED else _without_secrets(key, value)
            for key, value in definition.items()
        }
        raw = _json(definition)
        if secret_in(raw.decode("utf-8")) is not None:
            return None  # one that only the texts together make
    upload = _json({"hash": _sha256(raw), "text": raw.decode("utf-8")})
    return raw if len(upload) <= MAX_UPLOAD_BYTES else None


def _without_secrets(key, value):
    if isinstance(value, dict):
        return {inner: _without_secrets(inner, one) for inner, one in value.items()}
    if isinstance(value, list):
        held = [_without_secrets(key, one) for one in value]
        # Ids of other jobs: Fleet takes nothing else in their place.
        return [one for one in held if isinstance(one, str)] if key == "context_from" else held
    if not isinstance(value, str):
        return value
    code = secret_in(_json({key: value}).decode("utf-8"))
    if code is None:
        return value
    return _withheld(code, value.encode("utf-8") if key in _HASHED else None)


def _shown(said):
    """What may be kept of an error or a reason. Searched whole, then its chats masked, then cut: a
    cut can leave what looks like a chat again."""
    code = secret_in(_json({"text": said}).decode("utf-8"))
    if code is not None:
        return _withheld(code)
    text = chat_ids.mask(said)
    for _ in range(MASKED_AGAIN):
        cut = text[:MAX_SHOWN]
        text = chat_ids.mask(cut)
        if text == cut:
            return cut
    return _withheld("chat_id")


def _told(event):
    """The event in UTF-8 if Fleet's own check finds nothing in it, else without its text, else
    None."""
    raw = _json(event)
    code = refused_event(raw.decode("utf-8"))
    if code is None:
        return raw
    raw = _json({**event, "text": _withheld(code)})
    return raw if refused_event(raw.decode("utf-8")) is None else None


# ---- the fields ----------------------------------------------------------------------------


def _json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _withheld(code, data=None):
    return {"withheld": code} if data is None else {"withheld": code, "hash": _sha256(data)}


def _long(value):
    """A prompt: whole, or why not."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        return _withheld("unreadable")
    if not value.strip():
        return None
    return _checked(value, value.encode("utf-8", "surrogatepass"))


def _checked(text, data):
    if len(data) > MAX_TEXT_BYTES:
        return _withheld("too_large", data)
    return text if _is_text(text) else _withheld("not_text", data)


def _is_text(value):
    """Without NUL and without half a character: neither can be kept as text."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return "\0" not in value


def _short(value):
    if value is None:
        return None
    if not isinstance(value, str):
        return _withheld("unreadable")
    value = value.strip()
    if not value:
        return None
    if len(value) > MAX_SHORT:
        return _withheld("too_large")
    return value if _is_text(value) else _withheld("not_text")


def _several(values):
    if not isinstance(values, list):
        return None
    if len(values) > MAX_LISTED:
        return [_withheld("too_large")]
    return [text for value in values if (text := _short(value)) is not None]


def _skills(entry):
    """As Hermes reads them (`_normalize_skill_list`): a list, one name, or the older field."""
    skills = entry.get("skills")
    if skills is None:
        skills = entry.get("skill")
    return [skills] if isinstance(skills, str) else skills


def _own_name(entry):
    """The name the report shows, so never one Hermes made from the prompt: of a secret in it the
    cut would leave a piece."""
    name, code = schedules.name_of(entry)
    return name if code is None else _withheld(code)


def _switch(value):
    return value if isinstance(value, bool) else None


def _whole(value, low, high):
    """A whole number within what Hermes or Fleet takes; else Hermes uses its own, and so it is unset."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= high else None


def _host(address):
    """The host of an address, with its port: no user, no path, no query."""
    if address is None or address == "":
        return None
    if isinstance(address, str) and len(address) > MAX_SHORT:
        return _withheld("too_large")  # `urlsplit` may take quadratic time
    try:
        parts = urlsplit(address if "://" in address else f"//{address}")
        # What is no number is no port, but maybe a password: a ValueError.
        host, _port = parts.netloc.rpartition("@")[2], parts.port
        later = address.split(parts.netloc, 1)[1]
    except (AttributeError, TypeError, ValueError, IndexError):
        return _withheld("unreadable")
    hidden = _USER_LATER.search(later) or (":" in host and "@" in later)
    if hidden or not contract.matches(_HOST, host):
        return _withheld("unreadable")
    return host


def _job_ids(value):
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list):
        return None
    return [one for one in values[:MAX_LISTED] if contract.matches(contract.SCHEDULE_ID, one)] or None


def _places(value):
    """The platforms something is delivered to, each once and never its chat: another chat makes no
    new version."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return None
    words = [
        part.partition(":")[0].strip().lower()
        for one in value[:MAX_LISTED]
        if isinstance(one, str)
        for part in one[:MAX_SHORT].split(",")
    ]
    return list(dict.fromkeys(w if w in PLACES else OTHER_PLACE for w in words if w)) or None


def _unfit(said):
    if not isinstance(said, str):
        return "unreadable"
    if not _is_text(said):
        return "not_text"
    return "too_large" if len(said.encode("utf-8")) > MAX_SAID_BYTES else None


# ---- what happened: `(kind, moment, said)`, or an exception where there is none --------------


def _failed_run(entry):
    """`last_failure`, which Hermes keeps after a later success. Result and count are the last run's:
    they belong to it only while it is the last one."""
    failure = entry["last_failure"]
    result, count = None, None
    if entry.get("last_run_at") == failure["at"]:
        result, count = schedules.code_of(entry.get("last_status")), schedules.failures_of(entry)
    return RUN_FAILED, schedules.moment_of(failure["at"]), failure.get("detail"), result, count


def _failed_delivery(entry):
    """The error of the last run's delivery. Hermes 1.0 keeps an older one while a run says nothing
    or its delivery is still queued: then it is not this run's, and its time is not known."""
    error, status = entry["last_delivery_error"], entry.get("last_status")
    old = status == "delivery_queued" or (entry.get("last_run_silent") and status != "delivery_failed")
    if old or error is None or error == "":
        raise ValueError
    at = schedules.moment_of(entry.get("last_run_at"))
    return DELIVERY_FAILED, at, error, schedules.code_of(status), None


def _pause(entry):
    if not entry["paused_reason"]:
        raise ValueError
    return PAUSED, schedules.moment_of(entry.get("paused_at")), entry["paused_reason"], None, None
