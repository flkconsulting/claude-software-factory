# Module web

Web application with a browser front end, sign-in and sessions. Network steps only against targets from the profile (`target_check.py`).

| Tool | Image | Purpose |
| --- | --- | --- |
| trivy | `<pin before first use>` | image scan for known vulnerabilities |
| header check | none (plain HTTP requests from a script) | security headers against the local stack |
| ZAP baseline | `<pin before first use>` | passive scan without sign-in |
| testssl | `<pin before first use>` | TLS configuration |
| port scan | `<pin before first use>` | open ports of the local stack |

## Quick

- Image scan of the built images (`critical`, `high`).
- Security headers against the local stack on every response type: content security policy, frame protection, content-type options, referrer policy, HSTS where TLS is on; no external resources in the browser.

## Deep

- ZAP baseline without sign-in against the allowed target.
- TLS versions and ciphers, redirect from HTTP to HTTPS, HSTS.
- Open ports: only the web entry is reachable; database, storage, back end and admin interfaces are closed.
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
