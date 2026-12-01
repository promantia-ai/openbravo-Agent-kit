---
name: ob-map
description: Scan this Openbravo installation and explain it - which repos and modules are core, vendor or custom, what role each custom module plays, which extension points exist, and where customizations bypass them. Use when starting in a new Openbravo codebase, after modules are added, linked or upgraded, or when asked "what does module X do" / "what can we extend".
---

# Map the Openbravo installation

1. Run the scanner (uses `.openbravo-kit/config.json`):
   `python3 .openbravo-kit/bin/ob_scan.py`
   If it reports nothing to scan, ask for the Openbravo instance root (folder with `src-core/` and `build.xml`) and rerun with
   `--openbravo <path>` (add `--custom-prefix <javapackage prefix>` for custom modules that are real folders in `modules/`).
   Changing repo roles against the scanner's suggestion, the Openbravo root, custom roots, custom prefixes or the Tomcat base, and adding a new custom root, Openbravo root or other folder, needs the developer at a real terminal: the scanner refuses and prints
   the command. Show that line and let the developer run it in their own terminal, then rescan.
2. **Confirm repo roles** if the scanner says some are unconfirmed. Read the "Repos linked into modules/" table in
   `.openbravo-kit/module-map.md` and ask the user once, listing each unconfirmed repo with its suggested role
   (custom = ours, editable; vendor = not ours, read-only). Until confirmed, a repo is read-only.
   Then run either `python3 .openbravo-kit/bin/ob_scan.py --confirm-suggested` (all suggestions accepted) or
   `--repo-role <repo path>=custom|vendor` once per repo the user changed (then `--confirm-suggested` for the rest, if they said so).
   A scan that would let the agent edit more (another Openbravo root, custom roots or prefixes, Tomcat folders, a repo
   made custom that the scanner did not suggest) needs the developer: the scanner then changes nothing and prints the
   command. Show it and ask the user to run it in their own terminal; never work around it.
3. Read `.openbravo-kit/module-map.md` and skim the headers of `java-index.md`, `ui-index.md` and `extension-points.md`.
   Check `config.json`: `instance.source_path_ok` (false = `source.path` in Openbravo.properties points elsewhere; ant
   uses it), `tomcat` (which Tomcat/JDK, live webapp, running or not) and `in_development`.
4. Update `.openbravo-kit/module-roles.md`. Create it if missing; never delete lines people wrote.
   For each custom module that has no entry yet, add one line under a business-area heading (POS & payments,
   sales & orders, warehouse & logistics, finance & tax, integrations, masters & setup, reports, other):
   `- \`javapackage\` — <business role in plain words>. Extends: <vendor modules / tables / hooks it plugs into>.`
   Base the role on its name, description, own tables, hooks and a quick look at its main classes or JS.
   Mark guesses with "(inferred)".
   Then list the vendor modules that custom modules depend on most, with one line on what each provides.
5. Reply with a short summary: repos and module counts, the business areas, the 3–5 biggest upgrade risks and shortcut
   clusters from module-map.md, environment problems from step 3, and any module whose role you could not work out.
