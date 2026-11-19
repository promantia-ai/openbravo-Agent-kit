---
name: ob-eclipse
description: Optional Eclipse setup for an Openbravo instance - pick a compatible Eclipse version, check the Eclipse project files against modules/, regenerate .classpath and the WTP component file from Openbravo's templates, give the clicks to import projects and define the Tomcat server, verify the Eclipse-served webapp, and troubleshoot. Use when the user works in Eclipse, Eclipse shows build-path errors after modules changed, or asks to set up Eclipse.
---

# Eclipse helper (optional; Claude runs Tomcat fine without it)

Commands: `python3 .claude/openbravo/bin/ob_eclipse.py <cmd>` from the instance root. The developer's guide is
`.claude/openbravo/eclipse-guide.md`: read it first, follow its order, and point the user to it. Claude never writes
Eclipse `.metadata`.

0. **Why and which version.** If the user has not chosen Eclipse yet, say in two lines what it adds (navigation,
   refactoring, hot-swap in Debug) and that `/ob-deploy` plus the JPDA port works without it. Run `check` and read the
   compliance level: Java 7 or older needs Eclipse 2024-06 (4.32) or older (4.33 removed Java 7 and older compilation);
   otherwise any current "Eclipse IDE for Enterprise Java and Web Developers". Ask which Eclipse they have if it matters.
1. **Build first** if `check` reports generated sources missing: `/ob-deploy` (`ob_deploy.py ant smartbuild`).
2. `check`: report missing/extra `.classpath` entries, module `web/` source folders (they only copy JS into
   build/classes; they are not served), Tomcat runtime name vs the instance Tomcat, compiler level vs the JDK, and the
   support projects: OpenbravoCore, OpenbravoWAD, OpenbravoTrl present, WAD/Trl referenced from `openbravo` (Openbravo's
   template does this; Core arrives through them and `openbravo-core.jar`). Ignore `src-test` (OpenbravoTest): not needed.
   Explain each finding in one line.
3. `generate` (dry run): explain what changes. Then ask the user to **close Eclipse** and run `generate --apply`
   (add `--runtime-name "<name in Eclipse>"` when the Tomcat runtime differs). Old files are backed up under
   `.claude/openbravo/run/`. Never pass `--force` unless the user says Eclipse is closed and detection is wrong.
4. `steps`: show the clicks (import, Openbravo preferences file, JRE, Tomcat runtime, server with 240 s timeouts).
   Walk through them one at a time if the user wants; wait for "done" before the next.
5. Before the user starts the server in Eclipse, stop a Tomcat Claude started (`ob_deploy.py tomcat stop`). After the
   start: `verify` (and `verify --apply` to seed a missing `wtpwebapps/<context>` from the ant-built webapp), then
   rescan with `python3 .claude/openbravo/bin/ob_scan.py` so `config.json` records Eclipse as the Tomcat owner. From
   then on /ob-deploy never starts or stops Tomcat; it tells the user when to restart.
6. Explain the daily loop once (guide table): JS synced automatically; Java method bodies hot-swap in Debug; other
   Java and AD/DB changes go through /ob-deploy, then restart in Eclipse.
7. Problems: use the guide's troubleshooting table (build-path errors → check/generate; 45 s timeout; port in use;
   doubled `-agentlib:jdwp`; Eclipse too new for the JDK; old code served from the other webapp copy).
