# OCAF — decyzja właściciela: OMEGA-X Evolution

**OCAF-OMEGA-X-EVOLUTION-2026-11-29 · 2026-11-29 · OWNER DECISION / INTEGRATION OPEN**

OMEGA-X Evolution jest jedynym docelowym nadrzędnym silnikiem ewolucji agentów i rojów OCAF, OM Engine, OM Architect, Agents Builder oraz narzędzi i rozszerzeń. Zastępuje odrębne DGM, RSI i AlphaEvolve jako mechanizmy wykonawcze ewolucji. Nie usuwa historycznych dowodów ani wewnętrznych metod badawczych zastosowanych w OMEGA-X. Nie stanowi twierdzenia o przewadze benchmarkowej nad innymi silnikami.

Źródło: [OMEGA-X Evolution](https://github.com/mojealterego/Omega-X-Evolution-/tree/e33df08418ff3ccdd71c85c0c71a57d04dfb4202) — referencyjny commit e33df08418ff3ccdd71c85c0c71a57d04dfb4202; README blob 62aae19b5185d1a3a1411ac5edf15bc673e151fb. Dokumentacja źródłowa opisuje kontrolowaną ewolucję, selekcję wielokryterialną Pareto, ograniczoną koewolucję workflow, walidację AST/IR i uwierzytelnione checkpointy; nie dowodzi gotowej integracji OCAF ani dowolnej samomodyfikacji kodu Rust.

## Granice odpowiedzialności

- OMEGA-X generuje i ocenia propozycje w ograniczonym zakresie, przy przypiętej wersji silnika, benchmarku, budżecie i polityce.
- OM Engine pozostaje jedyną warstwą wykonawczą/koordynacyjną OCAF; integracja przez natywny adapter, OMAs/OMAt i Zenoh, bez obowiązkowego wewnętrznego MCP.
- Agents Builder kompiluje natywne artefakty Rust. Kandydaci nie otrzymują uprawnień do modyfikacji policy kernel, evaluator, signer, release authority, sekretów ani własnej autoryzacji.
- Zachować wymagania AB-OM-01–13, dwa cotygodniowe badania, comiesięczne badanie i dokładną zgodę operatora, niezależną ewaluację, podpisy, rollback, OSTc/PQC i fail-closed. Brak silnika lub dowodów oznacza brak promocji, nie automatyczny powrót do starego mechanizmu.
- Wersje historyczne i istniejący moduł Rust DGM/RSI pozostają do czasu migracji i testów kompatybilności. Nie nazywać ich adapterem OMEGA-X ani nową implementacją.

## Kryteria migracji (otwarte)

1. Zdefiniować wersjonowany kontrakt adaptera Rust z limitem zasobów, identyfikacją misji/tenantu, digestami źródeł, wyników i benchmarków, anulowaniem oraz recovery.
2. Wykazać rzeczywiste generowanie i ocenę kandydatów OMEGA-X, niezależną weryfikację i odmowę regresji; testować awarie, niedostępność, replay, konflikt wersji i brak zgody.
3. Powiązać wyniki z istniejącą bramką zgody i dopuszczenia OM Engine. Nie uruchamiać automatycznej promocji ani wdrożeń z samego wyniku optymalizacji.
4. Po potwierdzeniu zgodności zastąpić wywołania historycznego search kernel adapterem bez utraty archiwów i dowodów. Utrzymać odrębność statusu projektu, testów i wdrożenia.

Stan tego zapisu: decyzja architektoniczna, nie implementacja, kompilacja ani aktywacja silnika.
