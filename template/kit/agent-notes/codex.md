# Codex notes

- Run a line yourself: in your own terminal, not in the Codex prompt.
- Risky commands: DB-changing ant targets ask through Codex's own prompt in the default approval mode. Everything else risky (deletes, history rewrites) is blocked with "run it yourself in your terminal".
- Helper agents: spawn the `ob-tracer` agent for read-only tracing and the `ob-reviewer` agent for the review before reporting a change done.
- Skills are invoked as `$ob-start`, `$ob-customize`, and so on.
- Browser: only with `install.py --allow-unguarded` (the browser hook check is unverified in Codex); there an ask becomes a refusal: click it in the browser yourself.
- After installing or updating the kit, approve its hooks once with /hooks.
