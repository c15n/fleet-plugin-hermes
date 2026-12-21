"""Enrol this agent with Fleet, show the enrolment, end it.

Two ways, one code:

    hermes -p <profile> agent-fleet enrol https://fleet.example.com
    python3 <profile home>/plugins/agent-fleet/enrol.py https://fleet.example.com

and, inside Hermes only, every profile of the installation at once (ADR-0052, siblings.py):

    hermes agent-fleet enrol https://fleet.example.com --all-profiles

The second needs no Hermes at all. Both ask for the enrolment code, or read it from
standard input. A code on the command line is refused: other users of the machine can see
it there and the shell keeps it. Nothing given on the command line is ever printed back.
"""

import getpass
import os
import sys
import uuid

if not __package__:  # run as a script: load the plugin as the package it is
    import importlib.util

    _directory = os.path.dirname(os.path.abspath(__file__))
    _spec = importlib.util.spec_from_file_location(
        "agent_fleet",
        os.path.join(_directory, "__init__.py"),
        submodule_search_locations=[_directory],
    )
    _package = importlib.util.module_from_spec(_spec)
    sys.modules["agent_fleet"] = _package
    _spec.loader.exec_module(_package)
    __package__ = "agent_fleet"

from . import PLUGIN_NAME, __version__, contract, inventory, state, transport  # noqa: E402

WORDS = "agent_fleet_words"
COMMANDS = ("enrol", "status", "unenrol")

USAGE = """\
usage: enrol [--replace] <fleet address>   enrol this agent (asks for the enrolment code)
       enrol <fleet address> --all-profiles
                                           install and enrol every profile (inside Hermes)
       status                              show whether it is enrolled and the last result
       unenrol                             forget the enrolment on this machine
"""

REFUSALS = {
    "all_profiles_needs_hermes": (
        "--all-profiles runs inside Hermes: hermes agent-fleet enrol <fleet address> "
        "--all-profiles. Without Hermes, enrol each profile with its own enrol.py."
    ),
    "address_invalid": "The Fleet address must look like https://fleet.example.com, without a path.",
    "already_enrolled": "This agent is enrolled already. Add --replace to enrol it again.",
    "code_in_arguments": (
        "Never put the enrolment code on the command line: other users can see it and the "
        "shell keeps it. Nothing was sent. Revoke that code in Fleet, create a new one and "
        "enter it when asked, or pipe it in."
    ),
    "code_malformed": "That is not an enrolment code (fleetenrol_ and 43 characters).",
    "data_dir_not_writable": (
        "The plugin's data directory cannot be written, so the agent could not keep its "
        "token. The code was not used."
    ),
    "enrolment_refused": (
        "Fleet refused the code. It may be used, expired or revoked, this agent may be "
        "enrolled already, or the code belongs to another installation."
    ),
    "install_id_not_writable": (
        "The installation's id cannot be written in the root profile's data directory. The "
        "code was not used."
    ),
    "install_id_unreadable": (
        "The installation's id in the root profile's data directory is damaged. The code was "
        "not used."
    ),
    "not_installed_here": (
        "Run the enrol.py that lies in the profile's own plugins directory: it belongs to "
        "that profile."
    ),
    "profile_name_unsupported": (
        "Fleet accepts profile names of lower-case letters, digits and single hyphens only."
    ),
    "token_not_kept": (
        "Fleet accepted the code but the token could not be written. Revoke this agent's "
        "token in Fleet and enrol it again with a new code."
    ),
    "wrong_user": (
        "Run this as the user who owns the profile, not as root: the agent could not read "
        "the enrolment otherwise."
    ),
}


