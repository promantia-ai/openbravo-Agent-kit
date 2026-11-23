# openbravo-claude-starter

Claude Code setup for any Openbravo ERP / Retail project. It makes Claude a local development companion that:
1. **Is safe**: never edits core/vendor code (edit guard), and asks before anything destructive (file deletes, git history
   rewrites, DB drops, `update.database`, `export.database`, shell writes into core).
2. **Knows what to extend**: maps every module to the repo it is linked from, and builds indexes of the Java types,
   Enyo/SmartClient kinds, popups, arrays and hooks actually installed, with **core/vendor code as the reference** and
   shortcuts in custom code flagged as "don't copy".
3. **Renders changes in the running app**: web files are synced as they are edited; `/ob-deploy` builds, updates the DB
   or restarts Tomcat only as much as the change needs, using this instance's JDK and Tomcat.
4. **Sets up and checks the instance**: doctor, module linking from repos, properties, DB/first-build steps; Eclipse optional.
5. **Keeps local notes**: architecture overview and a plan/implementation record per change.

## Getting started (any machine, any Openbravo project)

One install per Openbravo instance. The same kit folder can be installed into as many instances as you like.

### 1. Get the kit onto the machine
```bash
git clone https://github.com/rajit-promantia/openbravo-claude-starter.git ~/tools/openbravo-claude-starter
```
The repo is private: you need access, and git asks for your GitHub login (use a personal access token as the password,
or SSH: `git@github.com:rajit-promantia/openbravo-claude-starter.git`). Without access, copy the folder instead
(about 400 KB): `tar czf kit.tgz --exclude=__pycache__ --exclude=.git openbravo-claude-starter`, then `tar xzf kit.tgz -C ~/tools`.

### 2. Prerequisites
- Linux (Tomcat process detection), Python 3.9+ (standard library only), Claude Code.
- The project's usual Openbravo stack: ant, the JDK its release needs, Tomcat, PostgreSQL. They do not have to work yet;
  `/ob-start` checks them and helps fix them.
- The instance: the folder with `src-core/` and `build.xml`, with the project's repos cloned and their modules linked
  into `modules/` the way the team normally does it (any number of repos; a team link script is fine).

