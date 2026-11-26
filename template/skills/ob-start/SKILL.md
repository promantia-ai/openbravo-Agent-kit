---
name: ob-start
description: First-session onboarding after the Openbravo starter pack is installed - applies a colleague's setup profile when one is given or waiting, checks what is already done and walks the developer through the rest in order (map and confirm repos, module roles, environment doctor, first build and server start, project context interview saved to docs/ob/architecture.md), then hands over to /ob-customize. Use right after install.py, when someone new joins an Openbravo project, when asked "how do I start", "set this project up", "onboard me", or to resume an unfinished setup.
---

# Start working on an Openbravo project

Goal: by the end, the agent knows this installation (modules, roles, extension points), the instance builds and runs, and
`docs/ob/architecture.md` holds the project facts the code cannot tell (branches, environments, test data, terms).
Everything stays local to this developer. Commands run from the instance root.

## 0. Where are we? (always first; this makes the skill resumable)
Check each item and show the list as done / to do. Start at the first "to do"; skip what is done.

| # | Done when | How to check |
|---|---|---|
| 1 | Kit installed and scanned | `.openbravo-kit/config.json` and `module-map.md` exist |
| 2 | Repo roles confirmed | no "**no**" in the Confirmed column of module-map.md "Repos linked into modules/" |
| 3 | Module roles written | every custom module in module-map.md has a line in `module-roles.md` |
| 4 | Environment healthy | `python3 .openbravo-kit/bin/ob_setup.py check` prints no Problems (or the user accepted the rest) |
| 5 | Builds and runs | `python3 .openbravo-kit/bin/ob_deploy.py tomcat status` shows `running` and `live_webapp_exists` true, and the user has logged in once |
| 5b | Agent's browser logged in (only when `browser.enabled` in config.json) | `ob_status.py` does not list it as open |
| 6 | Project context recorded | every heading under "## Project context" in `docs/ob/architecture.md` has content or "n/a" |

Before item 1: a **setup profile** is waiting when the user gave one (`/ob-start <file>`, in Codex `$ob-start <file>`) or
`python3 .openbravo-kit/bin/ob_status.py` lists "apply the setup profile". Then do "Setup profile" below first.

Missing config.json: the kit is not installed here. Print the install command from the kit's README
(`python3 <kit>/install.py <instance root> --custom-prefix ... --catalina-home ... --java-home ...`) and stop.

## Setup profile (only when one is given or waiting)
A colleague exported how their instance is set up; applying it gives this instance the same repos, module links, setup
properties and notes. Tell the user that in one line, then:
1. Ask where their repo clones live (offer the folder holding the repos already linked, else `~/git`) and whether they
   have the DB dump (its path, or later).
2. Dry run: `python3 .openbravo-kit/bin/ob_setup.py profile apply [<file>] --repos-dir <dir> [--dump <file>]`. Read it out
   briefly: version differences, repos found / missing, links it would create, properties it would change, notes it would fill.
3. With the user's OK, run it again with `--apply`. Lines marked `[you]` (`git clone`, `git checkout`, the rescan that
   makes a repo custom) are the user's: show them and wait. After clones, run `profile apply --apply` again until it
   prints "Profile applied".
4. Continue with item 1. Repo roles and module roles mostly come from the profile now: confirm only what is still open.
   In item 6, show the answers the profile filled and ask only the empty headings. The database and build steps the
   apply printed are item 5.

## 1-3. Map the installation
Follow the ob-map skill (`/ob-map`, in Codex `$ob-map`) (scan, confirm repo roles with the user, write module roles). Then show the user the business
areas and every role marked "(inferred)" and ask them to correct those in one pass. Their answers replace the guesses.

## 4. Environment
Follow the ob-setup skill (`/ob-setup`, in Codex `$ob-setup`), step 1 (doctor). One problem at a time, fix only with the user's agreement. Also point out:
- Custom repos far behind their default branch, or on another ticket's branch: the user decides whether to switch.
- No module In Development: export.database and instant JS reloads need the module being changed In Development
  (set in the Module window of the backoffice). Note it now; it matters for the first change, not for setup.

