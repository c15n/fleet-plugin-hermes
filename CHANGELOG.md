# Changelog: the Fleet plugin for Hermes (`agent-fleet`)

Releases of the plugin, published with it. Versions follow semver; the observation contract
it speaks has its own version (`observation: 1`).

## 0.7.0 (2026-12-30)

- **Sends what a recurring cron job does and why it failed when Fleet asks for it.** Until now no prompt, script or error
  ever left the agent. Fleet asks only in a space whose operator switched that on, by hashes the report just named, at most
  ten at a time. What is sent is the very text that report was made from, or nothing.
- An address whose password Hermes has already replaced (`https://***:***@example.com`) no longer holds a
  skill back. A password that only begins with `*` still does.
- A report names, by hash alone, what each recurring cron job does (prompt, schedule, model, tools, its scripts …) and its
  last failed run, failed delivery and pause, and says how often it has failed in a row. The texts are kept in the agent's
  memory only, until the next report. What looks like a password or a key and ids of chats never get into one; a script is read
  only inside the profile's `scripts` folder; nothing is taken from a job that runs once, or from a successful run.
- New setting `share_jobs`, on by default. With anything but `true` a report says of a cron job only what it said before,
  and how often it has failed in a row: not even a hash. It is read again right before each text is sent.
- Skills and cron jobs share one minute after a report. It is taken from the pause before the next look, so no upload puts
  off a report, not even with `interval_minutes: 1`. When Fleet refuses one or does not answer, only that one waits.
- Tested on Hermes 0.22.7, 0.23.3 and 1.0.8, which can start a job's runs up to a number of seconds late
  (`jitter_seconds`): that is part of what a job does.
- Needs a Fleet that collects cron jobs to have an effect; an older one never asks.

## 0.6.0 (2026-12-26)

- **Sends the files of a skill when Fleet asks for it.** Until now no text of a skill ever left the agent.
  Fleet asks only in a space whose operator switched collecting on, only for skills the agent wrote or
  changed, by the hash the report just named, at most five at a time. The plugin reads the skill's folder
  once and sends it only if it makes exactly that hash.
- Never sent: hidden files, links, anything outside the skill's own folder, skills from a hub, a plugin or
  another directory. What looks like a password or a key is held back; only its kind is sent.
- New setting `share_skills`, on by default. Anything but `true` keeps every file of this profile's skills in.
- A skill whose name the report cannot carry (with spaces or umlauts, say) is reported under its folder's
  name. If that does not fit either, or another listed skill has it, it is only counted, as before.
- A request's time limit now also holds while a long body is sent.
- Needs a Fleet that collects skills to have an effect; an older one never asks.

## 0.5.0 (2026-12-25)

- Reports the profile's cron jobs: for each its id, name, schedule, state (on, running, paused, finished or
  not schedulable), next run, last run and the result as a code. At most 100, those that run first;
  the rest is counted. Read from Hermes' own file `cron/jobs.json`, which is never changed. They travel
  with the ordinary report, so a run by itself sends none.
- A job's name is the first free text a report holds. One that Hermes made itself, from the first 50
  characters of the prompt or from the script, is left out, and so is one that looks like a path or an
  address. Never sent: the prompt, the output, an error's text, a script, where a job delivers.
- Says `schedules_unreadable` when the job file is there and cannot be read: empty, broken, too large or
  not permitted. Jobs may not be running then.
- Needs a Fleet that knows cron jobs to show them; an older one ignores them.
- Several Hermes processes can load the plugin, and Hermes does not reload all of them after an install:
  a dashboard behind a login, for example. Such a process went on reporting the old version for as long as
  Fleet accepted its reports. Now it stops at its next look, within about a minute, and the installed
  version reports. Only if none does for five minutes does the old code report again.
- The change before takes effect with the first update **from** 0.5.0: during an update to it, the older
  version decides. If an agent still reports 0.4.0 or 0.4.1 five minutes after that, restart its container.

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
