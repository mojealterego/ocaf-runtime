# Stage 0.60 OmniWeb — authorized extraction simulation acceptance

Date: 2026-12-09
Branch: `main`
Source basis: PDF22 semantic review, especially pages 14–17.
Decision: `PRODUCTION_ACCEPTED_SIMULATION` for the fixture-only authorized workflow.

## Implemented
- Tenant-owned exact host allowlists, HTTPS-only URL validation and pinned public DNS fixture addresses; private/reserved destinations, IP literals, credentials, malformed/non-default ports, redirects and rebinding are denied.
- Explicit terms, user consent, robots permission, per-tenant request budgets, policy-revision binding and tenant-scoped idempotent replay.
- Fixture-only navigation; there is no live HTTP/browser activity. 401/403/429 and CAPTCHA/Cloudflare/Turnstile/DataDome challenges fail closed; no bypass, proxy circumvention or fingerprint spoofing.
- Semantic HTML extraction using declared `data-ocaf-field` values and a closed JSON object schema. Scripts/styles/templates/iframes are ignored; nested fields, duplicate/unknown/missing fields and typed values are checked.
- Provenance binds source URL, response code, HTML SHA-256 and schema SHA-256. Page data remains explicitly untrusted.
- Static site/JSON bundle generation escapes HTML and uses restrictive CSP. Simulation HMAC evidence requires a reviewer but is not code signing and never deploys.

## Local verification
- Offline mirror harness: **14/14 tests PASS** for navigation policy, host/IP/redirect/consent controls, typed extraction, nested semantic fields, anti-bot challenge denial, status/rate/idempotency boundaries, tenant isolation, HTML escaping and approval-bound non-deployment.
- The harness was assembled from the repository implementation logic in an isolated local directory. Exact Git-blob equality to the current `main` checkout was **not established**; this is not represented as a SHA-pinned repository test run.
- Hosted workflow `ocaf-engineering-simulations.yml`, run `48416462320`, failed before exposing any job steps (`steps=null`, `logs_url=null`). No CI test result was produced.

## Explicit non-claims
No live browser, HTTP client, DNS resolver, proxy, CAPTCHA solving/bypass, fingerprint spoofing, hosting, REST deployment, TLS code signing or external release is claimed. Terms/robots/consent are injected policy facts, not live fetched documents.

## Verdict
`PASS` for authorized policy checks, fixture extraction, provenance, static site generation and approval gate only. Stage status: `PRODUCTION_ACCEPTED_SIMULATION`. `deployment_type=simulation_only`, `production_approved=false`, external release `DENY`.
