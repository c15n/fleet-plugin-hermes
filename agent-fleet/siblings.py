"""Set up every profile of one installation with one command (ADR-0052):

    hermes agent-fleet enrol https://fleet.example.com --all-profiles

The only module of the plugin that starts a process, and only from this command, never from
the reporter: Hermes' own installer for a sibling profile that lacks the plugin or has an
older one from the same source. Argument lists only, no shell, standard input closed, its
output discarded, a time limit per install. The source and the commit are this profile's own
install record's, checked first. The child never sees the enrolment code: it is asked for
once, after the installs, and used in this process.
"""

import os
import pwd
import re
import shutil
import subprocess

from . import PLUGIN_NAME, __version__, contract, inventory, state

INSTALL_SECONDS = 300
# The public mirror, as Hermes records it (ADR-0050).
MIRROR_SOURCE = re.compile(
    r"https://github\.com/c15n/fleet-plugin-hermes(?:\.git)?(?:#agent-fleet)?"
)
# Or an absolute local path, plain or as a file URL, optionally with the plugin's folder: a
# checkout the admin installed from (and CI). Whoever can write Hermes' install record can
# change the plugin's own files too, so a local source gives nothing more away.
LOCAL_SOURCE = re.compile(r"(?:file://)?/[A-Za-z0-9._/-]{1,400}(?:#agent-fleet)?")

# Why a profile was left out, in the summary.
WHY = {
    "name_unsupported": "a name Fleet does not accept",
    "other_user": "owned by another user",
    "plugin_newer": "a newer agent-fleet",
    "plugin_other_source": "agent-fleet from another source",
    "cannot_install": "this plugin's install record names no source to install from",
    "install_failed": "Hermes could not install the plugin",
    "install_timed_out": "Hermes' install did not finish in time",
    "code_refused": "Fleet refused the code",
    "refused": "Fleet refused this profile's enrolment; its answer does not say why",
    "rate_limited": "Fleet's limit was reached; try again in 15 minutes",
    "enrolment_failed": "the enrolment failed",
}


def _parts(version):
    return tuple(int(part) for part in version.split("."))


# The installer's environment (ADR-0020's allowlist for a `hermes` subprocess): fixed names
# with values from Hermes' path, this installation and the account, never the caller's
# environment — which in a profile holds that profile's `.env` values.
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def hermes_command():
    """Hermes' own command, as on this machine's path, absolute; None without one."""
    found = shutil.which("hermes")
    return None if found is None else os.path.abspath(found)


def child_environment(command, root):
    """A literal mapping, never a copy of the caller's environment."""
    try:
        home = pwd.getpwuid(os.geteuid()).pw_dir
    except (KeyError, OSError):
        home = str(root)
    return {
        "PATH": f"{os.path.dirname(command)}:{SYSTEM_PATH}",
        "HOME": home,
        "HERMES_HOME": str(root),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
    }


def source_of(home):
    """`(source, revision)` of agent-fleet in a profile, from Hermes' install record; each
    None where the record does not give one in a form this command uses."""
    record = inventory._install_record(home).get(PLUGIN_NAME)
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


def installed_version(home):
    return inventory._plugin_version(home / "plugins" / PLUGIN_NAME)


