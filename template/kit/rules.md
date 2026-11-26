# Openbravo development rules (from openbravo-claude-starter)

This workspace customizes Openbravo ERP / Retail. The platform and vendor modules are **not ours**:
requirements are met by adding or changing *custom modules* that plug into Openbravo's extension points.

## Know the installation before changing it
- `.openbravo-kit/module-map.md`: every module, whether it is core, vendor or custom, what it contributes, and upgrade risks.
- `.openbravo-kit/extension-points.md`: the Java hooks, POS hooks, extended tables and template changes that exist **in this version**.
- `.openbravo-kit/module-roles.md`: business role of each custom module (maintained by the ob-map skill, edited by people).
- `.openbravo-kit/java-index.md`: every core/vendor Java type that gets extended, with a core/vendor example and a clean custom example.
- `.openbravo-kit/ui-index.md`: Enyo/Backbone/SmartClient kinds, popups, menu/toolbar arrays and JS hooks, with examples.
  `ui-kinds.md`: every core/vendor kind with its parent and file (lookup only).
- `.openbravo-kit/extension-guide.md`: which extension mechanism to use for which kind of requirement.
Consult the relevant one before planning. `java-index.md`, `ui-index.md`, `ui-kinds.md` and `extension-points.md` are large
generated tables: `grep -n` them for the class, kind or hook name and read only the matching rows, never the whole file.
If they are missing or stale, run the ob-map skill.
- `docs/ob/architecture.md`: how this instance is wired (generated block) plus the developer's own notes.
- `docs/ob/changes/<ticket>-<slug>/plan.md` and `implementation.md`: per-change plan and record; read them when resuming work.
These docs are local to this developer (git-excluded). Never commit them or the agent's own config folders.

## Workflow
Skills (`/ob-start`; in Codex `$ob-start`): ob-start for a first session or an unfinished setup. ob-customize for any change (uses the `ob-tracer` helper agent to find the moment, writes plan.md, ends with ob-deploy and the
`ob-reviewer` helper agent). ob-debug for a bug whose cause is unknown (cases, root cause, repro, then the fix via ob-customize). ob-deploy to render a change. ob-setup for environment problems. ob-eclipse only if the user uses Eclipse.
No helper agents available? Follow `.openbravo-kit/agents/ob-tracer.md` / `ob-reviewer.md` yourself. Agent-specific notes: `.openbravo-kit/agent-notes/`.

## Boundaries
- Edit only custom modules (paths in module-map.md "Custom modules"). Core, vendor modules and deployed copies are read-only; a hook blocks edits there.
- Prefer the least invasive mechanism (extension-guide.md ladder). Every rung you climb is upgrade cost; say which rung you chose and why.
- Copy the API shape from an existing example in this codebase (`grep` the base class or hook name). Openbravo APIs differ by release; don't trust memory.
- Application Dictionary (windows, tabs, fields, columns, processes, messages) lives in the DB and is exported to `src-db/database/**.xml`.
  Make AD changes in the Openbravo UI (or dev-DB SQL) assigned to the custom module, then run `ant export.database`. Don't hand-write AD XML or UUIDs.
- Columns added to tables of other modules are named `EM_<PREFIX>_<NAME>`, where PREFIX is the owning module's DB prefix.
- A core change is the last resort. Never edit core in place: produce a `.diff` stored in the custom repo, explain why no extension point works, and flag it in the PR.

## The agent's browser (only when the kit set one up)
- Use only `ob-browser` (backoffice) and `ob-pos-browser` (POS, under `/web/org.openbravo.retail.posterminal/`): they are guarded. Never another browser tool.
- Never type a password. On a login page or a logged-out session, ask the user to log in in the browser window and go on after.
- This instance only: `http://localhost:<port>/<context>`; other URLs are refused. A click or key that reads like a process or commit (Complete, Process, Post, Void, Pay, Sync, popup OK) asks the user; don't reword to get around it.
- Screenshots land in the browser's output folder; copy the ones that matter into `docs/ob/changes/<ticket>-<slug>/`.

## Never without asking
A hook asks the user before these run; don't try to get around it (no rewording, no wrapping in scripts). Say why the command is needed first.
- Deleting files: `rm -r`/`rm -f`, `find -delete`.
- Losing git work or history: `reset --hard`, `clean -f`, `checkout -- .`, `restore`, `branch -D`, `stash drop/clear`, `rebase`, `commit --amend`, force push.
- Database: `dropdb`, `pg_restore --clean`, `psql` with DROP/TRUNCATE/ALTER or DELETE/UPDATE without WHERE.
- Openbravo: `ant update.database` (any flags, `-Dforce=true` above all), `ant create.database`, `ant export.database`, `ant install.source`, `ant apply.modules`, `ant smartbuild -Dlocal=no`.
- Shell writes into core/vendor paths (`sed -i`, `cp`, `mv`, `>`, `tee`, `patch`, `git apply`).
Kit scripts never run these themselves; they print the command and you run it through Bash so the user is asked.

## Choosing an example to copy
Core and vendor code is the reference for *how* to do something. Custom code often holds quick fixes made under time pressure.
Follow a core/vendor example first, a clean custom example second, and never one flagged in module-map.md "Upgrade risks"
(show it only as "don't copy"). When changing a module that already has shortcuts, build the new part properly, mention
the existing shortcut, and don't refactor it unless asked.

## Build and verify (run from the Openbravo root)
- `ant smartbuild`: after Java, JS or AD changes (compiles and deploys; with the default `local=true` it does not touch the DB).
- `ant update.database` / `ant smartbuild -Dlocal=no`: after pulling model changes (asks first).
- `ant export.database`: after AD changes in the UI (the module must be marked "In Development"; asks first).
- POS changes: reload the POS and clear its cached code if the old version still runs.
- Report what you ran and what you saw. "It compiles" is not verification of business behaviour.