### 3. Install into the instance
```bash
python3 ~/tools/openbravo-claude-starter/install.py /path/to/instance \
  --custom-prefix com.yourcompany \
  --catalina-home /path/to/tomcat \
  --java-home /path/to/jdk
```
| Option | Meaning |
|---|---|
| `--custom-prefix` | javapackage prefix of the project's own modules (repeatable). Needed for custom modules that are real folders in `modules/`; modules linked from repos are detected anyway, and you confirm repo roles later. |
| `--catalina-home` / `--catalina-base` | the Tomcat this instance runs on. Optional: `/ob-start` asks if missing. |
| `--java-home` | the JDK for ant and Tomcat. Optional: the doctor lists the JDKs it finds and diagnoses build-log JDK errors. |
| `--server-mode` | who runs Tomcat: `standalone` (Claude builds, starts and restarts it; no Eclipse needed) or `eclipse` (Eclipse's server runs it; Claude never starts/stops it). Asked during install when omitted; change later with `ob_deploy.py mode`. |

Everything is **local to you**: the rules import goes to `CLAUDE.local.md`, hooks/permissions to
`.claude/settings.local.json`, notes to `docs/ob/`, and the kit's paths are added to `.git/info/exclude`, so nothing
reaches the team's commits. Rerunning install is safe.

### 4. First session: `/ob-start`
```bash
cd /path/to/instance && claude
```
Then type `/ob-start`. It takes you from a fresh install to a ready workspace, and resumes where it stopped if run again:
1. map the installation and confirm which linked repos are yours (`/ob-map`), correct the inferred module roles;
2. environment doctor (`/ob-setup`): JDK, Tomcat, properties, links, repo branches;
3. first build and server start, with a login check;
4. a short interview recorded in `docs/ob/architecture.md` → "Project context": version and stack, branches and tickets,
   environments and delivery, local data and test setup, terms, team conventions (never passwords or keys);
5. hand over to `/ob-customize` for the first ticket.

Until it is finished, every Claude session in the instance starts with a one-line reminder of the open steps.

### 5. Daily use
| Need | Command |
|---|---|
| A ticket, CR or fix | `/ob-customize <ticket or requirement>` |
| See the change in the running app | `/ob-deploy` |
| Build or environment trouble | `/ob-setup` |
| Modules added, linked or upgraded | `/ob-map` |
| Working in Eclipse | `/ob-eclipse` |

Claude asks before anything destructive (deletes, git history rewrites, DB drops, `update.database`, `export.database`);
answer each prompt. Core and vendor files cannot be edited at all; changes go into custom modules.

### 6. Updating the kit
`git -C ~/tools/openbravo-claude-starter pull` (or copy the newer folder over the old one), then rerun the same
`install.py` command. Generated files are refreshed;
`module-roles.md`, `docs/ob/architecture.md` and `docs/ob/changes/` are never overwritten.

### 7. When to rescan (`/ob-map`)
The indexes describe the code as it was at the last scan. Rescan after: linking, adding or removing modules; switching
branches in several repos; upgrading Openbravo or a vendor module; installing a new release of the kit (install does it).
`module-roles.md` and your notes survive every rescan.

## How a change flows (`/ob-customize`)

1. **Moment**: Claude restates the requirement as "when <event> in <screen/process>, <do/block/show> <what>" and lists
   the layers it touches (data, business rule, backoffice UI, POS, process/integration, print). One question if unclear.
2. **Trace**: the `ob-tracer` agent finds where that moment happens in core/vendor code and which hook or extension
   point fires there, and which custom module already does something similar.
3. **Plan** in `docs/ob/changes/<ticket>-<slug>/plan.md`: owning module, mechanism per layer, the core/vendor file used
   as the example, files to change, AD changes as UI steps, how to deploy and test, upgrade risk.
   **Nothing is changed until you approve the plan.**
4. **Implement** inside the owning custom module only.
5. **Deploy and test** with `/ob-deploy`, then exercise the scenario (or Claude tells you exactly what to click).
6. **Review** by the `ob-reviewer` agent, then `implementation.md` records files, commands, results and follow-ups.

Claude picks the lowest rung of the extension ladder (`.claude/openbravo/extension-guide.md`) that covers the need,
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
exported with `ant export.database` (the module must be **In Development**). Claude never hand-writes AD XML or UUIDs.

## What each change needs to show up

`/ob-deploy` works this out from the files changed since the last deploy; for reference:

| Changed | Step | Then |
|---|---|---|
| JS / CSS in a module `web/` folder | synced automatically as Claude edits (`ob_sync` hook) | reload the browser; POS: reload, clear site data if old code runs. Module not In Development: restart Tomcat |
| Java, config, libraries | `ob_deploy.py ant smartbuild` | restart Tomcat |
| DB model or AD source data (`src-db/`) | `ob_deploy.py ant smartbuild -Dlocal=no` (asks first) | restart Tomcat |
| AD changed in the UI | `ob_deploy.py ant export.database` (asks first) | check the XML landed in the owning module |

All builds go through `ob_deploy.py ant …`, which uses this instance's JDK and Tomcat from `config.json` (not whatever
`JAVA_HOME` / `CATALINA_*` the shell has), keeps the full log in `.claude/openbravo/run/` (newest 10) and prints only
the summary. Tomcat runs with a JPDA debug port (default 8000) for any IDE.

## Safety in detail

**Edits (Edit/Write tools) are blocked** on: Openbravo's own folders (`src*`, `web`, `WebContent`, `lib`, …), vendor
modules, repos whose role is not yet confirmed, and deployed copies of modules. The list is generated into
`.claude/openbravo/guard.json` on every scan. `OB_ALLOW_CORE_EDIT=1 claude` lifts the edit block for one session;
shell writes and destructive commands still ask.

**Shell commands that ask first** (everything else runs):
- deleting: `rm -r` / `rm -f`, `find -delete`;
- losing git work: `reset --hard`, `clean -f`, `checkout -- .`, `restore`, `branch -D`, `stash drop/clear`, `rebase`,
  `commit --amend`, force push;
