---
name: ob-eclipse
description: Optional Eclipse setup for an Openbravo instance - pick a compatible Eclipse version, check the Eclipse project files against modules/, regenerate .classpath and the WTP component file from Openbravo's templates, give the clicks to import projects and define the Tomcat server, verify the Eclipse-served webapp, and troubleshoot. Use when the user works in Eclipse, Eclipse shows build-path errors after modules changed, or asks to set up Eclipse.
---

# Eclipse helper (optional; the agent runs Tomcat fine without it)

Commands: `python3 .openbravo-kit/bin/ob_eclipse.py <cmd>` from the instance root. The developer's guide is
`.openbravo-kit/eclipse-guide.md`: read it first, follow its order, and point the user to it. the agent never writes
Eclipse `.metadata`.

0. **Why and which version.** If the user has not chosen Eclipse yet, say in two lines what it adds (navigation,
   refactoring, hot-swap in Debug) and that the ob-deploy skill (`/ob-deploy`, in Codex `$ob-deploy`) plus the JPDA port works without it. Run `check` and read the
   project's compliance level and the Eclipse version line it prints (the level, not the JDK, decides). Ask which Eclipse
   they have if it matters. Never tell the user to raise the compliance to the JDK level; the shipped value is the target.
1. **Build first** if `check` reports generated sources missing: `/ob-deploy` (`ob_deploy.py ant smartbuild`).
2. `check`: report missing/extra `.classpath` entries, module `web/` source folders (they only copy JS into
   build/classes; they are not served), Tomcat runtime name vs the instance Tomcat, compliance vs the JDK (a problem
   only when above it), the support projects src-core/-wad/-trl present, and the project references Openbravo's
   `.classpath.template` declares (they differ by release; take them from the template, never from memory). No JARs
   are added by hand: WEB-INF/lib comes from the ant build. Ignore `src-test` (OpenbravoTest): not needed.
   Explain each finding in one line.
3. `generate` (dry run): explain what changes. Then ask the user to **close Eclipse** and run `generate --apply`
   (add `--runtime-name "<name in Eclipse>"` when the Tomcat runtime differs). Old files are backed up under
   `.openbravo-kit/run/`. Never pass `--force` unless the user says Eclipse is closed and detection is wrong.
4. `steps`: show the clicks (import only openbravo + the support projects, Openbravo preferences file, JRE, Tomcat
   runtime, server with 240 s timeouts, VM arguments taken from the team's CATALINA_OPTS / JAVA_OPTS / setenv.sh).
   After any ant build the user presses F5 on `openbravo`; after linking modules: build, `generate --apply`, F5.
   Walk through them one at a time if the user wants; wait for "done" before the next.
5. Ask which way they want to run: Eclipse's server (`ob_deploy.py mode eclipse`, which also stops a Tomcat the agent
   started), or keep `mode standalone` and attach Eclipse to port 8000 as a Remote Java Application (no Eclipse server,
   one webapp copy). For the Eclipse server: after the user starts it, `verify` (and `verify --apply` to seed a missing
   `wtpwebapps/<context>` from the ant-built webapp). From then on /ob-deploy never starts or stops Tomcat; it tells
   the user when to restart.
6. Explain the daily loop once (guide table): JS synced automatically; Java method bodies hot-swap in Debug; other
   Java and AD/DB changes go through /ob-deploy, then restart in Eclipse.
7. Problems: use the guide's troubleshooting table (build-path errors → check/generate; 45 s timeout; port in use;
   doubled `-agentlib:jdwp`; Eclipse too new for the JDK; old code served from the other webapp copy).