## 5. First build and start
Check `server_mode` (`ob_deploy.py mode`). If install could not ask, ask the user now: **standalone** (the agent runs Tomcat;
no Eclipse needed, any IDE can attach to port 8000) or **eclipse** (Eclipse's server runs it). Set it with
`ob_deploy.py mode <choice>`. For eclipse, do the build below, then follow the ob-eclipse skill (`/ob-eclipse`, in Codex `$ob-eclipse`) and let Eclipse start the server.
- No database yet: the ob-setup skill (`/ob-setup`, in Codex `$ob-setup`) step 3 (`ob_setup.py commands`) and run its commands one by one.
- Webapp missing or the last build failed: `python3 .openbravo-kit/bin/ob_deploy.py ant smartbuild`. If it fails,
  read the summary, run the doctor again (it diagnoses JDK and missing-class errors) and fix the cause before going on.
- Start: `ob_deploy.py tomcat start` (server_mode eclipse: the user starts it in Eclipse). Report
  the URL and any new ERROR lines. Ask the user to log in once and confirm it works; open the POS too if the project has one.
- Agent's browser (only when `.openbravo-kit/config.json` has `browser.enabled`; otherwise skip): the user logs in once in
  the browser window the agent drives; the agent never types a password.
  1. Open `http://localhost:<port>/<context>/security/Login` with `ob-browser`, tell the user to log in in that window, then
     check the backoffice loads. Never type into the login page.
  2. Project with the POS (`browser.pos.choice` is `old` or `current`): open
     `http://localhost:<port>/<context>/web/org.openbravo.retail.posterminal/` with `ob-pos-browser` when the choice is `old`,
     else with `ob-browser`. The user links the terminal there once (terminal key, login).
  3. `python3 .openbravo-kit/bin/ob_setup.py browser login-done`. No display or no wish for it: run the same command to skip the step.
  Browser missing or not installed: `ob_setup.py browser install`, or tell the user to rerun install with `--browser`.

## 6. Project context interview
The code shows how things are built, not how the team works. Make sure `docs/ob/architecture.md` has this section after
the generated block (add missing headings; never remove or rewrite what people wrote):

```
## Project context
### Version and stack
### Branches and tickets
### Environments and delivery
### Local data and test setup
### Terms
### Team conventions
```

Ask in two or three short rounds (not all at once), offering what you already found as the default answer.

- **Version and stack**: Openbravo release (check `src-core`/AD_MODULE versions first), POS in use, other systems connected
  (fill from the integrations listed in the generated block and ask what each one talks to).
- **Branches and tickets**: default branch per repo, ticket id format, branch naming, whether one ticket spans several
  repos, how repos are combined for a release (a module list, tags, a superproject).
- **Environments and delivery**: test / UAT / production, how a change gets there (module export, git pull on the server,
  CI), who deploys, anything that must never be done locally against a shared DB.
- **Local data and test setup**: where the DB dump comes from and how often to refresh it, the organization / store /
  POS terminal / user role to test with. Names only: **never write passwords, tokens or keys into any file**.
  POS only: which Chromium major version the stores' POS runs on, as a line `- POS browser: <major>` (118 or lower =
  old browser for the agent, higher = current). Ask only if the team cares; without it the kit decides from the code.
- **Terms**: business words, acronyms and module nicknames the team uses.
- **Team conventions**: commit message format, code review, who owns which modules, anything else "everyone knows".

Write answers as short bullets under each heading. Unknown → `?` plus who might know; not relevant → `n/a`.

## 7. Hand over
When items 4 and 5 are done (the user confirmed the login), run `python3 .openbravo-kit/bin/ob_status.py --done`.
Until then, and while any other item is open, every session starts with a reminder to run the ob-start skill (`/ob-start`, in Codex `$ob-start`).
When this instance builds and runs, add one line to the report: teammates can get the same setup with
"share my setup" (the ob-setup skill exports a profile and the message to send them).
Report: the six items with their state, open problems, and anything that needs someone else (access, a DB dump,
an answer). End with the next move: "Give me a ticket or requirement and I'll start with the ob-customize skill (`/ob-customize`, in Codex `$ob-customize`)."
