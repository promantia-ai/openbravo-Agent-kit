---
name: ob-customize
description: Turn an Openbravo requirement or bug into a change that lives in a custom module and plugs into existing extension points instead of altering core or vendor modules. Use for any Openbravo feature, CR, ticket or fix - backend (Java, DAL, processes), Application Dictionary (fields, windows, columns), backoffice UI or POS UI/behaviour.
---

# Customize Openbravo without altering core

Read `.openbravo-kit/extension-guide.md` first. If `.openbravo-kit/module-map.md` is missing, run the ob-map skill (`/ob-map`, in Codex `$ob-map`).
Use "Project context" in `docs/ob/architecture.md` (branch and ticket conventions, test setup, terms); if it is
empty, suggest the ob-start skill (`/ob-start`, in Codex `$ob-start`) once and go on.
Work notes live in `docs/ob/changes/<ticket>-<slug>/` (local to this developer, never committed). Ticket id is optional;
use a short slug otherwise. If the folder already exists, read `diagnosis.md` / `plan.md` / `implementation.md` there first and continue.

## 1. Pin down the moment
Restate the requirement as **"when <event> in <screen/process>, <do/block/show> <what>"**. List each layer it touches:
data, business rule, backoffice UI, POS UI/behaviour, process/integration, print/report.
If the trigger moment or expected result is unclear, ask one question before going on.
A bug whose cause isn't confirmed yet: run the ob-debug skill (`/ob-debug`, in Codex `$ob-debug`) first; it comes back here at step 5.

## 2. Find where it happens today
- Use the `ob-tracer` helper agent if available (read-only), otherwise follow `.openbravo-kit/agents/ob-tracer.md` yourself, to find the core/vendor code that runs at that moment and the hook, kind or
  extension point that fires there. Give it the moment from step 1. Reading core is fine; editing it is not.
- Check `module-roles.md` / `module-map.md` for a custom module that already does something similar. Extending it beats a new module.

## 3. Pick the owning module, the rung and the example
- Owning module: the custom module whose role fits; otherwise propose a new module (name, javapackage, DB prefix, dependencies).
- Rung: the lowest rung in the extension-guide ladder that covers every layer. If you go above rung 3, show why the lower rungs fail.
- Example to follow: from `java-index.md` / `ui-index.md`, a **core/vendor example first**; a clean custom example only
  to see local wiring; never a file listed under shortcuts/upgrade risks in module-map.md. Name the file in the plan.

## 4. Write the plan and wait for approval
Write `docs/ob/changes/<ticket>-<slug>/plan.md`:
moment · owning module · rung and mechanism per layer · the core/vendor example file followed · files to add or change
(per repo) · AD changes as UI steps (window → tab → field) · how it will be rendered (ob-deploy skill steps: `/ob-deploy`, in Codex `$ob-deploy`, DB update or not) ·
how to test the scenario · upgrade risk. Show a short summary and the path. Don't change AD, DB or code until the user agrees.

## 5. Implement
- Code only inside the owning custom module's folder. The edit guard blocks core and vendor paths; don't work around it.
- If the module already has shortcuts (module-map.md), build the new part properly, mention the old shortcut, don't refactor it unasked.
- AD: guide the user through the UI (or give dev-DB SQL when asked), then `ob_deploy.py ant export.database` (asks first),
  and check the exported XML landed in the owning module.
- POS hooks: always call `OB.UTIL.HookManager.callbackExecutor(args, callbacks)` on every path.
- Rung 6 only: copy the vendor file to a scratch folder, edit it there, and save `diff -u` output into the custom repo's
  patches folder with a header comment explaining why. Never edit the vendor file in place.

## 6. Render, review, record
- Web files are synced into the running app as you edit (the hook says reload or restart). When the change is complete,
  run `/ob-deploy`, then exercise the scenario in `ob-browser` (POS: `ob-pos-browser`) and take screenshots (before the
  change when it can still be reproduced, and after), copying them into `docs/ob/changes/<ticket>-<slug>/`. Steps that
  complete or process a document ask the user first. No browser, logged out or profile locked: tell the user exactly what to click.
- Run the `ob-reviewer` helper agent on the change (or follow `.openbravo-kit/agents/ob-reviewer.md` yourself); fix what it finds or explain why not.
- Write `docs/ob/changes/<ticket>-<slug>/implementation.md`: files changed per repo, AD exported, commands run and their
  result, test result, review findings, follow-ups. If a module's role changed, update its line in `module-roles.md`.
- Report the same briefly, including anything you couldn't test.
