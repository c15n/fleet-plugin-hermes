"""Ids of chats in the text of a cron job's event, masked before it leaves the agent (ADR-0074): a
failed delivery names its chat, `(target telegram:-100...:55)`.

The twin of Fleet's `src/domain/chat-ids.ts`, pattern by pattern: Fleet refuses a text in which an id
is left, and the shared examples in `contracts/observe/v1/job-contents/` hold the two together. A
net, not a proof: a number alone, or a name, is not known for a chat.

The text can be hostile and large, and this runs inside the agent's process: every pattern takes
linear time. Every character class is written out, because Python's and JavaScript's differ.
"""

import re

MASK = "***"

# What an id may be made of ends at a space, a comma, a quote, a bracket or `&`, and never with
# `:`, `;` or `.`, which belong to the sentence.
_ID = r"([^ \t\n\r\f\v,'\"`)\]}<>&]*[^ \t\n\r\f\v,'\"`)\]}<>&:;.])"

_NAMED = tuple(
    re.compile(before + _ID, re.ASCII | re.IGNORECASE)
    for before in (
        # `telegram:-100123:55`: the platforms Hermes delivers to. Not `line`: also `line:12`.
        r"\b((?:telegram|discord|whatsapp(?:_cloud)?|slack|signal|mattermost|matrix|email|sms"
        r"|bluebubbles|imessage|teams|google_chat|irc|ntfy|simplex|feishu|wecom|weixin|dingtalk"
        r"|qqbot|yuanbao|photon|buzz|raft|a2a|relay|webhook|msgraph_webhook|api_server|room|inbox"
        r"|bot[_-]chat):)",
        # Any other platform, where Hermes' sentences name a target. Not an address.
        r"\b((?:target|to|for|deliver=)[ ]?['\"`]?[a-z][a-z0-9_-]{0,63}:)(?!/)",
        # `chat_id=...`, `"thread_id": "..."`, `thread_id 55`. After a space alone only what
        # begins like an id: `chat_id is missing` stays. Nor `None` and `null`, also where a cut
        # left only their beginning.
        r"((?:chat|thread|topic|channel|room|group|guild|server|user|contact|recipient|conversation)"
        r"[ _-]?ids?[\"'`]?(?:[ \t]{0,4}[=:][ \t]{0,4}[\"'`\[(]{0,2}(?!n(?:one?|ull?|[ou])?\b)"
        r"|[ \t]{1,4}[\"'`]?(?=[-+]?[0-9]|[$!#@])))",
    )
)

# Ids known by their form wherever they stand.
_BY_FORM = tuple(
    re.compile(form)
    for form in (
        # Telegram's groups and channels
        r"(?<![A-Za-z0-9_.-])-[0-9]{9,}(?![A-Za-z0-9_])",
        # Discord's
        r"(?<![A-Za-z0-9_.-])[0-9]{17,}(?![A-Za-z0-9_-])",
        # a telephone number
        r"(?<![A-Za-z0-9_.+-])\+[0-9]{8,}(?![A-Za-z0-9_])",
        # Slack's channels and users
        r"(?<![A-Za-z0-9_])[CDGUW]0[A-Z0-9]{7,11}(?![A-Za-z0-9_])",
        # Matrix' rooms and users
        r"[!#@][A-Za-z0-9._=/-]{1,255}:[A-Za-z0-9-]{1,63}\.[A-Za-z0-9.-]{1,255}",
        # e-mail addresses, and WhatsApp's ids, which look like them
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@(?:lid(?![A-Za-z0-9_.-])"
        r"|[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}(?![A-Za-z0-9_]))",
    )
)


def _masked(match):
    """`***`, or what a cut left of it, is no id: masking twice changes nothing."""
    return match.group(0) if not match.group(2).strip("*") else match.group(1) + MASK


def mask(text):
    """`text` with every id of a chat in it replaced by `***`; the platform's name stays."""
    for pattern in _NAMED:
        text = pattern.sub(_masked, text)
    for form in _BY_FORM:
        text = form.sub(MASK, text)
    return text
