# agent-fleet: the Fleet plugin for Hermes

Shows a [Hermes](https://github.com/NousResearch/hermes-agent) agent in your own Fleet:
which version it runs, which skills, plugins and connections it has, and whether its cron jobs work. When your
Fleet asks, it also sends the skills the agent wrote or changed, and what its recurring cron jobs do and why
they failed: prompts, scripts, error texts (both below, each with a switch). The plugin reports; it does not control anything. The one thing it can change is itself: it updates to a released
version your Fleet names, unless you switch that off.

- **Hermes:** 0.22.7 or newer. Tested on 0.22.7, 0.23.3 and 1.0.8; on a version
  outside 0.22.7 to 1.0.x it still reports and says that the version is untested.
- **Needs:** nothing but Python's standard library, HTTPS to your Fleet and, for updates only,
  HTTPS to `github.com`.

## Know this first

**Only a running gateway reports.** Hermes loads the plugin in `hermes gateway run`, not in
`hermes chat`. An agent you use only from the command line enrols, but shows as *stale* in
Fleet until a gateway serves its profile.

## Set up a whole container

Fleet shows both commands, with the commit filled in, on the deployment's page. First the
default profile, pinned to a released commit:

```bash
hermes plugins install c15n/fleet-plugin-hermes/agent-fleet --ref <40-character commit> --enable
```

Then create an enrolment code in Fleet (on the deployment's page, valid for 15 minutes) and
let the plugin set up every other profile:

```bash
hermes agent-fleet enrol https://fleet.example.com --all-profiles
```

It lists the profiles, installs the plugin where it is missing with Hermes' own installer and
the same source and commit, updates an older one from the same source, asks once for the code
and enrols each profile. It prints names and plain words only: found, installed, updated,
enrolled, already enrolled, and each profile it left out with the reason — a newer plugin or
one from another source, a profile of another user, a name Fleet does not accept, a failed
install, Fleet refusing that profile's enrolment (its answer never says why — for instance,
Fleet still holds a live token for that name), or the code itself when no profile could use
it. One refusal does not stop the others; Fleet's limit does. Exit 0 only if every profile is
enrolled. Running it again changes nothing. The plugin starts a process only here and for an
update (below). Hermes' installer gets a fixed environment (`PATH`, `HOME`, `HERMES_HOME`,
`LANG`, `LC_ALL`, `TZ`), never the profile's `.env` values.

Use the full commit, never a branch or a tag: a pinned plugin changes only when you change it or
when your Fleet names a released version (below).

## One profile at a time

```bash
hermes -p <profile> plugins install c15n/fleet-plugin-hermes/agent-fleet --ref <40-character commit> --enable
```

1. In Fleet, create an enrolment code for the deployment. It is valid for 15 minutes and
   enrols every profile of one installation, each once.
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

`--all-profiles` (above) does the same for every profile with one prompt. The script
refuses it: it needs Hermes to install.

| Command | What it does |
|---|---|
| `hermes -p <profile> agent-fleet status` | whether the profile is enrolled, and the last result |
| `hermes -p <profile> agent-fleet enrol --replace <address>` | enrol again with a new code, after the old token was revoked in Fleet |
| `hermes -p <profile> agent-fleet unenrol` | forget the enrolment here; revoke the agent's token in Fleet as well |

## Settings

In the profile's `config.yaml`, all optional:

```yaml
plugins:
  entries:
    agent-fleet:
      settings:
        enabled: true # false stops reporting
        interval_minutes: 5 # 1 to 60; a change is reported within about a minute
        auto_update: true # false: this profile's plugin stays at its version
        share_skills: true # false: no file of a skill leaves this profile
        share_jobs: true # false: no prompt, script or error of a cron job leaves this profile
```

## It updates itself

From 0.4.0 on, the operator of your Fleet marks a released version, and Fleet names it in its answer
to a report. The plugin then:

1. asks the public mirror on `github.com` whether that version was released at exactly that commit,
   and stops if not;
2. installs it with Hermes' own installer, from that mirror only;
3. waits until Fleet accepts a report of the new version. If none comes within 3 minutes, or Fleet
   refuses it, the old version is put back. While Fleet cannot be reached, or only a proxy before it
   answers, it waits, 30 minutes at most, and then leaves the new version in place. Should Hermes not load the plugin again after
   an old version was put back, the running one reports on, after five minutes;
4. does the same install in the other profiles of the same installation that belong to the same
   deployment of the same Fleet.

It updates only `agent-fleet`, never Hermes, a skill or another plugin, never to a version before
0.4.0, and never a copy that came from anywhere else than the mirror. One update runs at a time per
installation, at least 10 minutes apart; after a failure it waits 5, 10, 20, 40, then 60 minutes, and
a day for a version that did not start.

**To switch it off** for a profile, set `auto_update: false`; anything but `true` counts as `false`.
It holds within about a minute, also for an update another profile leads. An update never switches
the plugin on where you disabled it, but if you disable it in the seconds an install takes, look
again afterwards. A profile that has not reported for half an hour is left alone too; it updates
itself once its gateway runs again.