- database: `dropdb`, `pg_restore --clean`, `psql` with DROP / TRUNCATE / ALTER or DELETE / UPDATE without WHERE;
- Openbravo: `ant update.database`, `create.database`, `export.database`, `install.source`, `apply.modules`,
  `smartbuild -Dlocal=no`;
- shell writes (`sed -i`, `cp`, `mv`, `>`, `tee`, `patch`, `git apply`) into core, vendor or deployed paths.

If your permission mode does not show these prompts (some auto/bypass modes), set `"bash_guard_mode": "deny"` in
`.claude/openbravo/config.json`: those commands are then refused and Claude asks you to run them yourself with `! <command>`.

**Repo roles.** Each repo linked into `modules/` is *custom* (yours, editable) or *vendor* (read-only). The scanner
suggests a role; you confirm it in `/ob-map`. Until confirmed, a repo is read-only.

**Secrets.** The DB password stays in `Openbravo.properties`; the kit reads it when it needs the database and never
writes it to `config.json` or notes. The `/ob-start` interview never records passwords, tokens or keys.

## Troubleshooting

| Symptom | Likely cause → fix |
|---|---|
| Build fails with `package javax.xml.ws does not exist` or "Unsupported major.minor" | wrong JDK for the release → `/ob-setup` lists the JDKs found; rescan with `--java-home` |
| Build fails with `cannot find symbol … class X` | a module (or the table behind an entity) is missing, unlinked or on another branch → the doctor's "Custom repos" branch lines; "does not declare as dependencies" in `module-map.md` |
| Plain `ant` deploys to the wrong Tomcat | shell `CATALINA_HOME` / `CATALINA_BASE` point elsewhere → always build with `ob_deploy.py ant …` |
| Tomcat won't start: "Cannot load this JVM TI agent twice" | your `CATALINA_OPTS` already has `-agentlib:jdwp` → remove it there, or set `JPDA_ADDRESS` to the port you want |
| JS change not visible | module not In Development (restart Tomcat), POS cache (clear site data), or Eclipse serves another webapp copy (see the Eclipse guide) |
| "Blocked: core/vendor path" when Claude edits | working as intended: the change belongs in a custom module; if the repo is really yours, confirm its role in `/ob-map` |
| Claude doesn't know a module or hook | indexes are stale → `/ob-map` |

## Limits and what it does not do (yet)

- **Installs nothing**: missing JDK, ant, Tomcat or PostgreSQL are diagnosed with what to install, not installed.
- **Database from scratch**: config files (non-interactive `ant setup` where the release has it, else copied from
  `config/*.template`), the PostgreSQL role (a `sudo` line you run), `~/.pgpass` and the restore from a dump are guided
  (`ob_setup.py commands --dump <file>`). Creating an empty DB with `ant install.source` is not guided yet.
  Passwords never go into the chat: the lines that carry one are run by you with `! <command>`.
- **Eclipse workspace**: project files are generated, but the workspace, project import, JRE and server are clicks you
  do (printed by `ob_eclipse.py steps`).
- **No commits, pushes or remote deploys**: work stays in your working tree; test/production delivery is your team's process.
- **Tested** on a real 18Q3 instance (Enyo POS) only. Newer releases with the React / state-API POS are untested: check
  the first `/ob-map` summary and `extension-points.md` there.
- **Claude Code only** for skills and hooks. The scripts in `.claude/openbravo/bin/` and the markdown files work from any
  shell or tool, but other agents would not get the safety hooks.
- `handoff-openbravo-claude-starter.md` and `docs/superpowers/` are notes for developing the kit, not needed to use it.

## Uninstall

Close Claude, then in the instance remove `.claude/openbravo/`, `.claude/skills/ob-*`, `.claude/agents/ob-*.md`, the
kit's hooks and permissions in `.claude/settings.local.json` (or the whole file if the kit created it), the
`@.claude/openbravo/rules.md` line in `CLAUDE.local.md`, and the kit's lines in `.git/info/exclude`. Keep `docs/ob/` if
you want your notes. Nothing in the team's repos is touched.

## Two ways to run Tomcat (`server_mode`)

