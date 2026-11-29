# OCAF Agents Builder — obowiązkowy kontrakt OM Engine i ewolucji

**OCAF-AB-OM-EVOLUTION-V1 · 2026-11-19 · main · SPECIFIED / NOT IMPLEMENTED AS COMPLETE PRODUCT**

Decyzje operatora z 19.11 rozszerzają kontrakt OM Architect z 08.11.2026. Wszystkie osiem natywnych aplikacji (Windows, macOS, Linux, Kali Linux, Android, iOS, HarmonyOS, KaiOS) ma identyczny obowiązkowy zakres funkcjonalny i premium standard Atelier Sovereign. Local/Cloud oraz Code/NoCode to tryby, nie osobne produkty. Nie renumerować istniejących etapów ani rekordów historycznych. [Kontrakt maszynowy](../roadmap/agents_builder_om_evolution_v1.json).

## Architektura

OM Engine jest jedyną wspólną warstwą wykonawczą/koordynacyjną agentów i rojów; OMAs i OMAt pozostają odrębnymi natywnymi serwerami, Zenoh transportem. Nie tworzyć ośmiu niezależnych silników ani duplikatów rejestru. Meta Agent Architekt jest plannerem, fabryką i projektantem ewolucji; Główny zarządca Agentów zarządza cyklem życia, katalogiem, kolejkami i rzeczywistym wykonaniem przez OM Engine. Każda aplikacja zawiera dostęp do obu ról, listy agentów i indywidualnych chatów, Architect Chat/Voice, centrum zarządzania, badań, ewolucji oraz wtyczek. Lokalnie lub zdalnie zgodnie z możliwościami i uprawnieniami, bez obietnicy wykonania na niedostępnym sprzęcie. Wszystkie aktywne agenty wymagają faktycznego modelu i dopuszczenia. Istniejące 111 pakietów i 33 roje mają status strukturalny; rejestr obecnie deklaruje 0 aktywnych runtime.

## Cykl ewolucyjny

Dwa odrębne cotygodniowe Advanced Deep Research (konkurencja; rynek, popyt, rentowność, braki i nisze) oraz jedno comiesięczne Ultra Deep Research (cała aplikacja, OM Engine i sam Architekt). Każde badanie ma aktualne źródła, daty, porównywalne metryki i koszt. Architekt opracowuje i implementuje ulepszonych i nowych agentów, narzędzia i wtyczki; testy oraz bramka dopuszczenia poprzedzają odświeżenie katalogu. Brak potwierdzonej przewagi nie oznacza sukcesu. Tygodniowe wydania w uprzednio zatwierdzonym odwracalnym zakresie delegacji; miesięczna ewolucja jedynie po jawnym zatwierdzeniu konkretnego kandydata przez operatora. Przygotowanie, ewaluacja, staging, zgoda, podpis, rollout z health checks i rollback to odrębne stany. Architekt nie może zatwierdzać własnej ewolucji ani zmieniać policy kernel, signer, evaluator, release authority czy magazynu sekretów. Harmonogram realizuje wspólny trwały scheduler; bez ośmiokrotnego powielania badań w klientach.

## Wtyczki

Centrum rozszerzeń OMAs/OMAt jest obowiązkowe w każdej aplikacji; Architekt tworzy lub dobiera nowe wtyczki na polecenie. Żadne rozszerzenie nie uzyskuje uprawnień z samego wpisu katalogowego; obowiązują podpis, wersjonowanie, walidacja kontraktów, izolacja, jawna autoryzacja i cofanie. OSTc (integracja Kryptografii Topologicznej) pozostaje odrębną funkcją bezpieczeństwa DISABLED i nie wolno obchodzić istniejącej bramki dostępu do źródeł. Nazwa trzeciej kategorii wtyczek niepotwierdzona; zachować OSTc i OCTs jako historyczne nazwy do rozstrzygnięcia, nie utożsamiać ich. Nie wymagać MCP jako wewnętrznego protokołu.

