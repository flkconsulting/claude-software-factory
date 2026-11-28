# AGENTS.md

Rules for coding agents (Claude Code, Cursor, helper agents) working in this repository.

## Names in tests, fixtures and examples

- Use neutral, made-up names only: servers `server-a`, `server-b`, hosts `user@server-a`, projects `proj-a`, paths under `tmp_path` or `/home/user`.
- Never use real internal server, host, customer or project names, not even in tests. The pre-push hook checks the pushed history against a private blocklist (see README, section "Development"); a hit in any commit blocks the whole push and can only be fixed by rewriting history.
- Before committing, maintainers can check the working tree with `python3 scripts/blocklist_check.py --all`.