| | `standalone` (default) | `eclipse` |
|---|---|---|
| Who runs Tomcat | Claude: `ob_deploy.py tomcat start/stop/restart` | Eclipse's server; Claude never starts or stops it |
| Webapp served | `<tomcat>/webapps/<context>` (one copy, what ant deploys) | Eclipse's `wtpwebapps/<context>` copy |
| After a Java/DB change | `/ob-deploy` builds and restarts | `/ob-deploy` builds; you press F5 and restart the server in Eclipse |
| Debugging | attach any IDE to port 8000 (Eclipse: Remote Java Application; hot-swap works) | Eclipse Debug |

Chosen at install (`--server-mode`, or a prompt), shown by `ob_deploy.py status` and the doctor, switched with
`ob_deploy.py mode standalone|eclipse` (asks in a terminal when no mode is given). Switching to eclipse stops Claude's
Tomcat; switching to standalone waits until Eclipse's server is stopped. Eclipse as an editor works in both modes.

## Using Eclipse (optional)

Not required: Claude builds with ant and runs Tomcat itself, with a JPDA debug port any IDE can attach to. If you want
Eclipse, run `/ob-eclipse`. You import four projects: `openbravo` (instance root), `OpenbravoCore` (`src-core`),
`OpenbravoWAD` (`src-wad`) and `OpenbravoTrl` (`src-trl`). Everything comes from the instance's own files
(`.classpath.template`, the component template, `.settings`), so it fits any release; `ob_eclipse.py check` verifies it. `src-test` (OpenbravoTest) is not needed.
The full guide is installed with the kit as `.claude/openbravo/eclipse-guide.md`
(source: `template/.claude/openbravo/eclipse-guide.md`). It covers which Eclipse version fits your Openbravo release
(chosen by the project's compliance level; 1.7 or older needs Eclipse 2024-06 or older), setup in order, the two webapp copies, the daily loop and troubleshooting.

## Commands

| Skill | Does |
|---|---|
| `/ob-start` | first session / onboarding: runs the steps below in order, records project context, resumable |
| `/ob-map` | scan, confirm repo roles, write module roles, summary of risks and environment |
| `/ob-customize` | requirement → plan.md (with core/vendor example) → implement in a custom module → `/ob-deploy` → review → implementation.md |
| `/ob-deploy` | what changed since the last deploy and the cheapest step to show it (copy+reload, smartbuild, DB update, restart) |
| `/ob-setup` | doctor, link modules from repos (or run the team's link script), export/restore link lists, properties, DB steps |
| `/ob-eclipse` | optional: regenerate `.classpath` / WTP component from Openbravo's templates, verify Eclipse's webapp, UI steps |

Agents: `ob-tracer` (read-only: where does this moment happen, which hook fires there), `ob-reviewer` (checks a finished change).

## What it adds

| Path | Purpose |
|---|---|
| `.claude/openbravo/rules.md`, `extension-guide.md` | boundaries, never-without-asking list, example rule, extension ladder |
| `.claude/openbravo/eclipse-guide.md` | optional Eclipse setup: version choice, steps, daily loop, troubleshooting |
| `.claude/openbravo/module-map.md` | generated: repos and roles, modules, upgrade risks, shortcuts per custom module, patch files |
| `.claude/openbravo/java-index.md`, `ui-index.md`, `ui-kinds.md`, `extension-points.md` | generated knowledge indexes (grep them; `ui-kinds.md` is the full kind lookup table) |
| `.claude/openbravo/module-roles.md` | business role per module (yours; never overwritten) |
| `.claude/openbravo/config.json`, `guard.json` | instance facts (repos, Tomcat, JDK, In Development modules) and read-only paths |
| `.claude/openbravo/bin/` | `ob_scan`, `ob_deploy`, `ob_setup`, `ob_eclipse`; hooks `guard_core` (blocks core edits), `guard_bash` (asks before destructive commands), `ob_sync` (syncs web files), `ob_status` (session-start reminder of open `/ob-start` steps) |
| `docs/ob/architecture.md`, `docs/ob/changes/` | local notes; the scanner rewrites only the generated block |

`OB_ALLOW_CORE_EDIT=1 claude` unblocks Edit/Write on core for one session; shell writes and destructive commands still ask.

## Test

```bash
python3 -m unittest discover -s tests
```
