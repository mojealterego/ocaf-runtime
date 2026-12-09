# OCAF OmniUX — bounded design-to-code pipeline

**Roadmap requirement:** \`0.57\` — OmniUX.  
**Acceptance class:** \`PRODUCTION_ACCEPTED_SIMULATION\` for the deterministic simulation scope only.  
**Deployment:** \`simulation_only\`.  
**External release:** always denied by this implementation.

## Architecture

- \`domain.py\` — strict, bounded JSON contract for a tenant-bound Figma-shaped design document; typed nodes, design tokens, Auto Layout, WCAG contrast math and pixel-diff value types.
- \`ports.py\` — application-owned ports for Figma source retrieval, frontend generation, rendering, accessibility, artifact persistence and bounded refinement.
- \`application.py\` — orchestration use case: import → validation → bounded refinement → source generation → multi-viewport rendering → baseline comparison → immutable report.
- \`infrastructure.py\` — deterministic Figma/OAuth fixture adapter, typed React/Svelte/Yew generator, responsive geometry renderer, accessibility critic and transactional SQLite evidence/baseline store.

The Figma fixture is an adapter implementing the same tenant/file/grant boundary expected from an external MCP connector. The fixture never makes network calls and supports deterministic timeout, unavailable and malformed-response faults. Access tokens are never written to SQLite or included in grant representations.

## Run

From the repository root:

\`\`\`bash
python3 -m unittest discover -s scripts/tests -p 'test_omniux*.py' -v
python3 scripts/omniux_acceptance.py --repo . --expected-head "$(git rev-parse HEAD)" --report omniux-stage057-acceptance.json
\`\`\`

The acceptance gate first checks every registered source/test byte against \`HEAD\` (including symlink rejection), then runs the complete OmniUX test group. The JSON report records the exact commit, Git blob IDs and SHA-256 digests.

## Safety and deterministic behavior

- No caller-supplied tenant value is trusted as identity; the trusted tenant and requested file ID are passed separately and must match the imported document and OAuth fixture grant.
- Duplicate JSON keys, unknown fields, non-finite numbers, invalid UTF-8, unsafe font tokens, mismatched token types, duplicate node IDs and oversized trees are rejected.
- Generated markup text and attributes are escaped. No user design text is evaluated as JavaScript, a template, shell code or a callback. Only React, Svelte and Yew target identifiers are accepted.
- Auto Layout reflows a horizontal frame to a vertical stack at its configured breakpoint. The bounded refiner may enlarge only the interactive controls named by the audit result; it cannot rewrite copy, colors or unrelated geometry.
- Accessibility checks include accessible names, input labels, image alternative text, heading order, text contrast and the project's 44×44 interactive-target policy. The 44×44 rule is an explicit design policy, not a claim that every WCAG 2.2 AA target-size criterion is 44×44.
- Pixel baselines are tenant/file/viewport scoped, immutable on first acceptance and replaced only with an explicit expected SHA-256 compare-and-swap. Pixel buffers must match viewport dimensions exactly.
- Artifact writes are transactional and idempotent. A repeated artifact with the same digest is a replay; conflicting source bytes for one Figma revision are rejected.
- Reports redact secrets and always contain \`release_admission=DENY_EXTERNAL_RELEASE\` and \`deployment_type=simulation_only\`.

## Explicit scope limits

This acceptance is **not** a claim of a live Figma account connection, real Figma OAuth handshake, real Figma MCP network traffic, actual browser DOM rendering, WebGPU/WASM/Firecracker isolation, real Svelte/Rust framework builds, deployed UI, or external release approval. The software rasterizer draws deterministic geometry and colors rather than browser text/font rasterization. The frontend \`FrontendElement\` tree is the typed intermediate/CST-like representation used by this bounded adapter; generated React/Svelte/Yew source is structurally checked, not all compiled with native framework toolchains. React output is additionally type-checked with the locally available TypeScript compiler and minimal ambient React/JSX declarations when \`tsc\` is present; that does not replace compilation against the real React package.

Those boundaries are recorded in the acceptance report and must remain visible in future integration work. \`production_approved\` for the overall OCAF runtime remains \`false\`.
