# Module web

Web application with a browser front end, sign-in and sessions. Network steps only against targets from the profile (`target_check.py`).

| Tool | Image | Purpose |
| --- | --- | --- |
| trivy | `docker.io/aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36` | image scan for known vulnerabilities |
| header check | none (plain HTTP requests from a script) | security headers against the local stack |
| ZAP baseline | `docker.io/zaproxy/zap-stable:2.17.1@sha256:d0fa70b1d435b883ed66ab97f8b50a5406dc75e9fbaeef80a8884293c8f9437c` | passive scan without sign-in |
| testssl | `ghcr.io/testssl/testssl.sh:3.2@sha256:e78aacdff8970a114022511e9f8d6e941551c95e2b8b46e34053076c86a9d13a` | TLS configuration |
| nmap | `sf-nmap:7.97-r0`, local build from `images/nmap/Dockerfile` (never pushed: nmap's licence NPSL forbids redistributing it in an image) | open ports of the local stack, connect scan `-sT` only |

## Quick

- Image scan of the built images (`critical`, `high`).
- Security headers against the local stack on every response type: content security policy, frame protection, content-type options, referrer policy, HSTS where TLS is on; no external resources in the browser.

## Deep

- ZAP baseline without sign-in against the allowed target.
- TLS versions and ciphers, redirect from HTTP to HTTPS, HSTS.
- Open ports (build once: `<plugin-dir>/scripts/heavy-run.sh docker build -t sf-nmap:7.97-r0 ${CLAUDE_SKILL_DIR}/images/nmap`): only the web entry is reachable; database, storage, back end and admin interfaces are closed.
- Admin interface of the identity service not reachable through the public address.
- Rate limit per sender works and a spoofed forwarding header does not bypass it (a few requests only, no load).
- No secrets in responses, error pages, delivered files (config files, front end bundle) or headers.

## Read-only review

- Sign-in and session: redirect addresses limited to registered ones (no open redirect), PKCE and `state`, token lifetime, refresh and revocation, sign-out ends the session at the identity service, idle timeout, lockout after failed attempts, no self-registration, second factor required for admin functions and not skippable, recovery flows single-use and time-limited.
- Roles: a forged or changed role in the sign-in token grants nothing; system roles come only from the application; service accounts are valid only at their own interface.
- Rights and visibility: an object the caller may not see behaves like an unknown one (404) on every route, in lists, search, feeds, export and live updates; no escalation between roles; separation of tenants or areas; approval by a second person cannot be bypassed by a second session, a changed request or undo; mass assignment (extra fields in the body such as owner, status, roles) is ignored; undo and save on foreign or invisible objects fail.
- Inputs and outputs: script payloads in every text field and filter; formula injection in spreadsheet and CSV export; SQL fragments in search; header injection in mail summaries; downloads encode file names safely.
- Embedding: only the pages meant for it can be framed, and only by a fixed list; sign-in windows cannot be framed; messages between windows check the origin.
- Deletion paths: needs the delete right (403, invisible 404), deletion locks hold, deleted content is gone from storage, preview, export, search and live updates, the deletion record holds no content.
- Live updates (server-sent events): no connection without a valid token, ends with token expiry, no event reveals existence or title of an invisible object, limited connections per person.

## Left to the external auditor

- Authenticated active scans as each role.
- Obtaining tokens through the browser sign-in flow and attacking with them.
- Business-logic abuse that needs real accounts in a production-like tenant.
- Load and denial-of-service tests.