def install(root, name, source, revision, update):
    """Hermes' installer for one profile: "ok", "failed" or "timed_out"."""
    command = hermes_command()
    if command is None:
        return "failed"
    words = [command, "-p", name, "plugins", "install", source, "--ref", revision, "--enable"]
    if update:
        words.append("--force")
    try:
        done = subprocess.run(  # noqa: S603 — fixed words, no shell (ADR-0052)
            words,
            env=child_environment(command, root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=INSTALL_SECONDS,
            check=False,
            close_fds=True,
        )
    except subprocess.TimeoutExpired:
        return "timed_out"
    except OSError:
        return "failed"
    return "ok" if done.returncode == 0 else "failed"


class Outcome:
    def __init__(self, names):
        self.found = list(names)
        self.installed, self.updated = [], []
        self.enrolled, self.already = [], []
        self.left = {}  # name -> reason

    def lines(self):
        def listed(names):
            return ", ".join(names) if names else "none"

        out = [
            f"Found {len(self.found)} profile{'' if len(self.found) == 1 else 's'}: "
            f"{listed([shown(name) for name in self.found])}.",
            f"Installed: {listed(self.installed)}.",
            f"Updated: {listed(self.updated)}.",
            f"Enrolled: {listed(self.enrolled)}.",
            f"Already enrolled: {listed(self.already)}.",
        ]
        if self.left:
            reasons = "; ".join(f"{shown(name)} ({WHY[why]})" for name, why in self.left.items())
            out.append(f"Not enrolled: {reasons}.")
        else:
            out.append("Not enrolled: none.")
        return out


def _profiles(root):
    """The root profile and every live named one, whatever its name: a name outside
    PROFILE_NAME is named in the summary (escaped), never dropped."""
    return ["default", *inventory.named_profiles(root)]


def shown(name):
    """A profile's name for the summary: printable ASCII as it is, anything else escaped, so
    a directory name cannot write to the terminal."""
    text = "".join(
        ch if " " < ch < "\x7f" and ch != "\\" else ascii(ch)[1:-1] for ch in name[:64]
    )
    return text + ("…" if len(name) > 64 else "")


def _home(root, name):
    return root if name == "default" else root / "profiles" / name


def _owned_by_us(home):
    if not hasattr(os, "geteuid"):
        return True
    try:
        return os.stat(home).st_uid == os.geteuid()
    except OSError:
        return False


def _enrolled_here(profile):
    """Enrolled on this machine and not since refused for good by Fleet."""
    directory = profile.data_dir
    if state.load_enrolment(directory, profile.native_key) is None:
        return False
    kept = state.read_json(directory / state.STATE_FILE) or {}
    return kept.get("stopped") != "revoked" and kept.get("result") not in (
        "revoked",
        "unauthorized",
        "agent_mismatch",
    )


def setup_all(running, enrol_one, read_code):
    """Install, update and enrol every profile of `running`'s installation. `enrol_one(profile,
    code, replace)` enrols one profile or raises the enrolment's Refusal; `read_code()` asks for
    the code. Returns the Outcome; prints nothing."""
    root = running.root
    outcome = Outcome(_profiles(root))
    source, revision = source_of(running.home)
    ours = _parts(__version__)
    candidates = []
    for name in outcome.found:
        if not contract.matches(contract.SLUG, name, 63):
            outcome.left[name] = "name_unsupported"
            continue
        home = _home(root, name)
        if home == running.home:
            candidates.append(name)  # it runs this very plugin
            continue
        if not _owned_by_us(home):
            outcome.left[name] = "other_user"
            continue
        version = installed_version(home)
        update = version is not None
        if update:
            theirs, _ = source_of(home)
            if theirs is None or theirs != source:
                outcome.left[name] = "plugin_other_source"
                continue
            if _parts(version) > ours:
                outcome.left[name] = "plugin_newer"
                continue
            if _parts(version) == ours:
                candidates.append(name)
                continue
        if source is None or revision is None:
            outcome.left[name] = "cannot_install"
            continue
        result = install(root, name, source, revision, update)
        if result == "ok" and installed_version(home) == __version__:
            (outcome.updated if update else outcome.installed).append(name)
            candidates.append(name)
        else:
            outcome.left[name] = "install_timed_out" if result == "timed_out" else "install_failed"
    profiles = [state.Profile(_home(root, name)) for name in candidates]
    waiting = [p for p in profiles if not _enrolled_here(p)]
    outcome.already = [p.native_key for p in profiles if p not in waiting]
    if not waiting:
        return outcome
    code = read_code()
    # Fleet answers every refusal with one constant 401 (ADR-0049): one profile's refusal —
    # Fleet may still hold a live token for its name — says nothing about the code. Every
    # profile is tried; the code is named only when no profile could use it. Fleet's limit
    # ends the run: nothing more is sent.
    stop, refused = None, []
    for profile in waiting:
        if stop is not None:
            outcome.left[profile.native_key] = stop
            continue
        replace = state.load_enrolment(profile.data_dir) is not None
        try:
            enrol_one(profile, code, replace)
        except Exception as refusal:  # the enrolment's Refusal: its code only
            why = getattr(refusal, "code", None)
            if why == "enrolment_refused":
                refused.append(profile.native_key)
                outcome.left[profile.native_key] = "refused"
                continue
            if why == "status_429":
                stop = "rate_limited"
            outcome.left[profile.native_key] = stop or "enrolment_failed"
            continue
        outcome.enrolled.append(profile.native_key)
    if refused and not outcome.enrolled:
        for name in refused:
            outcome.left[name] = "code_refused"
    return outcome
