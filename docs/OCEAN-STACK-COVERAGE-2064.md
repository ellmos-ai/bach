# Ocean-Stack-Abdeckung: Stand von `main` (Task #4524 / Ocean-Issue #2064)

**Gemessen:** 2026-12-05 an `origin/main` (`887b1e70f11`) durch Quelltextlesung und Suche in
`system/tests/`. Es wurden keine Produktivdaten berührt. Die Tests wurden für diesen Bericht nicht neu
ausgeführt; belegt ist, was die Testdateien **aufrufen und behaupten**, nicht, dass der Lauf grün ist.

Der Bericht ersetzt die erste Fassung (Task-Branch `task-4524`). Deren Befunde zu Modulzahl,
`stack_role`-Schreibweise und Deprecated-Marker sind inzwischen in `main` behoben (siehe Abschnitt 1);
ihre Aussage „deckt 10–11 der 12 Seams ab“ war nicht belegbar und wird durch Abschnitt 3 ersetzt.

## 1. Was die Doku heute sagt (und ob es stimmt)

| Aussage | Fundort in `main` | Code-Befund | Ergebnis |
| --- | --- | --- | --- |
| zwölf kanonische Module | `OCEAN-TRANSFER-PLAN.md` (Abschnitt „Konfigurierte Modulbindungen (2026-12-05)“), `ROADMAP.md` (Tabelle, „12 / 12 gebunden“) | `CANONICAL_MODULES` in `system/hub/_services/ocean_stack_bridge.py` hat 12 Einträge, `ocean_stack_status()` bindet 12 Loader | stimmt |
| `stack_role: "branded-partial-os-stack-of-ocean"` (Bindestriche) | `ROADMAP.md` | `ocean_stack_status()` liefert genau diese Schreibweise; `test_ocean_stack_status_all_modules_bound` prüft sie | stimmt |
| Marker `__ocean_deprecated__` / `__ocean_replacement__`, Warnung nur mit `BACH_WARN_DEPRECATED=1` | `OCEAN-TRANSFER-PLAN.md`, `DEPRICATED.md` | `deprecated_legacy_bach` setzt `__ocean_deprecated__`; Warnung nur bei `BACH_WARN_DEPRECATED == "1"` | stimmt |

Bewusst **nicht** angefasst: datierte Momentaufnahmen. `OCEAN-TRANSFER-PLAN.md` (Abschnitt „SOLL/IST-Abgleich … Stand
2026-11-02“, Meilenstein `v3.15.0-ocean-stack-m1`) und `DEPRICATED.md` (Tabelle „Gemessener Stand 2026-11-02“) nennen
dort „11 / 11“. Das war am jeweiligen Datum richtig (`agents-heart` kam danach hinzu) und ist als Verlauf kenntlich.
Wer die aktuelle Zahl braucht, liest sie aus `CANONICAL_MODULES`, nicht aus diesen Tabellen.

## 2. Umfang von `system/tests/test_ocean_stack_consumption.py`

Die Datei enthält **9 Testfunktionen**: `test_ocean_stack_status_all_modules_bound`,
`test_legacy_classes_marked_deprecated`, `test_bach_consumes_ocean_ram_distributor_and_watchdog`,
`test_bach_consumes_taskplan_lease_kernel`, `test_bach_consumes_configurable_review_worktree_and_escalation`,
`test_bach_multimodal_and_embodied_gui_endpoints`, `test_bach_consumes_agents_heart_assignment`,
`test_modularized_services_and_hot_wiring`, `test_llm_note_is_bound_without_shadowing_gui_package`.

`test_ocean_stack_status_all_modules_bound` belegt für **alle 12** Module nur, dass der Loader das Modul bindet
(`info["bound"] is True`) und dass die Modulmenge gleich `CANONICAL_MODULES` ist. Es ruft keine Fachfunktion auf.

## 3. Funktionale Abdeckung je kanonischem Modul

„Funktional“ heißt: eine Testfunktion ruft eine Fachfunktion des Moduls bzw. ihre BACH-Brücke auf und prüft das Ergebnis.

| Modul | Aufruf in `test_ocean_stack_consumption.py` | funktional |
| --- | --- | --- |
| `ocean-resources` | `evaluate_ocean_ram_admission(...)` (RAM-Zulassung, Watchdog) | ja |
| `task-master` | `execute_taskplan_lease` `take` → `renew` → `submit` | ja |
| `review-policy` | `evaluate_configurable_result_review(...)` | ja |
| `ellmos-worker` | `check_agent_worktree_policy(...)` | ja |
| `escalation-ladder` | `check_agent_escalation("worker", "store_submission", ...)` | ja |
| `persona-routing` | `validate_agent_persona_manifest(...)` | ja |
| `learning-loop` | `validate_skill_learning_candidate(...)` | ja |
| `agent-library` | `project_agent_library(...)` | ja |
| `capability-views` | `ocean_software_inventory(...)` | ja |
| `governance-bridge` | `ocean_governance_audit`, `ocean_task_assignees`, `ocean_task_result` | ja |
| `agents-heart` | `test_bach_consumes_agents_heart_assignment` (`evaluate_agents_heart_assignment`) | ja |
| `doc-keeper` | nur die aggregierte Bindung aus Abschnitt 2; `audit_repository_with_doc_keeper()` und `load_doc_keeper_module` kommen in keiner Testdatei unter `system/tests/` vor | **nein** |

Ergebnis: **11 von 12** Modulen haben einen funktionalen Aufruf im Consumer-Test, `doc-keeper` ist die einzige Lücke.
Die Namenssuche über `system/tests/` (Stand `887b1e70f11`) findet weder `doc_keeper` noch `audit_repository_with_doc_keeper`.

Delegation belegt (Quelltext): `evaluate_configurable_result_review` ruft `evaluate_ocean_configurable_review` (`task_result_service.py`), `check_agent_escalation` / `validate_agent_persona_manifest` / `check_agent_worktree_policy` (`system/core/agent_runtime.py`) importieren `check_authority_escalation`, `validate_module_persona_routing` und `check_worker_worktree_access` aus der Brücke; `validate_skill_learning_candidate`, `project_agent_library`, `ocean_software_inventory` und `ocean_governance_audit` laden `learning_loop`, `agent_library`, `capability_views` bzw. `governance_bridge` über ihre `load_*_module()`-Funktionen.

Hinweis zur Methode: Dieselben Modulnamen tauchen in anderen Testdateien auf (z. B. `test_persona_routing_2446.py`,
`test_agent_library*.py`, `test_agents_heart.py`, `test_ocean_resources_ram_distributor_2441.py`). Sie wurden hier nicht
mitgezählt, weil die Frage lautet, was der **Consumer-Test der Brücke** belegt.

## 4. Offener Punkt

Ein funktionaler Test für `audit_repository_with_doc_keeper()` (`ocean_stack_bridge.py`) fehlt. Erst damit trägt die
Aussage „12 / 12 Module funktional geprüft“; bis dahin ist „12 / 12 gebunden, 11 / 12 funktional im Consumer-Test“ die
belegbare Formulierung.

## 5. Kein Browser- und Betriebsnachweis

Der Bericht trifft nur Aussagen über Quelltext und Testdateien. Er ersetzt weder einen Testlauf noch eine Worker-,
Browser- oder Tray-Abnahme (siehe `scope_boundary` des Deploy-Preflights).