class Refusal(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def setup(parser):
    """Hermes hands over the command's own parser. Its words are taken as they are, because
    argparse would print an argument it does not know, and that may be the code."""
    original = parser.parse_known_args

    def parse_known_args(args=None, namespace=None):
        found, _rest = original([], namespace)
        setattr(found, WORDS, list(args or []))
        return found, []

    parser.parse_known_args = parse_known_args


def run(words, profile, inside_hermes):
    """Carry out one command. Returns the exit status; prints constant texts only."""
    words = [str(word) for word in words]
    if words and words[0] in COMMANDS:
        command, words = words[0], words[1:]
    else:
        command = None if inside_hermes else "enrol"
    if any("fleetenrol_" in word for word in words) or "--code" in words:
        return _refuse("code_in_arguments")
    if command is None or not words and command == "enrol" or {"-h", "--help"} & set(words):
        print(USAGE, end="")
        return 0 if {"-h", "--help"} & set(words) else 2
    try:
        if command == "enrol":
            replace = "--replace" in words
            everyone = "--all-profiles" in words
            addresses = [word for word in words if word not in ("--replace", "--all-profiles")]
            if len(addresses) != 1 or addresses[0].startswith("-") or (replace and everyone):
                print(USAGE, end="")
                return 2
            if everyone:
                return enrol_all(addresses[0], profile, inside_hermes)
            enrol(addresses[0], profile, replace, inside_hermes)
            print(
                f"Enrolled as {profile.native_key}. A running gateway sends the first report "
                "within two minutes."
            )
        elif words:
            print(USAGE, end="")
            return 2
        elif command == "status":
            status(profile)
        else:
            unenrol(profile)
    except Refusal as refusal:
        return _refuse(refusal.code)
    except KeyboardInterrupt:
        print("Cancelled.")
        return 130
    return 0


def _refuse(code):
    print(f"Not enrolled ({code}). {REFUSALS.get(code, 'Fleet could not be reached. Try again.')}")
    return 1


def _read_code():
    """From a prompt that does not echo, or one line of standard input."""
    if sys.stdin is None:
        raise Refusal("code_malformed")
    if sys.stdin.isatty():
        text = getpass.getpass("Enrolment code: ")
    else:
        text = sys.stdin.readline(512)
    code = text.strip()
    if not contract.matches(contract.ENROLMENT_CODE, code):
        raise Refusal("code_malformed")
    return code


def enrol_all(address, running, inside_hermes):
    """Every profile of the installation (ADR-0052). Names and constant words only."""
    if not inside_hermes:
        print(f"Not enrolled (all_profiles_needs_hermes). {REFUSALS['all_profiles_needs_hermes']}")
        for name in _profile_names(running.root):
            print(f"  python3 {running.root if name == 'default' else running.root / 'profiles' / name}"
                  f"/plugins/{PLUGIN_NAME}/enrol.py <fleet address>")
        return 1
    if transport.normalize_url(address) is None:
        raise Refusal("address_invalid")
    from . import siblings  # the one module that starts a process; never on the reporter's path

    def enrol_one(profile, code, replace):
        enrol(address, profile, replace, inside_hermes, code)

    outcome = siblings.setup_all(running, enrol_one, _read_code)
    for line in outcome.lines():
        print(line)
    return 1 if outcome.left else 0


def _profile_names(root):
    """The installation's profile names without Hermes: directories below `profiles/`."""
    names = ["default"]
    try:
        names += sorted(
            entry.name
            for entry in os.scandir(root / "profiles")
            if entry.is_dir(follow_symlinks=False)
            and contract.matches(contract.PROFILE_NAME, entry.name)
        )
    except OSError:
        pass
    return names


def enrol(address, profile, replace, inside_hermes, code=None):
    """Exchange a code for this agent's token and keep it. Everything that can fail on this
    machine is tried before the code is sent, because a code works only once. `code`: one the
    caller asked for already (`--all-profiles`)."""
    origin = transport.normalize_url(address)
    if origin is None:
        raise Refusal("address_invalid")
    if not contract.matches(contract.SLUG, profile.native_key, 63):
        raise Refusal("profile_name_unsupported")
    if hasattr(os, "geteuid") and os.geteuid() == 0 and _owner(profile.home) != 0:
        raise Refusal("wrong_user")
    directory = profile.data_dir
    if not replace and state.load_enrolment(directory, profile.native_key) is not None:
        raise Refusal("already_enrolled")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        reservation = state.Reservation(directory / state.ENROLMENT_FILE)
    except OSError:
        raise Refusal("data_dir_not_writable") from None
    try:
        try:
            install_id = state.ensure_install_id(profile)
        except state.StateError as error:
            raise Refusal(error.code) from None
        body = {
            "code": _read_code() if code is None else code,
            "native_key": profile.native_key,
            "install_id": install_id,
            "framework": _framework(inside_hermes),
            "plugin": {"name": PLUGIN_NAME, "version": __version__},
        }
        contract.check_enrolment(body)
        agent_id, token = _exchange(origin, body)
        enrolment = state.Enrolment(
            origin, token, agent_id, str(uuid.uuid4()), profile.native_key
        )
        try:
            reservation.commit(inventory.encode(enrolment.to_json()))
        except OSError:
            raise Refusal("token_not_kept") from None
    finally:
        reservation.cancel()


def _owner(path):
    try:
        return os.stat(path).st_uid
    except OSError:
        return 0


def _framework(inside_hermes):
    found = inventory.framework(ask_hermes=inside_hermes)
    return {"name": found["name"], "version": found["version"]}


def _exchange(origin, body):
    agent = f"fleet-plugin-hermes/{__version__}"
    try:
        answer = transport.post(origin, transport.ENROL_PATH, inventory.encode(body), agent)
    except transport.TransportError as error:
        raise Refusal(error.code) from None
    if answer.status == 401:
        raise Refusal("enrolment_refused")
    if answer.status != 200:
        raise Refusal(f"status_{answer.status}")
    found = answer.body or {}
    agent_id, token = found.get("agent_id"), found.get("token")
    if not contract.matches(contract.OBSERVE_TOKEN, token) or not contract.matches(
        contract.UUID, agent_id
    ):
        raise Refusal("answer_invalid")
    return agent_id, token


def status(profile):
    enrolment = state.load_enrolment(profile.data_dir, profile.native_key)
    if enrolment is None:
        print(f"{profile.native_key}: not enrolled.")
        return
    print(f"{profile.native_key}: enrolled.")
    kept = state.read_json(profile.data_dir / state.STATE_FILE) or {}
    code, at = kept.get("result"), kept.get("result_at")
    if (
        kept.get("enrolment_id") == enrolment.enrolment_id
        and contract.matches(contract.CODE, code)
        and contract.matches(contract.DATETIME, at)
    ):
        print(f"Last result: {code} at {at}.")
    else:
        print("No report yet. Only a running gateway reports.")


def unenrol(profile):
    removed = False
    for name in (state.ENROLMENT_FILE, state.STATE_FILE):
        try:
            os.unlink(profile.data_dir / name)
            removed = removed or name == state.ENROLMENT_FILE
        except FileNotFoundError:
            pass
        except OSError:
            raise Refusal("data_dir_not_writable") from None
    if removed:
        print("The enrolment is gone from this machine. Revoke the agent's token in Fleet too.")
    else:
        print(f"{profile.native_key}: not enrolled.")


def main(words):
    """The script: the profile is the one whose plugins directory holds this file."""
    directory = os.path.dirname(os.path.abspath(__file__))
    plugins = os.path.dirname(directory)
    if os.path.basename(plugins) != "plugins":
        return _refuse("not_installed_here")
    return run(words, state.Profile(os.path.dirname(plugins)), False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