**What its report says about updates**, as fixed words in the warnings:

| Word | Meaning |
|---|---|
| `auto_update_off` | the setting is off in this profile |
| `update_other_source` | not installed from the public mirror: update it by hand |
| `update_previous_unknown` | Hermes' record names no commit to put back: install it once with `--ref` |
| `update_tag_missing`, `update_tag_mismatch`, `update_version_too_old`, `update_malformed` | the mirror does not confirm what Fleet named, or it is no version for an update |
| `update_mirror_unreachable`, `update_mirror_unreadable` | `github.com` gave no usable answer |
| `update_install_failed`, `update_interrupted` | Hermes did not install it, or the update was cut short |
| `update_did_not_start`, `update_report_refused` | the new version did not report, or Fleet refused it; the old one is back |
| `update_unconfirmed` | the new version stays, but Fleet could not be asked for 30 minutes |
| `update_put_back_failed` | the old version could not be put back for 6 hours: install one by hand |
| `update_overtaken` | somebody disabled, removed or replaced the plugin, or switched updates off, meanwhile; it was left as it is |
| `update_not_loaded` | the version is installed, but Hermes still runs the one before: restart the gateway |
| `update_disabled`, `update_hermes_no_answer` | the plugin is disabled in this profile, or Hermes did not say |
| `update_lock_unavailable`, `update_state_not_writable` | the plugin's data directory cannot be written |
| `update_memory_unusable` | `update.json` is damaged: see below |

What failed and until when to wait is kept for the whole installation in
`plugin-data/agent-fleet/update.json` of the default profile. **If that file is damaged, no update
starts until you delete it.** Deleting it also ends a wait.

## Update by hand and remove

```bash
hermes -p <profile> plugins install c15n/fleet-plugin-hermes/agent-fleet --ref <new commit> --force --enable
hermes -p <profile> plugins remove agent-fleet
```

The enrolment survives an update. Run `unenrol` before removing.

## The skills your agent wrote

From 0.6.0 on, your Fleet can keep a copy of the skills an agent wrote or changed itself. Its operator
switches that on per space; it is off by default. Fleet then names, in its answer to a report, up to five
skills of that very report by their hash. The plugin:

1. looks only among the skills it has just reported, and only at the profile's own ones and Hermes' ones the
   agent changed: none from a hub, a plugin or another directory. A skill that lies inside another one's folder
   is part of that one and goes with it;
2. reads the skill's folder once, without hidden files (such as `.env`) and links, and goes on only if what it
   read makes exactly the hash that was asked for;
3. looks for passwords and keys in every file and file name. If something looks like one, no file is sent,
   only the kind of finding. The same for a skill over 1 MiB, one with a file name Fleet does not accept, and
   one whose `SKILL.md` is a link;
4. sends the files with their executable flag. Fleet checks hash, names and secrets again.

**The search for secrets is a net, not a proof.** A password in a sentence has no shape it could be known by.
What a skill says about people and work goes to your Fleet with it.

**To keep every skill in,** set `share_skills: false`; anything but `true` counts as `false`. It holds from the
next upload on, whatever Fleet asks. What Fleet has already stored is deleted there.

All uploads after one report take a minute at most, with those of cron jobs (below). If Fleet cannot be reached, is busy or fails, the plugin waits 5 to 60 minutes, or as long as Fleet asks, a day at most, and sends
the skill when Fleet asks again; reports go on meanwhile. A skill Fleet refuses for good is not sent again until
the plugin restarts.

## What your cron jobs do, and why one failed

From 0.7.0 on, your Fleet can keep what the agent's recurring cron jobs do, every version of it, and why a run
failed. Its operator switches that on per space; it is off by default. A report then still holds no such text. It
names each by a hash, and Fleet's answer may ask for up to ten of them. The plugin sends the very texts that report
was made from; it keeps them in memory only, until the next report. **Without a question from Fleet none of them leaves.**

**What a text can hold:**

- of a job: its name, prompt, skills, schedule with time zone and rules for late and missed runs, number of runs, model, provider,
  reasoning effort, toolsets, script and monitor script with name and content, interpreter, working directory, the ids of the jobs it
  reads from, the platforms it delivers to. Of the model's and the monitored address only the host;
- of its last failed run, failed delivery and pause: when, the result as a code, how often in a row, and the error's text or the pause's
  reason, up to 2,000 characters. **For a failed script that text is what the script printed; an agent that declares its run
  failed writes it itself.**

**Never in one:** anything of a successful run, the files in `cron/output`, anything of a job that runs only once (a reminder,
say, or a job with one repeat), the chat a job came from or delivers to, a file outside the profile's `scripts` folder.

