---
name: ob-install
description: Install or update the Openbravo Agent Kit in the current Openbravo instance, taking the same flags as install.py (--custom-prefix, --catalina-home, --catalina-base, --java-home, --ant-home, --require NAME=VERSION, --agent, --server-mode, --browser/--no-browser, --profile, --yes, --allow-unguarded), and getting the project's JDK/ant/Tomcat/node versions in place first. Flags given are used as they are; the rest are detected and confirmed with the developer. Use when asked to install, set up or update the Openbravo kit in an instance, or "/ob-install".
---

# Install the Openbravo Agent Kit into this instance

The kit lives in `{{KIT}}` (written by `install.py --global`; if that folder is gone, tell the developer to clone the kit
again and rerun `python3 <kit>/install.py --global`). This skill only builds and runs one command:

```
python3 "{{KIT}}/install.py" <instance> <flags>
```

The text after the command name is the developer's input: flags in install.py's own syntax, and optionally an instance
path. `--help` or `help`: run `python3 "{{KIT}}/install.py" --help`, show the options, stop.

## 0. Python
Run `python3 --version`. Not found, or older than 3.9: stop. Say the kit needs Python 3.9 or newer and give the line
for the developer to run themselves (Ubuntu/Debian: `sudo apt install python3`); never run sudo yourself.

## 1. The instance
The instance is the path given, else the current folder. It must hold `src-core/` and `build.xml` (or `modules/` for the
older custom-modules layout). If it does not, say so and stop; never guess another folder.

Already installed (`.openbravo-kit/config.json` exists): this is an update. Run step 4 with only the flags the developer
gave. install.py keeps the recorded agents, prefixes, Tomcat, JDK, server mode and browser choice; do not ask again.

## 2. Fill in what was not given (fresh install only)
Every flag the developer gave is used as it is: never ask about it again, never replace it with a detected value. For
the rest, detect, then show one list of the proposed values and ask the developer to confirm or correct it in one reply.

| Flag | How to propose it |
|---|---|
| `--agent` | the agent running this skill (Claude Code → `claude`, Codex → `codex`, Antigravity → `antigravity`); ask whether others should be set up too |
| `--custom-prefix` | folder names in `modules/` that are real folders (not symlinks) and not `org.openbravo.*`: their common javapackage prefixes, e.g. `com.yourcompany`. Symlinked modules are detected by install anyway. None found: leave it out |
| `--catalina-home` / `--catalina-base` | a Tomcat matching `--require tomcat=` (step 2a or 2b), else a running Tomcat (`ps -eo args` lines with `-Dcatalina.home=` / `-Dcatalina.base=`), else `$CATALINA_HOME` / `$CATALINA_BASE`. Several or none: list what you found and say it can be left out (`/ob-start` asks later) |
| `--require NAME=VERSION` | the project's versions: ask the developer for each of java, ant, tomcat, postgresql (and node when the browser is on). The kit has no release table: never pick a version yourself. Help them answer with step 2a. "Don't know" for one: leave it out. With `--profile`: read its `requirements` (else its `platform` java/tomcat) and use those as given; ask only for the ones it lacks |
| `--java-home` | a JDK matching `--require java=`: from step 2a, or the one step 2b downloads. No version asked for: the JDK the running Tomcat uses, else `$JAVA_HOME`, else leave it out |
| `--ant-home` | only when step 2b downloaded ant (its folder) |
| `--server-mode` | ask: `standalone` (the agent builds, starts and restarts Tomcat; default) or `eclipse` (Eclipse's server runs it) |
| `--browser` / `--no-browser` | ask: should the agent get its own browser to open the backoffice and POS (needs node 20+)? Default no |
| `--profile` | an `ob-profile.json` in the instance folder or one the developer named; otherwise leave it out |

### 2a. What is installed
`python3 "{{KIT}}/template/kit/bin/ob_runtimes.py" check --openbravo <instance> [--require NAME=VERSION ...]` lists, per
prerequisite, every version found on this machine (and in `~/tools/ob-runtimes`), the minimums the instance's
build.xml enforces, and a `fix` line for each version asked for that is missing or different. Show it before asking
for versions, and again with the developer's answers as `--require`.

### 2b. Missing or wrong versions
For each `fix` line:
- JDK, ant, Tomcat, node: `python3 "{{KIT}}/template/kit/bin/ob_runtimes.py" install <name> <version>` is a dry run
  (exact release, URL, size, folder under `~/tools/ob-runtimes`). Show all of them together, ask once, then rerun each
  with `--apply` (downloads, verifies the published checksum, unpacks). Use the printed folder for `--java-home`,
  `--catalina-home` or `--ant-home`.
- Already installed elsewhere (`... is installed at <dir> but not used`): use that folder for the flag instead.
- PostgreSQL: show the printed `sudo apt-get ...` lines for the developer to run themselves (`! <command>` in Claude).
  Do not wait for it: install can go ahead, and `/ob-start` checks the database later.
- The developer declines a download: leave that flag out; `/ob-start` reports it again.

Read-only commands only while detecting (`ls`, `ps`, `cat`, `readlink`, `echo $VAR`). Never pass `--yes` or
`--allow-unguarded` unless the developer wrote them: they remove agents without asking and turn guards off.

## 3. Show the command
Print the full command with every flag, one per line, and ask "Run it?". Run nothing until the developer agrees.

## 4. Run it
Run the command from the instance folder. It needs no terminal: with the flags filled in it does not prompt. It scans the
instance, so it can take a minute or two.

- It stops asking to remove agents that were left out: show its list of what would go, and rerun with `--yes` only if
  the developer agrees.
- It fails: show the error lines and what the message says to do. Do not retry with different flags on your own.

## 5. Hand over
Summarise what install printed (agents installed, server mode, anything not installed and why), then tell the developer:

1. Quit this agent session and start a new one in the instance (`claude`, `codex` or `agy`): the new skills and safety
   hooks load only in a new session.
2. Type `/ob-start` (`$ob-start` in Codex). It maps the modules, checks the environment, gets the first build running
   and records the project context, applying the setup profile first when one was given.

Codex only: the first time, trust the project and approve the kit's hooks with `/hooks`, or Codex runs without the guards.
