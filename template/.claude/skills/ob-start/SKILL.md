---
name: ob-start
description: First-session onboarding after the Openbravo starter pack is installed - checks what is already done and walks the developer through the rest in order (map and confirm repos, module roles, environment doctor, first build and server start, project context interview saved to docs/ob/architecture.md), then hands over to /ob-customize. Use right after install.py, when someone new joins an Openbravo project, when asked "how do I start", "set this project up", "onboard me", or to resume an unfinished setup.
---

# Start working on an Openbravo project

Goal: by the end, Claude knows this installation (modules, roles, extension points), the instance builds and runs, and
`docs/ob/architecture.md` holds the project facts the code cannot tell (branches, environments, test data, terms).
Everything stays local to this developer. Commands run from the instance root.

## 0. Where are we? (always first; this makes the skill resumable)
Check each item and show the list as done / to do. Start at the first "to do"; skip what is done.

| # | Done when | How to check |
|---|---|---|
| 1 | Kit installed and scanned | `.claude/openbravo/config.json` and `module-map.md` exist |
| 2 | Repo roles confirmed | no "**no**" in the Confirmed column of module-map.md "Repos linked into modules/" |
| 3 | Module roles written | every custom module in module-map.md has a line in `module-roles.md` |
| 4 | Environment healthy | `python3 .claude/openbravo/bin/ob_setup.py check` prints no Problems (or the user accepted the rest) |
| 5 | Builds and runs | `python3 .claude/openbravo/bin/ob_deploy.py tomcat status` shows `running` and `live_webapp_exists` true, and the user has logged in once |
| 6 | Project context recorded | every heading under "## Project context" in `docs/ob/architecture.md` has content or "n/a" |

Missing config.json: the kit is not installed here. Print the install command from the kit's README
(`python3 <kit>/install.py <instance root> --custom-prefix ... --catalina-home ... --java-home ...`) and stop.

## 1-3. Map the installation
Follow the `/ob-map` skill (scan, confirm repo roles with the user, write module roles). Then show the user the business
areas and every role marked "(inferred)" and ask them to correct those in one pass. Their answers replace the guesses.

## 4. Environment
Follow the `/ob-setup` skill, step 1 (doctor). One problem at a time, fix only with the user's agreement. Also point out:
- Custom repos far behind their default branch, or on another ticket's branch: the user decides whether to switch.
- No module In Development: export.database and instant JS reloads need the module being changed In Development
  (set in the Module window of the backoffice). Note it now; it matters for the first change, not for setup.

## 5. First build and start
Ask once whether the developer uses Eclipse. If yes, do the build below, then follow `/ob-eclipse` and let
Eclipse start the server instead of `ob_deploy.py tomcat start`. If no, go on; they can run `/ob-eclipse` later.
- No database yet: `/ob-setup` step 3 (`ob_setup.py commands`) and run its commands one by one.
- Webapp missing or the last build failed: `python3 .claude/openbravo/bin/ob_deploy.py ant smartbuild`. If it fails,
  read the summary, run the doctor again (it diagnoses JDK and missing-class errors) and fix the cause before going on.
- Start: `ob_deploy.py tomcat start` (or the user restarts it in Eclipse when config says Eclipse owns Tomcat). Report
  the URL and any new ERROR lines. Ask the user to log in once and confirm it works; open the POS too if the project has one.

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
- **Terms**: business words, acronyms and module nicknames the team uses.
- **Team conventions**: commit message format, code review, who owns which modules, anything else "everyone knows".

Write answers as short bullets under each heading. Unknown → `?` plus who might know; not relevant → `n/a`.

## 7. Hand over
Report: the six items with their state, open problems, and anything that needs someone else (access, a DB dump,
an answer). End with the next move: "Give me a ticket or requirement and I'll start with /ob-customize."