## Wymagania i odbiór

- **AB-OM-01 / 0.56 — OM Engine:** Wszystkie agenty i roje wykonują zadania przez OM Engine, z autoryzowanym OMAs/OMAt, rzeczywistym modelem, budżetem, anulowaniem, trace i recovery. Statyczny preview DAG nie jest wykonaniem. (OPEN_UNVERIFIED).
- **AB-OM-02 / 0.56 — Meta Agent Architekt i Główny zarządca:** Obie role dostępne w każdej aplikacji. Architekt projektuje, planuje, dobiera agentów, prowadzi badania i przygotowuje ewolucję. Zarządca odpowiada za cykl życia, wersje, zdrowie, kolejki, zasoby, wykonanie i monitoring; role nie podnoszą własnych uprawnień. (OPEN_UNVERIFIED).
- **AB-OM-03 / 0.50 — Dynamiczny katalog:** Wersjonowany wspólny katalog z istniejących 111 agentów i 33 rojów, rozszerzalny o nowe zweryfikowane wersje, wyszukiwalny według specjalizacji, aktualizowany podpisanymi zmianami, z widocznym zdrowiem, pochodzeniem, dostępnością i rollback. DRAFT/STAGED nie są ACTIVE. (OPEN_UNVERIFIED).
- **AB-OM-04 / 0.51 — Agent Chat i Architect Chat:** Użytkownik zleca zadanie wybranemu agentowi z listy w indywidualnym czacie albo Architektowi, który deleguje do jednego lub wielu odpowiednich agentów/rojów, uzasadnia wybór i scala rzeczywiste wyniki. Historia, postęp, koszty, anulowanie, izolacja tenantów. (OPEN_UNVERIFIED).
- **AB-OM-05 / 0.56 — Fabryka agentów i narzędzi:** Architekt przyjmuje opis tekstowy lub polecenie głosowe, projektuje, implementuje, kompiluje, testuje, benchmarkuje i dopuszcza nowe artefakty agentów/narzędzi do katalogu. STT/TTS wymaga rzeczywistych adapterów i stosownych zgód; OMAs/OMAt są natywnymi granicami. (OPEN_UNVERIFIED).
- **AB-OM-06 / 0.56 — Cotygodniowy Advanced Deep Research konkurencji:** Raz na okres tygodniowy bada istniejących agentów i bieżące rozwiązania konkurencyjne; źródła i daty, porównywalne benchmarki i baseline. Po stwierdzeniu przewagi konkurenta opracowuje lepszą wersję własnego agenta; promuje tylko kandydatów z udowodnioną poprawą i zachowanymi bramkami regresji/bezpieczeństwa. (OPEN_UNVERIFIED).
- **AB-OM-07 / 0.56 — Cotygodniowy Advanced Deep Research rynku:** Osobne zadanie bada popyt, potencjalną rentowność, braki i nisze, ocenia koszty i niepewność, projektuje i maksymalnie ulepsza nowe agenty, buduje/testuje/dopuszcza je i aktualizuje katalog. Prognoza zysku nie jest przychodem. (OPEN_UNVERIFIED).
- **AB-OM-08 / 0.56 — Comiesięczny Ultra Deep Research i ewolucja:** Bada cały system aplikacji, OM Engine, Architekta i jego strategie, UX, bezpieczeństwo, wydajność i architekturę. Przygotowuje rzeczywisty zweryfikowany pakiet ewolucji z diff, metrykami, ryzykiem, migracją i rollback; AWAITING_OPERATOR_APPROVAL. (OPEN_UNVERIFIED).
- **AB-OM-09 / 0.55 — Zatwierdzenie i aktualizacja:** Miesięczna ewolucja całego systemu i Architekta wyłącznie po jawnym zatwierdzeniu operatora dokładnego digestu kandydata; odrzucenie braku, zmiany, wygaśnięcia lub replay zgody. Podpis, health gates, audyt, rollback. Tygodniowe odwracalne aktualizacje agentów tylko w granicach uprzednio zatwierdzonej delegacji i zweryfikowanego wydania. (OPEN_UNVERIFIED).
- **AB-OM-10 / 0.56 — Trwały harmonogram:** Dwa samodzielne zadania cotygodniowe i jedno comiesięczne, konfigurowalny kalendarz/strefa czasowa, deduplikacja per okres i tenant/flota, lease/fencing, retry, checkpoint, catch-up, limity i egress. Offline pokazuje ostatni wynik i oczekiwanie. Harmonogram wymaga realnego wykonawcy; nie uruchamia się od samego wpisu. (OPEN_UNVERIFIED).
- **AB-OM-11 / 0.53 — Atelier Sovereign Luxury Professional Edition:** Osiem natywnych produktów premium: czerń, grafit, szampańskie złoto, szlachetna typografia, responsywność, dostępność, profesjonalne IDE, wizualny canvas NoCode, katalog, indywidualny i Meta Agent Chat/Voice, konsola zarządcy, centrum badań, ewolucji i wtyczek. Rzeczywista kontrola GUI, ergonomii i wizualna; nie dekoracyjna atrapa. (OPEN_UNVERIFIED).
- **AB-OM-12 / 0.55 — Pełny odbiór ośmiu produktów:** Każda platforma spełnia AB-OM-01–13 oraz istniejące cztery kombinacje Local/Cloud Code/NoCode, natywną instalację, bezpieczeństwo i podpis operatora. Dotychczasowe scoped E2E edytora zachowane; nie potwierdzają OM Engine ani pełnego produktu. (OPEN_UNVERIFIED).
- **AB-OM-13 / 0.43 — Centrum wtyczek i rozszerzeń:** Każda aplikacja umożliwia wyszukiwanie, dodawanie, instalację, aktualizację, konfigurację, włączanie/wyłączanie i usuwanie zweryfikowanych integracji OMAs i OMAt; manifesty, wersje, zależności, zakresy, podpisy, izolacja, ograniczenia tenantów, cofnięcie wersji. Meta Agent Architekt może tworzyć i integrować nowe wtyczki przez te same bramki. OSTc pozostaje przyszłą chronioną integracją kryptograficzną, fail-closed zgodnie z 0.43 i decyzją operatora; nie potwierdzono, że OSTc lub OCTs to dokładna trzecia kategoria wtyczek. Zastrzeżone rozszerzenie rejestru po potwierdzeniu nazwy, bez domyślnego włączenia OSTc i bez zastąpienia OMAs/OMAt przez MCP. (OPEN_UNVERIFIED).

