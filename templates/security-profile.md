# Security profile: <project>

Checked in with the project. Read by the `security-check` skill. No secrets here: credentials come from the project's configuration mechanism.

## Modules

<base, web, uploads, api - one per line; base is always on>

- base
- web

## Targets

Allowed scan targets, one per line (loopback and private addresses only unless a line states an approved exception). Anything not listed is forbidden. Production systems never belong here. How the local stack is started: <command from the Commands section of AGENTS.md>.

- 127.0.0.1:8443

Forbidden targets: <list, for example the test and production environments by name>.

## Test accounts

Roles only, no names or passwords. Credentials come from: <configuration mechanism or file name>.

- <role>: <purpose>

## Project checks

Checks only this project has (for example separation of tenants).

- <check>

## Known exceptions

| ID | Reason | Until | Decided by |
| --- | --- | --- | --- |
| <finding id> | <reason> | <date> | <role> |

## Customer report

- Customer report: <yes|no>
- Recipient (role only, no name): <role>
- Language: <de|en>
