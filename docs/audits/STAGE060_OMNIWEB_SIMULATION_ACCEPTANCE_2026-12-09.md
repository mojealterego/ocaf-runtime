# Stage 0.60 OmniWeb — authorized extraction simulation acceptance

Date: 2026-12-09
Branch: main
Source basis: PDF22 semantic review, pages 14–17.

## Implemented
- Tenant-owned exact host allowlists, HTTPS-only URLs, public DNS address pinning and comparison with supplied resolved address; private/reserved IPs, IP literals, credentials, non-default ports, redirects and rebinding are rejected.
- Explicit terms, user consent and robots permission gates, plus per-tenant request budgets and idempotent replay.
- Fixture-only navigation: no network requests and no browser automation. 401/403/429 and CAPTCHA/Cloudflare/Turnstile/DataDome challenges fail closed; no bypass or fingerprint spoofing.
- Semantic HTML extraction using declared `data-ocaf-field` values and a closed JSON object schema. Scripts/styles/templates/iframes are ignored; field types and required/unknown/duplicate keys are checked.
- Provenance binds source URL, response code, HTML SHA-256 and schema SHA-256. Page text is explicitly tagged untrusted.
- Static site + JSON bundle generation with HTML escaping and restrictive CSP; HMAC simulation receipt requires a reviewer and does not deploy.

## Tests
Command: `python3 -m unittest scripts.tests.test_omniweb_sim -v`
Coverage: HTTPS/host/credentials/port, private and rebound IP, redirect, consent/robots, schema errors, hostile script text, CAPTCHA/Cloudflare/Turnstile/DataDome, rate limit, tenant-isolated idempotency, 401/403/429 denial, escaping, human review and non-deployment.

## Verdict
`PRODUCTION_ACCEPTED_SIMULATION` for authorized policy checks, fixture extraction, provenance, static bundle generation and approval gate only. Real browser use, live DNS/HTTP, CAPTCHA solving/bypass, proxy routing, site hosting and external deployment are not implemented or approved. External release DENY; `production_approved=false`.
