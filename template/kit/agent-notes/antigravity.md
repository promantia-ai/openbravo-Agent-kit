# Antigravity notes

- Run a line yourself: in your own terminal, not in the agent panel.
- Risky commands (database changes, deletes, history rewrites) always ask, with a forced prompt, even in auto mode. If you really want one, you can also run it yourself in your terminal.
- Helper agents: invoke the `ob-tracer` subagent for read-only tracing and the `ob-reviewer` subagent for the review before reporting a change done.
- Skills are invoked as `/ob-start`, `/ob-customize`, and so on.
- Add the permission entries printed at install in the app settings: builds need write access to the custom repos outside the instance and the Tomcat base, and localhost network access.
- No browser for the agent (Antigravity's MCP config is global only): the user clicks in the app and pastes the console or network output.
