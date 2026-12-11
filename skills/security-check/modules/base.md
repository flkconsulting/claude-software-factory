# Module base (always)

Tools run as containers or the package manager's own audit. Each image is pinned to `tag@digest`, or built locally from a pinned Dockerfile under `images/` and never pushed; a new tool needs the human's approval first. A tool that is not approved yet is reported as `not checked: <tool>`.

| Tool | Image | Purpose |
| --- | --- | --- |
| gitleaks | `ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f` | secrets in the working tree and history |
| package audit | none (package manager's own audit command) | known vulnerable dependencies |
| semgrep | `docker.io/semgrep/semgrep:1.189.0@sha256:2408c330d17e5454690bb878ecbe48161ca20dca131c763128f0dc4b01e27d40` | static analysis: registry pack `p/<language>` plus the project's own rules in `.semgrep/` if present |

## Quick

- Secrets scan of the working tree and the commits since the previous release.
- Dependency audit of every lockfile; report `critical` and `high` only.
- Static analysis with the rule packs of the project's languages; report new findings only (compare with the previous release). Always `semgrep scan --metrics=off --disable-version-check --config p/<language>` (plus `--config .semgrep/` if present): only the rule pack is downloaded, nothing about the code is sent. Never `--config auto` (it sends the project URL), `semgrep login` or `semgrep ci`.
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
