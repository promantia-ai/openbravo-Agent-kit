# Claude Code notes

- Run a line yourself: type `! <line>` in the prompt (for example a command with a password or sudo).
- Risky commands (database changes, deletes, history rewrites) ask before running. If you really want one, run it yourself with `! <command>`.
- Helper agents: use the `ob-tracer` and `ob-reviewer` agents for read-only tracing and for the review before reporting a change done.
- Skills are invoked as `/ob-start`, `/ob-customize`, and so on.
