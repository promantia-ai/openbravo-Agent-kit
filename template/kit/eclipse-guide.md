# Using Eclipse with this Openbravo instance (optional)

You do not need Eclipse: the agent builds with ant and runs Tomcat itself (the ob-deploy skill: `/ob-deploy`, in Codex `$ob-deploy`), with a debug port (JPDA, default
8000) that any IDE can attach to. Use Eclipse if you want its Java navigation, refactoring and an Eclipse-run server with
hot-swap in Debug. The ob-eclipse skill (`/ob-eclipse`, in Codex `$ob-eclipse`) prepares the project files and walks you through the clicks; the agent never touches
Eclipse's workspace `.metadata`.

## Choose the Eclipse version
Pick the **"Eclipse IDE for Enterprise Java and Web Developers"** package (it has the server tools, WTP). The version
depends on the **compiler compliance level** the instance ships in `.settings/org.eclipse.jdt.core.prefs`
(`ob_eclipse.py check` prints it), not on the JDK:

| Project compliance | Eclipse |
|---|---|
| 1.7 or older | **2024-06 (4.32) or older**. Eclipse 4.33 (2024-09) removed compiler support for Java 7 and below. |
| 1.8 or newer | any current release |

The compliance can be lower than the instance JDK (e.g. 1.8 on a Java 11 JDK). That is deliberate: keep it. Raising
it to the JDK level can bring "package … is accessible from more than one module" errors from JARs that repackage
`javax.*`. `check` reports a problem only when the compliance is *above* the JDK.

Eclipse packages since 2020-09 run on their own bundled Java; the project's JDK is added separately (step 2 below), so
an old project JDK is fine.

## The Eclipse projects and how they connect
Development uses four Eclipse projects, all shipped with their own `.project` and `.classpath`:

| Folder | Project | Build path |
|---|---|---|
| instance root | `openbravo` | `.classpath.template` (its `src`, generated sources, the project reference(s) it declares) + every `modules/*/src` + the JARs in `WebContent/WEB-INF/lib` (Web App Libraries) |
| `src-core` | `OpenbravoCore` | its own `.classpath` |
| `src-wad` | `OpenbravoWAD` | its own `.classpath` |
| `src-trl` | `OpenbravoTrl` | its own `.classpath` |

Import these four. Which support project `openbravo` references (Core directly, or WAD/Trl) differs between releases;
the kit never assumes it: `generate` takes whatever `.classpath.template` declares and `check` reports it.
No JARs need adding by hand: the ant build copies `lib/runtime`, every `modules/*/lib/runtime` and the DB libraries into
`WebContent/WEB-INF/lib`, which Eclipse picks up. Module `web/` folders are not source folders (they would only copy JS
into `build/classes`, which is not served).
`src-test` (OpenbravoTest) holds Openbravo's own tests and is not needed: don't import it.
`ob_eclipse.py check` verifies the projects are present and the template's references are on `openbravo`'s build path;
`generate` restores missing references.

## Set it up (once per instance)
Run `/ob-eclipse`, or the same steps by hand:
1. **Build first**: `python3 .openbravo-kit/bin/ob_deploy.py ant smartbuild`. Eclipse needs the generated source
   folders (`src-gen`, `srcAD`, `build/javasqlc`); without them every class shows errors.
2. **Check**: `python3 .openbravo-kit/bin/ob_eclipse.py check` compares `.classpath` and the web-deploy file with
   `modules/`. Typical findings: module `src` folders missing (added since the file was made), module `web/` folders
   added as source folders (they are not served; remove them), a Tomcat runtime name that differs from your Tomcat.
3. **Generate**, with Eclipse closed: `ob_eclipse.py generate` (dry run), then `generate --apply`, adding
   `--runtime-name "Apache Tomcat v8.5"` (the name you give the runtime in Eclipse) when it differs. It rebuilds
   `.classpath` and `.settings/org.eclipse.wst.common.component` from Openbravo's own templates plus every module, keeps
   entries you added, and backs the old files up under `.openbravo-kit/run/`.
4. **Clicks in Eclipse**: `ob_eclipse.py steps` prints them with this instance's paths:
   import only `openbravo` and the three support projects, without copying them (with "Search for nested projects" on,
   leave `src-test` and anything under `modules/` unticked); import `config/eclipse/Openbravo-eclipse-prefs.epf` when your release ships
   it; add the JDK as the default JRE; add the Tomcat runtime; create the server, set start/stop timeouts to 240 s (the
   45 s default is too short for Openbravo) and its VM arguments. An Eclipse-run Tomcat ignores `CATALINA_OPTS` /
   `JAVA_OPTS` (e.g. from `.bashrc`) and `bin/setenv.sh`; `steps` prints those options ready to paste, without debug
   agents (Eclipse's Debug adds one) and without PermGen sizes the JDK no longer accepts.
5. **Start it**: stop any Tomcat the agent started (`ob_deploy.py tomcat stop`), start the server in Debug, then
   `ob_eclipse.py verify` (finds Eclipse's served copy, `wtpwebapps/<context>`; `verify --apply` fills it from the ant
   build if it is missing) and rescan with `python3 .openbravo-kit/bin/ob_scan.py`. From then on the agent knows Eclipse
   owns Tomcat and never starts or stops it.

## Two copies of the webapp
ant deploys to `<tomcat>/webapps/<context>`; an Eclipse-run server serves its own copy in
`<workspace>/.metadata/.plugins/org.eclipse.wst.server.core/tmp0/wtpwebapps/<context>`. If a change "does not show up",
it went to the copy that is not being served. Keep Eclipse publishing on, and let `/ob-deploy` tell you what to do.

## Daily loop with Eclipse
| You changed | What happens / what to do |
|---|---|
| JS / CSS in a module `web/` folder | synced automatically; reload the browser (POS: reload, clear site data if old code runs). Without the module In Development, restart the server. |
| Java method body, server running in Debug | hot-swapped by Eclipse; no restart |
| Other Java (new class, signature, annotations) | `/ob-deploy` builds; then restart the server in Eclipse |
| AD in the UI / DB model | export / update through `/ob-deploy` (asks first); restart in Eclipse |

After **any** ant build, press F5 on the `openbravo` project: Eclipse does not notice files ant regenerates (`src-gen`,
`srcAD`, `build/javasqlc`) and keeps compiling and publishing the old ones until refreshed.

## Troubleshooting
| Symptom | Fix |
|---|---|
| Build-path errors after modules were added or linked | ant build first (`/ob-deploy`: new modules' jars reach `WEB-INF/lib` only then); Eclipse closed → `ob_eclipse.py check`, `generate --apply`; F5 |
| Errors that don't match the code, or old classes served after an ant build | F5 on `openbravo`, then Project > Clean |
| "Server … failed to start within 45 seconds" | server editor → Timeouts → 240 s |
| Port already in use | a Tomcat started outside Eclipse is running: `ob_deploy.py tomcat stop` |
| "Cannot load this JVM TI agent twice" | your `CATALINA_OPTS` or VM arguments already contain `-agentlib:jdwp`; keep only one debug agent |
| Compliance errors, "Java 7 not supported" | Eclipse is too new for the project's compliance level; see the version table |
| "accessible from more than one module" errors | compliance was raised above the shipped value: restore `.settings/org.eclipse.jdt.core.prefs` (`git diff` it) |
| Old code still served | wrong webapp copy (see above); `ob_eclipse.py verify` shows which one Eclipse uses |

The helper is unit-tested; the full click-through has not yet been checked on every Eclipse release.