Przed pełnym PASS rozszerzyć istniejący GATE-10 v2 o dowody AB-OM-01–13 na wszystkich ośmiu platformach. Historyczne rzeczywiste E2E edytora Linux/Kali pozostają ważne w swoim zakresie. Nie stanowią pełnego odbioru produktu, nie wolno oznaczać symulacji jako fizycznego urządzenia ani dokumentacji jako działającego harmonogramu. Weryfikacja inżynieryjna może wykorzystywać deterministyczne symulacje brakującej infrastruktury, raportując ściśle zakres modelowanego kontraktu. Zewnętrzny audyt nie jest wymagany. Brak implementacji, podpisu lub wyników = OPEN/BLOCKED, nie PASS.


## 2026-11-19 — Agent Market, dossier i obligatoryjna ochrona OSTc/PQC

Operator rozszerzył kontrakt o [AB-OM-14–20](AGENT_MARKET_AND_CRYPTOGRAPHIC_PROTECTION_V1.md). W każdej aplikacji: pełne dossier, dokumentacja, certyfikaty, wycena każdego agenta, Agent Market (zakup licencji, wynajem, wtyczki), obowiązkowe zabezpieczenie wszystkich komponentów przez OSTc i kryptografię postkwantową. OSTc nazwany i wymagany docelowo; stan DISABLED do zweryfikowanej implementacji, brak produkcyjnego PASS bez ochrony. Dotychczasowe AB-OM-01–13 pozostają obowiązujące; łącznie AB-OM-01–20. Nowszy kontrakt doprecyzowuje sprzeczne wcześniejsze sformułowania o opcjonalności OSTc i odbiorze. Status OPEN_UNVERIFIED.


