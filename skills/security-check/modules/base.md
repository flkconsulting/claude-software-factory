# Module base (always)

Tools run as containers or the package manager's own audit; images are pinned only after the human approved them (`<pin before first use>`). A tool that is not approved yet is reported as `not checked: <tool>`.

| Tool | Image | Purpose |
| --- | --- | --- |
| gitleaks | `<pin before first use>` | secrets in the working tree and history |
| package audit | none (package manager's own audit command) | known vulnerable dependencies |
| semgrep | `<pin before first use>` | static analysis, default rule set of the project's language |

## Quick

- Secrets scan of the working tree and the commits since the previous release.
- Dependency audit of every lockfile; report `kritisch` and `hoch` only.
- Static analysis with the default rules of the language; report new findings only (compare with the previous release).
- Comparison with the previous release via `findings.py compare`.

## Deep

- Everything from Quick, with the full history for the secrets scan.
- Go through every static-analysis finding by hand: confirm, mark as noise with a reason, or add to the store.
- Go through the deferred findings: reason still valid, date not passed, decider named.

## Read-only review

- Configuration: no secret defaults, no debug mode in production settings, errors without internal details.
- Logging: no tokens, keys, authorization headers or needless personal data.
- Container files: non-root user, no secrets in layers, no needless packages.
- Dependencies: new packages since the last run, maintenance state and licence.

## Left to the external auditor

- Review of the whole code base by a third party.
- Assessment of build and supply chain at the provider.
- Anything that needs a signed-in active attack.
