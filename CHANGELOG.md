# Changelog: the Fleet plugin for Hermes (`agent-fleet`)

Releases of the plugin, published with it. Versions follow semver; the observation contract
it speaks has its own version (`observation: 1`).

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
