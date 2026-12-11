---
name: security-check
description: Use when a project's own security check is due - quick stage at every release (called from ship-release), deep stage on request before delivery or a pilot - runs the project profile's modules against allowed targets only, keeps one findings store and produces an internal report, a customer summary and a brief for an external auditor.
---

# Security check

One procedure for all projects; each project brings only its profile (`security-profile.md`, from `templates/security-profile.md`). Modes: `quick` (every release) and `deep` (on request).

**Why:** Teams built their security checks by hand, once each. One procedure with shared modules gives every release a cheap check and every customer a presentable result, without claiming more than was tested.

## Not goals

- No replacement for an independent external test; no attestation, no certificate.
- No authenticated active attack (reading tokens, escalating rights by exploiting). The safety filter stops that; never work around it. It stays with the external auditor.
- No tests against third-party infrastructure (hosting, cloud services, a real customer tenant).

## Fixed rules (every run)

- **Targets only from the profile.** Before every network step run `python3 ${CLAUDE_SKILL_DIR}/target_check.py <profile> <target>`; only exit 0 allows it (1 refused, 2 profile problem: stop). A target missing from `## Targets` is forbidden even if reachable. Production systems never belong in the profile. No `## Targets` section: the deep stage aborts.
- **Invented data and test accounts only.** Credentials come from the project's configuration mechanism, never into the profile, reports or logs.
- **New tools** (images, packages) are new dependencies: each one approved by the human, pinned to a fixed version. Propose the first list once: name, version, image. Until approved, a tool counts as missing.
- **Missing tool:** continue without it and report `not checked: <tool>` in the release report, never silently. Not a blocker.
- **Findings:** each is fixed or deferred with reason, date and decider. Deferring `critical` or `high` only with the human's decision. Fixes go on their own branch with tests and review.
- **Never commit** the internal report, evidence or findings store.

## Where things live

Resolve the main working tree (not a strand worktree) so the store survives worktrees:

```bash
SEC_DIR="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/security"
```

Check that `security/` is in `.gitignore`; if not, add it and report it. Layout: `$SEC_DIR/findings.jsonl`, `$SEC_DIR/runs/<version>.json`, `$SEC_DIR/<date>/` (internal report). Only the safe summary is committed (`docs/security/findings-summary.md`).

## Findings store

```bash
python3 ${CLAUDE_SKILL_DIR}/findings.py add --dir "$SEC_DIR" --id <id> --module <module> --severity <critical|high|medium|low|info> --title "<title>" --evidence "<internal evidence>"
python3 ${CLAUDE_SKILL_DIR}/findings.py set --dir "$SEC_DIR" --id <id> --status <open|fixed|deferred> --note "<one sentence>" [--until <date> --decided-by <role>]
python3 ${CLAUDE_SKILL_DIR}/findings.py run-save --dir "$SEC_DIR" --version <version>
python3 ${CLAUDE_SKILL_DIR}/findings.py compare --dir "$SEC_DIR" --version <version> --exceptions <ID,ID>
python3 ${CLAUDE_SKILL_DIR}/findings.py summary --dir "$SEC_DIR" [--lang de|en]
```

`--exceptions` lists the IDs from the profile's `## Known exceptions`. `compare` prints the release line (same / new / gone / open) and exits 3 when there is a new open `critical` or `high` finding that is not excepted.

## Stage quick (called by ship-release step 4)

1. Read the profile: modules, targets, known exceptions. Start the local stack named there (only profile targets).
2. Run the `## Quick` section of `modules/base.md` and of each chosen module. Check each network target with `target_check.py` first.
3. Add findings, then `run-save` and `compare` for the release version.
4. Exit 3 from `compare`: the release strand reports `RELEASE <version> BLOCKED` unless the exceptions table covers it. Otherwise return the one-line result and the `not checked:` lines to the release report. Details stay in the internal report.

Keep it short and quiet: do not report `info`, do not block on anything else.

## Stage deep (on request, own strand)

1. The human triggers it. Write a start file with the `delegate-work` skill (quote the approval), branch `fix/security-<date>`, server mode.
2. Start the local stack fresh. The stack and tool containers run only through `<plugin-dir>/scripts/heavy-run.sh`. Steps that cannot run on a server (windowed apps, rights checks with sign-in in a test tenant) become `local` steps in the project's table.
3. Run `## Quick` and `## Deep` of base and the chosen modules, and the `## Read-only review` lists by reading code and writing tests. Model: Opus for rights, separation and AI-agent checks (security decision), Sonnet for the rest.
4. Findings into the store; fix on the branch; re-check; `run-save`.
5. Internal report from `templates/report-internal.md` into `$SEC_DIR/<date>/`; commit only the summary.
6. Report file, first line `SECURITY <date> DONE`, `SECURITY <date> BLOCKED` or `SECURITY <date> IN PROGRESS` (while a decision or acceptance waits).

## Customer version

Only on request and only if the profile's `## Customer report` says yes. Build it from `findings.py summary` (fixed fields: ID, module, severity, title, status, one sentence on fix or deferral) plus `templates/report-customer.md`; never copy evidence or attack paths. The first paragraph is always the sentence from the template ("Eigene Pruefung ..." in German with umlauts written out as ae, oe, ue because tracked files have no umlauts (the filled German report uses real umlauts everywhere, including the mandatory first sentence with the umlauts in Pruefung, unabhaengig and Herstellers spelled normally); for `--lang en`: "Own check by the vendor; not an independent penetration test."). Say what was not checked. Build the PDF with the `markdown-pdf` skill. The human approves it before it goes anywhere; the factory sends nothing to customers.

## Brief for an external auditor

From the profile and the findings store with `templates/auditor-brief.md`: target, test environment, roles, checks per module, rules, what the own test covers and what is explicitly open (authenticated active attacks).

## Modules

`modules/base.md` (always), `web.md`, `uploads.md`, `api.md`. Each has `## Quick`, `## Deep`, `## Read-only review`, `## Left to the external auditor`. Tools appear as name, image `<pin before first use>`, purpose. The report states tool versions actually used.
