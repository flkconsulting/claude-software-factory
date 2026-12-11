# Module api

Machine interface where a partner system delivers data (inbound API, webhooks). Network steps only against targets from the profile.

| Tool | Image | Purpose |
| --- | --- | --- |
| schema check | none (the interface's own OpenAPI schema, read with a script) | list routes, auth requirements and field types |
| API tests | none (project tests marked as security tests) | auth, duplicate and error-code checks against the local stack |

## Quick

Not part of the quick stage.

## Deep

- Create and read routes accept only the token of a registered, active access; a deactivated access gets 403 even with a valid token; a person's token is refused at the partner interface.
- An access sees only its own records; foreign identifiers answer 404; there is no path from the partner credential into the rest of the application.
- Payload fields: oversize, wrong types, unknown fields, payloads aimed at screens that show the data.
- Duplicates: repeating a request with the same key creates nothing twice and never overwrites another access's records.
- Error codes carry no internal details (paths, stack traces, secrets).
- Rate limit per access works (a few requests as proof, no load).
- File parts follow the module uploads.

## Read-only review

- Authentication of partners: token validation (issuer, audience, expiry), scope per access, deactivation takes effect at once.
- Idempotency key handling and storage; race between two identical requests.
- Input validation by schema at the boundary; strict types; size limits set on the server.
- Logging of requests without tokens and payload secrets.
- Schema file matches the running interface (no undocumented routes).

## Left to the external auditor

- Attacks with a real partner credential in a production-like environment.
- Token theft and replay scenarios through the partner's own infrastructure.
- Load and denial-of-service tests.
