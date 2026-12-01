---
name: ob-setup
description: Check or set up a local Openbravo instance - doctor for JDK/ant/Tomcat/DB/Openbravo.properties problems, the project's prerequisite versions (download JDK/ant/Tomcat/node, PostgreSQL install lines), link modules from git repos into modules/, save or restore the module link list, fix properties, print the DB restore and first-build steps, and share this setup with a colleague as a setup profile. Use when setting up a new instance, when a build or Tomcat start fails for environment reasons, or when asked to link modules, "install the prerequisites", "what's wrong with my setup" or "share my setup".
---

# Check and set up the instance

Every command runs from the instance root as `python3 .openbravo-kit/bin/ob_setup.py <cmd>`. Work one step at a time:
show what a step will do, run it only after the user agrees, then re-check.

1. **Doctor**: `ob_setup.py check`. Go through "Problems" in the order printed and offer the fix for each:
   - Prerequisite versions (`java 11: ... ->`, `tomcat 9.0: ... ->` lines) and "project versions: none recorded": see
     **Prerequisites** below.
   - Wrong or missing JDK: show the "JDKs found" list and the build-log diagnosis; ask which JDK to use, then
     `python3 .openbravo-kit/bin/ob_scan.py --java-home <dir>`. If no JDK fits, see **Prerequisites** below.
   - Tomcat: `ob_scan.py --catalina-home <dir>` (and `--catalina-base` if separate). Changing the Tomcat home or base, or adding a new folder, needs the developer
     at a real terminal: if the scanner refuses, show the printed line and let the developer run it in their own terminal.
   - Shell `JAVA_HOME` / `CATALINA_*` pointing elsewhere: harmless when builds go through `ob_deploy.py ant`; mention it once.
   - `source.path` wrong: `ob_setup.py properties --set source.path=<instance root>` (dry run), then add `--apply`.
   - Build log "code uses a class that is not there": compare the "Custom repos" branch lines. A repo on an old branch
     (far behind its default, or another ticket's branch) usually lacks the class or table. Tell the user which repo and
     branch; switching branches is their call (local changes there must be committed or stashed first), and a new table
     then needs `ob_deploy.py ant smartbuild -Dlocal=no`. Never switch branches yourself.
   - **Prerequisites** (JDK, ant, Tomcat, PostgreSQL, node; also when asked to "install the prerequisites"). The kit
     has no table of which versions a release needs: the developer says. No versions recorded yet: ask for each one
     (java, ant, tomcat, postgresql, and node when the browser is on), showing the build.xml minimums and what is
     installed from `python3 .openbravo-kit/bin/ob_runtimes.py check`; never pick versions yourself. Record them with
     `/ob-install --require java=<v> --require tomcat=<v> ...` (the same flags to install.py).
     For each `fix` line: JDK, ant, Tomcat or node missing or the wrong version: run
     `python3 .openbravo-kit/bin/ob_runtimes.py install <name> <version>` (dry run: release, URL, size, folder in
     `~/tools/ob-runtimes`), show it, and add `--apply` only after the developer agrees. Then do what it prints
     (`ob_scan.py --java-home` / `--catalina-home`; a refused scanner line is for the developer's terminal). PostgreSQL,
     git and Python need sudo: show the printed lines for the developer to run in their own terminal;
     never run sudo yourself.
2. **Link modules** (only when asked, or when modules are missing):
   - If the doctor lists a team link script, show it to the user and ask whether to run it instead; don't parse or edit it.
   - Otherwise: `ob_setup.py link <repo or folder of repos> ...` (dry run). Read the decisions out:
     `create` (new link), `ok`, `duplicate` (ask which copy), `conflict` (current link points elsewhere: a printed
     `rm` + `ln -s` command, run only if the user picks it; the safety hook asks), `blocked` (real folder in the way: leave it),
     `missing` (in the list but in no repo).
   - Then `link ... --apply`, rescan (`ob_scan.py`), and confirm new repo roles with the ob-map skill (`/ob-map`, in Codex `$ob-map`).
   - `ob_setup.py export` saves the current links to `.openbravo-kit/module-links.txt`; `link --list <file> --apply`
     recreates them on another machine or instance.
   - **Share my setup** (a colleague wants the same setup): `ob_setup.py profile export` writes
     `.openbravo-kit/ob-profile.json` (repos by remote URL and branch, module links, repo roles, setup properties, notes;
     no passwords, hosts or local paths) and prints a message to send with it. Show the user that message and the file
     path; the DB dump goes separately. Mention anything it lists as not carried (real-folder modules, repos with no remote).
   - **Applying a colleague's profile** is the ob-start skill's "Setup profile" step (`/ob-start`, in Codex `$ob-start`);
     use that flow.
3. **Config, database and first build**: `ob_setup.py commands [--dump <file>]` prints the steps in order. Without
   `config/Openbravo.properties` it prints only the setup part (non-interactive `ant setup` when the release supports
   it, else `ob_setup.py templates --apply`, then the properties line); after those, run `commands` again for the
   database part (role, `pgpass`, createdb, restore, build, start). Ask the user for DB name, user, host and port.
   Lines marked `[you]` are the user's: show them and wait; the user runs them in their own terminal (they hold a password or need sudo); never run them or
   put a password in a Bash command. Run the other lines one by one through Bash; the hook asks before each
   DB-changing step. Stop at the first failure and use the doctor again. If `pg_restore` fails on extensions or
   ownership, show the error: restoring as the postgres superuser is the user's call.
4. Report what changed, what is still open, and the next command the user should expect.
