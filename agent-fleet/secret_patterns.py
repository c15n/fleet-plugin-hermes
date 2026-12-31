"""Secrets in a skill, found by shape, before its files leave the agent (ADR-0063, ADR-0073,
ADR-0074).

The twin of Fleet's `src/domain/secret-patterns.ts`, rule by rule: Fleet searches again before it
stores anything, and the shared examples in `contracts/observe/v1/skill-contents/` hold the two
together. A net, not a proof: a password in a sentence has no shape. The result is a constant
code, never what was found.

The text can be hostile and up to 1 MiB, and the search runs inside the agent's process: every
pattern takes linear time, no run of characters can start again inside itself.
"""

import base64
import re

PRIVATE_KEY = "secret_private_key"
TOKEN = "secret_token"
ASSIGNMENT = "secret_assignment"
IN_URL = "secret_in_url"
# The most serious first.
CODES = (PRIVATE_KEY, TOKEN, ASSIGNMENT, IN_URL)

# Patterns over bytes: `\b`, `\d` and `\w` mean ASCII, as in Fleet's. White space is written out,
# and `\Z` is the end: Python's `$` also matches before a last line break, JavaScript's does not.
_SHAPES = {
    PRIVATE_KEY: (re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),),
    TOKEN: (
        # Fleet's own credentials
        re.compile(rb"\bfleet(?:login|session|agent|enrol|obs)?_[A-Za-z0-9_-]{43}"),
        # Anthropic, OpenAI and the many providers that copied `sk-`
        re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}"),
        re.compile(rb"\b[ps]k-lf-[A-Za-z0-9-]{8,}"),
        re.compile(rb"\b(?:gh[posur]_[A-Za-z0-9]{20,}|github_pat_\w{20,})"),
        re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
        re.compile(rb"\bgl(?:pat|dt|rt|cbt|ptt|ft|soat|agent)-[A-Za-z0-9_-]{20,}"),
        re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
        re.compile(rb"\bAIza[0-9A-Za-z_-]{35}"),
        # Telegram's bot tokens
        re.compile(rb"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
        # A JSON Web Token, by its second part: from the first it would take quadratic time.
        re.compile(rb"[A-Za-z0-9_-]{8}\.eyJ[A-Za-z0-9_-]{8,}\."),
        re.compile(rb"Bearer[ \t\n\r\f\v]+[A-Za-z0-9._~+/=-]{16,}"),
    ),
    IN_URL: (
        # Not a password of only `*` before the host: Hermes has already removed it (ADR-0074).
        re.compile(
            rb"://[^/ \t\n\r\f\v:@]+:"
            rb"(?!\*+@[^/ \t\n\r\f\v@\"'`<>\\]*(?:[/ \t\n\r\f\v\"'`<>\\]|\Z))"
            rb"[^/ \t\n\r\f\v@]+@"
        ),
        re.compile(
            rb"[?&](?:token|key|secret|sig|api_key|access_token)=[A-Za-z0-9._~%+/=-]{16,}",
            re.IGNORECASE,
        ),
    ),
}

# A name that ends like a secret's (English or German), `=`, `:` or a table's `|`, and the value:
# in quotes, in backticks, or up to a space; Markdown may set either in bold, italics or code. The
# value is only looked at, not consumed: inside one that is no secret may stand one that is.
_ASSIGNED = re.compile(
    rb"(?:token|secret(?:[ _-]?(?:access[ _-]?)?key)?|passwor[dt]|passwd|kennwort|api[ _-]?key)"
    rb"[\"'`*_]{0,4}[ \t]{0,8}(:=|=>|[:=|])[*_]{0,3}[ \t]{0,8}[*_]{0,3}"
    rb"(?=(?:\"([^\"\n]{1,200})\"|'([^'\n]{1,200})'|`([^`\n]{1,200})`"
    rb"|([^ \t\n\r\f\v\"'`,;)\]}]{1,200})))",
    re.IGNORECASE,
)
# `?token=` in an address, also as HTML writes it: the rule for addresses is stricter.
_IN_ADDRESS = re.compile(rb"(?:[?&]|&amp;|&#x26;|&#38;)[A-Za-z0-9_-]{0,32}\Z", re.IGNORECASE)
_TABLE_ROW = re.compile(rb"[ \t>]{0,8}\|")
# `curl -u user:password`, on one line.
_CURL_USER = re.compile(
    rb"\bcurl\b[^\n]{0,300}?[ \t](?:-u[ \t]{0,4}|--user[ \t=]{1,4})[\"']?"
    rb"[^ \t\n\"':]{1,100}:([^ \t\n\"']{1,200})"
)
# `Basic` is an ordinary word: only what decodes to `user:password` counts.
_BASIC = re.compile(rb"\bBasic[ \t]+([A-Za-z0-9+/]{8,400}={0,2})")
_PRINTABLE = re.compile(rb"[\x20-\x7e]+")

