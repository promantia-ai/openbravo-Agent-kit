---
name: ob-debug
description: Use when an Openbravo bug's cause is not known yet - an error, stack trace, wrong data, wrong total, a hook or process that does nothing, POS sync or import failures, "works for X but not for Y", "started after the last deploy", "only happens in production" - or when asked to debug, investigate, find the root cause or reproduce an issue. Use instead of ob-customize until the cause is confirmed.
---

# Debug: root cause and reproduction first, fix second

No code change until the fix in step 5 is approved. A fix without a confirmed root cause is a guess; if asked to skip
ahead, say which step is missing and what it would take.
Notes: `docs/ob/changes/<ticket>-<slug>/diagnosis.md` (local, never committed). If the folder exists, read
`diagnosis.md`, `plan.md` and `implementation.md` there first and continue. "Project context" in `docs/ob/architecture.md`
has test data, environments and terms.

## 1. Capture the symptom
Write down exactly: error text or stack trace, screen or process, user, role, org, the record or data involved,
expected vs actual, since when, every time or only sometimes, which environment and Openbravo version.
Ask one question if the moment or the error is missing; don't invent it.
Evidence (read-only):
- Server logs: `python3 .openbravo-kit/bin/ob_deploy.py tomcat logs --tail 80` (error lines since the last start). Older:
  `grep -n` in `<tomcat.catalina_base>/logs/catalina.out` and `openbravo.log` (from `.openbravo-kit/config.json`),
  `zgrep` in the rotated `openbravo-<date>-<n>.log.gz`. Read the lines around a hit; never cat a whole log.
  With `server_mode` eclipse, Eclipse's Console view has the server output: ask the user to paste the trace.
- Browser console and network calls: read them yourself with `ob-browser` (POS: `ob-pos-browser` when the project has one;
  URLs under `/web/org.openbravo.retail.posterminal/`). No browser, logged out or profile locked ("in use by another
  session"): ask the user to copy them. POS sync/import errors: the
  Data Import Entries and Errors While Importing POS Data windows.
- DB: `psql -h <host> -p <port> -U <bbdd.user> -d <bbdd.sid> -c "SELECT ..."`, SELECT only, with WHERE and LIMIT.
  Take the connection from `config/Openbravo.properties` with `grep -E '^bbdd\.(url|sid|user)='`; never print the file
  or `bbdd.password`. If psql asks for a password, suggest `ob_setup.py pgpass` (dry run, `--apply` after the user agrees).
- Running the source you read? `python3 .openbravo-kit/bin/ob_deploy.py status`: undeployed changes, or POS JS cached in
  the browser, mean the app runs other code.
- Only on another environment (production, UAT): get its log excerpt, its module versions (Module window, or
  `SELECT javapackage, version FROM ad_module`) and the record involved, and compare with local before tracing.

## 2. Trace the code path
- From a stack trace: the topmost frame in a custom module first, then the core/vendor frame that called it.
- From a moment ("when the POS saves a receipt..."): the `ob-tracer` helper agent (or follow `.openbravo-kit/agents/ob-tracer.md`).
- Read the whole path in this instance's code, core/vendor and custom: hooks and their order, callouts, event
  handlers, processes, queries. Openbravo differs by release; don't answer from memory.
- "Started after X": `git -C <repo> log --since=<date> --stat` and `git -C <repo> log -S '<symbol>'` in the custom repos.

## 3. List the cases that could produce this symptom
Only conditions on the traced path that can produce **this exact** symptom. One row each in diagnosis.md:

| # | Case (condition) | Where (`file:line`) | Evidence for | Evidence against | Status |

Common Openbravo causes, as prompts and not rows to fill: missing, inactive or other-org record; client/org/role
access; a preference or config value; document status; rounding, decimals or currency; date or timezone; hook order, or
a POS hook not calling `OB.UTIL.HookManager.callbackExecutor` on some path; async callback timing; offline POS data or
browser cache; concurrent edits; stale build or deployed copy; two custom modules using the same extension point.
Check the cheapest cases first. Mark each **ruled out** or **possible** with the evidence (log line, query result,
`file:line`), never on opinion.
Not enough evidence to decide? Ask the user to set a breakpoint (JPDA port 8000, or Eclipse Debug) or to raise the log
level for that package in `config/log4j2-web.xml`, or add a temporary log line in the custom module only, marked
`TEMP ob-debug`, and remove it before step 6 ends.

## 4. Confirm the root cause and the reproduction
- Root cause: the one case still possible, with `file:line`, the exact condition and why it gives this symptom.
  If two remain, find a check that tells them apart (a query, a log line, a data variant) before choosing.
- Reproduction: the shortest steps (data, user/role/org, clicks or request) that fail every time, and a near variant
  that does **not** fail. Run what you can (a query showing the bad data, the logs after an attempt). Run the steps in
  `ob-browser` / `ob-pos-browser` and read the console and `tomcat logs` after; save screenshots of the failing run and of
  the near variant into `docs/ob/changes/<ticket>-<slug>/` (copy them from the browser's output folder). Steps that
  complete, post, void or process ask the user first. No browser, logged out or profile locked: give the user the steps,
  ask for the result, then read `tomcat logs`. Use the local dev DB only.
- If it can't be reproduced: say so, keep the strongest case as **likely**, and say what evidence would confirm it.
- Root cause in core/vendor code: search the Openbravo issue tracker and newer core for an existing fix (generic error
  text only, never client data). An upstream fix may mean a backport or an upgrade rather than a workaround.
- Write diagnosis.md: symptom · cases table · root cause · reproduction · confidence (confirmed / likely / unconfirmed).

## 5. Propose the fix and wait
Fix the root cause, not the symptom, where it belongs:
- bug in a custom module: fix it there;
- core/vendor behaviour: pick the owning module, rung and example as in ob-customize step 3 (lowest rung of
  `.openbravo-kit/extension-guide.md`; rung 6 patch only when nothing lower works, with the reason);
- bad data or config: correction steps (UI, or dev-DB SQL the user approves), not code.
Write `plan.md` in the same folder in the ob-customize step 4 format, linking diagnosis.md. Show the root cause in one
line, the fix, files per repo, what else it could affect, and how the reproduction will prove it. Stop for approval;
this approval is the plan approval.

## 6. Fix and verify
- Implement and render with the ob-customize skill (`/ob-customize`, in Codex `$ob-customize`) from its step 5.
- Run the reproduction again: it must no longer fail, and the near variant must still behave. If the owning module
  has tests, add one for the reproduction.
- Remove every `TEMP ob-debug` line. Append the result to diagnosis.md and report: root cause, fix, reproduction before
  and after, anything not tested.
