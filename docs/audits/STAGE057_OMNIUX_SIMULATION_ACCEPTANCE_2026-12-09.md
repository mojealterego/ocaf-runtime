# OCAF Runtime — etap 0.57 OmniUX: odbiór wariantu symulacyjnego

**Data:** 2026-12-09  
**Gałąź:** \`main\`  
**Etap:** \`0.57\` — OmniUX  
**Status zakresu symulacyjnego:** \`PRODUCTION_ACCEPTED_SIMULATION\`  
**Deployment type:** \`simulation_only\`  
**Globalne \`production_approved\`:** \`false\`  
**Zewnętrzne wydanie:** \`DENY_EXTERNAL_RELEASE\`

## 1. Zakres źródłowy

Roadmapa 0.57 wymaga integracji projektu Figma, importowania design tokens i Auto Layout, generowania dostępnych komponentów UI, wizualnej regresji na wielu viewportach i kontroli accessibility. Zidentyfikowane role OmniUX to:

1. \`DesignKognitywista_MCP\` — tenant-scoped import pliku/projektu, tokenów i układu.
2. \`FrontendCSTGenerator\` — typowane generowanie UI dla React/Svelte/Yew i kontrola struktury artefaktu.
3. \`WizualnyKrytykWasm\` — render, kontrast/accessibility i pixel diff na wielu viewportach.

Zamiast nieosiągalnego połączenia do konta Figma, przeglądarki i silnika WASM wykonano deterministyczne adaptery inżynieryjne. Adaptery zachowują granice tenant/file/grant, schemat danych, operacje generowania, renderer, raport i model awarii. Nie są przedstawiane jako fizyczna integracja zewnętrzna.

## 2. Wykonane moduły

| Warstwa | Implementacja | Dowód zachowania |
|---|---|---|
| Domain | strict schema, typed nodes/tokens/bounds/layout, SHA-256 źródła | błędne JSON, duplicate keys, unknown fields, zły tenant/file, bounds i limity są odrzucane |
| Ports | FigmaSource, FrontendCompiler, DesignRenderer, DesignAuditor, ArtifactStore, DesignRefiner | pipeline korzysta z interfejsów, nie z bezpośredniej usługi zewnętrznej |
| Figma adapter | fixture OAuth grant, scope \`file_content:read\`, termin ważności, tenant/file binding i fault injection | brak scope, błędny token, obcy tenant, wygasły grant, timeout/unavailable/malformed są negatywnie testowane |
| Frontend generator | typed element tree, React/Svelte/Yew source, CSS custom properties, escaping | deterministic source digest, unknown target rejection, markup parse, hostile text remains data |
| Responsive renderer | software rasterizer i Auto Layout breakpoint | trzy viewports i reflow poziomy→pionowy |
| Accessibility critic | kontrast WCAG, heading sequence, input labels, button names, image alt, overflow, target sizing | findingi pozytywne/negatywne, brak release przy błędach |
| SQLite evidence | WAL/FULL, tenant-bound keys, append-only artefacts, source SHA, immutable baselines, CAS replacement | replay, collision, cross-tenant, concurrent duplicate writes, bad pixel lengths, wrong digest and CAS rejection |
| Application | import→audit/refine→generate→render→diff→store | 3 viewport pipeline, bounded refine rounds, missing baseline/regression blocks, external release zawsze denied |

## 3. Testy

Komenda:

\`\`\`bash
python3 -m unittest discover -s scripts/tests -p 'test_omniux*.py' -v
\`\`\`

Wynik w lokalnym checkout symulacyjnym: **34/34 PASS**, 0 FAIL, bez zależności sieciowych. Zestaw obejmuje:

- 8 testów domeny i ścisłego parsera (UTF-8, duplicate keys, unknown fields, limity, typy tokenów, tenant/file binding, revision SHA, obliczenie współczynnika kontrastu);
- 6 testów adaptera OAuth fixture, redakcji sekretu, generatora React/Svelte/Yew, wstrzykniętego tekstu oraz opcjonalnego TypeScript check;
- rzeczywisty \`tsc --noEmit\` dla wygenerowanego React TSX, jeśli lokalny TypeScript compiler jest dostępny (w środowisku testowym użyto \`tsc 5.8.3\`; minimalne ambient declarations nie są pełnym pakietem React);
- 8 testów SQLite, Auto Layout i pixel diff: idempotency, exact-once dla 12 współbieżnych writerów, tenant isolation, integrity digest, błędna długość bufora i baseline CAS;
- 7 testów pipeline success, fail-closed, missing baseline, accessibility errors, timeout, transport fault, visual regression i baseline approval;
- 4 testy acceptance gate: exact HEAD bytes, expected SHA, modified source rejection i symlink rejection.

Bramka źródłowa:

\`\`\`bash
python3 scripts/omniux_acceptance.py --repo . --expected-head "$(git rev-parse HEAD)" --report omniux-stage057-acceptance.json
\`\`\`

Bramka sprawdza każdą zarejestrowaną ścieżkę z \`HEAD\` przez \`git rev-parse HEAD:path\` i \`git hash-object --stdin --no-filters\`, odrzuca modyfikację i symlink, a dopiero później uruchamia testy. Raport JSON wiąże test z exact commit SHA i Git blob SHA.

## 4. Negatywne przypadki i zabezpieczenia

- Wstrzyknięty tekst UI jest escapowany; brak wykonywania HTML/JS lub dynamicznego callbacku.
- Obcy tenant, niepasujący file ID, scope lub access token nie dopuszczają importu.
- Niepoprawny typ tokenu, CSS injection, duplikaty węzłów i zbyt duże drzewa są odrzucane.
- Niewystarczający kontrast, brak accessible name/label/alt, niepoprawny heading order i overflow powodują findingi blokujące.
- Zbyt małe cele mogą być rozszerzone tylko wtedy, gdy znalazły się na liście \`TARGET_TOO_SMALL\`; refiner nie zmienia niepowiązanych węzłów.
- Visual baseline nie może zostać nadpisany bez oczekiwanego SHA-256. Błędna długość bufora lub hash kończy się odmową.
- Zmiana Figma source bytes w tej samej revision jest konfliktem; nowe bajty wymagają zwiększenia revision.
- Raport i artefakty zawierają digesty, tenant ID, revision i no-release policy, nie access token.

## 5. Jawne granice odbioru

\`PRODUCTION_ACCEPTED_SIMULATION\` obejmuje wyłącznie powyższy lokalny kontrakt symulacyjny. NIE oznacza:

- prawdziwego połączenia z Figma API/MCP ani network OAuth handshake;
- prawdziwego DOM/browser screenshot/pixel rendering z fontami i silnikiem CSS;
- kompilacji Svelte z oficjalnym kompilatorem ani Yew przez \`rustc\`/Cargo;
- renderowania w WASM/WebGPU/Firecracker lub dowodu izolacji sprzętowej;
- wdrożenia UI, podpisania artefaktu, instalacji, publikacji albo uruchomienia produkcyjnego.

\`SoftwarePixelRenderer\` jest deterministycznym rasteryzatorem geometrii i kolorów, nie przeglądarką. Typed \`FrontendElement\` tree jest ograniczonym IR/CST-like source model, a nie pełnym grammar-backed CST dla każdego frameworka. React TSX podlega dodatkowej kontroli TypeScript wyłącznie, gdy \`tsc\` jest dostępne. Zewnętrzny etap integracji musi w przyszłości wymienić fixture/browser/wasm adaptery na właściwe port adapters bez zmiany kontraktu domeny.

## 6. Werdykt

**PASS — \`PRODUCTION_ACCEPTED_SIMULATION\` dla zdefiniowanego wariantu lokalnego.** Wszystkie wymienione testy pozytywne i negatywne wykonano w lokalnym środowisku. Nie zmieniono globalnego \`production_approved=false\`, nie otwarto dostępu do wydania i nie utożsamiono symulacji z rzeczywistą infrastrukturą. Link do commit oraz ewentualny wynik GitHub Actions należy dopisać po zatwierdzeniu dokładnego commita; brak logów lub nieuruchomiony workflow nie może być opisywany jako CI PASS.


## 7. Commit and CI boundary

Implementation commit on main: \`e4cdc9a116b04e8bf9bd64bd6ae6148172d2c8ed\`.

The existing Rust CI was extended with the exact-HEAD OmniUX acceptance command. GitHub run **48378670992** ended as \`failure\` before exposing any job steps (\`steps=null\`, \`logs_url=null\`); therefore the GitHub workflow did not produce an OmniUX test result and is not reported as PASS. The **34/34** result refers only to the locally executed deterministic suite against the isolated simulation checkout. The separate Git provenance gate is wired into the workflow for subsequent executions; no claim is made that the hosted runner executed it in this run.

Global \`production_approved=false\` and \`DENY_EXTERNAL_RELEASE\` remain unchanged.
