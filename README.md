# Openbravo Agent Kit

Coding-agent setup for any Openbravo ERP / Retail project (Claude Code, Codex, Antigravity). It makes the agent a local development
companion that:
1. **Is safe**: never edits core/vendor code (edit guard), and asks before anything destructive (file deletes, git history
   rewrites, DB drops, `update.database`, `export.database`, shell writes into core).
2. **Knows what to extend**: maps every module to the repo it is linked from, and builds indexes of the Java types,
   Enyo/SmartClient kinds, popups, arrays and hooks actually installed, with **core/vendor code as the reference** and
   shortcuts in custom code flagged as "don't copy".
3. **Renders changes in the running app**: web files are synced as they are edited; `/ob-deploy` builds, updates the DB
   or restarts Tomcat only as much as the change needs, using this instance's JDK and Tomcat.
4. **Sets up and checks the instance**: doctor, module linking from repos, properties, DB/first-build steps; Eclipse optional.
5. **Debugs before it fixes**: `/ob-debug` lists every case on the code path that could cause a bug, rules them out with
   evidence, and confirms the root cause and a reproduction before any code changes.
6. **Can drive the app itself** (optional, `--browser`): a guarded Playwright browser for the backoffice and the POS
   (old Chromium when the POS needs WebSQL) to reproduce and check changes; you log in, it never types a password.
7. **Keeps local notes**: architecture overview and a plan/diagnosis/implementation record per change.

## Contents

