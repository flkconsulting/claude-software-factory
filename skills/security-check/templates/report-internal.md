# Internal security report <date>

**Never commit this file.** It holds evidence and attack details. Store: `security/<date>/` in the main working tree, listed in `.gitignore`. Only the safe summary (`findings.py summary`) is committed.

SECURITY <date> <DONE|BLOCKED|IN PROGRESS>

## Scope

- Project / version: <project>, <version>
- Mode: <quick|deep>
- Modules: <list from the profile>
- Targets (all from the profile, each checked with `target_check.py`): <list>

## Tools used

| Tool | Version | Result | `not checked` reason |
| --- | --- | --- | --- |
| <tool> | <version> | <ran / not checked> | <reason or ->

## Findings

| ID | Module | Severity | Title | Evidence (internal only) | Fix or deferral | Status | First run | Last run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| <id> | <module> | <severity> | <title> | <evidence> | <fix / reason, until, decided by> | <offen|behoben|vertagt> | <date> | <date> |

## Comparison with the previous release

<output of `findings.py compare`: same / new / gone / open; exit code>

## Deferred findings

<ID, reason, until, decided by; `kritisch` and `hoch` only with the human's decision>

## Not checked

<modules, tools without approval, areas left to the external auditor>

## Next steps

<fixes, re-check, decisions waiting for the human>
