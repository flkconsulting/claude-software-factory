# Test brief: <product>

Brief for an external auditor. Built from the project profile and the findings store; contains no secrets and no real data.

## 1. Goal and frame

What the application does: <one paragraph>. Goal of the test: find weaknesses by which someone

- reaches data or functions without signing in,
- sees or may do more than their role allows (other tenants or areas),
- bypasses sign-in, second factor, session or emergency access,
- runs code, leaks data or disturbs operation through uploads, inputs or content,
- injects instructions through processing of content (if the product has AI parts).

Binding frame:

- Only the test environment in section 2 is in scope. It holds invented data only.
- Never test an installation with real data, and no systems of the manufacturer or its customers outside that environment.
- The own tests (<dates>) are summarized in <summary file>; known, deferred points are handed over separately so they are not reported twice (your own rating is welcome).

## 2. Test environment

- Address: <target>
- How it is built and reset: <command or description>
- Not available in the test environment: <list>

### Test accounts

| Role | Purpose | Credentials |
| --- | --- | --- |
| <role> | <purpose> | handed over separately, never in this file |

## 3. Scope and checks

The checks are a minimum, not a complete list. Take the section `## Deep` and `## Read-only review` of each module in the profile (<modules>) and list them here per area:

### 3.1 <area, for example sign-in and session>

- <check>

### 3.2 <area, for example rights and visibility>

- <check>

### 3.3 <area, for example input and upload>

- <check>

## 4. Rules

- Target only the environment from section 2; no other addresses, not even for comparison.
- No load or denial-of-service tests; no flooding beyond proving a rate limit.
- No social engineering.
- No attacks on third parties (identity providers, cloud and hosting providers, model providers); only the application's own behaviour toward them.
- Invented data only.
- Stop and report at once on a critical finding (access without sign-in, other tenants' data, code execution, secrets); do not exploit further; continue after agreement. Contact: <contact>.
- Treat credentials and findings as confidential; delete local copies of tokens and credentials after the test.

## 5. What the own test covers and what is open

Covered by the own check: <modules and areas, tools with versions>.

Explicitly open: authenticated active attacks as each role, anything that needs real accounts in a production-like tenant, load tests, review of third-party infrastructure.

Open and deferred findings from the store (safe fields only): <ID, severity, title, status>.

## 6. Expected result

Per finding: description and place (route, page, role); severity by CVSS (vector and short reason); steps to reproduce; recommendation.

Overall report: scope, period, method and tools, areas checked and not checked, passed checks.

Summary for customers without attack details: scope, period, number of findings per severity, state of fixes, limits of the test.

The manufacturer fixes the findings and asks for a re-check of critical and high ones.
