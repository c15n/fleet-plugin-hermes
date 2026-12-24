# Changelog: the Fleet plugin for Hermes (`agent-fleet`)

Releases of the plugin, published with it. Versions follow semver; the observation contract
it speaks has its own version (`observation: 1`).

## 0.4.1 (2026-12-24)

- No functional change: only the version differs from 0.4.0. It exists to prove that installed
  plugins update themselves from 0.4.0 on, before a release has to rely on it.

## 0.4.0 (2026-12-24)

- Updates itself: when Fleet names a released version (`X.Y.Z` and its full commit), the plugin
  asks the public mirror itself whether that version exists at exactly that commit, installs it
  with Hermes' own installer, waits until Fleet accepts a report of the new version, and puts the
  old one back if it does not start or its report is refused. A `404` that is not Fleet's own, as a
  proxy answers while Fleet is deployed anew, is no refusal. Then the installation's other
  profiles follow, if they belong to the same deployment. Nothing but `agent-fleet` is updated, and
  never to a version before 0.4.0 or from another source.
- A new setting, `auto_update` (default `true`): `false` keeps the plugin at its version. An update
  never switches the plugin on where it is disabled.
- Every report says when updates are off (`auto_update_off`) or impossible because the plugin was
  not installed from the public mirror (`update_other_source`), and why the last update failed.
- Asks one more address, `github.com`, and only for an update Fleet named.
- Counts what it receives from Fleet, headers included: no declared length makes it read more than
  64 KiB.
- Needs Hermes 0.22.7 or newer (before: 0.22.5). On an older one Hermes refuses the install and the
  installed version goes on reporting: update Hermes first. Tested on 0.22.7, 0.23.3 and 1.0.6.
- An update from 0.3.0 or older is the last one by hand.

## 0.3.0 (2026-12-20)

- One command sets up every profile of a container: `hermes agent-fleet enrol <fleet address>
  --all-profiles` installs the plugin where it is missing, updates an older one from the same
  source with Hermes' own installer, asks for one code and enrols each profile. A second run
  changes nothing. The plugin starts a process here, and only here, with a fixed environment
  (never the profile's `.env` values). A profile Fleet refuses does not stop the others; the
  code is named only when no profile could use it.
- Never falls silent on its own: a refused report is tried again after 5 minutes and then up
  to every hour; a `401` once a day. Only Fleet stops it, for a token Fleet revoked, and Fleet
  may tell it to wait (`sleep`). Needs a Fleet that knows `observation: 1`'s new fields
  (December 2026 or later): an older one refuses this version's reports.
- Says where skills come from as Hermes' records in the profile list them: `hermes` for the
  ones Hermes' own list names, `hub` for those from a skills hub — the agent's claim, since
  the agent can write those files; Fleet calls a skill Hermes' only by its content — and the
  names of the bundled ones it counts.
- A memory provider (`memory.provider`) is reported as enabled; Hermes' old key
  `observability/langfuse` counts as the `langfuse` plugin, which appears once.
- Counts only live profiles, and the default profile names the ones that do not report, and
  why (names only, never anything else of them).
- A copied enrolment (`hermes profile create --clone-all`) is no longer used by the copy.

**Known problem (found 2026-12-23):** on Hermes 0.22.5, `--all-profiles` in an installation with more
than one profile makes Hermes build a Python environment without its gateway's packages. When the
gateway's process next restarts by itself, it comes up without its API server; its log says
`API Server: aiohttp not installed`. Restarting the container repairs it; updating Hermes to 0.22.7
or newer does so for good. 0.1.0, 0.2.0 and other versions of Hermes are not affected.

## 0.2.0 (2026-12-20)

- Runs on Hermes 0.22.5 and newer (before: 0.23.3). Nothing changes for an enrolled agent;
  an update keeps the enrolment.
- Finds Hermes' version on 0.22.5 too, from the installed package, and reports that this is
  where it comes from. Needs a Fleet that knows `package_version` (December 2026 or later): an
  older one refuses such a report.
- An MCP server with `disabled: true` is reported as on where Hermes itself ignores that
  setting (before 0.23.2).
- Tested on Hermes 0.22.5, 0.22.7, 0.23.3 and 1.0.6.

## 0.1.0 (2026-12-18)

- Reports what the agent it is installed in is and has: Hermes version, plugin version and
  source, skills (Hermes' bundled ones only counted), plugins, MCP connections by name and
  transport, model and memory provider. Never chat content, secrets or environment values.
- Enrolment with a one-time code: `hermes -p <profile> agent-fleet enrol <address>`, or
  `enrol.py` with Python alone. The code comes from a prompt or standard input only.
- Tested on Hermes 0.23.3 and 1.0.6.
