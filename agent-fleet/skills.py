"""The files of a skill Fleet asked for (ADR-0063, ADR-0073).

Fleet's answer to a report may name up to five hashes. Only a hash of the report just sent is
looked at, and only one of a skill the agent wrote or changed itself. Its folder is read once, by
the walk that makes the hash: no hidden file, no link. What was read must make the hash that was
asked for, or nothing leaves. So the files that leave are exactly those Fleet asked for.

A skill that is too large, holds what looks like a secret or cannot be sent is answered with a
constant code. Nothing of a skill is ever logged, not even its name.

`uploads.py` sends what this makes.
"""

import base64
import hashlib

from . import contract, inventory, secret_patterns

SKILL_FILE = "SKILL.md"


def offered(body, places):
    """Where the skills of this very report lie, by hash: those Fleet may ask for."""
    listed = {
        item["hash"]
        for item in body["inventory"]["skills"]["items"]
        if item["tier"] in contract.COLLECTED_TIERS
    }
    return {digest: place for digest, place in places.items() if digest in listed}


def content(place, digest):
    """The body for Fleet: every visible file of the skill, or why it is held back. None when it lies
    nowhere (`place`), or its files do not make `digest` (any more)."""
    if place is None:
        return None
    code, files = _read(place, digest)
    if code is not None:
        return {"hash": digest, "withheld": code}
    if files is None:
        return None
    return {
        "hash": digest,
        "files": [
            {
                "path": path,
                "executable": executable,
                "content": base64.b64encode(data).decode("ascii"),
            }
            for path, data, executable in files
        ],
    }


def _read(place, digest):
    """`(code, None)`, `(None, files)`, or `(None, None)` when the files are others by now."""
    if not place.relative.parts:
        # A SKILL.md in the skills directory itself: "the skill" would be every skill.
        return "unreadable", None
    found, files, size = hashlib.sha256(), [], 0
    try:
        for path, data, executable in inventory.visible_files(place.directory):
            inventory.add_file(found, path, data)
            size += len(data)
            if size > contract.MAX_SKILL_BYTES:
                files.clear()  # read on for the hash only
            else:
                files.append((path, data, executable))
    except (OSError, inventory.SkillTooLarge):
        return None, None
    if found.hexdigest() != digest:
        return None, None
    if size > contract.MAX_SKILL_BYTES:
        return "too_large", None
    if not all(contract.is_skill_path(path) for path, _data, _executable in files):
        return "name_unsupported", None
    if SKILL_FILE not in (path for path, _data, _executable in files):
        return "unreadable", None  # it is a link: the files here are not the whole skill
    secrets = {
        secret_patterns.find_secret(text)
        for path, data, _executable in files
        for text in (path.encode("utf-8"), data)
    }
    return next((code for code in secret_patterns.CODES if code in secrets), None), files
