# agent-fleet: the Fleet plugin for Hermes

Shows a [Hermes](https://github.com/NousResearch/hermes-agent) agent in your own Fleet:
which version it runs, which skills, plugins and connections it has. The plugin reports;
it does not control anything.

- **Hermes:** 0.22.5 or newer. Tested on 0.22.5, 0.22.7, 0.23.3 and 1.0.6; on a version
  outside 0.22.5 to 1.0.x it still reports and says that the version is untested.
- **Needs:** nothing but Python's standard library, and HTTPS to your Fleet.

## Know this first

**Only a running gateway reports.** Hermes loads the plugin in `hermes gateway run`, not in
`hermes chat`. An agent you use only from the command line enrols, but shows as *stale* in
Fleet until a gateway serves its profile.

## Install

In each profile you want to see, pinned to a released commit. Fleet shows the command with
the commit filled in on the deployment's page.

```bash
hermes -p <profile> plugins install c15n/fleet-plugin-hermes/agent-fleet --ref <40-character commit> --enable
```

Use the full commit, never a branch or a tag: a pinned plugin changes only when you change it.

## Enrol

1. In Fleet, create an enrolment code for the deployment. It is valid for 15 minutes, for as
   many agents as you choose, each once.
2. In each profile, enter the code when asked:

   ```bash
   hermes -p <profile> agent-fleet enrol https://fleet.example.com
   ```

   If Hermes does not know the command (another plugin with a clashing command hides it),
   use the script in the profile's home. It needs no Hermes:

   ```bash
   python3 <profile home>/plugins/agent-fleet/enrol.py https://fleet.example.com
   ```

The agent appears in Fleet within two minutes while a gateway runs.

**The code never goes on the command line.** Other users of the machine could see it there,
and the shell keeps it. Both ways refuse it and send nothing. Without a terminal, pipe it in
from a file or your password manager:

```bash
hermes -p <profile> agent-fleet enrol https://fleet.example.com < code.txt
```

Run it as the user Hermes runs as. In Hermes' container `hermes` takes care of that; for the
script use `docker exec -u hermes`.

Several profiles with one code (made for at least that many agents):

```bash
for profile in default alpha beta; do
  hermes -p "$profile" agent-fleet enrol https://fleet.example.com < code.txt
done
```

| Command | What it does |
|---|---|
| `hermes -p <profile> agent-fleet status` | whether the profile is enrolled, and the last result |
| `hermes -p <profile> agent-fleet enrol --replace <address>` | enrol again with a new code, after the old token was revoked in Fleet |
| `hermes -p <profile> agent-fleet unenrol` | forget the enrolment here; revoke the agent's token in Fleet as well |

## Settings

In the profile's `config.yaml`, both optional:

```yaml
plugins:
  entries:
    agent-fleet:
      settings:
        enabled: true # false stops reporting
        interval_minutes: 5 # 1 to 60; a change is reported within about a minute
```

## Update and remove

```bash
hermes -p <profile> plugins install c15n/fleet-plugin-hermes/agent-fleet --ref <new commit> --force --enable
hermes -p <profile> plugins remove agent-fleet
```

The enrolment survives an update. Run `unenrol` before removing.

## What leaves the agent

| Sent | Never sent |
|---|---|
| Hermes' version and what named it, the plugin's version, commit and source | messages, prompts, tool arguments and results |
| the profile's name, a random id of the installation, the number of profiles | other profiles' names |
| skills: name, category, a hash of the files (hidden files and links left out); Hermes' own untouched skills only as a number | a skill's text or description |
| plugins: name, version, source, on or off | their settings |
| MCP connections: name, transport, on or off | command, address, headers, environment |
| model and provider ids, the memory provider's name | keys, addresses, memories |

The report has no field for free text. A name that does not look like one (with spaces, say)
is left out and counted. The plugin never reads the environment, `.env` files, sessions,
memories or `SOUL.md`.

Fleet labels everything the plugin sends as *self-reported*: whoever controls the agent
controls what it says.

## A guest in your agent

The plugin runs inside the gateway and is built so that it cannot get in its way: one
background thread, no network or disk work on Hermes' threads, at most 15 seconds and 64 KiB
per request, waits of 5 to 60 minutes after a failure, and one log line per change of state.
If Fleet is down, nothing changes for the agent. If the data directory cannot be written, the
plugin keeps reporting from memory and enrolment refuses before it uses the code.

It keeps its files in `<profile home>/plugin-data/agent-fleet/`: the address and token
(`enrolment.json`, readable by the owner only), the last result and a lock. The default
profile's directory also holds the installation's id.

## Known limits

- Only a running gateway reports (above).
- `plugins.isolation: host` is not supported. The plugin says so in its report when it can.
- No HTTP proxy is used.
- Fleet accepts profile names of lower-case letters, digits and single hyphens. A profile
  named `my_agent` cannot enrol.

## Tests

```bash
python3 -W error -m unittest discover -s tests -t .
```

Python 3.11.4 or newer and `openssl`. `tests/hermes/` holds Hermes' own interface files for
each tested version (MIT, see the `LICENSE` beside them).

## This repository

It holds the released plugin: one commit and one tag per version, written by Fleet's release
workflow. `agent-fleet/TREE.sha256` lists the plugin's files as released; the plugin compares
itself with it and tells Fleet when a file was changed. That is a hint, not a protection.

Please report problems as [issues](https://github.com/c15n/fleet-plugin-hermes/issues).
Changes are made in Fleet's own repository, so pull requests here cannot be merged.

MIT licensed.