## 2026-11-20 — granica ochrony dystrybucyjnej agentów

Decyzja operatora 2026-11-20: kod i artefakty własnych agentów oraz rojów w kontrolowanej strefie właściciela (rozwój, kompilacja, testy, DGM/RSI, wewnętrzne wykonanie) nie wymagają szyfrowania ani obfuskacji dystrybucyjnej. Zatwierdzony dostęp do źródeł roboczych przez uprawnionego właściciela lub izolowany wykonawca ewolucji nie jest eksportem chronionych źródeł przez OMAt. OSTc/PQC ochrony pakietu, podpis wydania i licencja obowiązują przed przekroczeniem tej granicy: sprzedaż, wynajem, instalacja u klienta, eksport lub przekazanie własnościowego artefaktu poza strefę. Nie wolno ufać deklaracji klienta o strefie; nieznany kontekst lub brak zaufanego poświadczenia oznacza odmowę wydania. Reguła nie znosi mTLS/Zenoh, uwierzytelnienia, izolacji, uprawnień narzędzi, ochrony sekretów i danych ani kontroli integralności. Publiczny GitHub nie jest prywatną strefą; ujawnionych źródeł nie można później uczynić tajnymi przez szyfrowanie. Publiczne źródła dopuszczone przez właściciela pozostają publiczne, nowe niepubliczne własnościowe źródła należy przechowywać w prywatnym środowisku. Wewnętrzne uruchomienie wymaga odrębnego autorytatywnego trybu OM Engine, gotowego modelu, testów, budżetu, polityki i audytu; nie oznacza produkcyjnego ACTIVE ani uprawnienia do chronionych źródeł. Istniejące wykonywalne bramki fail-closed pozostają bez zmian do implementacji i testów odrębnego trybu.

## 2026-11-21 — AB-OM-09 i AB-OM-10: ograniczony zakres wdrożenia

Wersja zawiera rzeczywisty lokalny proces UTC tworzący i odtwarzający okresy badań w SQLite, z 90-dniowym ograniczeniem, bez naruszania istniejących dzierżaw. Harmonogram nie wykonuje sam Deep Research ani nie wywołuje OMAs/OMAt.

Bramka Ed25519 przyjmuje podpis operatora dopasowany do kandydata, rewizji i tożsamości tenanta/floty; jednorazowe użycie nie jest równoznaczne z wdrożeniem. Operator musi zostać poprawnie związany z przypiętym kluczem na zaufanej granicy, a stan SQLite zabezpieczony przed rollbackiem zewnętrznym.

Dowody: ../audits/AB_OM_09_10_CATCHUP_APPROVAL_RUNNER_2026_11_21.md. Pełny AB-OM-09 i AB-OM-10: OPEN_UNVERIFIED.

## 2026-11-21 — rzeczywisty most scheduler do OM Engine

Nowy architect_workflow_bridge.rs rejestruje okresy badań jako trwałe kontrakty OM Engine z typowanym DAG Planner, Architect, Verifier, przypiętym source SHA i budżetem. bin/ocaf-architect-scheduler.rs może przy jawnie przypiętych ustawieniach uruchamiać tę rejestrację podczas cyklu harmonogramu. Rejestracja nie oznacza wykonania Deep Research ani aktywacji agenta; w pełnym zakresie AB-OM-01 i AB-OM-10 pozostają OPEN_UNVERIFIED.