- [Getting started](#getting-started-any-machine-any-openbravo-project)
  - [1. Get the kit onto the machine](#1-get-the-kit-onto-the-machine)
  - [2. Prerequisites](#2-prerequisites)
  - [3. Install into the instance: `/ob-install`](#3-install-into-the-instance-ob-install)
  - [4. First session: `/ob-start`](#4-first-session-ob-start)
  - [5. Daily use](#5-daily-use)
  - [Kit scripts from a shell](#kit-scripts-from-a-shell)
  - [Prerequisite versions](#prerequisite-versions)
  - [6. Updating the kit](#6-updating-the-kit)
  - [7. When to rescan (`/ob-map`)](#7-when-to-rescan-ob-map)
  - [8. Same setup on a colleague's machine](#8-same-setup-on-a-colleagues-machine-setup-profile)
- [Supported agents](#supported-agents)
- [How a change flows (`/ob-customize`)](#how-a-change-flows-ob-customize)
- [How a bug is debugged (`/ob-debug`)](#how-a-bug-is-debugged-ob-debug)
- [What each change needs to show up](#what-each-change-needs-to-show-up)
- [Safety in detail](#safety-in-detail)
- [The agent's browser](#the-agents-browser)
- [Troubleshooting](#troubleshooting)
- [Limits and what it does not do (yet)](#limits-and-what-it-does-not-do-yet)
- [Uninstall](#uninstall)
- [Two ways to run Tomcat (`server_mode`)](#two-ways-to-run-tomcat-server_mode)
- [Using Eclipse (optional)](#using-eclipse-optional)
- [Commands](#commands)
- [What it adds](#what-it-adds)
- [Test](#test)

## Getting started (any machine, any Openbravo project)

One install per Openbravo instance. The same kit folder can be installed into as many instances as you like.

**Quick start.** Once per machine:
```bash
git clone https://github.com/rajit-promantia/openbravo-Agent-kit.git ~/tools/openbravo-Agent-kit
python3 ~/tools/openbravo-Agent-kit/install.py --global
```
Then for each instance, start the agent there (`cd /path/to/instance && claude`, or `codex`, `agy`) and type:
```
/ob-install
```
Start a new agent session in the instance when it is done and type `/ob-start`. The steps below explain each one.
In Codex, commands start with `$` instead of `/` (`$ob-install`, `$ob-start`).

### 1. Get the kit onto the machine
```bash
git clone https://github.com/rajit-promantia/openbravo-Agent-kit.git ~/tools/openbravo-Agent-kit
# or over SSH:
git clone git@github.com:rajit-promantia/openbravo-Agent-kit.git ~/tools/openbravo-Agent-kit
```
The repo is private: you need access, and over HTTPS git asks for your GitHub login (use a personal access token as the
password). Without access, copy the folder from someone who has it (about 400 KB):
```bash
# on their machine, in ~/tools:
tar czf kit.tgz --exclude=__pycache__ --exclude=.git openbravo-Agent-kit
# on yours:
mkdir -p ~/tools && tar xzf kit.tgz -C ~/tools
```
The repo was called `openbravo-claude-starter` before. An older clone keeps working (GitHub redirects); to point it at
the new name: `git -C <your clone> remote set-url origin https://github.com/rajit-promantia/openbravo-Agent-kit.git`.
The folder name does not matter, as long as you use the same path in the `install.py` commands below.

### 2. Prerequisites
- Linux (Tomcat process detection), Python 3.9+ (standard library only), and one or more of Claude Code, Codex, Antigravity.
- The project's usual Openbravo stack: ant, the JDK its release needs, Tomcat, PostgreSQL. They do not have to be
  installed yet: you tell `/ob-install` which versions the project uses, and the kit downloads JDK, ant, Tomcat and node
  into `~/tools/ob-runtimes` (after asking) and prints the PostgreSQL install lines for you. See
  [Prerequisite versions](#prerequisite-versions).
- Optional, for the agent's browser: node 20 or newer (`npx`). Without it install skips the browser and the doctor says what to install.
  The headed browser needs a display (X11 or Wayland).
- The instance: the folder with `src-core/` and `build.xml`, with the project's repos cloned and their modules linked
  into `modules/` the way the team normally does it (any number of repos; a team link script is fine).

### 3. Install into the instance: `/ob-install`
**Once per machine**, make the `/ob-install` command available in every folder:
```bash
python3 ~/tools/openbravo-Agent-kit/install.py --global
```
It adds the command to the user-level skills of each agent found in your home folder (`~/.claude/skills`,
`~/.agents/skills` for Codex, `~/.gemini/config/skills` for Antigravity); `--global --agent codex` picks them yourself.
The command remembers where the kit folder is: rerun `--global` if you move it.

**Then in each instance**, start the agent in the instance folder and type `/ob-install`, with any of the options below
in the same syntax:
```
/ob-install
/ob-install --require java=11 --require ant=1.10 --require tomcat=9.0 --require postgresql=10
/ob-install --custom-prefix com.yourcompany --catalina-home /opt/tomcat --java-home /usr/lib/jvm/java-8 --agent claude
/ob-install --agent claude --agent codex --server-mode standalone --no-browser
/ob-install --profile ~/Downloads/ob-profile.json
/ob-install --help
```
It first checks Python (3.9+), then asks which versions of Java, ant, Tomcat and PostgreSQL the project uses (the kit
has no release table: you say), shows what is installed and what the instance's `build.xml` requires at minimum, and
offers to download what is missing. Options you give are used as they are. For the rest, the agent looks at the instance (custom module folders, a running
Tomcat, `$CATALINA_HOME`, `$JAVA_HOME`, installed JDKs), shows the values it proposes, and asks which agents, who runs
Tomcat and whether to set up the browser. It shows the full command and runs it only when you agree. With every option
given, it asks nothing but that confirmation. In an instance that already has the kit, `/ob-install` updates it and keeps
the agents and settings already installed.

When it is done, **start a new agent session** in the instance: skills and safety hooks installed during a session only
load in the next one.

**Without the agent** (scripts, CI, or before any agent works), `install.py` takes the same options directly:
```bash
python3 ~/tools/openbravo-Agent-kit/install.py /path/to/instance \
  --custom-prefix com.yourcompany \
  --catalina-home /path/to/tomcat \
  --java-home /path/to/jdk \
  --agent claude
```
Run from inside the instance, the path can be left out. Without `--agent`, a first install asks which agents in a
terminal (pressing Enter picks Claude) and installs Claude when there is no terminal; later runs keep the agents already
installed. See [Supported agents](#supported-agents). Install also runs the first scan, so it can take a minute on a
large instance.

| Option | Meaning |
|---|---|
| `--custom-prefix` | javapackage prefix of the project's own modules (repeatable). Needed for custom modules that are real folders in `modules/`; modules linked from repos are detected anyway, and you confirm repo roles later. |
| `--agent` | `claude`, `codex` or `antigravity` (repeatable). Newly listed agents are added; installed agents you leave out are removed after a confirmation. |
| `--yes` | skip that removal confirmation (needed when there is no terminal). |
| `--allow-unguarded` | install an agent even when its safety hooks cannot be written. See [Supported agents](#supported-agents). |
| `--catalina-home` / `--catalina-base` | the Tomcat this instance runs on. Optional: `/ob-start` asks if missing. |
| `--java-home` | the JDK for ant and Tomcat. Optional: the doctor lists the JDKs it finds and diagnoses build-log JDK errors. |
| `--require NAME=VERSION` | a version the project needs (repeatable): `java=11`, `ant=1.10`, `tomcat=9.0`, `postgresql=10`, `node=20`. A partial version names a release line. Recorded in `config.json`; the doctor checks it. A setup profile's JDK and Tomcat lines are used when none is given. |
| `--ant-home` | the ant to build with, when not the one on `PATH` (e.g. one the kit downloaded). |
| `--profile` | a setup profile from a colleague's instance (see [8](#8-same-setup-on-a-colleagues-machine-setup-profile)): its custom prefixes and server mode are used unless given, and `/ob-start` applies the rest. |
| `--browser` / `--no-browser` | set up (or not) a browser the agent drives itself, see [The agent's browser](#the-agents-browser). Without either, a terminal asks; no terminal means off. |
| `--server-mode` | who runs Tomcat: `standalone` (the agent builds, starts and restarts it; no Eclipse needed) or `eclipse` (Eclipse's server runs it; the agent never starts/stops it). Asked during install when omitted; change later with `ob_deploy.py mode`. |

Everything is **local to you**: shared state goes to `.openbravo-kit/`, notes to `docs/ob/`, each agent's skills, rules and
hooks to its own folders (table below), and the kit's paths are added to `.git/info/exclude`, so nothing reaches the
team's commits. Files the team tracks in git are never edited. Rerunning install is safe.

### 4. First session: `/ob-start`
```bash
cd /path/to/instance
claude      # Claude Code
codex       # Codex (first time: trust the project and approve the hooks with /hooks, see below)
agy         # Antigravity
```
Then type `/ob-start` (`$ob-start` in Codex). It takes you from a fresh install to a ready workspace, and resumes where it stopped if run again:
1. map the installation and confirm which linked repos are yours (`/ob-map`), correct the inferred module roles;
2. environment doctor (`/ob-setup`): JDK, Tomcat, properties, links, repo branches;
3. first build and server start, with a login check; then, when the browser is on, you log in once in the agent's browser window (and link a POS terminal) and the agent runs `ob_setup.py browser login-done`;
4. a short interview recorded in `docs/ob/architecture.md` → "Project context": version and stack, branches and tickets,
   environments and delivery, local data and test setup, terms, team conventions (never passwords or keys);
5. hand over to `/ob-customize` for the first ticket.

Until it is finished, every agent session in the instance starts with a one-line reminder of the open steps.

### 5. Daily use
| Need | Command |
|---|---|
| A ticket, CR or fix | `/ob-customize <ticket or requirement>` |
| A bug with an unknown cause | `/ob-debug <error or symptom>` |
| See the change in the running app | `/ob-deploy` |
| Build or environment trouble | `/ob-setup` |
| Modules added, linked or upgraded | `/ob-map` |
| Working in Eclipse | `/ob-eclipse` |

The agent asks before anything destructive (deletes, git history rewrites, DB drops, `update.database`, `export.database`);
answer each prompt (Codex blocks most of them instead, see below). Core and vendor files cannot be edited at all; changes go into custom modules.

### Kit scripts from a shell
The skills call these scripts; you can run them yourself from the instance folder. Where this README writes
`ob_deploy.py …` or `ob_setup.py …`, it means `python3 .openbravo-kit/bin/ob_deploy.py …` and so on.

| Need | Command |
|---|---|
| What the app runs vs the source, server mode | `python3 .openbravo-kit/bin/ob_deploy.py status` |
| Build with this instance's JDK and Tomcat | `python3 .openbravo-kit/bin/ob_deploy.py ant smartbuild` |
| Start / stop / restart Tomcat (standalone mode) | `python3 .openbravo-kit/bin/ob_deploy.py tomcat start` (`stop`, `restart`, `status`) |
| Errors since the last Tomcat start | `python3 .openbravo-kit/bin/ob_deploy.py tomcat logs` |
| Switch who runs Tomcat | `python3 .openbravo-kit/bin/ob_deploy.py mode standalone` (or `eclipse`) |
| Environment doctor | `python3 .openbravo-kit/bin/ob_setup.py check` |
| Link modules from repos (dry run; add `--apply`) | `python3 .openbravo-kit/bin/ob_setup.py link <repo folders>` |
| DB setup and restore steps | `python3 .openbravo-kit/bin/ob_setup.py commands --dump <file>` |
| Rescan modules and indexes | `python3 .openbravo-kit/bin/ob_scan.py` |
| Prerequisite versions: wanted, found, fix | `python3 .openbravo-kit/bin/ob_runtimes.py check` |
| Download JDK / ant / Tomcat / node (dry run; add `--apply`) | `python3 .openbravo-kit/bin/ob_runtimes.py install java 11` |
| PostgreSQL install lines (you run them) | `python3 .openbravo-kit/bin/ob_runtimes.py postgresql 14` |
| Eclipse check and click steps | `python3 .openbravo-kit/bin/ob_eclipse.py check`, `... steps` |
| Re-download the agent's browser | `python3 .openbravo-kit/bin/ob_setup.py browser install` |

Each script prints its options with `--help`.

### Prerequisite versions
The kit does not guess which versions an Openbravo release needs: the developer says, once per instance
(`/ob-install` asks; or `--require java=11 --require tomcat=9.0 ...`). Then:
- **Check**: the doctor (`/ob-setup`, `/ob-start`) compares each version asked for with what is installed and in use,
  and with the minimums the instance's `build.xml` enforces (e.g. 19Q3: Java 8+, ant 1.9.2+). Python 3.9+, git and the
  PostgreSQL client tools (`psql`, `pg_restore`, `createdb`) are checked too.
- **Install, no sudo**: JDK (Eclipse Temurin), ant and Tomcat (Apache archive) and node (nodejs.org) are downloaded into
  `~/tools/ob-runtimes/`, shared by every instance on the machine, after one confirmation. Each archive is checked
  against its published checksum before it is unpacked, and the system's own Java is never touched. The instance is
  then pointed at it (`--java-home`, `--catalina-home`; a downloaded ant is used for builds automatically).
- **Install, sudo**: PostgreSQL, Python and git. The kit prints the exact lines (for PostgreSQL including its own apt
  repository, for versions your OS does not ship) and you run them.

A version already installed elsewhere on the machine (e.g. another JDK in `/usr/lib/jvm`) is offered before any download.

### 6. Updating the kit
```bash
git -C ~/tools/openbravo-Agent-kit pull      # or copy the newer folder over the old one
python3 ~/tools/openbravo-Agent-kit/install.py --global   # refreshes /ob-install itself
```
Then type `/ob-install` in each instance (or run `python3 ~/tools/openbravo-Agent-kit/install.py /path/to/instance`): it
keeps the installed agents and settings. Rerunning the original command with all its options works too. Generated files are refreshed;
`module-roles.md`, `docs/ob/architecture.md` and `docs/ob/changes/` are never overwritten. New skills (such as `/ob-debug`)
arrive the same way; an install from before `.openbravo-kit/` (kit files in `.claude/openbravo/`) is migrated in place.
Restart agent sessions in the instance afterwards so they load the new skills and hooks.

### 7. When to rescan (`/ob-map`)
The indexes describe the code as it was at the last scan. Rescan after: linking, adding or removing modules; switching
branches in several repos; upgrading Openbravo or a vendor module; installing a new release of the kit (install does it).
`module-roles.md` and your notes survive every rescan.

### 8. Same setup on a colleague's machine (setup profile)
Once one instance is set up, a colleague can get the same setup on theirs without redoing your discovery work.

```mermaid
flowchart LR
  A[Your instance] -->|/ob-setup share my setup| P[ob-profile.json]
  D[(DB dump)] -.->|shared separately| B
  P -->|/ob-install --profile| B[Colleague's instance]
  B -->|/ob-start| S[clone / checkout · links · properties · notes · restore · build]
```

**You (the set-up machine):** in the agent, ask `/ob-setup share my setup` (`$ob-setup` in Codex). `/ob-start` suggests it
once your instance builds and runs. It writes `.openbravo-kit/ob-profile.json` and prints a message to send with it:
```
To get the same Openbravo setup as mine (Openbravo <version>):
1. Get access to: <repo URLs>
2. Get the kit, once per machine:
   git clone https://github.com/rajit-promantia/openbravo-Agent-kit.git ~/tools/openbravo-Agent-kit
   python3 ~/tools/openbravo-Agent-kit/install.py --global
3. Have the Openbravo instance folder of the same release. Open the agent in it and type
   /ob-install --profile <path to>/ob-profile.json   (Codex: $ob-install)
4. Start a new agent session in the instance and type /ob-start (Codex: $ob-start). ...
```
Send the profile, that message and the DB dump (the dump is never inside the profile).

**The colleague:** follows the message. Getting the kit onto the machine is the only command they type by hand. `--profile` copies the
profile into `.openbravo-kit/` and takes your custom prefixes, server mode and versions, so no other flags are needed:
`/ob-install` shows which of your JDK / ant / Tomcat / PostgreSQL / node versions they already have, offers to download
the missing JDK, ant, Tomcat or node into `~/tools/ob-runtimes`, and prints the PostgreSQL lines for them to run. A
version they state themselves (`--require`) wins over yours. From then on:
- every agent session starts with a reminder that a setup profile is waiting, until it is applied;
- `/ob-start` finds the profile by itself (or `/ob-start <file>` for one kept elsewhere), asks where their clones are,
  shows a dry run (version differences and prerequisite fixes, repos found and missing, links, properties, notes), and applies it after they agree;
- what only they can do is shown for them to run: `git clone` for a missing repo, `git checkout` for a repo on another
  branch, the rescan that makes a repo custom; `/ob-start` applies again after the clones;
- then it carries on as usual: doctor, DB restore, first build, login, and a project context interview where only the
  headings the profile left empty are asked.

**What the profile holds:** Openbravo / JDK / Tomcat versions, the project's prerequisite versions (`requirements`: the
ones you stated with `--require`, else the release lines your instance runs on: JDK, ant, Tomcat, PostgreSQL, node),
server mode, custom prefixes, each repo by its `origin` URL
with branch, commit and confirmed role, which module comes from which folder of which repo, the setup keys of
`Openbravo.properties` (`context.name`, `deploy.mode`, `bbdd.rdbms`, `bbdd.driver`, `bbdd.sid`, `bbdd.user`,
`bbdd.sessionConfig`), `module-roles.md` and the "Project context" notes. **No passwords, hosts or local paths.**
- Nothing the colleague wrote is overwritten: notes are filled only where empty, properties are backed up first, and their
  password stays theirs.
- Not carried: modules that are untracked real folders in `modules/` (export counts them, apply names the missing ones to copy by hand), machine fixes such as log paths,
  debug ports or Eclipse files, and the database itself.
- A profile from someone else is checked: unknown property keys and values with line breaks are ignored, and so are
  requirements that are not a known prerequisite with a plain version number. Notes are copied
  as written, so keep secrets out of them.

Underneath, the skills run `ob_setup.py profile export` and `ob_setup.py profile apply [FILE] --repos-dir DIR [--dump FILE]
[--apply]` (dry run without `--apply`); both work from any shell too.

## Supported agents

One instance can be set up for Claude Code, Codex and Antigravity (`agy`), each with the same skills, rules and guards.
Skills are named `/ob-start`, `/ob-customize` and so on (`$ob-start` in Codex).

| | Claude Code | Codex | Antigravity |
|---|---|---|---|
| Skills | `.claude/skills/ob-*` | `.agents/skills/ob-*` | `.agents/skills/ob-*` |
| Rules in context | `@.openbravo-kit/rules.md` in `CLAUDE.local.md` | printed by the session-start hook | `.agents/rules/openbravo.md` |
| Hooks | `.claude/settings.local.json` | `.codex/hooks.json` + `[features] hooks = true` in `.codex/config.toml` | `.agents/hooks.json` |
| Pre-approved commands (kit scripts, `ant smartbuild`, `compile.development`, `compile.web`) | `permissions.allow` in settings | `.codex/rules/openbravo.rules` | in the hook |
| Helper agents (`ob-tracer`, `ob-reviewer`) | `.claude/agents/ob-*.md` | `.codex/agents/ob-*.toml` (read-only by instruction, not enforced) | `.agents/agents/ob-*.md` (tools: `read_file` and `run_command`) |
| Browser (`ob-browser`, `ob-pos-browser`) | `.mcp.json` (git-excluded) + guarded hooks | only with `--allow-unguarded` (its hook deny for MCP is unverified) | none: its MCP config is global only; the doctor notes it |
| Risky commands | ask | DB-changing ant targets ask through Codex's own prompt in its default approval mode; other risky commands are blocked with "run it yourself in your terminal" | always a forced prompt, even in auto mode |

All files are merged, never replaced: the kit only adds and removes its own entries (those pointing at `ob_hook.py`, and files
named `ob-*` or `openbravo.*`). A hook file tracked in git is never touched: that agent is not installed and install prints
the entry to add by hand.

### Codex: one-time steps
1. Trust the project when Codex asks.
2. Run `/hooks` and approve the kit's hooks. Do it again after each kit update that changes them. Without the approval Codex
   runs without the guards.

Trade-off: the kit turns network access on in Codex's workspace sandbox (and makes the Tomcat base and your confirmed custom
repos outside the instance writable), so builds reach PostgreSQL and Tomcat. The hook therefore checks shell commands
(on every agent it also stops piped or interactive `psql` and `apply_patch` run from a shell) and reports any change in
core folders right after the command and again at session start. That report needs the Openbravo root to be a git
repository; the doctor says when it is not.

### Antigravity: permissions
Antigravity keeps its sandbox in the app settings, which the kit does not change. Install prints `write_file(<path>)` entries
for the custom repos outside the instance and the Tomcat base: add them there, and allow localhost network access, or
builds and server steps prompt or fail. Install says "none yet" until `/ob-map` has confirmed custom repos; rerun install after it.
`agy` in auto mode does not ask by itself (it ran `update.database` unprompted): the kit hook is what stops risky commands.

### Switching and using two at once
```
/ob-install --agent claude --yes
```
(or `python3 ~/tools/openbravo-Agent-kit/install.py /path/to/instance --agent claude --yes` from a shell) sets the installed agents to exactly the ones listed: new ones are added, the others are removed. The removal lists what
goes first and asks; `--yes` skips the question (required without a terminal). The new agents are installed first: if one
of them fails, nothing is removed and the old agent stays installed. Kept: module roles, repo roles, notes, server
mode and `/ob-start` progress, because they live in `.openbravo-kit/` and `docs/ob/`, so the new agent carries on where the
old one stopped. Several agents at once: `--agent claude --agent codex`. They share the same state in `.openbravo-kit/`.

### `--allow-unguarded`
If an agent's hook file cannot be written (tracked in git, or a Codex table that conflicts with the kit's), that agent is not
installed at all: no skills or rules without guards. `--allow-unguarded` installs it anyway, **without** the safety hooks: core
edits and destructive commands are then not stopped for that agent. Do not use it lightly; fix the hook file instead.

### Removing an agent
`install.py <instance> --agent <the agents to keep> --yes` deletes only that agent's kit files and entries (the table above;
`.agents/skills/ob-*` goes when neither Codex nor Antigravity remains). A kit file you edited is kept and named.
`.openbravo-kit/` and `docs/ob/` stay. To remove the last agent, delete `.openbravo-kit/` by hand as described under Uninstall.

## How a change flows (`/ob-customize`)

1. **Moment**: the agent restates the requirement as "when <event> in <screen/process>, <do/block/show> <what>" and lists
   the layers it touches (data, business rule, backoffice UI, POS, process/integration, print). One question if unclear.
2. **Trace**: the `ob-tracer` agent finds where that moment happens in core/vendor code and which hook or extension
   point fires there, and which custom module already does something similar.
3. **Plan** in `docs/ob/changes/<ticket>-<slug>/plan.md`: owning module, mechanism per layer, the core/vendor file used
   as the example, files to change, AD changes as UI steps, how to deploy and test, upgrade risk.
   **Nothing is changed until you approve the plan.**
4. **Implement** inside the owning custom module only.
5. **Deploy and test** with `/ob-deploy`, then exercise the scenario (or the agent tells you exactly what to click).
6. **Review** by the `ob-reviewer` agent, then `implementation.md` records files, commands, results and follow-ups.

The agent picks the lowest rung of the extension ladder (`.openbravo-kit/extension-guide.md`) that covers the need,
and says why if it climbs:

| Rung | Mechanism | Upgrade risk |
|---|---|---|
| 0 | configuration (preferences, roles, POS terminal type) | none |
| 1 | Application Dictionary in your module (tables, `EM_` columns, fields, processes, messages) | low |
| 2 | template module config script (change other modules' AD without code) | low–medium |
| 3 | declared extension points: Java hooks, event handlers, callouts, action handlers, POS hooks | low |
| 4 | UI composition: new subkinds, popups and buttons registered into existing containers | medium |
| 5 | overrides of existing behaviour (in-place `extend`, prototype wrapping) | high |
| 6 | core patch kept as a `.diff` in a custom repo | highest |

Application Dictionary changes are made in the Openbravo UI (or dev-DB SQL) assigned to the custom module, then
exported with `ant export.database` (the module must be **In Development**). The agent never hand-writes AD XML or UUIDs.

## How a bug is debugged (`/ob-debug`)

For a bug whose cause is not known yet: an error, a stack trace, wrong data or totals, a hook that does nothing, POS
sync/import failures, "works for X but not for Y", "only in production". Once the cause is known, `/ob-customize` does
the fix. Start it with the symptom, as exactly as you have it:
```
/ob-debug POS receipt sync fails with "NullPointerException in OrderLoader" for store 0123 since yesterday's deploy
```
1. **Symptom**: error text or trace, screen, user/role/org, record, expected vs actual, since when, how often, which
   environment. One question if the moment or the error is missing.
2. **Evidence, read-only**: `ob_deploy.py tomcat logs` (errors since the last start), `grep`/`zgrep` in `catalina.out`,
   `openbravo.log` and its rotated `.gz` files, the Data Import Entries / Errors While Importing POS Data windows,
   `psql -c "SELECT …"` with WHERE and LIMIT (connection from `Openbravo.properties`, never the password), and
   `ob_deploy.py status` to rule out the app running other code than the source. Only on another environment: its log
   excerpt and module versions are compared with local first.
3. **Trace** from the stack trace (topmost custom frame first) or from the moment with the `ob-tracer` agent;
   `git log` in the custom repos for "started after X".
4. **Cases**: every condition on the path that can produce this exact symptom, one row each in `diagnosis.md` with
   `file:line`, evidence for, evidence against, and **ruled out** / **possible**. When evidence is short: a breakpoint you
   set (JPDA port, or Eclipse Debug), a log level you raise, or temporary log lines in the custom module marked
   `TEMP ob-debug`.
5. **Root cause and reproduction**: the one case left, with `file:line` and why; the shortest steps that fail every time
   and a near variant that does not. If two cases remain, a check that tells them apart comes first. A core/vendor cause
   is first looked up in Openbravo's issue tracker (generic error text only).
6. **Fix proposal and plan**: in the custom module that has the bug, through the lowest extension rung for core/vendor
   behaviour, or as data/config steps for bad data. `plan.md` links `diagnosis.md`. **Nothing is changed until you approve.**
7. **Fix and verify** through `/ob-customize` (implement, `/ob-deploy`, review): the reproduction must pass, the near
   variant must still behave, and every `TEMP ob-debug` line is removed. The `ob-reviewer` agent checks the fix targets
   the root cause named in `diagnosis.md`.

With [the agent's browser](#the-agents-browser) the agent runs the reproduction itself in the session you logged in,
reads the console and network calls, and asks you before any Complete/Post/Pay-type click. Without it you do the clicks:
it gives you the steps, asks for the result (and the browser console for POS), then reads the logs. The notes stay in `docs/ob/changes/<ticket>-<slug>/`
(`diagnosis.md`, `plan.md`, `implementation.md`); `/ob-debug <same ticket>` resumes from them.

### Example: `/ob-debug` with the browser

The browser is a [Playwright MCP](https://github.com/microsoft/playwright-mcp) server (`ob-browser`, plus
`ob-pos-browser` for a WebSQL POS) that the kit installs for the agent. Playwright drives a real Chromium window on your
desktop; the agent sees each page as a snapshot (the page's text and controls), and can take screenshots and read the
browser console and network calls. It is limited to this instance's `http://localhost:<port>/<context>/`.

**Before the first run** (once per instance):
1. Install with the browser: `/ob-install --browser` (or `install.py <instance> --browser` from a shell).
2. Tomcat running: `python3 .openbravo-kit/bin/ob_deploy.py tomcat start` (or start it in Eclipse).
3. Start the agent in the instance folder (`cd <instance> && claude`) and check `/mcp` lists `ob-browser` as connected.
4. Log in once: ask *"open the backoffice login in ob-browser"*, then type your user and password **in the Chromium
   window**, not in the chat. The profile keeps the session, so later runs start logged in. `/ob-start` does this step
   for you on a new instance.

The tickets below are made-up examples of the flow.

**A backoffice bug.** You type:
```
/ob-debug TCK-812 Completing a sales order for business partner "Store 0123" shows "No price list version found",
other partners complete fine, since the 28 Nov deploy
```
What happens, step by step:

| Step | What the agent does | What you see / do |
|---|---|---|
| 1. Symptom | Writes the symptom into `docs/ob/changes/TCK-812-.../diagnosis.md`; reads `ob_deploy.py tomcat logs` | Answers one question if the role/org or record is missing |
| 1. Evidence | Opens *Sales Order* in `ob-browser`, filters to a draft order of Store 0123, reads the browser console and the network call behind the error (the response body has the server message) | The Chromium window moves through the screens; nothing is clicked that changes data |
| 2. Trace | Follows the code from the error text: the Complete process, the price list lookup, the custom module's hooks (`ob-tracer` agent) | Nothing |
| 3. Cases | Lists each condition that can give this exact error: no valid version for the order date, inactive price list, partner's price list in another org, a custom hook replacing the price list... and checks each with a `SELECT` or a screen | Reads the cases table in `diagnosis.md` |
| 4. Reproduction | Builds the shortest failing steps and a near variant (another partner, same order date). Runs them in the browser. When it reaches **Complete**, it stops: | **The agent's prompt asks before the Complete click.** You approve (local dev DB) or decline and click it yourself |
| 4. Proof | Takes a screenshot of the failing run and of the near variant, reads the console and `tomcat logs` after each, and copies the screenshots from `.openbravo-kit/browser/out-ob-browser/` to `docs/ob/changes/TCK-812-.../` | Screenshots you can attach to the ticket |
| 5. Plan | Writes the root cause (`file:line`, the condition) and the fix into `plan.md` | **You approve the plan**; nothing is changed before this |
| 6. Verify | After the fix (`/ob-customize`, `/ob-deploy`), runs the same steps again: the failing case now completes, the near variant still does | Before and after screenshots in the same folder |

**A POS bug.** Same flow, in `ob-pos-browser` when the POS needs the old Chromium (WebSQL, for example 19Q3):
```
/ob-debug POS terminal VBS-1 freezes on "Pay" when the receipt has a gift card line, no error on screen
```
The agent opens `/<context>/web/org.openbravo.retail.posterminal/`, builds the receipt, reads the **console** (where
POS JavaScript errors and hook failures show) and the **network** calls (the order sync request and its response), and
asks you before **Pay**. Sync errors are then checked in *Errors While Importing POS Data* in `ob-browser`. The POS
terminal must already be linked in the agent's POS profile (`/ob-start` step); the agent never types the terminal key
or password.

Plain requests work too, outside `/ob-debug`:
- "open Goods Receipt 1000234 in the browser and show me the console errors"
- "open the POS, add product 4512 and take a screenshot of the receipt"
- "show me the network calls when I click Process on this invoice" (it asks before the click)

**When the browser can't be used**, `/ob-debug` keeps going without it:

| Situation | What you see | What to do |
|---|---|---|
| Logged out (session expired) | The agent stops on the login page and asks you to log in | Type the login in the Chromium window; it continues |
| "In use by another session (profile lock)" | A second agent session on the same instance holds the browser | Close the other session, or let the agent give you the clicks |
| `ob-browser` not in `/mcp` | Installed without `--browser`, or the session started before the install | Rerun `/ob-install --browser`, restart the agent |
| Tomcat down | Pages don't load | `ob_deploy.py tomcat start` |

In each case the agent gives you the steps, asks you for the result and the console (F12 → Console), and reads
`tomcat logs` itself.

## What each change needs to show up

`/ob-deploy` works this out from the files changed since the last deploy; for reference:

| Changed | Step | Then |
|---|---|---|
| JS / CSS in a module `web/` folder | synced automatically as the agent edits (`ob_sync` hook) | reload the browser; POS: reload, clear site data if old code runs. Module not In Development: restart Tomcat |
| Java, config, libraries | `ob_deploy.py ant smartbuild` | restart Tomcat |
| DB model or AD source data (`src-db/`) | `ob_deploy.py ant smartbuild -Dlocal=no` (asks first) | restart Tomcat |
| AD changed in the UI | `ob_deploy.py ant export.database` (asks first) | check the XML landed in the owning module |

All builds go through `ob_deploy.py ant …`, which uses this instance's JDK and Tomcat from `config.json` (not whatever
`JAVA_HOME` / `CATALINA_*` the shell has), keeps the full log in `.openbravo-kit/run/` (newest 10) and prints only
the summary. Tomcat runs with a JPDA debug port (default 8000) for any IDE.

## Safety in detail

**Edits (the agent's edit tools) are blocked** on: Openbravo's own folders (`src*`, `web`, `WebContent`, `lib`, …), vendor
modules, repos whose role is not yet confirmed, and deployed copies of modules. The list is generated into
`.openbravo-kit/guard.json` on every scan. `OB_ALLOW_CORE_EDIT=1 claude` (or `codex`, `agy`) lifts the edit block for one session;
shell writes and destructive commands still ask.

**Shell commands that stop for you** (everything else runs; Claude and Antigravity ask, Codex differs, see below):
- deleting: `rm -r` / `rm -f`, `find -delete`;
- losing git work: `reset --hard`, `clean -f`, `checkout -- .`, `restore`, `branch -D`, `stash drop/clear`, `rebase`,
  `commit --amend`, force push;
- database: `dropdb`, `pg_restore --clean`, `psql` with DROP / TRUNCATE / ALTER or DELETE / UPDATE without WHERE;
- Openbravo: `ant update.database`, `create.database`, `export.database`, `install.source`, `apply.modules`,
  `smartbuild -Dlocal=no`;
- shell writes (`sed -i`, `cp`, `mv`, `>`, `tee`, `patch`, `git apply`) into core, vendor or deployed paths;
- piped or interactive `psql`, interactive `bash`/`sh`/`python3`, and `apply_patch` run from a shell (on every agent);
- a pre-approved command (kit scripts, `ant smartbuild`, `compile.*`) with anything extra: `ant -f` / `-buildfile` /
  `-lib` / `-propertyfile`, chaining (`&&`, `;`, `|`), redirects, `` ` `` or `$( )`. Only the plain command runs
  without asking.

If your permission mode does not show these prompts (some Claude auto/bypass modes), set `"bash_guard_mode": "deny"` in
`.openbravo-kit/config.json`: those commands are then refused and the agent asks you to run them yourself (in Claude, with `! <command>`).

**The agent's browser** has its own check on every action: free / asks / refused, see
[What the browser may do](#what-the-browser-may-do).

**The guard protects itself.** Edits and shell writes are also blocked on `.openbravo-kit/bin/`, `guard.json`,
`config.json`, the kit's change-detection state and install record in `.openbravo-kit/run/`, each agent's hook files and
the rules files, and a fixed floor (`src-core/`, `src/`, `src-db/`, `src-wad/`, `src-trl/`, `modules_core/`,
`lib/`, `build.xml`) is always guarded whatever `guard.json` says.

**Repo roles.** Each repo linked into `modules/` is *custom* (yours, editable) or *vendor* (read-only). The scanner
suggests a role; you confirm it in `/ob-map`. Until confirmed, a repo is read-only. Confirming a role the scanner did not
suggest (vendor to custom), or adding or moving a root, needs you at a real terminal: the scanner stops and prints the exact
line for you to run yourself.

**Secrets.** The DB password stays in `Openbravo.properties`; the kit reads it when it needs the database and never
writes it to `config.json` or notes. The `/ob-start` interview never records passwords, tokens or keys.

## The agent's browser

Optional. Install with `--browser` and the agent gets a real browser it drives itself, so it can open a screen, run the
reproduction, read the console and network calls and take screenshots, instead of asking you to click and paste.
`/ob-debug` (reproduction and near variant), `/ob-deploy` (reload and look after a change) and `/ob-customize` (exercise
the scenario, before/after screenshots) use it; screenshots that matter are copied into `docs/ob/changes/<ticket>-<slug>/`.
Without it, or when it can't be used (logged out, in use by another session), those skills fall back to giving you the
clicks.

### What you get
| Browser | For | Chromium |
|---|---|---|
| `ob-browser` | the backoffice, and the POS when the POS does not need an old browser | Playwright's current Chromium (falls back to the system Chrome if that download fails) |
| `ob-pos-browser` | the POS, only when it needs WebSQL (see below) | Chromium 117 (from playwright 1.38.1) |

Both run `@playwright/mcp@0.0.86` through `npx`, headed (a visible window). Each keeps its own profile in the instance
(`.openbravo-kit/browser/profile`, `pos-profile`), so your login and a linked POS terminal survive restarts, and writes
its page snapshots and screenshots to `.openbravo-kit/browser/out-ob-browser` / `out-ob-pos-browser`. All of
`.openbravo-kit/browser/` stays on your machine.

### What it needs
- node **20 or newer** with `npx` (found on `PATH` or under `~/.nvm`). Without it install skips the browser and says so;
  install node (`nvm install 20`) and rerun `/ob-install --browser`.
- A display (X11 or Wayland) for the window. No display: skip the login step (below) and the skills fall back.
- Disk and network on first install: Playwright's Chromium (about 150 MB), plus Chromium 117 for a WebSQL POS (about
  150 MB more). The first browser start also downloads `@playwright/mcp` into npm's cache.

### Setting it up
1. `/ob-install --browser` (or answer **Y** to "Set up a browser for the agent?"; `--no-browser` turns it
   off; with neither flag and no terminal it stays off). Reruns keep your choice, and with the browser on each rerun
   checks the downloads again (quick when they are already there).
2. Install decides which POS browser the instance needs, downloads the browsers and writes the agent's files.
3. In the first session, `/ob-start` opens `http://localhost:<port>/<context>/security/Login` in the agent's window:
   **you** log in there. With the POS it then opens `/<context>/web/org.openbravo.retail.posterminal/` (in
   `ob-pos-browser` when the POS needs the old browser, else in `ob-browser`) and you link the terminal once (terminal key,
   login). The agent then runs `ob_setup.py browser login-done`; run the same command yourself to skip the step.
4. Later: `python3 .openbravo-kit/bin/ob_setup.py browser install` downloads the browsers again and updates the agent's
   files. A failed download keeps a browser that still works.

### Launching and using it
You never start the browser yourself: the agent's session starts the browser servers, and the window opens on the
agent's first browser action.
1. Start the agent in the instance folder, after the install with `--browser`:
   `cd /path/to/instance && claude` (or `codex`, see [Per agent](#per-agent)). Already in a session when you installed?
   Quit and start it again: the agent loads its browser servers only at session start.
2. Check they are there (Claude): type `/mcp`; `ob-browser` (and `ob-pos-browser` when the POS needs it) should show as
   connected. Not listed: rerun `/ob-install --browser` and look at the doctor (`/ob-setup`).
3. Use it through the skills (`/ob-debug`, `/ob-deploy`, `/ob-customize` open it when they need it), or ask in plain
   words, for example: "open Sales Order in the browser and take a screenshot", "open the POS in the browser and show me
   the console errors", "reproduce the bug in the browser".
4. A window opens on your desktop. Watch it, and when the agent asks before a click (Complete, Post, Pay, ...) approve
   or decline in the agent's prompt. When it asks you to log in, type the login in that window.
5. Closing the window is fine: the next browser action opens it again with the same profile, still logged in.

Tomcat must be running for the pages to load (`ob_deploy.py tomcat start` in standalone mode; with `server_mode` eclipse, start it in Eclipse).

The agent **never types a password**. A logged-out session shows the login page: the agent asks you to log in in the
window and continues after.

### Which POS browser (per instance)
Openbravo's POS stored its offline data in WebSQL, which Chromium removed after version 118. Newer POS releases use a WASM
SQLite store instead. The kit decides, in this order:
1. **Your project context**: a line `- POS browser: <major>` under "## Project context" in `docs/ob/architecture.md`
   (the Chromium version your stores run). 118 or lower → old browser; higher → current. `/ob-start` asks for it only if
   the team cares.
2. **The code**: a `window.openDatabase(` call in `modules/org.openbravo.mobile.core/web/**/source` → the POS can use
   WebSQL → old browser.
3. Otherwise the current browser; no `org.openbravo.retail.posterminal` module → no POS browser.

The doctor prints the result and the reason, for example
`PR19Q3.4 · POS storage websql → POS browser: old (mobile.core has a WebSQL path ...)`, and warns when your project
context asks for a current browser but the code still has WebSQL. On 19Q3 the store is chosen per terminal
(`obpos_applications.use_wasm_impl`): most terminals use WebSQL, so it gets the old browser, and WASM terminals also run in
it. An old Chromium has unpatched security holes: it is held to the same localhost-only rule as the other.

### What the browser may do
The kit checks every browser action before it runs, from the last page snapshot.

**Free** (no prompt): snapshots, screenshots, console and network lists, hover, wait, tabs, resize, close, going back,
navigating anywhere inside this instance, typing in a named text field, choosing an option, clicks on labelled elements
that are not risky, and plain keys (letters, arrows, Tab, Escape).

**Asks you first:**
- a click or typing on an element whose text, or a button around it, reads like a process or commit: Complete, Process,
  Post, Unpost, Book, Void, Close, Reactivate, Reverse, Cancel, Confirm, Submit, Approve, Delete, Remove, Generate,
  Create, Pay, Sync, Done, OK, Total, Yes, Accept, and the Spanish Aceptar, Completar, Procesar, Contabilizar, Eliminar,
  Borrar, Anular, Reactivar, Pagar;
- an element with no visible label (icon-only buttons), or one that is not in the last snapshot;
- typing into something that is not a text field, text with Enter, Tab, Escape or another control character, or
  `submit`;
- the keys Enter, Space, Delete, Backspace and any Control, Alt or Meta combination;
- a URL inside the instance that runs an old servlet command (`Command=` other than `DEFAULT`, `/ad_actionbutton/`,
  `/ad_process/`): a GET there can change data;
- running JavaScript, dialogs, drag and drop, file uploads, and any tool the kit does not know;
- a snapshot of a login page, and reading a network request that is not in the last request list.

**Refused:**
- any URL outside `http://localhost:<port>/<context>` (other sites, other Tomcat apps, `..;` tricks);
- typing on a login page or into a password field;
- reading the login request (it carries your password);
- `filename` arguments (the browser would write files past the edit guard).

If the check itself fails (a bug, an unreadable config), the action asks instead of running, and navigation is refused.
Passwords that end up in the page snapshot files are replaced by `[redacted]` after every action.

### Per agent
| Agent | Browser |
|---|---|
| Claude | both servers in `.mcp.json` (git-excluded when the kit creates it, started without an approval prompt), free tools pre-approved, every call checked by the kit's hook; asks show as Claude's normal prompt |
| Codex | only with `--allow-unguarded`, on every install run (a rerun without it removes Codex's browser): the kit's hook check is not verified to stop MCP calls in Codex. Every ask becomes a refusal: "ask the developer to click it in the browser" |
| Antigravity | none: its MCP config is global, not per project. The doctor notes it |

### Known gaps
- Risky buttons labelled in another language than the word list are not recognised (they are free if they have a label).
- SmartClient form fields without an accessible name may ask on every type.
- One session per profile: a second agent session on the same instance gets "the agent's browser is in use by another
  session (profile lock)".
- If a recorded Chromium file is deleted, the doctor still shows the backoffice browser as OK but it will not start: run
  `ob_setup.py browser install`.
- Not yet tried in a live session on a real instance (unit tests and reviews only).

## Troubleshooting

| Symptom | Likely cause → fix |
|---|---|
| Build fails with `package javax.xml.ws does not exist` or "Unsupported major.minor" | wrong JDK for the release → `/ob-setup` lists the JDKs found; rescan with `--java-home` |
| Build fails with `cannot find symbol … class X` | a module (or the table behind an entity) is missing, unlinked or on another branch → the doctor's "Custom repos" branch lines; "does not declare as dependencies" in `module-map.md` |
| Plain `ant` deploys to the wrong Tomcat | shell `CATALINA_HOME` / `CATALINA_BASE` point elsewhere → always build with `ob_deploy.py ant …` |
| Tomcat won't start: "Cannot load this JVM TI agent twice" | your `CATALINA_OPTS` already has `-agentlib:jdwp` → remove it there, or set `JPDA_ADDRESS` to the port you want |
| JS change not visible | module not In Development (restart Tomcat), POS cache (clear site data), or Eclipse serves another webapp copy (see the Eclipse guide) |
| "Blocked: core/vendor path" when the agent edits | working as intended: the change belongs in a custom module; if the repo is really yours, confirm its role in `/ob-map` |
| The agent doesn't know a module or hook | indexes are stale → `/ob-map` |
| "the agent's browser is in use by another session (profile lock)" | another agent session holds the browser profile → close that session (or its browser window) and retry |
| The agent's browser is logged out (login page shows) | the session expired → log in again in the browser window; the agent never types the password |
| Install says no node 20, browser skipped | install node 20+ and rerun `/ob-install --browser` |
| An error or wrong behaviour in the app, cause unclear, or a fix that didn't hold | `/ob-debug <symptom>`: root cause and reproduction before the next fix |

## Limits and what it does not do (yet)

- **Versions come from you**: the kit has no table of which JDK / Tomcat / PostgreSQL each Openbravo release needs
  (Openbravo's requirements page needs a partner login). It enforces only the minimums the instance's `build.xml` states.
- **Installs without sudo only**: JDK, ant, Tomcat and node are downloaded (after asking); PostgreSQL, Python and git
  need your package manager, so the kit prints the lines and you run them.
- **Database from scratch**: config files (non-interactive `ant setup` where the release has it, else copied from
  `config/*.template`), the PostgreSQL role (a `sudo` line you run), `~/.pgpass` and the restore from a dump are guided
  (`ob_setup.py commands --dump <file>`). Creating an empty DB with `ant install.source` is not guided yet.
  Passwords never go into the chat: the lines that carry one are run by you with `! <command>`.
- **Eclipse workspace**: project files are generated, but the workspace, project import, JRE and server are clicks you
  do (printed by `ob_eclipse.py steps`).
- **No agent browser** (not installed, Codex without `--allow-unguarded`, Antigravity, no display): backoffice/POS
  reproductions and the browser console are yours to run and paste. With `server_mode` eclipse the server output is in
  Eclipse's Console view, not `catalina.out`. `/ob-debug` has not yet been tried on a real bug.
- **No commits, pushes or remote deploys**: work stays in your working tree; test/production delivery is your team's process.
- **The agent's browser** has passed its unit tests and reviews but not yet a live session on a real instance (see [Known gaps](#known-gaps)).
- **Tested** on a real 18Q3 instance (Enyo POS) only. Newer releases with the React / state-API POS are untested: check
  the first `/ob-map` summary and `extension-points.md` there.
- **Other agents** than Claude Code, Codex and Antigravity get no skills or safety hooks. The scripts in
  `.openbravo-kit/bin/` and the markdown files still work from any shell.
- `handoff-openbravo-claude-starter.md` and `docs/superpowers/` are notes for developing the kit, not needed to use it.

## Uninstall

Easiest: `/ob-install --agent <the ones to keep> --yes` (or the same options to `install.py`) removes the others (see Supported agents). By hand,
close the agent, then in the instance remove `.openbravo-kit/`, the agent folders in the table above (Supported agents), the
kit's hooks and permissions in `.claude/settings.local.json` (or the whole file if the kit created it), the
`@.openbravo-kit/rules.md` and `@.openbravo-kit/agent-notes/claude.md` lines in `CLAUDE.local.md` (Claude), and the kit's lines in `.git/info/exclude`. Keep `docs/ob/` if
you want your notes. Nothing in the team's repos is touched.

## Two ways to run Tomcat (`server_mode`)

| | `standalone` (default) | `eclipse` |
|---|---|---|
| Who runs Tomcat | the agent: `ob_deploy.py tomcat start/stop/restart` | Eclipse's server; the agent never starts or stops it |
| Webapp served | `<tomcat>/webapps/<context>` (one copy, what ant deploys) | Eclipse's `wtpwebapps/<context>` copy |
| After a Java/DB change | `/ob-deploy` builds and restarts | `/ob-deploy` builds; you press F5 and restart the server in Eclipse |
| Debugging | attach any IDE to port 8000 (Eclipse: Remote Java Application; hot-swap works) | Eclipse Debug |

Chosen at install (`--server-mode`, or a prompt), shown by `ob_deploy.py status` and the doctor, switched with
`ob_deploy.py mode standalone|eclipse` (asks in a terminal when no mode is given). Switching to eclipse stops the agent's
Tomcat; switching to standalone waits until Eclipse's server is stopped. Eclipse as an editor works in both modes.

## Using Eclipse (optional)

Not required: the agent builds with ant and runs Tomcat itself, with a JPDA debug port any IDE can attach to. If you want
Eclipse, run `/ob-eclipse`. You import four projects: `openbravo` (instance root), `OpenbravoCore` (`src-core`),
`OpenbravoWAD` (`src-wad`) and `OpenbravoTrl` (`src-trl`). Everything comes from the instance's own files
(`.classpath.template`, the component template, `.settings`), so it fits any release; `ob_eclipse.py check` verifies it. `src-test` (OpenbravoTest) is not needed.
The full guide is installed with the kit as `.openbravo-kit/eclipse-guide.md`
(source: `template/kit/eclipse-guide.md`). It covers which Eclipse version fits your Openbravo release
(chosen by the project's compliance level; 1.7 or older needs Eclipse 2024-06 or older), setup in order, the two webapp copies, the daily loop and troubleshooting.

## Commands

| Skill | Does |
|---|---|
| `/ob-install` | machine-wide (from `install.py --global`): install or update the kit in the current instance, taking `install.py`'s options; detects and confirms the ones not given |
| `/ob-start` | first session / onboarding: applies a waiting setup profile, runs the steps below in order, records project context, resumable |
| `/ob-map` | scan, confirm repo roles, write module roles, summary of risks and environment |
| `/ob-customize` | requirement → plan.md (with core/vendor example) → implement in a custom module → `/ob-deploy` → review → implementation.md |
| `/ob-debug` | symptom → every case on the code path where it can arise → root cause and reproduction in diagnosis.md → fix approved, then `/ob-customize` → repro rerun |
| `/ob-deploy` | what changed since the last deploy and the cheapest step to show it (copy+reload, smartbuild, DB update, restart) |
| `/ob-setup` | doctor, link modules from repos (or run the team's link script), export/restore link lists, setup profile for a colleague's machine, properties, DB steps |
| `/ob-eclipse` | optional: regenerate `.classpath` / WTP component from Openbravo's templates, verify Eclipse's webapp, UI steps |

Helper agents: `ob-tracer` (read-only: where does this moment happen, which hook fires there; used by `/ob-customize` and
`/ob-debug`), `ob-reviewer` (checks a finished change; for a bug fix also that it targets the diagnosed root cause).

## What it adds

| Path | Purpose |
|---|---|
| `.openbravo-kit/rules.md`, `extension-guide.md` | boundaries, never-without-asking list, example rule, extension ladder |
| `.openbravo-kit/eclipse-guide.md` | optional Eclipse setup: version choice, steps, daily loop, troubleshooting |
| `.openbravo-kit/module-map.md` | generated: repos and roles, modules, upgrade risks, shortcuts per custom module, patch files |
| `.openbravo-kit/java-index.md`, `ui-index.md`, `ui-kinds.md`, `extension-points.md` | generated knowledge indexes (grep them; `ui-kinds.md` is the full kind lookup table) |
| `.openbravo-kit/module-roles.md` | business role per module (yours; never overwritten) |
| `.openbravo-kit/config.json`, `guard.json` | instance facts (repos, Tomcat, JDK, In Development modules) and read-only paths |
| `.openbravo-kit/bin/` | `ob_scan`, `ob_deploy`, `ob_setup`, `ob_runtimes`, `ob_eclipse`; `ob_hook.py` is the one hook entry point of every agent: it blocks core edits, stops destructive commands, syncs web files and gives the session-start reminder of open `/ob-start` steps |
| `.mcp.json`, `.openbravo-kit/browser/` | only with `--browser`: the `ob-browser` / `ob-pos-browser` servers (git-excluded) and their profiles and page snapshots |
| `docs/ob/architecture.md`, `docs/ob/changes/<ticket>-<slug>/` | local notes: architecture (the scanner rewrites only the generated block), `diagnosis.md`, `plan.md`, `implementation.md` per change |

`OB_ALLOW_CORE_EDIT=1` before starting the agent unblocks edits on core for one session; shell writes and destructive commands still stop.

## Test

```bash
python3 -m unittest discover -s tests
```
