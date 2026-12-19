# Changelog: the Fleet plugin for Hermes (`agent-fleet`)

Releases of the plugin, published with it. Versions follow semver; the observation contract
it speaks has its own version (`observation: 1`).

## 0.1.0 (2026-12-18)

- Reports what the agent it is installed in is and has: Hermes version, plugin version and
  source, skills (Hermes' bundled ones only counted), plugins, MCP connections by name and
  transport, model and memory provider. Never chat content, secrets or environment values.
- Enrolment with a one-time code: `hermes -p <profile> agent-fleet enrol <address>`, or
  `enrol.py` with Python alone. The code comes from a prompt or standard input only.
- Tested on Hermes 0.23.3 and 1.0.6.