Dowody: ../audits/AB_OM_01_10_RESEARCH_ENGINE_BRIDGE_2026_11_21.md.

## 2026-11-21 — Dowody podpisane Ed25519 i wiązanie z OM Engine

Wprowadzono odrębną warstwę przyjmowania i utrwalania podpisanych raportów z ról Planner, Architect, Verifier. Dowody są związane z tenantem, konkretnym workflow, epoch i attempt, a niezależny podpis Verifier wskazuje konkretny SHA-256 uprzedniego badania. Uruchamialny CLI --submit przeprowadza lokalne odbieranie raportów z zaufanego kanału operatora i zapisuje do OM Engine tylko potwierdzenia po pozytywnej weryfikacji podpisów i dzierżaw.

Żaden komponent nie przeprowadza automatycznie badań internetu. URL-e źródeł to metadane, a nie dowód pozyskania prawdziwej treści. OSTc / OMAt i wymagania zewnętrznego wykonawcy pozostają fail-closed. Odbiór AB-OM-01/06/07/08 pozostaje OPEN_UNVERIFIED. Dokument dowodowy: ../audits/AB_OM_SIGNED_RESEARCH_EVIDENCE_2026_11_21.md.

## 2026-11-24 — podpisana finalizacja badań Planner / Architect / Verifier

Dołożono moduł architect_research_finalizer.rs oraz proces ocaf-architect-finalizer --once. Wyłącznie spójne trzy podpisy i potwierdzenia OM Engine umożliwiają zamknięcie okresu badawczego. Autentyczne badania sieciowe, OMAs/OMAt, zewnętrzne kotwiczenie i produkcyjne wdrożenia pozostają poza ukończonym zakresem. AB-OM-01 i AB-OM-10 pozostają OPEN_UNVERIFIED. Dowody: ../audits/AB_OM_SIGNED_RESEARCH_FINALIZATION_2026_11_24.md.

## 2026-11-24 — fizyczne pozyskiwanie źródeł HTTPS w kontrolowanej strefie

Udostępniono owner-only Pinned HTTPS Fetcher z przypiętym publicznym IPv4, certyfikatem TLS i SHA-256 rzeczywiście odebranej treści. Implementacja znajduje się poza niedopuszczonym jeszcze OMAt i nie pozwala agentowi obchodzić ograniczeń OSTc. Potwierdzono rzeczywisty zewnętrzny transfer, ale nie uruchomiono automatycznego odkrywania i oceny konkurencji/rynku. AB-OM-06 i AB-OM-07 pozostają OPEN_UNVERIFIED.

Dowody: ../audits/AB_OM_PINNED_HTTPS_SOURCE_FETCH_2026_11_24.md.

## 2026-11-24 — source archive, signed reports and archived finalization

Operator-owned pinned HTTPS source fetch saves actual response BLOB and digest to tenant-scoped SQLite. ResearchEvidenceGate.submit_with_archive verifies that source references resolve to retained exact bytes; finalize_due_with_archive and ocaf-architect-finalizer --once-archived revalidate those bytes before sealing SUCCEEDED. Old modes remain for compatibility and must not serve as the production source-backed admission path. Test results: 788 and 829 full Rust PASS, 0 FAIL, real HTTPS archive smoke PASS. Research agents, OMAt execution, authentic benchmarking and release gate remain OPEN_UNVERIFIED.

Evidence: ../audits/AB_OM_SOURCE_ARCHIVE_PROVENANCE_2026_11_24.md.


## Decyzja właściciela 2026-11-29 — wybór silnika ewolucji

[OMEGA-X Evolution](OMEGA_X_EVOLUTION_INTEGRATION_DECISION_2026_11_29.md) zastępuje odrębne DGM/RSI/AlphaEvolve jako docelowy silnik ewolucji. Wszystkie wymagania AB-OM, dotychczasowe statusy i bramki pozostają bez zmian. Integracja wykonawcza pozostaje otwarta.