# A variable, a call, a template, a path or an address: it says where the secret is. (`env` stands
# last: before another alternative Hermes' security scan of plugins takes it for a shell's pipe.)
_REFERENCE = re.compile(
    rb"^(?:[$<{[(/]|~/|\.{1,2}/|%[A-Za-z0-9_]{1,100}%\Z)|://|\$\{|\$\("
    rb"|environ|getenv|import\.meta|process\.env",
    re.IGNORECASE,
)
# Nothing but one variable, with or without a default: what stands inside is no assignment.
_WHOLE_VARIABLE = re.compile(rb"\$\{[^{}]{1,198}\}?")
# Code, not a value: `settings.api_key2`, `load(…`, `keys[…`. Not in quotes.
_EXPRESSION = re.compile(
    rb"[(\[]|^[A-Za-z_][A-Za-z0-9_]{0,100}(?:\.|->|::)[A-Za-z_][A-Za-z0-9_.]{0,100}\Z"
)
_VARIABLE_NAME = re.compile(rb"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_PLACEHOLDER = re.compile(
    rb"your|example|change[_-]?me|placeholder|redacted|xxx|\.\.\.|\*\*\*|<[^>]{0,100}>",
    re.IGNORECASE,
)
# What examples write for a password.
_EXAMPLE_PASSWORD = re.compile(rb"pass|password|passwd|pw|pwd|secret|token", re.IGNORECASE)
_DIGIT = re.compile(rb"[0-9]")


def _is_table_row(text, index):
    """Whether what follows `index` stands in a table: its line begins with `|`. Elsewhere `|`
    is a pipe. Looks back a bounded way, never a whole long line."""
    before = text[max(0, index - 300) : index]
    start = before.rfind(b"\n") + 1
    if start == 0 and index > 300:
        return False
    return _TABLE_ROW.match(before, start) is not None


def _is_mentioned(value):
    return _REFERENCE.search(value) is not None or _PLACEHOLDER.search(value) is not None


def _is_literal_secret(value):
    """A literal that may well be a secret: seven characters or more, a digit, no space."""
    return (
        len(value) >= 7
        and _DIGIT.search(value) is not None
        and b" " not in value
        and b"\t" not in value
        and not _is_mentioned(value)
        and _VARIABLE_NAME.fullmatch(value) is None
    )


def _has_assignment(text):
    skip_to = 0
    for match in _ASSIGNED.finditer(text):
        if match.start() < skip_to:
            continue
        separator, double, single, ticked, bare = match.groups()
        # In backticks stands code as often as a value: the same exceptions as without quotes.
        unquoted = ticked if ticked is not None else bare
        value = next((v for v in (double, single, unquoted) if v is not None), b"")
        if _WHOLE_VARIABLE.fullmatch(value):
            skip_to = match.end() + len(value)
            continue
        if unquoted is not None and _EXPRESSION.search(unquoted):
            continue
        if not _is_literal_secret(value):
            continue
        if separator == b"|" and not _is_table_row(text, match.start()):
            continue
        if _IN_ADDRESS.search(text[max(0, match.start() - 40) : match.start()]):
            continue
        return True
    return False


def _is_written_password(value):
    """The password of `user:password` where it is written out: six characters or more."""
    return (
        len(value) >= 6
        and not _is_mentioned(value)
        and _EXAMPLE_PASSWORD.fullmatch(value) is None
    )


def _has_curl_password(text):
    return any(_is_written_password(m.group(1)) for m in _CURL_USER.finditer(text))


def _has_basic_credentials(text):
    for match in _BASIC.finditer(text):
        encoded = match.group(1)
        if len(encoded) % 4 != 0:
            continue
        try:
            decoded = base64.b64decode(encoded)
        except ValueError:
            continue
        if _PRINTABLE.fullmatch(decoded) is None:
            continue
        colon = decoded.find(b":")
        if colon > 0 and _is_written_password(decoded[colon + 1 :]):
            return True
    return False


_MORE = {TOKEN: (_has_basic_credentials,), ASSIGNMENT: (_has_assignment, _has_curl_password)}


def _holds(code, text):
    return any(shape.search(text) for shape in _SHAPES.get(code, ())) or any(
        rule(text) for rule in _MORE.get(code, ())
    )


def find_secret(data):
    """The kind of secret `data` seems to hold, the most serious first, or None. Text with NUL
    bytes is read a second time without them: UTF-16, as Windows tools write it."""
    texts = [data, data.replace(b"\0", b"")] if b"\0" in data else [data]
    for code in CODES:
        if any(_holds(code, text) for text in texts):
            return code
    return None
