"""Where the plugin meets Hermes: the command, the reporter thread, the settings.

Hermes is imported here only when it calls, and only through modules of its published
plugin API.
"""

import logging

from . import PLUGIN_NAME, enrol, state
from .reporter import DEFAULT_INTERVAL_MINUTES, Reporter, interval_minutes

logger = logging.getLogger(__name__)

THREAD_NAME = "agent-fleet-reporter"


def start(ctx):
    """Register the command and start the reporter. No disk, no network, no waiting."""
    from hermes_constants import get_hermes_home

    profile = state.Profile(get_hermes_home())
    reporter = Reporter(
        profile,
        lambda: settings(ctx),
        data_dir,
        lambda: share_skills(ctx),
        lambda: share_jobs(ctx),
    )
    try:
        ctx.register_cli_command(
            PLUGIN_NAME,
            "Enrol this agent with your Fleet",
            enrol.setup,
            lambda arguments: command(arguments, reporter),
            "Enrol this agent with your Fleet, or show and end its enrolment.",
        )
    except Exception as error:  # the reporter works without the command, and enrol.py too
        logger.warning("agent-fleet: no command (%s)", type(error).__name__)

    from agent.memory_provider import spawn_context_thread

    # The thread keeps this profile's context: Hermes scopes home and settings by it.
    thread = spawn_context_thread(reporter.run, name=THREAD_NAME, daemon=True)
    ctx.on_unload(reporter.stop)
    thread.start()
    return reporter


def settings(ctx):
    enabled = ctx.get_config("enabled", True)
    minutes = ctx.get_config("interval_minutes", DEFAULT_INTERVAL_MINUTES)
    # Only `true` lets code be replaced: whatever else stands there, somebody meant to stop it.
    auto_update = ctx.get_config("auto_update", True) is True
    return enabled is not False, interval_minutes(minutes), auto_update


def share_skills(ctx):
    """Whether this profile lets Fleet have its skills' files (ADR-0073). Only `true` does."""
    return ctx.get_config("share_skills", True) is True


def share_jobs(ctx):
    """Whether this profile lets Fleet know what its cron jobs do and why they failed (ADR-0074).
    Only `true` does; else a report holds not even a hash of it."""
    return ctx.get_config("share_jobs", True) is True


def data_dir():
    from plugins.plugin_storage import plugin_data_dir

    return plugin_data_dir(PLUGIN_NAME)


def command(arguments, reporter):
    """`hermes agent-fleet …`: a short-lived process that does not report itself."""
    from hermes_constants import get_hermes_home

    reporter.stop()
    code = enrol.run(getattr(arguments, enrol.WORDS, []), state.Profile(get_hermes_home()), True)
    if code != 0:
        raise SystemExit(code)
