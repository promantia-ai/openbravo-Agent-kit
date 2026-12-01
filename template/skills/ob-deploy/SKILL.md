---
name: ob-deploy
description: Make finished Openbravo changes visible in the running instance with the cheapest sufficient step - copy web files and reload, build, update the DB, or restart Tomcat - then check the server came up and show new errors. Use after a change in a custom module is complete, or when asked to deploy, rebuild, restart Tomcat, start the server or "see it in the app".
---

# Deploy the change to the running instance

All commands run from the instance root. `ob_deploy.py` uses this instance's JDK and Tomcat from `.openbravo-kit/config.json`,
not whatever the shell has in `JAVA_HOME` / `CATALINA_HOME`. If the config has no Tomcat or JDK, ask the user for them
and rerun `python3 .openbravo-kit/bin/ob_scan.py --catalina-home <dir> --java-home <jdk>` (changing the Tomcat home or base, or adding a new folder, needs the developer at a real terminal: if the scanner refuses, show the printed line and let them run it themselves).

1. **See what changed and what it needs**:
   `python3 .openbravo-kit/bin/ob_deploy.py status`
   It lists changed files in custom modules since the last deploy, grouped as web / build / skin / db, and prints the steps.
2. **Run the printed steps in order, one Bash call each.** Typical cases:
   - web only, module In Development: `ob_deploy.py sync-web`, then tell the user to reload the browser (POS: reload; clear site data if old code runs).
   - web only, module not In Development: `sync-web`, then `ob_deploy.py tomcat restart`.
   - Java / config / lib: `ob_deploy.py ant smartbuild`, then `tomcat restart`.
   - DB model or sourcedata: `ob_deploy.py ant smartbuild -Dlocal=no`. The safety hook asks the user first; say which
     model/AD files changed and why the DB update is needed. If they decline, stop and report.
   - First build on this instance (no live webapp yet, or `build/` came from another machine or branch):
     `ob_deploy.py ant update.database` (asks first), then `ob_deploy.py ant compile.complete.deploy`. smartbuild is
     incremental and trusts old build output; the full compile doesn't. Use `-Dforce=true` only if update.database
     stops because the DB was "modified locally" and the user agrees those changes can be overwritten.
   Never call `ant` directly for these: the wrapper sets the right JDK/Tomcat and keeps the full log out of the chat.
3. **If the build fails**: read the summary lines; open the full log path it prints for context. Fix the cause in the
   custom module and run the same step again. Don't switch to `-Dforce=true` or a full rebuild to get past an error
   without asking.
4. **server_mode** (`config.json`, shown by `status` and the doctor) decides who runs Tomcat:
   - `standalone`: the agent starts/restarts Tomcat (`tomcat restart`); debugging = attach any IDE to port 8000.
   - `eclipse`: don't start/stop it. Tell the user to restart (or Clean + Publish) the server in Eclipse after a build,
     and to press F5 on the project first; hot-swap covers method-body-only Java changes while debugging.
   To switch: ask the user which mode, then `ob_deploy.py mode standalone|eclipse` (it stops the agent's Tomcat when going
   to eclipse, and refuses to go standalone while Eclipse's server runs). Never switch without asking.
5. **After a restart**: `tomcat restart` already waits for the login page and prints new ERROR lines from `catalina.out`
   and `openbravo.log`. Report them; if they come from the changed module, fix and redeploy.
   Browser available (`ob-browser`, POS: `ob-pos-browser`): after a restart or `sync-web`, reload and open the changed
   screen; check it loads and the console has no new errors. Logged out: ask the user to log in in the window. No
   browser or profile locked: tell the user to reload and look.
6. Report: the steps run, build result, whether the server is up, new errors, and what the user should click to see the change.

Debugging: Tomcat starts with JPDA on port 8000 (config `tomcat.jpda_address`), so any IDE can attach a remote debugger.
