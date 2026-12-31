"""The Fleet plugin for Hermes: observes the agent it is installed in and reports to Fleet.

A guest in the agent's process (ADR-0048): `register` starts one background reporter and
returns. It never raises into Hermes, never waits for the network and never reads a
conversation, an `.env` file or an environment variable. The files of a skill the agent wrote or
changed leave only when Fleet asks for that skill (ADR-0073).
"""

import logging

__version__ = "0.7.0"
PLUGIN_NAME = "agent-fleet"

logger = logging.getLogger(__name__)


def register(ctx):
    """Called by Hermes once per profile that enables the plugin."""
    try:
        from . import host

        host.start(ctx)
    except Exception as error:  # a guest never breaks its host
        logger.warning("agent-fleet: not started (%s)", type(error).__name__)