**Held back alone,** with a fixed word in its place: a text with what looks like a password or a key, a prompt or script over 64 KiB, one
that is no text, a script that is missing or lies elsewhere. Of a prompt or script held back its hash is sent, so that a change
still shows. Ids of chats in an error are masked. Fleet searches everything again and does not store what it finds.

**The search is a net, not a proof,** as for skills. What a prompt or an error says about people goes to your Fleet with it, and so does
a chat's id that somebody wrote into a prompt or a script.

**To keep all of it in,** set `share_jobs: false`; anything but `true` counts as `false`. The setting is read again right before each
text is sent. From the next report on not even the hashes are in it, only what 0.5.0 said of a job, and how often it has
failed in a row. What Fleet has already stored is deleted there.

Skills and jobs share one minute after a report, taken from the pause before the next look, so neither puts off a report, an
update or Hermes' end. Each waits for itself when Fleet cannot be reached, is busy or fails: 5 to 60 minutes, or as long as Fleet asks, a day at most. What Fleet refuses for
good is not sent again until the plugin restarts.

## What leaves the agent

| Sent | Never sent |
|---|---|
| Hermes' version and what named it, the plugin's version, commit and source | messages, prompts, tool arguments and results |
| the profile's name, a random id of the installation, the number of profiles | anything else of other profiles |
| from the default profile only: the names of the installation's profiles that do not report, and why (no plugin, not enrolled, a name Fleet does not accept) | |
| skills: name, category, a hash of the files (hidden files and links left out), where Hermes' own records say it came from (Hermes, a skills hub); Hermes' own untouched skills by name and number. One with a name Fleet does not accept goes under its folder's name | hidden files, links |
| only when Fleet asks for that skill, and `share_skills` is on: the visible files of a skill the agent wrote or changed, or a fixed word why not | what looks like a secret; skills from a hub, a plugin or another directory |
| plugins: name, version, source, on or off | their settings |
| MCP connections: name, transport, on or off | command, address, headers, environment |
| model and provider ids, the memory provider's name | keys, addresses, memories |
| cron jobs: id, name, schedule (expression, minutes or time), on, running, paused or finished, next run, last run, the result as a code, failures in a row; with `share_jobs` on, of a recurring one also hashes of what it does and of its last failures | the output of a run that worked |
| only when Fleet asks for that text, and `share_jobs` is on: what a recurring job does and why it failed or was paused, as listed above | what looks like a secret; anything of a job that runs once; a chat's id or name from Hermes' own fields; the schedule as it was typed; an address beyond its host; a file outside `scripts` |

A cron job's name is the one piece of free text in a report: up to 80 characters, without invisible ones. Hermes names
a job nobody named after the first 50 characters of its prompt, or after its script; the plugin compares
and leaves such a name out, and so it does with one of 49 or 50 characters, which may be such a cut, and
with one like a path or an address. What it cannot know: a shorter name made from a prompt or a script
that was changed later. A job without a prompt has its first skill's name, which the report holds anyway. Every other name that does not look like one (with spaces, say) is left out and counted. The plugin never reads the environment, `.env` files, sessions,
memories or `SOUL.md`.

Fleet labels everything the plugin sends as *self-reported*: whoever controls the agent
controls what it says.

## A guest in your agent

The plugin runs inside the gateway and is built so that it cannot get in its way: one
background thread, no network or disk work on Hermes' threads, at most 15 seconds and 64 KiB
per request to Fleet (15 seconds and 2 MiB for the mirror; a minute for everything Fleet asked for in one answer, each piece under 2 MiB, taken from the pause between two looks), waits of 5 minutes to a day after a
failure, and one log line per change of state.
If Fleet is down, nothing changes for the agent. If the data directory cannot be written, the
plugin keeps reporting from memory and enrolment refuses before it uses the code.

It keeps its files in `<profile home>/plugin-data/agent-fleet/`: the address and token
(`enrolment.json`, readable by the owner only, with the profile it belongs to), the last
result, a lock and, for the installation's other profiles, its deployment and whether it may be
updated (`shared.json`, written anew every 10 minutes). The default profile's directory also holds
the installation's id and the two files of an update (`update.lock`, `update.json`). A profile
copied with its data (`hermes profile create --clone-all`) does not use the copied enrolment:
enrol the copy with a new code.

**When it reports.** Fleet may tell the plugin to wait (`sleep`), and to stop only for a token
Fleet revoked. Every other refusal is tried again after 5, 10, 20, 40, then every 60 minutes; a
token Fleet does not know any more is asked once a day. The plugin never falls silent on its
own, and a new version asks at once.

## Known limits

- Only a running gateway reports (above).
- `plugins.isolation: host` is not supported. The plugin says so in its report when it can.
- No HTTP proxy is used.
- Cron jobs are as old as the last report, at most `interval_minutes`.
- Fleet accepts profile names of lower-case letters, digits and single hyphens. A profile
  named `my_agent` cannot enrol; the default profile tells Fleet about it.
- `--all-profiles` installs only from the public repository or a local path, as the default
  profile's plugin was installed.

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
