# BACH ROADMAP - Strategische Vision

**Stand:** 2026-11-14 | **Version:** 4.4.7 (`v3.15.0-ocean-stack-m7`) | **Review:** 2026-11-14 (Tasks -58..-60: Lockfile Auto-Refresh & Checksum-Audit, Tray Gespeicherte Boards & Direkt-Run im Chat, Feed-Roundtrip Auto-Export -> Feed-Sync -> Auto-Update + Pull-Sync)

## SOLL/IST-Übersicht der Meilenstein-Linie (Stand 2026-11-02)

| Meilenstein / Bereich | SOLL (Zielbild) | IST (Verifizierter Stand 2026-11-02) |
|---|---|---|
| **Gemeinsame GUI (`ellmos-system-gui`)** | Einzige kanonische GUI (`v0.2.30`, 42 Seiten inkl. 4-Stufen-Onboarding `SET-02`) auf Windows & Mac Studio aktiv | Release `v0.2.30` (`1277f0afc6e5`, SHA-256 `f6f9d7c5...`, 42 Seiten) gebaut, veröffentlicht und in `kit_manifest.json` / `gui-consumer.v1.json` gepinnt |
| **Ocean-Stack-Consumer-Brücke (`ocean_stack_bridge.py`)** | Alle 12 kanonischen Kernmodule produktiv in `ocean_stack_status()` gebunden | **12 / 12 gebunden** (`ocean-resources`, `task-master`, `ellmos-worker`, `review-policy`, `escalation-ladder`, `persona-routing`, `learning-loop`, `agent-library`, `capability-views`, `governance-bridge`, `doc-keeper`, `agents-heart`) |
| **Neue Modul-Repos (`ocean-resources`, `agents-heart`)** | Eigenständige GitHub-Repos unter `ellmos-ai/*` + Katalog-Registrierung | **`ellmos-ai/ocean-resources` (`06aa475`)** & **`ellmos-ai/agents-heart` (`a4ec348`)** erstellt, gepusht, geklont und in `.MODULES/modules.catalog.json` registriert |
| **Desktop-Harness (`#2337`) & Store-Readiness (`#2497`)** | Gemeinsamer Desktop-Vertrag + 15/15 Store-Readiness-Checks grün | `desktop_harness_contract.py` in `open-ocean`, `ellmos-system-gui` & `bach`; `store_readiness.py` 15/15 grün |
| **Automatische API-/CLI-Referenz (`#2556`)** | Aus Code generierte HTTP-/CLI-Referenz mit CI-Drift-Test | `system/tools/generate_api_cli_reference.py`, `docs/api/*` und `test_api_cli_reference_drift.py` aktiv |

## Meilenstein 2026-10-31 / 2026-11-02: BACH als gebrandeter Teil-OS-Stack von Ocean (`v3.15.0-ocean-stack-m1`)

Mit dem GUI-Meilenstein `v3.15.0` (*„BACH fließt ins Meer – gemeinsame GUI“*, Pin `ellmos-system-gui 0.2.30` @ `1277f0afc6e5`) und dem Architektur-Meilenstein **`v3.15.0-ocean-stack-m1`** ist die in Abschnitt *„Aktueller Transformationsrahmen: OCEAN als Nachfolgerlinie“* beschriebene Konvergenz produktiv im Code verankert:

1. **Zentrale Ocean-Stack-Consumer-Brücke (`system/hub/_services/ocean_stack_bridge.py`):**
   - BACH konsumiert die herausgelösten und neuen Ocean-Module direkt als gebrandeter Teil-OS-Stack (`stack_role: "branded-partial-os-stack-of-ocean"`, Live-Status über `GET /api/ocean/stack-bindings`).
   - **11 aktive Modulbindungen zum Meilenstein:**
     1. `ocean-resources`: `RAMDistributor` & `WatchdogHysteresisPolicy` über `ocean_resources_adapter.evaluate_ocean_ram_admission()` (#2441 — löst das frühere Fackel-/Compute-Lock-Problem aus dem Programm *„Modell-Backend = das Herz von BACH“*).
     2. `task-master` (`taskplan`): `TaskLeaseManager` (`claim`, `heartbeat`, `release`, `sweep_expired`) über `taskplan_bridge.execute_taskplan_lease()` sowie gemeinsames CLI `bach.py task` / `ocean.py task` (#2096, #2124 — führt den *TASKPLAN-Cutover* fort; ATI-Datenbank wird stillgelegt).
     3. `ellmos-worker`: Multi-Repo-Arbeitsbaum- und Schreibschutzvertrag für alle Ocean-Modulrepos (`open-ocean/tools/worker_worktree_policy.py`, #2577).
     4. `review-policy`: Konfigurierbare Modellregeln (*„Default: jedes Modell in frischem Lauf“*) & Auto-Accept für Text-Ergebnisse ohne Code-Scope (`open-ocean/tools/task_result_review_policy.py`, #2210).
     5. `escalation-ladder`: 5-stufige Autoritäts- und Eskalationsleiter (`open-ocean/tools/escalation_ladder.py`, #1958).
     6. `persona-routing`: Rollen- und Wartungsmanifest-Prüfung `roles[]` & `maintenance[]` (`open-ocean/tools/persona_routing.py`, #2447, #2448).
     7. `learning-loop`: Skill-Gärtner-Pipeline (vormals Hermes) und Kandidatenvertrag (`open-ocean/tools/learning_loop.py` & `skill_keeper_service.py`, #1999–#2003, #2455).
     8. `agent-library`: Einheitliche Agenten-Bibliothek für Vorlagen, Prompt-Agenten und Systemprofile (`open-ocean/tools/agent_library.py`, #2478).
     9. `capability-views`: Kanonisches Software-Inventar `/api/capabilities/software` (`open-ocean/tools/capability_views.py`, #2075).
     10. `governance-bridge`: Governance-Audit, Task-Assignees und Task-Result-Projektion (`open-ocean/tools/governance_bridge.py`, #2094, #2097, #2098).
     11. `doc-keeper`: Dokumentations-Qualitätswächter (`doc_keeper`).
2. **Verbindlicher Deprecation-Mechanismus (`@deprecated_legacy_bach("<canonical-ocean-module>")`):**
   - Abgelöste BACH-interne Klassen (`OceanRamDistributor`, `BundledTaskPlanClient`) sind mit `@deprecated_legacy_bach(...)` dekoriert (`__ocean_deprecated__ = True`) und in [`DEPRICATED.md`](DEPRICATED.md) dokumentiert. Beim Aufruf wird `DeprecationWarning` nur mit `BACH_WARN_DEPRECATED=1` ausgelöst.
   - Die verbleibenden **54 `OCEAN-TRANSFER`-Tasks (`#1854`–`#1916`)** werden schrittweise nach demselben 3-Stufen-Muster (*Ocean-Seam aktivieren → BACH-Altcode `@deprecated_legacy_bach` → nach Paritätsabnahme entfernen*) umgesetzt.
3. **Aktualisierung älterer Roadmap-Stränge in diesem Dokument:**
   - **Programm „Modell-Backend = das Herz von BACH“ (unten ab Z. 860):** Die offenen Punkte vom 13.09.2026 sind entschieden und modular aufgeteilt: Besetzung/Autorisierung in `agents-heart` + `persona-routing`, Vorlagen in `agent-library`, Ressourcen/RAM-Distributor in `ocean-resources`, atomarer Task-Claim in SALT (`task_lease.py` / `taskplan.lease`) und Single-Writer-Schutz in Polarstern (`resource_lease.py`).
   - **Trithon / Muschelgrund / Polarstern:** Polarstern (`resource_lease.py`) und SALT-Taskleases laufen produktiv; Muschelgrund (`trithon/muschelgrund.py`) ist als idempotente, datenschutzgefilterte Fact/Lesson-Projektion abgeschlossener Receipts (`status == "done"`) nach USMC definiert; die Herauslösung von `trithon` in ein eigenes Ocean-Modul folgt für den Multi-Host-Verbundmodus.
   - **SentinelFleet-/Schwester-Repo-Übernahmen (unten ab Z. 2040):** Durch Nutzerentscheidung vom 25.10.2026 (MIT-Neulizenzierung durch Lukas Geiger) wandern die Fähigkeiten aus der isolierten Kopie `system/imported_capabilities/` in echte Ocean-Module (`content-guard` in `ellmos-development-system`, DNS-Pinning in `web-scraper`, Außenwirkungs-Raster in Governance).
   - **Quellenübergreifender Wissensindex (unten ab Z. 2019):** **ERLEDIGT durch `gardener`** (`ellmos-ai/GARDENER`, FTS5-Tabelle `everything` über Dual-DB `~/.gardener/gardener.db` + `~/.gardener/user.db`).

## Verbindliche Produkt- & Meilenstein-Roadmap (Nutzerentscheidung 2026-10-31)

### 1. Die Meilenstein-Linie & Nutzer-Reise: Vom Monolithen zu Ocean
1. **`BACH meets Ocean` (`v3.15.0`) — ERREICHT:** Gemeinsame GUI (`ellmos-system-gui`) für BACH und Ocean.
2. **`BACH flows into Ocean` (`v3.15.0-ocean-stack-m1` bis `v3.x`) — AKTIV:**
   - Schrittweise Weiter-Modularisierung und Modifikation von BACH zu Ocean: Modul für Modul über `ocean_stack_bridge.py` / Adapter anschließen, BACH-Altcode mit `@deprecated_legacy_bach` kennzeichnen und nach Parität abbauen.
   - **Nutzer-Einstieg & Betriebssystem-Installer (Windows `.exe` · macOS `.dmg`/`.pkg` · Linux `.AppImage`/`.deb` + App-Stores als Zusatzservice):**
     - Normale Nutzer, die nach Ocean oder BACH suchen, landen auf `open-ocean` oder `bach` und werden von der jeweiligen README direkt zum aktuellen **Installer für ihr Betriebssystem** geleitet (ergänzt um die jeweiligen App-Stores wie den Windows Store als Zusatzservice).
     - **Hermes-inspirierte 4-stufige Out-of-the-Box-Menüführung (von wichtig zu unwichtiger):**
       1. **Stufe 1 — Modelle, Subscriptions & API-Keys:** Lokale Modelle (Ollama) + Subscriptions & Cloud-APIs (Claude, Codex/OpenAI, Gemini, OpenRouter, Ollama Cloud, Kimi) verbinden.
       2. **Stufe 2 — Wichtige System-MCPs, Berechtigungs- & Autoritätseinstellungen:** `ellmos-filecommander` und `ellmos-controlcenter-mcp` (sowie `codecommander`/`homebase`) konfigurieren und Berechtigungs-/Autoritätsstufen (`write_scope`, Review-Modus, 5-stufige Eskalationsleiter) festlegen.
       3. **Stufe 3 — Connectoren:** Telegram, WhatsApp, Discord und E-Mail-Bridge einrichten.
       4. **Stufe 4 — Ausdehnung (`Rinnsal ↔ BACH ↔ Meer`), Plugins, weitere MCPs & Skills:** Optionale Plugins, Fach-MCPs, Skills und Bundles auswählen (jederzeit später einzeln nachinstallierbar oder deinstallierbar).
   - **Verbindliche SOLL/IST-Dokumentationsregel:** Jede Dokumentation führt explizit den **SOLL-Stand** (Zielbild) und den **IST-Stand** (aktuell verifizierter Stand) getrennt auf.
   - **Eintrittsweg bestimmt das Branding (`open-ocean` vs. `bach`):**
     - **Eintritt über `bach`:** Der Nutzer erhält das **BACH-Branding**, bei dem **ebenfalls Ocean im Vordergrund der GUI steht**, BACH aber als eine kuratierte Versions-/Ausprägungsform von Ocean dargestellt wird (*„BACH — eine Edition von Ocean“*).
     - **Eintritt über `open-ocean`:** Das BACH-Branding entfällt; es erscheint reines **Ocean-Branding**.
3. **`BACH becomes Ocean` / `BACH is Ocean` (`v4.0.0`) — ZIELBILD:** Sobald die Modularisierung abgeschlossen ist, bestehen BACH und Ocean vollständig aus denselben Ocean-Modulen.

### 2. Kanonische Definition der Ocean-Ausdehnungen und Berechtigungsstufen (2026-10-31)

Statt starrer Produkt-Forks trennt die Architektur sauber zwischen **individueller Ausdehnung** (was man installiert) und **Berechtigungs-/Zugangsstufe** (worauf der Installer Zugriff hat):

| Achse | Stufe / Begriff | Verbindliche Definition |
| :--- | :--- | :--- |
| **1. Individuelle Ausdehnung**<br/>*(Konfiguration durch An-/Abwählen von Modulen & Bundles)* | **Standard-Ocean / BACH (OS-Installer & Stores)** | Die öffentliche Standard-Ausdehnung mit GUI (`ellmos-system-gui` + Desktop-App via Windows `.exe`, macOS, Linux und Stores), die man sich direkt holen kann und die sofort lokale + nicht-lokale Modelle, Memory, Tasks und Alltags-Workflows beherrscht. |
| | **Rinnsal ↔ BACH ↔ Meer (Individuelles Ocean)** | Über `ellmos-installer` und die System-GUI lassen sich Module und Bundles bei der Installation und jederzeit nachträglich abwählen oder hinzunehmen — das eigene Ocean kann schlank wie ein **Rinnsal**, kuratiert wie ein **BACH** oder breit ausgebaut wie ein **Meer** sein. |
| **2. Berechtigungs- & Systemstufen**<br/>*(Zugangskonzept am Installer & Host)* | **`full-ocean`** *(Installer-Zugangsversprechen)* | An den **`ellmos-installer`** gebundenes Berechtigungskonzept: Der Installer erfüllt das Versprechen des Zugangs zum **vollen Ocean-Katalog, soweit der jeweilige Nutzer dazu berechtigt ist** (für normale Nutzer alle öffentlichen Module; für berechtigte Personen zusätzlich nicht-öffentliche/lizenzierte Fachmodule gemäß Systemkonfiguration/Grants). |
| | **`ocean-dev`** | Entwickler-, Diagnose- und Bau-Module (`system-explorer`, `system-auditor`, `system-gap-master`, `ellmos-tests`, `module-gate` u. a.), die durchaus öffentlich sein können, die ein normaler Endnutzer in der Standardversion aber nicht zwingend mitinstalliert. |
| | **`ocean-admin`** | Das vollständige Betreiber-/Maintainer-System von Lukas (mit **Mac Studio als 24/7-Leader**, `ASUS-GEI`, `WORKSTATION-LG`, `IDEAPAD-GEI`, allen unveröffentlichten privaten Fach- und Forschungsmodulen, `.SYNC` und voller Systemkonfiguration). |

## ARCHIV (veraltet) — Navigations-Index

> **Reiner Index-Anker, rein additiv (0 Bewegungsrisiko).** Verschiebt NIX — verweist
> nur auf die bestehenden, verteilten „Abgeschlossen"-Blöcke. Inhalte bleiben an ihren
> bisherigen Stellen. Aktuelle/Offene Visionen (z. B. MCP-Server 2026-06-03, Persona-System
> Phase 2) und der aktuellste Changelog-Eintrag (4.3.64, 2026-09-10) sind **nicht** als
> veraltet gekennzeichnet und bleiben aktiv.
>
> Status-Quelle: Task #1215 (Option A') / Folgeaufgabe #1216.

| Block (veraltet / abgeschlossen) | Abschnitt (bleibt in-place) |
|---|---|
| Weitere abgeschlossene Blöcke | [→ ## Weitere abgeschlossene Bloecke (ehemals Prio 1-3)](#weitere-abgeschlossene-bloecke-ehemals-prio-1-3) |
| Abgeschlossene Phasen | [→ ## Abgeschlossene Phasen (BACH-internes Entwicklungsprotokoll)](#abgeschlossene-phasen-bach-internes-entwicklungsprotokoll) |
| Abgeschlossene Meilensteine | [→ ## Abgeschlossene Meilensteine](#abgeschlossene-meilensteine) |
| Changelog (komprimiert) | [→ ## Changelog (komprimiert)](#changelog-komprimiert) *(ältere Historie; aktuellste 4.3.64 bleibt aktiv)* |

## Review 2026-11-14 (Abend-Lauf: BACH TASKS UND DEV - Gemini 4 Hydrogen)

Abgeschlossene Tasks (`Task #-61`, `Task #-62`, `Task #-63`):

- **Task #-61 (GUI & PromptBoard: Board-Runner Sequenz-/Batch-Ausführung & Live-Tray-Refresh):** `GET /api/prompt-library/boards/{board_ref}` (`system/gui/server.py`), Button `▶ Board starten` in `prompt-library.html`, Sequenz-/Batch-Runner-Banner (`#chat-board-runner` mit Pause/Weiter/Nächster/Abbrechen + entferntem doppelten `loadLibraryDraft()`-Aufruf) in `chat.html`, sowie `▶💬 Gesamtes Board im Web-Chat starten` und DB-/Datei-Signatur-basierter Live-Tray-Refresh (`_prompt_db_signature()`, `_check_prompt_boards_refresh()`) in `chat_tray.py`.
- **Task #-62 (Einheitliche Self-Update-Orchestrierung `bach update stack`):** `ModulesHandler.run_stack_update()` (`system/hub/modules.py`), `bach update stack` / `bach modules stack-update` (`system/hub/update.py`, `system/hub/modules.py`) sowie `POST /api/modules/stack-update` (`system/gui/server.py`) für durchgängige Verkettung von Feeds-Sync, Modul-Auto-Update, `ocean_stack_bridge`-Hot-Wiring und striktem Drift-/Dependency-Check.
- **Task #-63 (Legacy-Kandidaten-Audit & Standalone-Export `permissions, config, backup, connector`):** `ModulesHandler.audit_legacy_candidates()` (`bach modules audit-legacy [--json]`) sowie Export und Hot-Wiring von 4 neuen self-contained Modulen unter `.MODULES/{permissions,config,backup,connector}` (inkl. `manifest.json`, `tests/` und `ocean_stack_bridge.py`-Bindung) mit aktualisiertem `.MODULES/modules.lock.json`. Stand: **34 / 34 Standalone-Module (100,0 %)**, **0 Drift**.
- **Neue Folge-Aufgaben angelegt:** `Task #-64` (Board-Runner Session-Historie & Stop-on-Error Option), `Task #-65` (Legacy-Handler direkte Delegation an Standalone-Module `permissions, config, backup, connector`), `Task #-66` (Manifest-Feed Checksum-Verifikation & Minimal Core-Installer-E2E).

## Review 2026-11-14 (Mittags-Lauf: BACH TASKS UND DEV - Gemini 4 Hydrogen)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **Modularer Core: Lockfile Auto-Refresh & Checksum-Audit fuer `.MODULES/prompt` (Task #-58, Erledigt):**
  - `ModulesHandler.refresh_lockfile()` in `system/hub/modules.py` ergänzt: auditiert vor Lockfile-Regenerierung Manifest, Syntax und Modultests aller gedrifteten Module (fail-closed bei Testfehlern).
  - CLI `bach modules bootstrap --refresh-lockfile` sowie strikter CI-Drift-Gate `bach modules drift --strict` implementiert (`EXIT 1` bei aktivem Drift/fehlenden Dependencies).
  - Live-Audit für `.MODULES/prompt` (`3/3` Tests grün) durchgeführt und `.MODULES/modules.lock.json` aktualisiert: `bach modules drift --strict` bestätigt **30/30 intakt | 0 Checksum-Drift** (`EXIT 0`).

- **Tray & PromptBoard: Gespeicherte `prompt_boards` im System Tray Submenu (Task #-59, Erledigt):**
  - `BACHTray._load_db_prompt_boards()` in `system/hub/_services/chat/chat_tray.py` implementiert (lädt `prompt_boards` + `prompt_board_items` read-only aus `BACH_DB`).
  - Menüstruktur um `📋 Gespeicherte Boards (<N>)` im `PromptBoard`-Submenu sowie vereinheitlichten `_build_prompt_action_items()`-Builder inkl. `▶💬 Im Web-Chat ausführen` (`_make_prompt_run_in_chat_action` mit `?prompt=...&autorun=1`) erweitert; `system/gui/templates/chat.html` (`loadLibraryDraft()`) wertet Query-Drafts inkl. sauberem `history.replaceState` aus.
  - `promptboard_smoke_snapshot()` erweitert um `prompt_boards_count`, `prompt_boards` und `prompt_board_submenu_ready: true`.

- **Modularer Core: Feed-Roundtrip (`Auto-Export -> Feed-Sync -> Auto-Update`) & Pull-Sync (Task #-60, Erledigt):**
  - Einheitliche `file://`-URI- und Verzeichnisauflösung (`_resolve_local_source_path`) in `sync_feeds()` und `_install_module()`, sodass lokale/geteilte Feeds ohne Umwege synchronisierbar sind.
  - Ungepinnte Upgrades in `_auto_update_cycle()` / `_update_modules()` lassen `modules.lock.json` bei regulären Updates durchlässig (Pins in `.version_pins.json` und Quarantäne bleiben strikt blockierend; `--respect-lock` optional verfügbar) und aktualisieren das Lockfile nach erfolgreichem Upgrade automatisch.
  - Kontrollierter Sibling Pull-Sync in `sync_repos(..., pull_newer=True)` / CLI `bach modules auto-export|sync-repos --pull-newer` für `import_newer_from_repo` (inkl. Pin-/Quarantäne-Prüfung, Backup/Smoke-Test/Auto-Rollback und Feed-/Lockfile-Aktualisierung).

- **Verifikation:** 147/147 Tests (`test_modular_core_telemetry_and_sync.py`, `test_modules_handler.py`, `test_modular_core_ci_and_bootstrap.py`, `test_modules_feed_and_auto_heal.py`, `test_connectors_and_tray.py`), 30/30 Standalone-Module (67 Modultests in `bach modules test`), `bach modules drift --strict` (EXIT 0) und `chat_tray.py --smoke-promptboard` erfolgreich.
- **Neue Folge-Aufgaben angelegt:** `Task #-61` (Board-Runner Sequenz-/Batch-Ausführung & Live-Tray-Refresh), `Task #-62` (Einheitliche `bach update stack` Self-Update-Orchestrierung), `Task #-63` (Legacy-Kandidaten-Audit `permissions/config/backup/connector`).

## Review 2026-11-07 (Mittags-Lauf: BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **Modularer Core: Export Dienstgruppe (skills, tools, agents) als autarke Standalone-Module (Task #-40, Erledigt):**
  - 3 autarke Standalone-Module in `.MODULES/` erstellt und validiert:
    - `skills` (`.MODULES/skills/`): Eigenständiger Skill-Katalog, Frontmatter-Parser für `SKILL.md`, Tag- und Kategoriensuche sowie dynamische Directory-Discovery.
    - `tools` (`.MODULES/tools/`): Tool-Registry, Parameter-Schema-Validierung, Berechtigungsprüfung vor Ausführung (`permissions_required`) und detaillierter Audit-Log.
    - `agents` (`.MODULES/agents/`): Agenten- und Experten-Registry, Rollen-Taxonomie, Modell-Tiering (`thinker_reviewer`, `worker`, `light_worker`) und intelligentes Keyword/Kategorie-Task-Routing.
  - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_skills_module()`, `load_tools_module()`, `load_agents_module()` angebunden und registriert.
  - Standalone-Zähler in `ocean_modularized_services_status()` auf **30/30 gebundene Module** erweitert (**100.0% autarker Standalone-Betrieb**).
  - 9/9 Modultests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - Task #-40 als erledigt gebucht.

- **GUI & Tray: PromptBoard Quick-Insert & Favoriten-Synchronisation (Task #-41, Erledigt):**
  - Cross-Platform `_simulate_paste()` in `system/hub/_services/chat/chat_tray.py` implementiert (Windows SendInput/keybd_event, macOS osascript, Linux xdotool).
  - Quick-Insert Handler `_make_prompt_quick_insert_action(text)`: Überträgt Text in die Zwischenablage und fügt ihn nach kurzer Fokusübergabe (120ms) direkt in das aktive Zielfenster ein.
  - Tray-Menü: Direkte Aktion `⚡ Direkt einfügen` sowohl für alle Favoriten-Prompts als auch innerhalb aller PromptBoard-Kategorien eingebunden.
  - Neue Menü-Aktion `⭐ Favoriten synchronisieren`: Führt Zwei-Wege-Sync zwischen PromptBoard `library.json` und BACH `prompt_templates` aus und aktualisiert die Favoriten-Vorschau.
  - Smoke-Test `--smoke-promptboard` mit `quick_insert_supported: true` validiert.
  - Task #-41 als erledigt gebucht.

- **Modularer Core: Auto-Update Background-Runner (Task #-42, Erledigt):**
  - Neuer CLI-Befehl `bach modules auto-update [--apply] [--dry-run]` in `system/hub/modules.py`.
  - Programmatischer Runner `run_modules_auto_update_runner()` für autonome Hintergrundzyklen via Scheduler/Daemon.
  - Vollständige Testabdeckung (9/9 Tests in `test_modules_handler.py`).
  - Task #-42 als erledigt gebucht.

- **Neue Folge-Aufgaben angelegt:**
  - `Task #-43`: Modularer Core: Paket-Generator & Self-Contained Bundler (`bach modules pack <name> --bundle-deps` zur automatischen Bündelung von Vendor-Dependencies in Standalone-Modulen) (P3, infrastructure)
  - `Task #-44`: GUI Prompt-Editor & Direktausführung: Integration des Prompt-Generators und Direktsenden mit Stream-Vorschau im Web-Chat (`/chat` & `/prompt-library`) (P3, gui)
  - `Task #-45`: Modularer Core & Auto-Update: Daemon Scheduler Integration des Auto-Update-Runners (`system/daemon/service.py`) (P3, core)

## Review 2026-11-07 (Früh-Lauf: BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **Modularer Core: Export Dienstgruppe (plugins, hooks, memory) als autarke Standalone-Module (Task #-39, Erledigt):**
  - 3 autarke Standalone-Module in `.MODULES/` erstellt und validiert:
    - `plugins` (`.MODULES/plugins/`): Eigenständige Plugin-Registry, Manifest-Inspektion (`plugin.json`), Lifecycle (load, unload, enable, disable), Trust-Level-Management (`untrusted`, `standard`, `trusted`, `core`) und Capability-Auditing.
    - `hooks` (`.MODULES/hooks/`): Priorisiertes Event-Hook- und Dispatcher-Framework, Once-Listener mit Auto-Cleanup, fehlertolerante Callback-Ausführung mit Signatur-Erkennung und Ausführungs-Auditlog.
    - `memory` (`.MODULES/memory/`): Episodisches & Working Memory, Facts-Speicher mit Konfidenzen, Sessions-Protokoll mit Zeitmessung, TTL-Decay-Bereinigung (`cleanup_expired`), Keyword-Suche sowie Daten-Export/Import.
  - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_plugins_module()`, `load_hooks_module()`, `load_memory_module()` angebunden und registriert.
  - Standalone-Zähler in `ocean_modularized_services_status()` auf **27/27 gebundene Module** erweitert (**100.0% autarker Standalone-Betrieb**).
  - 9/9 Modultests in `.MODULES/*/tests/` und `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - Task #-39 als erledigt gebucht.

- **Modularer Core & Tray/GUI: Automatischer Update-Check & Live-Indikator (Task #-38, Erledigt):**
  - Caching & Update-Check Engine in `system/hub/modules.py`:
    - `check_for_updates(cache_ttl_sec=60)`: Automatischer Quellpfad-Scan mit SemVer-Vergleich und Timestamp-Caching gegen Disk-Thrashing.
    - Neue CLI-Operation `bach modules check-updates` implementiert.
  - Web-GUI (`system/gui/server.py` & `system/gui/templates/index.html`):
    - Neuer Endpunkt `GET /api/modules/update-check` hinzugefügt und in `AUTH_EXEMPT_PREFIXES` eingetragen.
    - Dashboard: Neuer Live-Badge `#modules-update-badge` mit animiertem Puls und dynamischer Erkennung verfügbarer Updates bei Seitenaufruf und Polling.
  - Tray-App (`system/hub/_services/chat/chat_tray.py`):
    - Periodische Hintergrundprüfung auf Modul-Updates (`_check_module_updates`) in der Refresh-Schleife.
    - Benachrichtigung (System-Toast) bei neu erkannten Modul-Updates.
    - Menü-Erweiterung: Dynamischer Menüeintrag `⚡ Modul-Updates (X verfügbar)` mit 1-Click Aktualisierung (`_trigger_modules_update_action`).
    - Neuer CLI-Schalter `--smoke-modules` für Headless-Validierung integriert.
    - PromptBoard Start-Resilienz erweitert: `_open_promptboard` unterstützt nun auch Python-Skripte (`src/promptboard.py`) als Startziel neben `.exe`/`.bat`/`.msix`.
  - Testabdeckung: 8/8 Tests in `system/tests/test_modules_handler.py` grün.
  - Task #-38 als erledigt gebucht.

- **Neue Folge-Aufgaben angelegt:**
  - `Task #-40`: Modularer Core: Export Dienstgruppe (skills, tools, agents) als autarke Standalone-Module (P3, infrastructure)
  - `Task #-41`: GUI & Tray: PromptBoard Quick-Insert & Favoriten-Synchronisation (Direktes Einfügen von Prompts in aktive Eingabefelder aus der Tray) (P3, gui)
  - `Task #-42`: Modularer Core: Auto-Update Background-Runner (bach update modules scheduler zur automatisierten Hintergrundaktualisierung) (P3, core)

## Review 2026-11-05 (Mittags-Lauf: BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **Modularer Core: Export Dienstgruppe (session, cache, scheduler) als Standalone-Module (Task #-36, Erledigt):**
  - 3 autarke Standalone-Module in `.MODULES/` erstellt und validiert:
    - `session` (`.MODULES/session/`): Eigenständiges Session-Lifecycle-Management, Dauer-Berechnung und Coaching-Nudges für Zwischen-Task-Prüfungen (`between_task_check`).
    - `cache` (`.MODULES/cache/`): Multi-Tier Key-Value Store mit TTL-Ablauf, Namespace-Isolation (`cache.namespace("...")`), `@cached` Funktionsdekorator mit Hash-Keys, Hit/Miss/Eviction-Telemetrie und JSON-Persistenz.
    - `scheduler` (`.MODULES/scheduler/`): Standalone periodische Job-Scheduling-Engine mit Intervallsteuerung, Error-Containment, Quittungs-Historie und Einzellauf-Erzwingung (`run_job`).
  - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_session_module()`, `load_cache_module()`, `load_scheduler_module()` angebunden.
  - Standalone-Zähler in `ocean_modularized_services_status()` auf 24/24 gebundene Module erweitert (100.0% autarker Standalone-Betrieb).
  - 10/10 Modultests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - Task #-36 erledigt gemeldet.

- **Modularer Core & Update-Zentrale: CLI/API Modul-Paketmanager (Task #-37, Erledigt):**
  - Neuer CLI/API Handler `ModulesHandler` (`system/hub/modules.py`):
    - CLI-Operationen: `bach modules list`, `bach modules status`, `bach modules check [name]`, `bach modules install <path|zip>`, `bach modules update [--dry-run]`, `bach modules export <name>`, `bach modules wire`, `bach modules help`.
    - SemVer-basierter Update-Scan gegen lokale Quellen und Checkouts.
  - Integration in `system/hub/update.py`: `bach update modules [--dry-run]` triggert automatisch den Modul-Update-Scan.
  - Web-GUI (`system/gui/server.py` & `system/gui/templates/index.html`):
    - Neue API-Endpunkte: `GET /api/modules/list`, `POST /api/modules/update`, `POST /api/modules/wire`.
    - Dashboard-Erweiterung: Neuer Button `📦 Auf Updates prüfen` mit Live-Feedback.
  - Testabdeckung: 7/7 Tests in `system/tests/test_modules_handler.py` erfolgreich durchgeführt.
  - Task #-37 erledigt gemeldet.

- **Neue Folge-Aufgaben angelegt:**
  - `Task #-38`: Modularer Core: Automatischer Update-Check & Notification in Tray und GUI (Live-Indikator bei verfuegbaren Modul-Updates) (P3, gui)
  - `Task #-39`: Modularer Core: Export Dienstgruppe (plugins, hooks, memory) als autarke Standalone-Module (P3, infrastructure)

## Review 2026-11-05 (Früh-Lauf: BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **GUI & Web-Chat: Direkte Prompt-Ausführung (Prompt-Runner) mit Persona-Binding (Task #-35, Erledigt):**
  - `prompt-chat-draft.js` erweitert: Unterstützung von Metadaten (`autorun`, `agent_id`, `slot_id`, `persona`) in `store()` und `consume()` bei Wahrung der String-Rückwärtskompatibilität und maximaler Längenbeschränkung.
  - Web-GUI (`prompt-library.html` & `index.html`): Neue Prompt-Runner-Aktionen `🚀 Direkt ausführen` für aufgelöste und rohe Templates sowie im Dashboard-Schnell-Prompt mit Persona-/Ziel-Selektor (`#pl-chat-target`).
  - Chat-GUI (`chat.html`): Automatische Übergabe von `draftAgentId` an den Chat-Turn (`/api/chat-control/chat`) und automatisierte Ausführung via `pendingPromptAutorun` nach erfolgreicher Bereitschaftsprüfung.
  - 17/17 Tests in `test_prompt_chat_draft.py` erfolgreich durchgeführt.
  - Task #-35 erledigt gemeldet.

- **Modularer Core: Export Dienstgruppe (inbox, email_bridge, notify) als Standalone-Module (Task #-34, Erledigt):**
  - 3 autarke Standalone-Module in `.MODULES/` erstellt und validiert:
    - `inbox` (`.MODULES/inbox/`): Sicheres Datei-Scanning, Ausschlussfilter für Locks/temporäre Dateien und atomare Aufnahme.
    - `email_bridge` (`.MODULES/email_bridge/`): Zwei-Phasen-Entwurfssicherheit (Draft-First), E-Mail-Adressvalidierung und Outbox-Statusverwaltung.
    - `notify` (`.MODULES/notify/`): Multi-Channel Benachrichtigungsrouter (Desktop, Console, Queue, Webhook) mit Tag-Präfixen und persistenter Warteschlange.
  - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_inbox_module()`, `load_email_bridge_module()`, `load_notify_module()` angebunden.
  - Standalone-Zähler in `ocean_modularized_services_status()` auf 21/21 gebundene Module erweitert (100% autarker Betrieb).
  - 16/16 Tests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - Task #-34 erledigt gemeldet.

- **Neue Folge-Aufgaben angelegt:**
  - `Task #-36`: Modularer Core: Export Dienstgruppe (session, cache, scheduler) als autarke Standalone-Module (P3, infrastructure)
  - `Task #-37`: Modularer Core & Update-Zentrale: CLI/API Modul-Paketmanager (bach modules update/install) (P3, core)

## Review 2026-11-04 (Abend-Lauf: BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **GUI & Tray: PromptBoard Two-Way-Sync (Task #-33, Erledigt):**
  - Neuer Zwei-Wege-Sync `sync_promptboard()` in `system/hub/prompt.py` und CLI-Befehl `bach prompt sync-promptboard [library.json] [--category CAT] [--dry-run]` implementiert: vollständige bidirektionale Synchronisation zwischen BACH SQLite-Datenbank (`prompt_templates`, `prompt_versions`) und externer PromptBoard `library.json`, inklusive automatischer Versionsarchivierung bei Aktualisierungen, Tag-Reconciliation und atomarem Schreibschutz.
  - Web-GUI (`system/gui/server.py` & `system/gui/templates/prompt-library.html`): API-Endpunkte `GET /api/prompt-library/sync-promptboard/preview` und `POST /api/prompt-library/sync-promptboard` mit neuem 1-Click Button `🔄 Zwei-Wege-Sync` und Status-Feedback.
  - Tray-App (`system/hub/_services/chat/chat_tray.py`): Neuer Menüeintrag `🔄 PromptBoard Zwei-Wege-Sync` mit nativer Systembenachrichtigung.
  - 36/36 Tests in `test_promptboard_import.py` und Tray-Integrationstests in `test_connectors_and_tray.py` erfolgreich durchgeführt.
  - Task #-33 erledigt gemeldet.

- **Modularer Core: Export Dienstgruppe (prompt, message_delivery, conversation_store) als Standalone-Module (Task #-32, Erledigt):**
  - 3 autarke Standalone-Module in `.MODULES/` erstellt und validiert:
    - `prompt` (`.MODULES/prompt/`): Template-Verwaltung, Tag-Formatierung, Versionierung und PromptBoard-Sync.
    - `message_delivery` (`.MODULES/message_delivery/`): Nachrichtensystem mit Routing für Inbox/Outbox/Archiv und Partner-Presence/Ack.
    - `conversation_store` (`.MODULES/conversation_store/`): Transkript-Speicherung in `session_snapshots` mit gehashten Session-IDs (`chat-runtime:v1:<sha256>`), Rollen-Gatekeeper und `max_messages`/`max_content_chars`-Begrenzung.
  - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_prompt_module()`, `load_message_delivery_module()`, `load_conversation_store_module()` angebunden.
  - Standalone-Zähler in `ocean_modularized_services_status()` auf 18/18 gebundene Module erweitert (100% autarker Betrieb).
  - 7/7 Tests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - Task #-32 erledigt gemeldet.

- **Neue Folge-Aufgaben angelegt:**
  - `Task #-34`: Modularer Core: Export Dienstgruppe (inbox, email_bridge, notify) als autarke Standalone-Module (P3, infrastructure)
  - `Task #-35`: GUI & Web-Chat: Direkte Prompt-Ausführung (Prompt-Runner) mit Modell- und Persona-Vorauswahl (P3, gui)

## Review 2026-11-04 (Mittags-Lauf: BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **Modularer Core: Export Dienstgruppe (telemetry, limits, worker_policy) als Standalone-Module (Task #-30, Erledigt):**
  - Autarke Standalone-Module für `telemetry` (Low-Cardinality Counter Engine & SQLite/In-Memory Adapter), `limits` (Laufzeit-Limits & Timeout-Registry) und `worker_policy` (Fail-Soft Worker Review & Execution Policy) via `bach skills export-module` exportiert und validiert.
  - Synchronisation nach `.MODULES/` via `bach update modules --sync` und Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py` (`load_telemetry_module()`, `load_limits_module()`, `load_worker_policy_module()`).
  - `system/hub/telemetry.py` und `system/hub/worker_policy.py` delegieren nahtlos an die Standalone-Loader.
  - `ocean_modularized_services_status()` auf 15/15 gebundene Standalone-Module erweitert (100% Standalone-Betrieb).
  - 8/8 Tests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - Task #-30 erledigt gemeldet.

- **GUI & Tray: Modul-Installations- & Update-Zentrale in GUI einbinden (Task #-31, Erledigt):**
  - Web-GUI (`system/gui/templates/index.html`): Neue interaktive Dashboard-Card „📦 Standalone-Module & Update-Zentrale“ integriert (Live-Badge `15/15 aktiv (Standalone)`, 15-Modul-Statusgrid mit Echtzeit-Indikatoren, 1-Click `🔄 Jetzt synchronisieren (Live-Sync)` via `POST /api/modules/sync` mit dynamischem Reload).
  - Tray-App (`chat_tray.py`): Dynamische Zählung aktiver Standalone-Module (`📦 Standalone-Module (15/15 aktiv)`) im Kontextmenü und bei Status-Benachrichtigungen.
  - 124/124 Tests in `test_connectors_and_tray.py` und `test_ocean_stack_consumption.py` vollständig grün.
  - Task #-31 erledigt gemeldet.

- **Neue Folge-Aufgaben angelegt:**
  - `Task #-32`: Modularer Core: Export & Entflechtung der nächsten Dienstgruppe (prompt, message_delivery, conversation_store) mit Standalone-Validierung (P3, infrastructure)
  - `Task #-33`: GUI & Tray: PromptBoard Two-Way-Sync (direktes Bearbeiten und bidirektionales Synchronisieren von Prompts zwischen BACH Web-GUI, Tray und externer library.json) (P3, gui)

## Review 2026-11-03 (BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **Modularer Core: Export Dienstgruppe (token_budget, rate_limit_policy, audit_logger) als Standalone-Module (Task #-28, Erledigt):**
  - Autarke Standalone-Module für `token_budget` (Token-Quota, Burn-Rate-Status & Soft-Gate), `rate_limit_policy` (429 Cooldowns, Retry-After Header Parser & Exponential Backoff) und `audit_logger` (Strukturierte Audit-Events & Fail-Soft System-Health Audit) via `bach skills export-module` exportiert und validiert.
  - Synchronisation nach `.MODULES/` via `bach update modules --sync` und Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py` (`load_token_budget_module()`, `load_rate_limit_policy_module()`, `load_audit_logger_module()`).
  - `ocean_modularized_services_status()` auf 12/12 gebundene Standalone-Module erweitert (100% Standalone-Betrieb).
  - Relative-Import-Fix in `session_checkpoint_adapter.py` zur nahtlosen autarken Ausführung.
  - 8/8 Tests in `test_ocean_stack_consumption.py`, 30/30 in `test_skills_handler.py` und 61/61 in `test_update_handler.py` bestanden (100% grün).
  - Task #-28 erledigt gemeldet.

- **GUI & Tray: Auto-Update Check & Status-Indikator für Standalone-Module im Dashboard und Tray (Task #-29, Erledigt):**
  - Neuer API-Endpunkt `GET /api/modules/status` (exponiert Standalone-Count 12, Gesamtübersicht, verbleibende Monolithen und Auto-Update-Bereitschaft) und `POST /api/modules/sync` in `system/gui/server.py` implementiert; `GET /api/status` um `modular_services` erweitert; Pfade in `EXEMPT_API_PATHS` registriert.
  - Tray-App (`chat_tray.py`): Neuer Menüeintrag `📦 Standalone-Module (12/12 aktiv)` mit Submenü (Status-Indikatoren aller 12 Module, 1-Click `🔄 Modul-Sync ausführen`, Smoke-Snapshot-Verdrahtung).
  - 116/116 Tests in `test_connectors_and_tray.py` vollständig grün.
  - Task #-29 erledigt gemeldet.

- **Neue Folge-Aufgaben angelegt:**
  - `Task #-30`: Modularer Core: Export & Entflechtung der nächsten Dienstgruppe (telemetry, limits, worker_policy) mit Standalone-Validierung (P3, infrastructure)
  - `Task #-31`: GUI & Tray: Modul-Installations- & Update-Zentrale in GUI einbinden (Live-Sync Button für Standalone-Module) (P3, gui)

## Review 2026-11-02 (BACH TASKS UND DEV - Gemini 3.8 Flash)

Automatisierter Lauf (BACH TASKS UND DEV). Befund, erledigte Roadmap-Ziele und Status:

- **PromptBoard- & Tray-App-Integration (Task #-6, Erledigt):**
  - Tray-Menü (`chat_tray.py`) um direkten Web-Zugang ("Prompt-Bibliothek (Web) öffnen") und für jeden Prompt um "💬 Im Chat öffnen" (Prompt in Zwischenablage + Web-Chat `/chat` als Entwurf) erweitert.
  - Auf Windows `.exe`-Starts via `os.startfile` entkoppelt und robust gemacht.
  - 114 Tray- und Connector-Tests in `test_connectors_and_tray.py` vollständig grün.
  - Task #-6 erledigt gemeldet.

- **Modularisierung: Self-contained Modul- & Skill-Export und Re-Import (Task #-5, Erledigt):**
  - `skills export` (`hub/skills.py`) um ungepackte self-contained Verzeichnisstruktur (`export_path / "skill"`) mit `manifest.json` (`selfcontained: true`, `consumers: [BACH, Ocean, Standalone]`) und Tools/Workflows erweitert.
  - `skills install` um direkte Installation aus entpackten Verzeichnissen und nahtloses Ersetzen/Upgraden von Legacy-Single-File-Skills mit automatischem Backup in `exports/_backups/` erweitert.
  - 20 Skills-Tests in `test_skills_handler.py` vollständig grün.
  - Task #-5 erledigt gemeldet.

- **Update-Engine: `bach update` für regelmäßige Modul- und Skill-Synchronisation (Task #-7, Erledigt):**
  - `bach update skills [--apply]`: Versionsvergleich mit kanonischen Quellen aus `data/skill_sources.json`, automatisches Backup und In-Place-Update.
  - `bach update modules`: Inventarisierung und Statusanzeige aller geteilten Module unter `.MODULES/.CONTROL/`.
  - `bach update all`: Führt Core-Git-Check, Skills-Sync und Modul-Status gebündelt aus.
  - 55 Update-Tests in `test_update_handler.py` vollständig grün.
  - Task #-7 erledigt gemeldet.

- **PromptBoard GUI Vorschau & Tag-Filtering (Task #-9, Erledigt):**
  - GET-Endpoint `/api/prompt-library/import-promptboard/preview` für Dry-Run-Vorschau ohne Schreibzugriff hinzugefügt.
  - "PromptBoard-Vorschau"-Button sowie interaktive Tag- und Kategorie-Pills (mit Klick-Filterung) in `prompt-library.html` integriert.
  - 8/8 Tests in `test_prompt_chat_draft.py` vollständig grün.
  - Task #-9 erledigt gemeldet.

- **Multi-Device / Multi-Agent Skill-Synchronisation (Task #-10, Erledigt):**
  - `bach update skills` um `--sync-copies` (sowie automatische Spiegelung bei `--apply`) für `~/.claude/skills` und `~/.codex/skills` erweitert.
  - Automatische Spiegelung von `SKILL.md` an registrierte Kopien in `data/skill_sources.json` implementiert und verifiziert.
  - 56/56 Tests in `test_update_handler.py` vollständig grün.
  - Task #-10 erledigt gemeldet.

- **Lokales Ocean-Resources Repository gebunden:**
  - `https://github.com/ellmos-ai/ocean-resources.git` geklont unter `C:\_Local_DEV\repos\ocean-resources`.

- **PromptBoard GUI Drag & Drop JSON-Import (Task #-12, Erledigt):**
  - Prompt-Bibliothek (`system/gui/templates/prompt-library.html`) um Drag & Drop-Dateiupload und Datei-Auswahl (`.json`) erweitert.
  - Endpoints `POST /api/prompt-library/import-json/preview` und `POST /api/prompt-library/import-json` in `server.py` implementiert.
  - `PromptHandler.import_promptboard` (`system/hub/prompt.py`) erweitert, um sowohl Dateipfade als auch direkte JSON-Payloads/Listen atomar und duplikatsicher zu importieren.
  - 41 Tests in `test_promptboard_import.py` und `test_prompt_chat_draft.py` vollständig grün.
  - Task #-12 erledigt gemeldet.

- **Modul-Installations- & Synchronisations-Pipeline in `bach update` (Task #-11, Erledigt):**
  - `bach update modules` (`system/hub/update.py`) um `--sync`, `--install`, `--apply` und gezielte Modulfilterung (`ocean-resources`, `agents-heart`, etc.) erweitert.
  - Automatisches Klonen fehlender Standalone-Repositories aus GitHub / `source_of_truth` sowie robuster `.CONTROL`-Abgleich ohne `.git`- oder Cache-Kollisionen implementiert.
  - Standalone-Repos `agents-heart`, `anonymizer`, `condition-gates`, `doc-keeper`, `ellmos-system-gui`, `foerderplaner`, `law-checker`, `worksheet-generator` etc. erfolgreich synchronisiert.
  - 58 Tests in `test_update_handler.py` vollständig grün.
  - Task #-11 erledigt gemeldet.

- **Ocean-Stack Bridge: `agents-heart` als 12. kanonisches Modul gebunden (Task #-8, Erledigt):**
  - `agents-heart` (`src/agents_heart/__init__.py`) als 12. Seam in `system/hub/_services/ocean_stack_bridge.py` (`CANONICAL_MODULES`) verankert.
  - `load_agents_heart_module()` und `evaluate_agents_heart_assignment()` implementiert; Rollenvertrag und Besetzungsnachweis angebunden.
  - Hardware- und GUI-Capability-Extensions (`ellmos-sensation`, `ellmos-homecontrol`, `ellmos-robotics`) geklont und synchronisiert.
  - Alle 12 kanonischen Kernmodule in `ocean_stack_status()` aktiv gebunden (`bound: true`); 7/7 Tests in `test_ocean_stack_consumption.py` vollständig grün.
  - Task #-8 erledigt gemeldet.

- **Roadmap-Fortschritt & Erledigte Aufgaben (Tasks -13, -14, -15):**
  - **Prompt-Editor Variablen-Ersetzung & Live-Vorschau (Task #-13, Erledigt):**
    - Interaktives Template-Variablen-Panel (`#pl-variables-panel`) in `system/gui/templates/prompt-library.html` integriert.
    - Automatische Regex-Erkennung von `{variable}` und `{{variable}}`, dynamische Eingabefelder mit Live-Vorschau (`#pl-preview-box`) und Echtzeit-Ersetzung.
    - Übergabe aufgelöster Prompts via `BachChatDraft.store(...)` an `/chat`. 11/11 Tests in `test_prompt_chat_draft.py` grün.
  - **Modularisierung: Core-Entflechtung & Installer-Modulpaket-Resolution (Task #-14, Erledigt):**
    - Ausbaustufen-Auflösung in `system/hub/update.py` implementiert: `bach update modules --tier=rinnsal|bach|meer` (bzw. `--bundle=...`).
    - *Rinnsal* (4 Minimal-Module), *BACH* (12 kanonische Ocean-Stack Module) und *Meer* (79 Module aus `modules.catalog.json`).
    - Kanonische Installations- und Modularisierungsanleitung `docs/INSTALLATION.md` verfasst. 60/60 Tests in `test_update_handler.py` grün.
  - **Module-Lifecycle: Automatisierte Validierung vor Re-Import (Task #-15, Erledigt):**
    - `verify_selfcontained_module()` in `system/hub/skills.py` implementiert (Manifest-Syntax, SemVer, Entrypoints-Existenz, Boundaries, Zip-Slip-Schutz und Hygiene).
    - Neuer CLI-Befehl `bach skills verify <path>` / `bach skills lint <path>` bereitgestellt.
    - Fail-Closed Vorab-Validierung in `SkillsHandler._install()` verankert; fehlerhafte Pakete werden vor Schreibaktionen abgewiesen. 28/28 Tests in `test_skills_handler.py` grün.

- **Roadmap-Fortschritt & Erledigte Aufgaben (Tasks -16, -17, -18, 1157):**
  - **Tray-App & PromptBoard Integration (Task #-16, Erledigt):**
    - In `system/hub/_services/chat/chat_tray.py` die Aktion `PromptBoard in BACH importieren` (`_import_promptboard_action`) integriert.
    - Kanonische Datenbankprompts (`prompt_templates` in `bach.db`) als Fallback eingebunden (`_load_db_prompts`).
    - Repository-Kandidatensuche um `promptboard` und `PromptBoard` erweitert.
    - 5/5 Tests in `test_connectors_and_tray.py` vollständig grün. Task #-16 erledigt gemeldet.
  - **Installer-CLI & Tier-Resolution (Task #-17, Erledigt):**
    - 4-Stufen Installations- und Modularisierungsanleitung `docs/INSTALLATION.md` verfasst.
    - Auflösung der 3 Tiers (Rinnsal, BACH, Meer) und 79 Katalogmodule in `system/hub/update.py` (`bach update modules --tier=...`) abgedeckt. Task #-17 erledigt gemeldet.
  - **Modul-Export-Generator (Task #-18, Erledigt):**
    - Neuer CLI-Befehl `bach skills export-module <name> [output_dir]` in `system/hub/skills.py` implementiert.
    - Automatische Extraktion von Legacy-Hub-Diensten / Seams in autarke Standalone-Modul-Strukturen mit `manifest.json`, `src/`, `tests/`, `README.md` und `.zip`.
    - Strikte Vorab- und Abschlussprüfung über `verify_selfcontained_module()`.
    - 29/29 Tests in `test_skills_handler.py` vollständig grün. Task #-18 erledigt gemeldet.
  - **Startseite & Chatoberflächen-Funktionstest (Task #1157, Erledigt):**
    - Analyse der Startseite und Chat-Architektur abgeschlossen: Chat-Backend läuft über Startspine `/api/chat-control/*` mit Proxy in `server.py`, Verläufe und Sessions werden in `/chat` dargestellt.
    - Startseite `system/gui/templates/index.html` um Card `Schnell-Prompt & Dialog` erweitert: Prompt-Auswahl aus der Bibliothek, Direkteingabe, Ziel-Agent-Wahl, Übergabe via `BachChatDraft.store` direkt in `/chat` und Verlaufs-Links.
    - 12/12 Tests in `test_prompt_chat_draft.py` vollständig grün. Task #1157 erledigt gemeldet.

- **Roadmap-Fortschritt & Erledigte Aufgaben (Tasks -19, -20, -21):**
  - **Modularisierungs-Audit (Task #-19, Erledigt):**
    - `bach skills audit` / `export-audit` in `system/hub/skills.py` implementiert.
    - Vollständiger Scan über alle 151 Hub-Dienste: 113 Dienste bereits entflochten (74.8% Seams), 32 export-bereite Dienste identifiziert.
    - Ausgabe von Koppelungsgrad, internen Abhängigkeiten und One-Click-Export-Befehlen (`bach skills export-module <name>`). 30/30 Tests in `test_skills_handler.py` grün. Task #-19 erledigt gemeldet.
  - **Tray-App & Sprach-Prompt Chat-Handoff (Task #-20, Erledigt):**
    - `_record_audio_prompt_action` in `system/hub/_services/chat/chat_tray.py` integriert: Nutzt `ellmos-voice-io` (`VoiceIO.stt`) zur Erkennung und übergibt an Chat bzw. öffnet Talk-GUI bei fehlender lokaler Hardware.
    - Menüpunkt "🎙️ Sprach-Prompt aufnehmen (Chat-Handoff)" in der Tray verankert. 114/114 Tests in `test_connectors_and_tray.py` grün. Task #-20 erledigt gemeldet.
  - **PromptBoard Two-Way-Sync & Export (Task #-21, Erledigt):**
    - `PromptHandler.export_promptboard` in `system/hub/prompt.py` implementiert (CLI `bach prompt export-promptboard [path] [--dry-run]`, idempotentes Matching, Erhalt bestehender Felder und UUID-Generierung).
    - Menü-Aktion "Prompts nach PromptBoard exportieren" in `chat_tray.py` integriert.
    - Neuer Endpunkt `POST /api/prompt-library/export-promptboard` in `server.py` und UI-Button "Nach PromptBoard exportieren" in `prompt-library.html`. 34/34 Tests in `test_promptboard_import.py` grün. Task #-21 erledigt gemeldet.

- **Roadmap-Fortschritt & Erledigte Aufgaben (Tasks -22, -23, -24):**
  - **Modularisierung: Export der ersten Top-Kandidaten (Task #-22, Erledigt):**
    - `agent_spawn_gate`, `context_hints` und `session_checkpoint_adapter` via `bach skills export-module <name>` in autarke Standalone-Module exportiert.
    - Vollständige Pakete mit `manifest.json`, `src/`, `tests/`, `README.md` und Zip-Archiven erzeugt und via `verify_selfcontained_module()` abgenommen. Task #-22 erledigt gemeldet.
  - **Update-Engine: Automatischer Re-Import & Hot-Wiring (Task #-23, Erledigt):**
    - `bach update modules` um automatischen Re-Import (`--reimport`, `--sync`) erweitert: erkennt exportierte Standalone-Module in `exports/modules/`, validiert sie fail-closed und synchronisiert sie in `.MODULES/`.
    - `ocean_stack_bridge.py` um dynamische Seam-Loader (`load_agent_spawn_gate_module()`, `load_context_hints_module()`, `load_session_checkpoint_adapter_module()`), `invalidate_module_cache()` und `ocean_modularized_services_status()` erweitert.
    - 61/61 Tests in `test_update_handler.py` und 8/8 Tests in `test_ocean_stack_consumption.py` grün. Task #-23 erledigt gemeldet.
  - **GUI & Chat: Direkte Audio-Prompt-Aufnahme mit ellmos-voice-io STT-Streaming (Task #-24, Erledigt):**
    - `chat.html` um lokale MediaRecorder-Aufnahme mit direktem STT-Streaming zu `POST /api/voice/stt` erweitert. Funktioniert auf allen Browsern ohne Cloud-Zwang.
    - Web Speech API als parallele Live-Vorschau gekoppelt; nahtloser Tray-Handoff via `?voice=1`.
    - `ellmos-voice-io` und `server.py` (`/api/voice/stt`) um robuste Fallbacks und `transcribe_bytes` erweitert. 14/14 Tests in `test_prompt_chat_draft.py` grün. Task #-24 erledigt gemeldet.

- **Roadmap-Fortschritt & Erledigte Aufgaben (Task -25):**
  - **Modularisierung: Export der nächsten Dienstgruppe (Task #-25, Erledigt):**
    - `domain_writer_gate`, `scheduler_provider` und `db_sync_adapter` via `bach skills export-module <name>` in autarke Standalone-Module exportiert.
    - Vollständige Pakete mit `manifest.json`, `src/`, `tests/`, `README.md` und Zip-Archiven erzeugt und via `verify_selfcontained_module()` validiert.
    - `ocean_stack_bridge.py` um dynamische Seam-Loader (`load_domain_writer_gate_module()`, `load_scheduler_provider_module()`, `load_db_sync_adapter_module()`) und `ocean_modularized_services_status()` (jetzt 6/6 Standalone-Module gebunden) erweitert.
    - Smoke-Tests in allen 3 Modulen und Integrationstests in `test_ocean_stack_consumption.py` 100% grün. Task #-25 erledigt gemeldet.

- **Roadmap-Fortschritt & Erledigte Aufgaben (Tasks -26, -27):**
  - **Tray & GUI: Prompt-Bibliothek Schnellzugriff und Auto-Vorschau in Tray-Kontextmenü für Favoriten-Prompts (Task #-26, Erledigt):**
    - `POST /api/prompt-library/{prompt_id}/favorite` Endpoint und `is_favorite` Eigenschaft in `server.py` implementiert.
    - CLI & SDK Handler: `bach prompt favorite <id_oder_name> [--list]` in `system/hub/prompt.py` verankert.
    - Web-GUI `prompt-library.html`: Neuer Schnellfilter `⭐ Favoriten`, 1-Click Inline-Stern in der Liste und Favorit-Button in den Aktionen.
    - Tray-App `chat_tray.py`: Neuer Top-Level Menübereich `⭐ Favoriten-Prompts (Schnellzugriff)` mit Auto-Vorschau (`🔍 "..."`), Kopieren, Direkt-Senden und Chat-Entwurf.
    - 16/16 Tests in `test_prompt_chat_draft.py` und 114/114 Tests in `test_connectors_and_tray.py` vollständig grün. Task #-26 erledigt gemeldet.
  - **Modularer Core: Auto-Erkennung veralteter In-Tree-Dienste und automatische Umschaltung auf Standalone-Module via ocean_stack_bridge (Task #-27, Erledigt):**
    - `detect_legacy_in_tree_services()`: Automatischer Abgleich aller 151 Hub-Dienste gegen Standalone-Pakete in `exports/modules/`, `.MODULES/` und Repos.
    - `get_service_or_standalone()` & `auto_switch_to_standalone_modules()`: Dynamischer Resolver und Umschaltung auf Standalone-Module mit `@deprecated_legacy_bach` Fallback.
    - Export der nächsten 3 High-Readiness Module (`agent_process_provider`, `session_checkpoint_provider`, `db_sync_readiness`) via `bach skills export-module` und Hot-Wiring in `ocean_modularized_services_status()` (jetzt 9/9 Standalone-Module gebunden).
    - 8/8 Tests in `test_ocean_stack_consumption.py` und 61/61 Tests in `test_update_handler.py` vollständig grün. Task #-27 erledigt gemeldet.

- **Nächste Aufgaben der Roadmap (Erstellt):**
  - Task ID `-28`: `Modularer Core: Export der nächsten Dienstgruppe (token_budget, rate_limit_policy, audit_logger) als autarke Standalone-Module` (P3, infrastructure).
  - Task ID `-29`: `GUI & Tray: Auto-Update Check & Status-Indikator für Standalone-Module im Dashboard und Tray` (P3, gui).

## Review 2026-11-01 (Daily Care & Dev Check - Gemini 3.8 Flash)

Automatisierter Daily Care & Dev Check (BACH TASKS UND DEV). Befund und Status:

- **Session-Dauer-Validierung & Task #-4 (Erledigt):**
  - Bug behoben: `bach session check --set-duration=MIN` validiert positive ganze Minuten vor dem Schreiben in `user_config.json`.
  - Null, negative Werte und ungültige Strings werden abgewiesen (`[FEHLER]`), vorheriger Wert bleibt unberührt, `[DRY-RUN]` führt keine Schreibaktionen aus.
  - Regressionstests in `system/tests/test_session_handler.py` (5 neue isolierte Tests) vollständig grün.
  - Task #-4 erledigt gemeldet.

- **PromptBoard-Integration, System-Tray & Prompt-Import (Erledigt & Verifiziert):**
  - Dynamische Pfad-Erkennung in `system/hub/_services/chat/chat_tray.py` und `system/hub/prompt.py` erweitert:
    - Erkennt Plan D Repositories (`C:\_Local_DEV\repos\REL-PUB_PromptBoard-tasksolver-1136-1137`, `REL-PUB_PromptBoard`).
    - Erkennt OneDrive Software-Ordner (`OneDrive\.TOPICS\.SOFTWARE\DATA\REL-PUB_PromptBoard`).
    - Erkennt Windows-Executables in `dist/` und `releases/**/PromptBoard-*-win64.exe` (`v1.1.1`).
  - System Tray Smoke Snapshot: `app_found: true`, `menu_has_open_app: true`, `library_found: true`, `prompt_source: ...\library.json`.
  - Atomarer Prompt-Import durchgeführt: PromptBoard-Templates erfolgreich in BACH `prompt_templates` importiert; Handoff an Web-Chat (`/chat`) und GUI-Prompt-Manager verifiziert.
  - Task #-1 erledigt gemeldet.

- **Session-Lifecycle & Partner-Scope (Tasks #-2 & #-3 Verifiziert):**
  - Eigene Session-IDs, atomare Partner-Scopes und Shutdown-Begrenzung aus PR #441 und #445 (konsolidiert in commit `4f40f0d0`) geprüft und Tasks #-2 und #-3 als erledigt markiert.

- **Roadmap-Fortschritt & Neue Aufgaben (Erstellt):**
  - Task ID `-5`: `Modularisierung: Modul- und Skill-Export als selfcontained Pakete und Re-Import verdrahten` (P2, core).
  - Task ID `-6`: `PromptBoard und Tray: App-Start und Prompts-in-Chat Handoff end-to-end testen` (P2, gui).
  - Task ID `-7`: `Update-Engine: bach update fuer regelmaessige Modul- und Skill-Synchronisation erweitern` (P2, infrastructure).

## Review 2026-10-08 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Session-Lifecycle & Partner-Status:**
  - Partner-Session `session_20261008_162204` für Partner `gemini` im Silent-Modus gestartet und via `session end` sauber beendet (6 Änderungen im Directory-Scan erfasst, Auto-Snapshot erstellt, Continuation-Context intakt, 0 offene Sessions).
  - Working Memory Cleanup: 0 abgelaufene Einträge; 189 Einträge analysiert (12 <7d, 15 7-14d, 162 >14d).
- **Repository-Stand & Main-Branch-Parität:**
  - Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (PRs #190–#253 integriert: u. a. Native Sequences & Marblerun-Worker-Fencing aus PR #253, Shared GUI v0.1.4, Astro Static Assets Allowlist, Agenten-Werkstatt & Blueprints, Life Routinen & Kalender, Domänenkatalog-Manifeste, Salt-Lease-Vertrag v1 für Lead-TaskDB und CodeQL-Sicherheitsremediation).
- **Upgrade- & Release-Katalog-Status (`v3.14.0`):**
  - Live-Release `v3.14.0` bestätigt (`current_release_registered: true`, `repair_recommended: false`, 3 Releases: `v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - 3.394 getrackte Dateien, 3.626 Manifest-Einträge im Verteilungskatalog.
  - Topologie-Audit via `system-explorer` liefert 100% fehlerfreie Evidenz (0 Drift).
- **Task-Audit:**
  - 29 offene Tasks auditiert (9 P1/P2, 0 blocked). Alle Zustände konsistent; #1693 & #1694 bei Codex verankert; #1340 Haltefrist bis 2026-10-12 gewahrt.
- **Agent Doctor, Scheduler & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Scheduler Doctor: 7/7 Checks bestanden (`ready: true`, 4/5 Jobs aktiv).
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien verknüpft, 0 Fehler).
- **Testsuite-Vollprüfung (100% grün):**
  - 138/138 Tests bestanden in 46.29s (`test_setup_handler.py`, `test_maintain_handler.py`, `test_db_guard_hook.py`, `test_explorer_provider_wiring.py`).
- **System- & Registrierungs-Wartung:**
  - Registry-Health: `system/bach.py maintain registry check --json` meldet `healthy: true` (0 actionable issues, 3 stale, 78 historische Einträge geschützt).
  - Skill-Health: `system/bach.py maintain skills` meldet `GESUND` (30/30 Skills, 10/10 Agenten).
  - Backup: Frisches lokales Backup `userdata_2026-10-08_162846.zip` (0.81 MB) erfolgreich erstellt (7 Backups erhalten).
  - Dokumentations-Report `Doc_Update_Report_2026-10-08_16-25.md` (2.101 Dokumente geprüft) und 30-Tage-Changelog (`2026-10_docs_report.md`, 138 Änderungen) aktualisiert.
  - Memory-Notiz via `python bach.py --memory write` persistiert.
- **OpenClaw Competitive Watch (Stand v2026.9.8):**
  - Stand `v2026.9.8` (8. Oktober 2026) verifiziert (Multi-Agent Inter-Agent Reply Stabilität, Session-Zuweisungsintegrität, Speicheroptimierung für parallele Codex-Agenten, Windows Updater-Retry-Logik, 20-Sprachen-Hilfetexte für Silence-Settings). Relevanz für BACHs Boss-Expert-Orchestrierung, Session-Continuation Snapshots, atomare Release- & Rollback-Grenzen (`distribution_releases` v3.14.0) und Task #1118 (OPS-RUN-001) bestätigt.

## Review 2026-10-03 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Session-Lifecycle & Partner-Status:**
  - Partner-Session `session_20261003_164801` für Partner `gemini` im Silent-Modus gestartet und via `session end` sauber beendet (7 Änderungen im Directory-Scan erfasst, Auto-Snapshot erstellt, Continuation-Context intakt, 0 offene Sessions).
  - Working Memory Cleanup: 0 abgelaufene Einträge; 182 Einträge analysiert (18 <7d, 7 7-14d, 157 >14d).
- **Repository-Stand & Main-Branch-Parität:**
  - Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (PRs #185-#189 integriert: Ocean GUI deployment, Agent Studio GET routes read only, honest session summaries, Compare-Race worker tree bounds & guarded SDK adapter).
- **Fehlerbehebung & CI-Härtung:**
  - *Test-Regression in `test_hook_provider_wiring.py` behoben:* Assert auf `self._get_memory_hook_context(text, chat_id)` angepasst, sodass die Profile-Guard-Bedingung `hook_ctx = "" if session.profile_binding else self._get_memory_hook_context(text, chat_id)` aus Commit `3b6609c` valide geprüft wird.
  - *Hermetische Test-Isolation & TestLibraryAPI in `conftest.py` gehärtet:* Pfad-Fehlauflösung von `system_dir` in `_ensure_distribution_manifest` korrigiert (Verdopplung von `system/` entfernt) und Bereitstellung der `schema.sql`-Tabellen für isolierte Testläufe verankert, wodurch `TestLibraryAPI` und In-Process-API-Aufrufe (`bach_api.task`, `bach_api.memory`, `bach_api.prompt`, `app.execute`) 100% deterministisch grün laufen.
- **Upgrade- & Release-Katalog-Status (`v3.14.0`):**
  - Live-Release `v3.14.0` bestätigt (`current_release_registered: true`, `repair_recommended: false`, 3 Releases: `v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - 3.394 getrackte Dateien, 3.626 Manifest-Einträge im Verteilungskatalog.
  - Topologie-Audit via `system-explorer` liefert 100% fehlerfreie Evidenz (0 Drift).
- **Task-Audit & Erledigung:**
  - Tasks #1214 (Stale `.db-wal` Bereinigung in `system/data/`), #1204 & #1205 (Dead-Code `self.webchat_url` auf Port 8080 verifiziert entfernt/auf `/chat` konsolidiert), #1202 (`chat.html:738` mit `main-header`-Klasse verifiziert) und #1134 (Memory-Archiv geprüft) erledigt.
- **Agent Doctor, Scheduler & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Scheduler Doctor: 7/7 Checks bestanden (`ready: true`, 4/5 Jobs aktiv).
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien verknüpft, 0 Fehler).
- **Testsuite-Vollprüfung (100% grün):**
  - 349/349 Tests bestanden in 251.44s (Core-Suite inkl. TestLibraryAPI, Provider- & Wiring-Suite, Upgrade-Suite, Side-Effects-Suite).
- **System- & Registrierungs-Wartung:**
  - Registry-Health: `system/bach.py maintain registry check --json` meldet `healthy: true` (0 actionable issues, 3 stale, 78 historische Einträge geschützt).
  - Skill-Health: `system/bach.py maintain skills` meldet `GESUND` (30/30 Skills, 10/10 Agenten).
  - Backup: Frisches lokales Backup `userdata_2026-10-03_171021.zip` (0.81 MB) erfolgreich erstellt.
  - Dokumentations-Report `Doc_Update_Report_2026-10-03_16-49.md` erstellt.
- **OpenClaw Competitive Watch (Stand v2026.9.7):**
  - Stand `v2026.9.7` (30. September 2026) verifiziert (Stabilität für lange Konversationen, OpenAI Agents API, "Sign in with ChatGPT" Beta, erweiterte Update-Backups mit Rollback-Schutz, Desktop/Mobile-Kontinuität). Relevanz für BACHs Session-Continuation Snapshots, atomare Release- & Rollback-Grenzen (`distribution_releases` v3.14.0) und Task #1118 (OPS-RUN-001) bestätigt.
## GUI-Dashboard-Korrektur 2026-10-03 (Task #1693, Review ausstehend)

- Die Astro-Startseite zählt offene Tasks über einen gefilterten API-Gesamtwert vor der Pagination, zeigt die kanonische Zuständigkeit und behandelt Ladefehler mit einem erneuten Versuch.
- Die Darstellung nutzt ein kleines eigenständiges Frontend-Modul mit Vertragstests; die bestehenden API-Felder bleiben kompatibel. Dies ist ein begrenzter Stabilitätsschritt innerhalb der GUI-Roadmap.
- Lieferung über einen separaten PR. Promptboard-/Tray-Integration, modulare Installer und die offenen Compare-Race-Aufgaben bleiben eigene Arbeitspakete; daraus wird kein abgeschlossener Live-Test abgeleitet.
- Diagnose-Folgeaufgabe #1694: Taskänderungen und Abschluss aus Rheingold-Workern zum Lead propagieren; lokaler Cache und Lead-Status dürfen nicht auseinanderlaufen. Separat vom Recurring-/ID-Kollisions-Slice #1346 bearbeiten.

## PromptBoard-Import 2026-10-08 (Kandidat zur Integration)

- Gemeinsamer Handler für GUI, CLI und Library-API ersetzt die bisherige GUI-eigene Importlogik. Vorschau, Feldprüfung und atomare Transaktion erhalten vorhandene Vorlagen und verhindern Teilimporte.
- Dies schafft einen klaren Adapter für die spätere Modulgrenze; es ist noch kein eigenständiges PromptBoard-Paket und kein modularer Installer.
- Folgearbeit: `BACH-PROMPTBOARD-IMPORT-01` in TODO und lokaler Offline-Draft. Nach Review und Integration Import, Tray-Start und Chat-Ausführung am Desktop abnehmen. Lead-Writer-Reconciliation (#1694) bleibt Voraussetzung für einen zentralen Taskabschluss.

## Session-Ownership 2026-10-16 (Kandidat zur Integration)

Bericht und Abschluss erhalten eine explizite Session-/Partneradresse in CLI, API und MCP.
Die BACH-lokale Verdrahtung schützt parallele Sitzungen und bindet Bericht, Zähler und
Fortsetzung atomar an den ursprünglichen Datensatz. Globale Wartung bleibt ein eigener
Vorgang. Dies stabilisiert den bestehenden State-Owner vor einem späteren Modultransfer;
es behauptet weder einen Memory-Cutover noch GUI-/Tray-Geräteabnahme.

## Review 2026-10-01 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Session-Lifecycle & Partner-Status:**
  - Partner-Session `session_20261001_161927` für Partner `gemini` im Silent-Modus erfolgreich gestartet.
  - Working Memory Cleanup: 0 abgelaufene Einträge; 179 Einträge analysiert (17 <7d, 5 7-14d, 157 >14d); Continuation-Context intakt.
- **Repository-Stand & Main-Branch-Parität:**
  - Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (Integration von PR #180 expliziter geteilter Adapter mit geforderter Pinned-Source CI, PR #181 Capabilities: Härtung von Leases und Guarded Journals, PR #182 Seal: Identitäts-Update an verifizierten logischen Singleton gebunden, PR #183 Docs(T797): Feature-Vergleich an vollständige statische Paket-Closures gebunden, PR #184 T903: Native Readiness und Pinned Carrier CI gefordert).
- **Fehlerbehebung & Systemhärtung:**
  - *Standard-Library Beschattung in `upgrade check --json` behoben:* Redundantes `sys.path.insert(0, str(HUB_DIR))` in `system/bach.py` (`_handle_upgrade`, `_handle_cookbook`, `_handle_pipeline`, restore, downgrade) entfernt, wodurch Stdlib-`email` nicht mehr durch `system/hub/email.py` überschattet wird.
  - *Hermetische Topologie-Zustandsisolation:* In `system/hub/explorer_provider.py` und `UpgradeHandler._topology_evidence_payload` wird `_state_file` nun relativ zum übergebenen `base_path` aufgelöst, sodass Test-Suiten mit temporären Umgebungen keine Zugriffe auf das Checkout-Datenverzeichnis mehr versuchen.
- **Upgrade- & Release-Katalog-Status (`v3.14.0`):**
  - Live-Release `v3.14.0` bestätigt (`current_release_registered: true`, `repair_recommended: false`, 3 Releases: `v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - 3.394 getrackte Dateien, 3.626 Manifest-Einträge im Verteilungskatalog.
  - Topologie-Audit via `system-explorer` liefert 100% fehlerfreie Evidenz (260 Dateien, 286 Verzeichnisse, 1.733 Knoten, 1.765 Kanten, 0 Drift).
- **Task-Audit & Erledigung:**
  - Tasks #1125 (Backup-Status), #1135 (Anschlussanalyse Registry/Skills), #1136 (Dokumentations-Frische) und #1137 (Docs-Changelog) verifiziert und als erledigt markiert.
- **Agent Doctor, Scheduler & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Scheduler Doctor: 7/7 Checks bestanden (`ready: true`, 4/5 Jobs aktiv).
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien verknüpft, 0 Fehler).
- **Testsuite-Vollprüfung (100% grün):**
  - Core-Suite: 124 passed in 285.34s (`test_memory_working_cleanup.py`, `test_registry_watcher.py`, `test_self_heal_handlers.py`, `test_core.py`, `test_dry_run_side_effects.py`).
  - Provider- & Wiring-Suite: 149 passed in 96.60s (`test_explorer_provider_wiring.py`, `test_hook_provider_wiring.py`, `test_scheduler_provider_wiring.py`, `test_transit_sync_provider_wiring.py`, `test_db_guard_hook.py`).
  - Upgrade- & Explorer-Suite: 74 passed in 53.20s (`test_upgrade_handler.py`, `test_explorer_provider_wiring.py`).
- **System- & Registrierungs-Wartung:**
  - Registry-Health: `system/bach.py maintain registry check --json` meldet `healthy: true` (0 actionable issues, 3 stale, 78 historische Einträge geschützt).
  - Skill-Health: `system/bach.py maintain skills` meldet `GESUND` (30/30 Skills, 10/10 Agenten).
  - Backup: Frisches lokales Backup `userdata_2026-10-01_155334` (0.80 MB) verifiziert.
  - Dokumentations-Report (`Doc_Update_Report_2026-10-01_16-30.md`, 2.099 Dokumente geprüft, 0 ungültige Pfade) und 30-Tage-Changelog (`2026-10_docs_report.md`, 148 Änderungen) erstellt.
- **OpenClaw Competitive Watch (Stand v2026.9.7):**
  - Abgleich mit neuester OpenClaw Version `v2026.9.7` (veröffentlicht am 30. September 2026, folgend auf `v2026.9.6`):
    - *Stabilität bei langen Konversationen:* Optimierungen für lange Chatverläufe und hohe Last.
    - *OpenAI Agents API & Auth:* Integration von OpenAIs Agents API und "Sign in with ChatGPT" (Beta).
    - *Backup & Rollback-Schutz:* Verbesserte Update-Backups und erweiterte Rollback-Absicherung.
    - *Multi-Device Continuity:* Verbesserte Desktop/Mobile-Unterstützung (Mac, iPhone, iPad).
  - *Relevanz für BACH:* Bestätigt BACHs Session-Continuation Context & Snapshots, atomare Release- & Rollback-Reparatur (`bach update apply` / `rollback` / `upgrade repair`, `distribution_releases` v3.14.0) und Task #1118 (OPS-RUN-001 aktive Laufsteuerung).

## Review 2026-09-30 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Session-Lifecycle & Partner-Status:**
  - Partner-Session `session_20260930_161936` für Partner `gemini` im Silent-Modus erfolgreich gestartet.
  - Directory-Scan erfasste 2 neue Dateien (`data/schema/migrations/migrate_unify_distribution.py`, `tests/test_migrate_unify_distribution.py`) und 1 gelöschte Migration aus PR #175.
  - Working Memory Cleanup ohne abgelaufene Einträge; Continuation-Context konsistent.
- **Repository-Stand & Main-Branch-Parität:**
  - Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (Integration von PR #176 atomare lokale S7-Fencing-Zustände, PR #177 Activity-Shell-Extraktion mit CI-Gates, PR #178 S4 Policy & neutrale Context-Hints und PR #179 Seal-Sampling & hermetische CI-Testdatenbank-Fixtures).
  - Alle Testsuiten (Core-Suite inkl. TestApp-Hermetik mit 53 Tests, 189 Provider-/Wiring-Tests, 87 Distribution-Migrationstests, 2 Dry-Run-Side-Effects-Tests) zu 100% grün.
- **Upgrade- & Release-Katalog-Status (`v3.14.0`):**
  - Live-Release `v3.14.0` bestätigt (`current_release_registered: true`, `repair_recommended: false`, 3 Releases: `v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - 3.394 getrackte Dateien, 3.626 Manifest-Einträge im Verteilungskatalog.
- **Task-Audit & Konsistenzprüfung:**
  - Aufgaben im Task-Backlog geprüft (#1061, #1062, #1341, #1343, #1346, #1044, #1118, #1340).
  - Keine unberechtigten Statusverschiebungen; Fail-Closed gewahrt.
- **Agent Doctor, Scheduler & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Scheduler Doctor: 7/7 Checks bestanden (`ready: true`, 4/5 Jobs aktiv).
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien verknüpft, 0 Fehler).
- **System- & Registrierungs-Wartung:**
  - Registry-Health: `system/bach.py --maintain registry check --json` meldet `healthy: true` (0 actionable issues, 3 stale, 78 historische Einträge geschützt).
  - Skill-Health: `system/bach.py maintain skills` meldet `GESUND` (30/30 Skills, 10/10 Agenten).
  - Memory-Hygiene: Working Memory analysiert (175 Einträge; 0 abgelaufene `is_active`-Bereinigungen nötig).
  - Backup: Frisches lokales Backup `userdata_2026-09-30_155235` (0.80 MB) verifiziert.
  - Dokumentations-Report (`Doc_Update_Report_2026-09-30_16-25.md`) und 30-Tage-Changelog (`2026-09_docs_report.md`) erstellt.
- **OpenClaw Competitive Watch (Stand v2026.9.6):**
  - Abgleich mit neuester OpenClaw Version `v2026.9.6` (Stand September 2026):
    - *Modellunterstützung:* Neuankömmlinge wie Claude Opus 5.5, GPT-6 Sol/Luna und Grok 4.7 integriert.
    - *GitHub Reader:* Direkte Ingestion von öffentlichen Diffs und Diskussionen.
    - *Managed-Update Outcomes & Recovery:* Atomare Update-Zustände und Wiederaufnahme unfertiger Konversationen nach Neustarts.
    - *30-Tage-Usage Reporting:* Kompakte, aggregierte Nutzungsberichte.
  - *Relevanz für BACH:* Bestätigt die Architektur von atomaren Release- & Snapshot-Reparaturen (`distribution_releases` v3.14.0), Session-Continuation Context & Task #1118 (OPS-RUN-001) sowie das Design lokaler Low-Cardinality Telemetrie-Zähler (`system/core/telemetry.py` / Task #1315).

## Review 2026-09-29 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Session-Lifecycle & Partner-Status:**
  - Partner-Session `session_20260929_162252` für Partner `gemini` im Silent-Modus erfolgreich initialisiert.
  - Vorherige Session ordnungsgemäß mit Auto-Snapshot abgeschlossen; Directory-Scan und Continuation-Context intakt.
- **Repository-Stand & Main-Branch-Parität:**
  - Lokaler `main`-Branch auf den neuesten Stand von `origin/main` per Fast-Forward aktualisiert (74 Commits nachgezogen, u. a. PR #169 Importierte Fähigkeiten aus Kategorien 1-3, Trithon Phasen 2-5 Routing/Fencing, Device-Auth-Strategie, Task-Model-Binding, Safe-Exec-Härtung).
  - Arbeitsverzeichnis sauber bis auf dokumentarische Pfad-Konsolidierungen in `system/docs/help/health.txt` und `health_en.txt` (`~/.bach/bach.db` kanonisch verankert).
- **Upgrade- & Release-Katalog-Status (`v3.14.0`):**
  - Live-Release `v3.14.0` bestätigt (`current_release_registered: true`, `repair_recommended: false`, 3 Releases: `v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - 3.394 getrackte Dateien, 3.626 Manifest-Einträge im Verteilungskatalog.
- **Task-Audit & Konsistenzprüfung:**
  - 8 Aufgaben im Task-Backlog verifiziert: #1061 (Installer E2E), #1062 (GUI Regression), #1341 (assistant-core Checkout-Pin), #1343 (i18n Release Drift), #1346 (Recurring-Task-Erzeugung / ID-Kollisionen Reconcilierung), #1044 (Mail-Service), #1118 (Supervisor/Runner), #1340 (TRANSFER-09 Haltefrist bis 2026-10-12).
  - Keine unberechtigten Statusverschiebungen; Fail-Closed gewahrt.
- **Agent Doctor, Scheduler & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Scheduler Doctor: 7/7 Checks bestanden (`ready: true`, 4/5 Jobs aktiv).
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien verknüpft, 0 Fehler).
- **System- & Registrierungs-Wartung:**
  - Registry-Health: `system/bach.py --maintain registry check --json` meldet `healthy: true` (0 actionable issues, 3 stale, 78 historische Einträge geschützt).
  - Skill-Health: `system/bach.py maintain skills` meldet `GESUND` (30/30 Skills, 10/10 Agenten).
  - Memory-Hygiene: Working Memory analysiert (171 Einträge; 0 abgelaufene `is_active`-Bereinigungen nötig).
- **OpenClaw Competitive Watch (Stand v2026.9.6):**
  - Abgleich mit neuester OpenClaw Version `v2026.9.6` (Stand 2026-09-29):
    - *Managed-Update Outcomes & Recovery:* Verbesserungen der Update-Zuverlässigkeit und Recovery nicht abgeschlossener Aufgaben über Restarts hinweg.
    - *Security Guardrails:* Verstärkte System-Prompt-Leitplanken und strikte Befehlsautorisierung gegen unbefugte Shell-Ausführungen.
    - *Background Task Orchestration:* Steuerung von Hintergrund-Tasks direkt über Command-Palette und verbesserte Telemetrie/30-Tage-Reportings.
  - *Relevanz für BACH:* Bestätigt vollumfänglich BACHs Architekturfokus: atomare Release- & Update-Reparatur (`distribution_releases` v3.14.0), Session-Continuation Context & Snapshots, `safe_exec.py` ohne Shell & Allowlist-Validierung (#137) sowie Task #1118 (OPS-RUN-001 aktive Laufsteuerung).

## Review 2026-09-24 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Session-Lifecycle & Bereinigung:**
  - Verwaiste 192h-Session `session_20260916_161820` ordnungsgemäß heruntergefahren (`bach session end`).
  - Auto-Snapshot `auto_20260924_162147` erstellt und Continuation-Context gesichert.
  - Frische Session `session_20260924_162242` für Partner `gemini` im Silent-Modus gestartet.
- **Upgrade- & Release-Katalog-Status (`v3.14.0`):**
  - Live-Release `v3.14.0` bestätigt (`current_release_registered: true`, `repair_recommended: false`, 3 Releases: `v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - 3.394 getrackte Dateien, 3.626 Manifest-Einträge im Verteilungskatalog.
- **Task-Audit & Konsistenzprüfung:**
  - 6 Aufgaben im Task-Backlog unverändert verifiziert (#1061 Installer E2E, #1062 GUI Regression, #1341 assistant-core Checkout-Pin [4/4 grün auf Windows], #1044 Mail-Service, #1118 Supervisor/Runner, #1340 TRANSFER-09 mit Haltefrist bis mindestens 2026-10-12).
  - Keine unberechtigten Statusverschiebungen.
- **Agent Doctor & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien verknüpft).
- **Testsuiten 100% grün (378/378 Tests bestanden):**
  - Core-Suite (191 Tests): 191/191 bestanden in 214s (`test_memory_working_cleanup.py`, `test_registry_watcher.py`, `test_self_heal_handlers.py`, `test_smoke.py`, `test_core.py`).
  - Provider- & Modulrücktransfer-Suite (187 Tests): 187/187 bestanden in 108s (`test_accounts_via_accounts_core.py`, `test_explorer_provider_wiring.py`, `test_hook_provider_wiring.py`, `test_scheduler_provider_wiring.py`, `test_scheduler_provider.py`, `test_transit_sync_provider_wiring.py`, `test_notify_via_assistant_core.py`, `test_bach_mcp_server.py`, `test_db_guard_hook.py`).
- **System- & Dokumentations-Wartung:**
  - Dokumentations-Prüfung (`bach --maintain docs report`): 2.110 Dokumente analysiert, 0 Dokumente veraltet (>60 Tage), 0 ungültige Pfade, 0 fehlende Sektionen (`Doc_Update_Report_2026-09-24_16-30.md`).
  - Docs-Changelog (`system/hub/_services/docs/docs_changelog.py report`): 137 Änderungen / 101 Dateien im 30-Tage-Fenster erfasst.
  - Memory-Hygiene: Working Memory analysiert (164 Einträge, 7 <7d, 13 7-14d, 144 >14d, 0 abgelaufene `is_active`-Bereinigungen nötig).
  - Registry-Health: `system/bach.py --maintain registry check --json` meldet `healthy: true` (0 actionable issues).
- **OpenClaw Competitive Watch (Stand v2026.9.6):**
  - Abgleich mit neuester OpenClaw Version `v2026.9.6` (September 2026, Folgeversion nach `v2026.9.5`):
    - *Managed-Update Outcomes:* Verbesserungen an automatischen Update-Abschlüssen und atomaren Rollback-Grenzen.
    - *Work Recovery after Restarts:* Robuste Wiederaufnahme laufender / unterbrochener Agenten-Tasks über Gateway-Restarts hinweg.
    - *Aggregated Usage Reporting:* Härtung und Vereinheitlichung aggregierter Nutzungsmetriken ohne Payload-Leaks.
  - *Relevanz für BACH:* Bestätigt direkt die Richtigkeit von BACHs atomaren Release- & Reparaturpfaden (`bach upgrade repair`, `distribution_releases` v3.14.0), Session-Continuation Context & Task #1118 (OPS-RUN-001 aktive Laufsteuerung) sowie dem lokalen Low-Cardinality Telemetrie-Design (OPS-TELEM-001 / Task #1315).

## Review 2026-09-23 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Session-Lifecycle & Bereinigung:**
  - Verwaiste 52h-Session `session_20260921_121554` ordnungsgemäß heruntergefahren (`bach session end`).
  - Auto-Snapshot `auto_20260923_163539` erstellt und Continuation-Context gesichert.
  - Frische Session `session_20260923_163545` für Partner `gemini` im Silent-Modus gestartet.
- **Upgrade- & Release-Katalog-Status (`v3.14.0`):**
  - Live-Release `v3.14.0` bestätigt (`current_release_registered: true`, `repair_recommended: false`, 3 Releases: `v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - 3.394 getrackte Dateien, 3.626 Manifest-Einträge im Verteilungskatalog.
- **Task-Audit & Konsistenzprüfung:**
  - 6 Aufgaben im Task-Backlog unverändert verifiziert (#1061 Installer E2E, #1062 GUI Regression, #1341 assistant-core Checkout-Pin [4/4 grün auf Windows], #1044 Mail-Service, #1118 Supervisor/Runner, #1340 TRANSFER-09 mit Haltefrist bis mindestens 2026-10-12).
  - Keine unberechtigten Statusverschiebungen.
- **Agent Doctor & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien).
- **Testsuiten 100% grün & Cross-Platform Härtung:**
  - Core-Suite (191 Tests): 191/191 bestanden in 271s (`test_memory_working_cleanup.py`, `test_registry_watcher.py`, `test_self_heal_handlers.py`, `test_smoke.py`, `test_core.py`).
  - Provider- & Modulrücktransfer-Suite (187 Tests): 187/187 bestanden in 116s (`test_accounts_via_accounts_core.py`, `test_explorer_provider_wiring.py`, `test_hook_provider_wiring.py`, `test_scheduler_provider_wiring.py`, `test_scheduler_provider.py`, `test_transit_sync_provider_wiring.py`, `test_notify_via_assistant_core.py`, `test_bach_mcp_server.py`, `test_db_guard_hook.py`).
  - Härtung `test_db_guard_hook.py`: Robuste Cross-Platform-Auflösung von `Git/bin/bash.exe` auf Windows integriert (analog zu `test_git_harvester.py`), wodurch 11/11 DB-Guard-Tests auf Windows fehlerfrei laufen.
- **System- & Dokumentations-Wartung:**
  - Dokumentations-Prüfung (`bach --maintain docs report`): 2.110 Dokumente analysiert, 0 Dokumente veraltet (>60 Tage), 0 ungültige Pfade, 0 fehlende Sektionen.
  - Memory-Hygiene: Working Memory analysiert (162 Einträge, 6 <7d, 12 7-14d, 144 >14d, 0 abgelaufene `is_active`-Bereinigungen nötig).
  - Registry-Health: `system/bach.py --maintain registry check --json` meldet `healthy: true` (0 actionable issues).
- **OpenClaw Competitive Watch (Stand v2026.9.5 LTS):**
  - Abgleich mit OpenClaw Stable `v2026.9.5` (Stand 2026-09-23):
    - *Extended-Stable LTS:* Gateway-only Extended-Stable LTS mit kritischen Security-Patches und Modellsupport.
    - *Docker Image Pinning:* Klare Empfehlung, Docker-Images auf konkrete Versionen zu pinnen, anstatt unkontrollierte `:latest`-Aktualisierungen zuzulassen.
    - *Rolling Plugins & Gateways:* Häufige Release-Zyklen für Channel-Plugins bei stabiler Gateway-Basis.
  - *Relevanz für BACH:* Bestätigt BACHs release-gebundenes Distributionsmodell (`distribution_releases`), strikte Pinnings und Entkopplung von Live-Providern und Quellcode.

## Review 2026-09-22 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Upgrade-Status & Release-Katalog-Reparatur (`v3.14.0`):**
  - Live-Release `v3.14.0` wurde via `bach upgrade repair --version v3.14.0` erfolgreich im lokalen Verteilungskatalog registriert.
  - `bach upgrade status --json` bestätigt: `current_release_registered: true`, `repair_recommended: false`, 3 registrierte Releases (`v3.12.4-earth`, `v3.13.0-bluesky`, `v3.14.0`).
  - Upgrade-Check verifiziert 3.439 Dateien im Distribution-Tree, 0 beschädigt, 0 fehlend.
- **Task-Audit & Konsistenzprüfung:**
  - 6 verbliebene Aufgaben im Task-Backlog geprüft: #1061 (T05 Installer E2E) und #1062 (T08 GUI Regression) verbleiben als manuelle Testtickets; #1341 (assistant-core Checkout-Pin) steht 4/4 grün auf Windows (mac-studio Verifikation folgt); #1044 (Mail-Service) und #1118 (Supervisor/Runner) verbleiben pending; #1340 (TRANSFER-09) besitzt strikte Haltefrist bis mindestens 2026-10-12.
  - Keine unberechtigten Statusverschiebungen.
- **Agent Doctor & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: Jeweils 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten (`bach agent start ati --dry-run`) fehlerfrei.
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien).
- **Regressionstest-Suite 100% grün:**
  - Core-Suite (123 Tests: `test_memory_working_cleanup.py`, `test_registry_watcher.py`, `test_self_heal_handlers.py`, `test_smoke.py`): 123/123 bestanden mit strenger `~/.bach`-Isolation.
  - Modulrücktransfer-Suite (161 Tests: `test_accounts_via_accounts_core.py`, `test_explorer_provider_wiring.py`, `test_hook_provider_wiring.py`, `test_scheduler_provider_wiring.py`, `test_scheduler_provider.py`, `test_transit_sync_provider_wiring.py`): 161/161 bestanden.
  - Assistant-Core Suite: 4/4 Tests (`test_notify_via_assistant_core.py`) grün.
  - Bytecode-Hygiene in `conftest.py` gehärtet (`sys.dont_write_bytecode = True`, Ausschluss von `.pyc` in Source-Runtime-Write-Guard).
- **System- & Dokumentations-Wartung:**
  - Dokumentations-Prüfung (`bach --maintain docs report`): 2.110 Dokumente analysiert, 0 Dokumente veraltet (>60 Tage), 0 ungültige Pfade, 0 fehlende Sektionen.
  - Memory-Hygiene: Working Memory analysiert (161 Einträge, 0 abgelaufene `is_active`-Bereinigungen nötig).
  - Registry-Health: `system/bach.py --maintain registry check --json` meldet `healthy: true` (0 actionable issues).
- **OpenClaw Competitive Watch (Stand v2026.9.5):**
  - Abgleich mit OpenClaw Stable `v2026.9.5` (Release 2026-09-19):
    - *Atomic Updates:* Hintergrund-Vorbereitung neuer Versionen mit automatischem Rollback bei Fehlern zur Verhinderung unvollständiger oder gebrochener Installationen.
    - *Plugin Hot-Reloading:* Dynamisches Neuladen und Aktualisieren von Plugins ohne Gateway-Neustart.
    - *Conversation Sharing & Archives:* Durchsuchbare Archive vergangener Konversationen und sicheres Teilen von Sitzungen.
    - *Live Integration & Specialist Guided Setup:* Begleiteter Setup-Assistent für spezialisierte Agenten-Teams sowie erweiterte Browser-Kollaboration.
  - *Relevanz für BACH:* Bestätigt den Kern von BACHs atomarer Upgrade- und Rollback-Architektur (`bach update apply` / `rollback` / `upgrade repair`), die strikte Trennung von Arbeits- und Runtime-Daten (`~/.bach`) sowie die Spezialisten- und Boss-Expert-Orchestrierung.

## Review 2026-09-21 (Windows-Nachzertifizierung)

- **Task-DB mit dem zertifizierten Stand versöhnt:** Die bereits im Code, Changelog
  und Modulrücktransfer-Zertifikat abgeschlossenen Tasks #1071 und #1219–#1224
  wurden nach erneuter Gegenprobe von `pending` auf `done` gesetzt.
- **Windows-Regressionsnachweis:** Die kombinierte Sandbox-/Modulrücktransfer-Suite
  ist auf WORKSTATION-LG mit 175 bestandenen und 9 plattform- bzw.
  verfügbarkeitsbedingt übersprungenen Tests grün; der assistant-core-Notify-Pfad
  besteht zusätzlich 4/4 Tests. Das ersetzt noch keinen echten 3-Host-Lauf.
- **Preflight-Pfaddrift behoben:** `bach setup preflight` prüft und erzeugt jetzt
  das kanonische Runtime-DB-Verzeichnis (`~/.bach`) statt `system/data` im
  Quell-Checkout. Ein Regressionstest schützt diese Trennung.
- **Offene Gates explizit fortgeführt:** TRANSFER-09 ist als Task #1340 mit
  frühestem Termin 2026-10-12 angelegt. Der hostübergreifende assistant-core-Pin
  ist separat Task #1341. Die Archivierung bleibt bis zum Ablauf der Haltefrist,
  zum echten 3-Host-Nachweis und zu allen Live-Provider-Gegenproben gesperrt.

## Review 2026-09-16 (Daily Care & Dev Check)

Automatisierter Daily Care & Dev Check. Befund und Status:

- **Task-DB-Bereinigung abgeschlossen:** Die zehn verbliebenen Test-Spam-Tasks
  #1166–#1175 („ich teste ob du antwortest…“) wurden endgültig in der Live-Datenbank
  als erledigt (`done`) markiert. Die offene Task-Liste wurde von 21 auf 11 bereinigt.
  Aktiver Fokus verbleibt auf den realen Aufgaben: MODULRUECKTRANSFER Stufen 6–8
  (#1222–#1224), OPS-RUN-001 (#1118) und Sandbox Stufe 2 (#1071).
- **Agent Doctor & Dry-Runs:**
  - Agent Doctor für `ati` und `entwickler`: 7/7 Checks bestanden, 0 Fehler, `ready: true`, `can_start: true`.
  - Dry-Run-Starts für Agenten erfolgreich durchgeführt.
  - Usecase-Suite: 50/50 Tests grün (100% mit zugeordneten Workflow-Dateien).
- **Regressionstest-Suite 100% grün:**
  - Core-Suite (123 Tests: `test_memory_working_cleanup.py`, `test_registry_watcher.py`, `test_self_heal_handlers.py`, `test_smoke.py`): 123/123 bestanden mit strenger `~/.bach`-Isolation.
  - Modulrücktransfer-Suite (161 Tests: `test_accounts_via_accounts_core.py`, `test_explorer_provider_wiring.py`, `test_hook_provider_wiring.py`, `test_scheduler_provider_wiring.py`, `test_scheduler_provider.py`, `test_transit_sync_provider_wiring.py`): 161/161 bestanden nach Präzisierung des isolierten Backend-Error Fail-Soft-Tests in `test_hook_provider_wiring.py`.
- **System- & Dokumentations-Wartung:**
  - Dokumentations-Prüfung: 2.106 Dokumente analysiert, 0 Dokumente veraltet (>60 Tage).
  - Memory-Hygiene: Working Memory analysiert (157 Einträge, 0 abgelaufene `is_active`-Bereinigungen nötig), Decay-Prüfung durchgeführt.
  - Registry-Health: `system/bach.py --maintain registry check` meldet 0 Issues, Status `healthy: true`.
- **OpenClaw Competitive Watch (Stand v2026.9.2):**
  - Abgleich mit OpenClaw Stable `v2026.9.2` (Release 2026-09-05):
    - *Reaktive Chat- & Dashboard-Performance:* Auslagerung langlebiger Transkripte und I/O-Ladevorgänge aus dem Haupt-Event-Loop.
    - *Restart-Resilienz für Agenten-Antworten:* Aktive, gequeuete und delegierte Antworten überstehen Gateway-Restarts ohne Marker-Verlust; Fortführungshinweise bleiben über Compaction hinweg erhalten.
    - *Dynamische Konfiguration:* Laufzeit-Neuladen von Agent-, Model- und Tool-Parametern ohne Gateway-Neustart.
    - *GPT-6 Astra Integration:* Asynchrone Tool-Aufrufe, WebSocket-gestütztes Active Steering und orchestrale `/think ultra`-Steuerung.
    - *Datensicherheit:* Backup-Erhalt bei NUL-Bytes und Härtung gegen defekte Archiv-Header.
  - *Relevanz für BACH:* Bestätigt den BACH-Fokus auf Session-Resilienz und unterbrechungsfreie Task-Delegation (analog zu OPS-RUN-001 / Task #1118). Relevante architektonische Impulse für BACH sind die Entlastung des I/O-Busses bei wachsenden Transkripten sowie verbesserte Compaction-Erholung für langlebige Agenten-Konversationen.

## Review 2026-09-11 (Task #1126)

Automatisierte Roadmap-Review. Befund:

- **Erledigte Tasks:** Prio 1–3 sind bereits als „Alle erledigt (2026-03-02)" markiert und
  in die „Abgeschlossenen Blöcke" verschoben — konsistent, keine Änderung nötig.
  Priorität 4 (Visionen/Experimente) ist vollständig DONE (SQ016–SQ056, ENT-25).
- **Offene Items:** TASKPLAN-Cutover (#1175 / TASKPLAN #299) und „Priorität 1 – Security/
  Plugin-Härtung/Self-Heal" sind korrekt als OFFEN/aktiver Fokus ausgewiesen. Keine offene
  Roadmap-Position konnte als bereits abgeschlossen verifiziert werden (offene BACH-Tasks
  1071, 1062, 1061, 1118, 1044 stehen alle noch `pending`).
- **Prioritäten:** Kohärent. P1–3 erledigt, P4 nach Release, aktiver Fokus = Security-Prio-1.
- **Archivierung:** Die abgeschlossenen Blöcke sind bereits auf mehrere Abschnitte verteilt
  („Weitere abgeschlossene Blöcke", „Abgeschlossene Phasen", „Abgeschlossene Meilensteine").
  Es existiert noch **kein** zentraler `## ARCHIV`-Abschnitt. Konsolidierung in einen
  einzigen Archiv-Abschnitt + Auslagerung der ältesten Daten-Notizen ist als
  Decision-Task #1126 (Klärung) zur Nutzerentscheidung vorgelegt — nicht automatisch ausgeführt
  (zu risikobehaftet für 1168 Zeilen ohne Nutzerfreigabe).

### Entscheidung 2026-09-11 (Task #1215): ROADMAP-ARCHIV-Konsolidierung

**Entscheidung: Option A' — Status quo des Inhalts + optionaler, reiner Navigations-Index
(additiv, kein Inhalt umziehen).** Begründung nach Analyse der 1187 Zeilen:

- Der wortwörtliche Option-[A]-Vorschlag (kompletten „Changelog"-Block + alte SQ-Tabelle
  auslagern) ist **fehlerhaft**: Der „Changelog (komprimiert)"-Block (ab Zeile 754) trägt
  die **aktuellsten** Einträge oben (4.3.63, 2026-09-10) — ein kompletter Auslager-Block
  würde aktuelle Daten bestatten.
- Die unteren Datums-Notizen (Persona-System 03-12, Safe DB 03-12, Claude Hooks 03-12,
  MCP-Server 06-03, Cross-Source 07-06) sind **gemischt offen/geschlossen**: z.B. MCP-Server
  ist „VISION/LANGFRISTIG — OFFEN", Persona-System Phase 2 „OFFEN" — diese dürfen NICHT als
  veraltet archiviert werden.
- Die bestehenden verteilten „Abgeschlossen"-Sektionen („Weitere abgeschlossene Blöcke",
  „Abgeschlossene Phasen", „Abgeschlossene Meilensteine") erfüllen bereits die Archiv-Rolle
  und sind konsistent (P1–3 „Alle erledigt 2026-03-02").

**Konsequenz:** Kein zentraler, inhaltlich vollstädkiger `## ARCHIV`-Abschnitt durch
Block-Umzug (zu risikobehaftet, bestattet aktuelle Daten). Stattdessen:
- **Inhalt bleibt wie jetzt** (Status quo = Option B für den Inhalt).
- **Optional** (separat genehmigbar, additiv): ein kurzer `## ARCHIV (veraltet)`-Index-Anker
  oben, der nur auf die bestehenden verteilten Abschnitte verweist (Reinleitung + Anker),
  OHNE Inhalte zu verschieben — 0 Bewegungsrisiko, rein navigationsunterstützend.
- Dieser optionale Index-Task ist als Folgeaufgabe angelegt und wird **nicht** automatisch
  ausgeführt (wartet auf Nutzerfreigabe).

## Review 2026-09-12 (Task #1225)

Automatisierter Roadmap-Review (P2, wiederkehrend). Befund:

- **Erledigte Module-Rueckspiegelung nachgetragen:** Die Strategieentscheidung „B + C —
  Rueckspiegelung der Module" hat ihren ersten realisierten Meilenstein: MODULRUECKTRANSFER-
  Stufen 1–5 sind abgeschlossen (Inventar & Schnittstellenmatrix, ellmos-tests, ellmos-scheduler,
  accounts-core CAMT-Saldenimport, system-explorer; BACH-Tasks 1217–1221, 2026-09-11/12, jeweils
  mit Rollback-Schaltern, Regressionstests und Live-Nachweisen). Nachgetragen: Fokus-Sektion
  „MODULRUECKTRANSFER" (unten), Statuszeile in der Langzeit-Vision, Steuer-Banking-Phase 5
  („Saldenimport komplett"). Stufen 6–8 bleiben offen (BACH-Tasks 1222–1224).
- **Obsolete Task-Referenzen korrigiert (ID-Wiederverwendung):** Die BACH-2.0-Kette
  #1184–#1195, #1181 (ellmos-tests-Kandidat) und #1175 (TASKPLAN-Cutover) sind in der
  heutigen Task-DB nicht mehr aufloesbar — die IDs wurden am 2026-09-08 mit abgeschlossenen
  GUI-Tasks bzw. Wegwerf-Test-Tasks neu belegt. Additiv korrigiert: BACH-2.0-Sektion,
  clutch-M8-Sektion, TASKPLAN-Cutover-Ueberschrift. Gates und allgemeine Sicherheitsregeln bleiben als
  Regelwerk gueltig (NACHTRAG 2026-09-27: Tagesvertrag auf Nutzerentscheid abgeschafft; Rückfluss läuft nachweisbasiert so schnell wie die Prüfungen es erlauben); die laufende Rueckspiegelung nutzt den MODULRUECKTRANSFER-PLAN
  (docs/architecture/MODULRUECKTRANSFER-PLAN.md) als Gate-Quelle.
- **Prioritaeten:** Kohaerent. P1–3 erledigt; P4 nach Release. Aktiver Fokus:
  MODULRUECKTRANSFER Stufen 6–8, TASKPLAN-Cutover (TASKPLAN #299/#300–#302) und
  Security-Prio-1 (OPS-TELEM-001 offen; SANDBOX-002-Ressourcenlimit = BACH-Task 1071;
  OPS-RUN-001 = BACH-Task 1118 — beide unverändert pending; 1062 GUI-Regressionstest,
  1061 Installer-E2E, 1044 Wiki-Autor ebenfalls offen). Keine weitere offene
  Roadmap-Position konnte als bereits abgeschlossen verifiziert werden.
- **Offene Visionen unangetastet (Option A' von #1215 respektiert, rein additiv):**
  MCP-Server-Bundle-Split (06-03), Persona-System Phase 2 inkl. Boss-Agent-Rolle,
  Cross-Source-Wissensindex (07-06), Safe-DB Hook-Prompt und Skill-/Plugin-Reset-Hook-
  Verdrahtung — alle korrekt als OFFEN ausgewiesen; keine Block-Umzuege ins ARCHIV.
- **Task-DB-Aufraeumung:** Zehn identische Wegwerf-Test-Tasks #1166–#1175 („ich teste ob du
  antwortest…") geschlossen — die erfragte Antwort ist erbracht (Identitaet: Buddha,
  integrierter KI-Assistent des BACH-Systems); die Tasks verstopften die Fokus-Liste und
  kollidierten mit der obsoleten #1175-Cutover-Referenz.
- **CHANGELOG-Pflege:** Zwei ueberfluessige Merge-Konflikt-Marker-Zeilen im
  v3.14.0-Changed-Block entfernt (Junk ohne Konfliktpartner; Inhalt war bereits konsolidiert).

---

## Aktueller Qualitätsfortschritt (2026-07-29)

- Task 1146 ist lokal auf dem Judging-Hold-Branch umgesetzt: `bach --test self QUICK`
  bewertet ein erfolgreiches B001-Inventar konsistent und führt für BACH einen
  isolierten O001-Task-Lebenszyklus über die produktive Task-API und `BACH_DB` aus.
- Die JSON-Ergebnisse erklären jetzt, dass Scores nur die dokumentierten
  Einzelprüfungen abbilden. Ein QUICK-Score ist keine pauschale Systemnote.
- Die Änderung wurde nach Aufhebung des Build-Week-Judging-Holds in den
  Post-Hold-Integrationsstand übernommen.

Copyright (c) 2026 BACH Contributors. Alle Rechte vorbehalten.

> Die ROADMAP definiert Vision und Phasen. Konkrete Tasks siehe: `bach task list`
> Post-Release-Details (SQ-Nummern): ehemals `BACH_Dev/ROADMAP.md` — jetzt hier konsolidiert.


## Aktueller Transformationsrahmen: OCEAN als Nachfolgerlinie [U 2026-08-28]

OCEAN ist die Nachfolgerlinie und funktional das neue BACH. Die Hauptentwicklung verlagert sich
schrittweise auf OCEAN. Das bisherige BACH bleibt während der Konvergenz eine aktive
Kompatibilitäts-, Referenz- und Rückfalllinie. Es wird Capability für Capability so umgebaut,
dass es dieselben kanonischen Module und Bundles wie OCEAN konsumiert. Verbesserungen dieser
Bausteine halten dadurch beide Produktlinien aktuell, ohne Code zwischen ihnen zu kopieren.

Die Extraktion hat im Regelfall bereits stattgefunden. Neue BACH-Unikate dürfen nur noch
ausnahmsweise extrahiert werden, wenn ihr eigenständiger Wert, ihre Wiederverwendbarkeit,
Testbarkeit, Wartbarkeit sowie ihre sichere öffentliche oder klar private Abgrenzung belegt sind.
Reine BACH-Verdrahtung bleibt im schlanken Kompatibilitätskern.

### Zielarchitektur

```mermaid
flowchart TB
    C[Kanonische Module und Bundles<br/>eine Quelle je Capability]
    D[OCEAN Full Dev<br/>vollständige lokale Komposition]
    P[OCEAN Public<br/>freigegebene Community-Projektion]
    B[BACH-Konvergenz<br/>gleiche Module plus Legacy-Adapter]
    T[Gemeinsame Verträge und Verbrauchertests]
    R[Capability Resolver und dünne Adapter]
    U[ellmos-unified-gui und CONTROLROOM]

    C --> D
    C --> B
    D -->|explizite öffentliche Allowlist| P
    D --> T
    B --> T
    D --> R
    P --> R
    B --> R
    R --> U
```

OCEAN Full Dev ist die vollständige Entwicklungs- und Testkomposition auf den eigenen Systemen.
Sie kennt alle katalogisierten Module und Bundles und prüft Installation, Start, Update,
Verträge, Integration und Rollback. Private Entwicklungsquellen dürfen lokal referenziert,
aber niemals mit Secrets, Instanzdaten, persönlichen Pfaden oder privaten Rezepten in die
öffentliche Projektion übernommen werden.

OCEAN Public wird reproduzierbar aus einer expliziten Allowlist freigegebener Bestandteile
abgeleitet. Eine Änderung der Repository-Sichtbarkeit oder öffentliche Freigabe bleibt eine
ausdrückliche Nutzerentscheidung. CONTROLROOM ist die Operator- und Kompositionsebene, keine
zweite GUI und keine neue fachliche Datenautorität.

### Parallele, autoritätsgetrennte Spuren

| Spur | Arbeitsauftrag | Harte Grenze |
|---|---|---|
| BACH-Konvergenz | Vorhandenes Modul oder Bundle einsetzen, Altbereich einzäunen, testen und umschalten | genau ein produktiver Schreiber je Capability |
| OCEAN Full Dev | Vollkomposition, Installer, Inventar, Verträge und Systemtests fertigbauen | gemeinsame Änderungen müssen auch die BACH-Verbrauchermatrix bestehen |
| OCEAN Public | Privacy- und policy-gegatete Community-Projektion erzeugen | keine Veröffentlichung ohne vollständige Gates und Nutzerfreigabe |
| Gemeinsame Module | Fehler und Verbesserungen an der kanonischen Quelle beheben | keine stillen Produkt-Forks; Abweichungen nur als begründeter Compatibility-Pin |

Vorbereitung, Build und Tests dürfen konfliktfrei parallel laufen. Produktive Umschaltungen
derselben Capability und konkurrierende Schreiber dürfen nicht parallel laufen.

### Adaptiver Modul- und Bundlezyklus

Es gibt keine feste fachliche Domänenreihenfolge. Verbindlich ist die Gate-Reihenfolge innerhalb
eines Zyklus:

1. Wissens- und Policy-Ritual quittieren.
2. Live-Zustand, Holds, Locks, Autoritäten, Datenflüsse, Abhängigkeiten und Rollbackfähigkeit
   inventarisieren.
3. Den Kandidatenpool nach jeder Vorarbeit neu bewerten und genau einen reifen Kandidaten oder
   ein begründetes unteilbares Bundle auswählen; andernfalls `NO_OP/BLOCKED` melden.
4. Vor einer Verhaltensänderung den passenden fehlschlagenden Test schreiben und den roten Lauf
   belegen; danach minimal grün implementieren und bei grüner Suite refaktorieren.
5. Backup, Shadowbetrieb, Writer-Fencing, Migrations- und Rollbackprobe durchführen.
6. Gemeinsame Module gegen BACH und OCEAN Full prüfen; produktspezifische Adaptertests getrennt
   halten.
7. Betroffene Dokumentations-, Root-, Help-, Architektur-, Versions-, Sprach- und
   Aufgabenflächen im selben Lauf nachziehen oder `NO_CHANGE` belegen.
8. Änderungen thematisch committen, pushen, unabhängig prüfen und erst nach Integration auf dem
   kanonischen Release-Commit mit einem eindeutigen See-, Natur- oder Süßigkeiten-Codenamen taggen.
9. Eine Halteperiode sowie mindestens einen Update-/Rollback-Zyklus belegen, bevor der
   eingezäunte Altbereich archiviert oder entfernt wird.

Codex-Security-Scan-Skills sind für BACH ausdrücklich aus diesem Ablauf entfernt. Die
Sicherheitsabnahme erfolgt über lokal ausführbare, deterministische Projektgates wie LOCK-,
Secret-/PII-, Pfad-, Provenienz-, Abhängigkeits-, statische Analyse- und Diff-Prüfungen. Ein
blockierter externer Sicherheitsdienst darf den BACH-Lauf nicht aufhalten; seine spätere
Wiederaufnahme benötigt eine neue ausdrückliche Nutzerentscheidung.

### Wissens- und Policy-Ritual für jeden neuen Abschnitt

Vor jedem OCEAN-Bauabschnitt und jedem BACH-Modul- oder Bundlezyklus:

1. Ab `.AI` die aktuellen Root-Steuerdokumente, Glossar, Muster, Ontologie, Kaskade und das
   Widerspruchsregister lesen. Ein fehlendes kanonisches Dokument ist `UNAVAILABLE/DRIFT`, nicht
   leer; eine datierte Fassung ist nur historischer Beleg.
2. Den Verweisen in die betroffenen Ebenen `.MODULES`, `.BUNDLES`, `.SYSTEMS`, `.STACKS`, `.OS`
   und das kanonische Repository folgen. Kataloge und Manifeste gewinnen bei technischen
   Ist-Aussagen vor erzählender Dokumentation.
3. Gardener mit stabilen IDs, Capability-, Modul-/Bundle- und Produktbegriffen abfragen und
   Herkunft, Datum und Geltungsgrenze der Treffer protokollieren.
4. Die lokale Policy-Registry mit Scope und Consumer über `search`, `resolve` und `verify`
   abfragen; den gewählten Pointer anschließend direkt an seiner kanonischen Quelle lesen.
5. Sichtbarkeits-, Release-, Lock-, Sprach- und Projektrichtlinien direkt zurücklesen und Quellen
   als `CURRENT`, `HISTORICAL`, `SUPERSEDED`, `CONTRADICTORY` oder `UNAVAILABLE` klassifizieren.
   Die jüngste ausdrückliche Nutzerentscheidung gewinnt; technische Ist-Aussagen werden live
   gemessen.

### Selbststeuerung, Aufgaben und Task-Master-Migration

Der read-only Planner darf ROADMAP, CHANGELOG, aktuelle Aufgaben, Modul-/Bundlekataloge,
Gardener-/Policy-Befund, Locks, Abhängigkeiten und den letzten Beleg auswerten. Er erzeugt genau
einen Vorschlag oder `NO_OP/BLOCKED`; ein produktiver Cutover bleibt an alle Gates gebunden.

- BACH #1208 / `BOC-PROGRAM-001`: adaptiven Programmrahmen steuern.
- BACH #1209 / `OCEAN-FULL-DEV-001`: OCEAN Full Dev vollständig komponieren und testen.
- BACH #1210 / `OCEAN-PUBLIC-001`: öffentliche Projektion ableiten; hängt von #1209 ab.
- Die vorhandene BACH20-Gatekette #1185–#1195 bleibt maßgeblich und wird nicht dupliziert. Ihre
  verwaiste Abhängigkeit auf die fehlende #1184 bleibt fail-closed und wird nicht geraten.

Bis zum gegateten Task-Master-Cutover bleibt die BACH-Tasktabelle autoritativ. Bei der späteren
Migration werden `bach:<ID>` und die stabile Quell-ID idempotent mit Status, Provenienz und
Abhängigkeiten in einem Mapping-Ledger erhalten. Es gibt keinen stillen Doppelwriter und keine
Löschung vor Reconciliation und bewiesenem Rollback.

### Sprach- und Pflegestrategie

Core-Dokumentation bleibt mindestens in Deutsch und Englisch parallel. Wenn eine Aussage eine
bereits vorhandene BACH-Sprachfamilie berührt, werden EN, DE, ES, RU, JA und ZH im selben
Integrationslauf inhaltlich und strukturell synchronisiert. Code, IDs, Pfade, Zahlen, Links und
Beispiele bleiben invariant; deutsche Endnutzungsflächen verwenden echte Umlaute. Laufzeittexte
werden ausschließlich über den bestehenden i18n-Mechanismus und seine Generatoren geändert.

Nach jedem Lauf werden README-Familien, CHANGELOG, ROADMAP, Architektur-, Start-, Sicherheits-,
Beitrags-, Versions-, Release-, `llms.txt`- und Help-Flächen sowie CLI-/API-/MCP-/GUI-Hilfe
geprüft. Nur tatsächlich betroffene Flächen werden geändert; sonst wird ein belegtes `NO_CHANGE`
festgehalten.

### Reife- und Lebenszyklusgate

BACH wird nicht automatisch eingestellt. Erst belegte OCEAN-Parität, Stabilität im realen
Betrieb, gemeinsame Modulupdates, ein frischer Fremdhost-Install, Update und Rollback erlauben
eine ausdrückliche Nutzerentscheidung zwischen aktiver Koentwicklung, LTS/Wartung, Freeze oder
Archiv. Die Vor-Umbau-Baseline bleibt bis zum vollständigen Abschluss von #1207, unabhängiger
Reviewfreigabe, Integration, System-/Sicherheitsabnahme und Release-Readback blockiert.

<!-- Historischer Strategiestand; nicht als aktuellen Arbeitsauftrag auswerten. -->
## Historischer Strategiestand: BACH Core + Module (durch den Rahmen vom 28.08.2026 abgelöst)

> Dieser Abschnitt bewahrt die frühere Herleitung. Bei Widersprüchen gelten der aktuelle
> Transformationsrahmen und die jüngste ausdrückliche Nutzerentscheidung.

Parallel entsteht in `.OS/sovereign-private` ein **modulares, besser wartbares BACH**, das
BACHs gute Bestandteile als eigenstaendige Module (`.MODULES`) erntet. BACH bleibt dabei
unangetastete Quelle der Wahrheit und **entscheidet selbst, wann** es Schritte uebernimmt.

**Langfristige Richtung fuer BACH (Langzeitprojekt, kein Zwang):**

1. Module schrittweise **auf BACH-Niveau** bringen.
2. Wo ein Modul **gleichwertig oder besser** ist als BACHs eigener Teil: BACHs
   Eigenimplementierung durch das Modul **ersetzen** (eine Quelle der Wahrheit, kein Feature-Sync).
3. Was zwingend bleiben muss, damit **BACH BACH bleibt** (Integration/Verdrahtung), wandert in
   einen schlanken **BACH Core** — das ist dann das eigentliche BACH: Core + eingebundene Module.

Methodik/Analyse: `.OS/sovereign-private/_dev/CLUSTER_ANALYSE_PLAN.md`.
Vorbild bereits in dieser ROADMAP: *"clutch als Routing-Engine uebernehmen"* (Modul ersetzt Fork).

**Status 2026-09-12:** Die Rueckspiegelung laeuft aktiv — Umsetzung ueber den
MODULRUECKTRANSFER-PLAN (`docs/architecture/MODULRUECKTRANSFER-PLAN.md`):
Stufen 1–5 ABGESCHLOSSEN (ellmos-tests, ellmos-scheduler, accounts-core CAMT-Salden,
system-explorer; BACH-Tasks 1217–1221), Stufen 6–8 offen (BACH-Tasks 1222–1224).
Details: Fokus-Sektion „MODULRUECKTRANSFER" weiter unten.

---

## Strategiemodell: Core, Membran, Endozytose, MasterBach [P 2026-06-19]

BACH muss **nicht** vollständig synchron mit allen externen Modulen, Skills, Repos oder
LLM-Umgebungen sein. Wichtiger ist, dass BACH auf dem jeweiligen System **kohärent**,
anschlussfähig und lernfähig bleibt. Für die Weiterentwicklung werden drei Wege gesehen:

### A) BACH bleibt wie es ist

Vorteil: lokal stark, sofort nutzbar, besonders gut für integrierte lokale LLM-Nutzung.
Nachteil: externe LLMs, capability-spezifische Usecases und auswärtige Innovationen bleiben
schwer andockbar oder müssen als Ganzes mitgeschleppt werden.

### B) BACH modularisiert sich schrittweise

Verstreute Tool-/Skill-/Handler-/Service-/Script-/Workflow-Bereiche werden in **echte
Einheiten** überführt, die auch außerhalb von BACH sinnvoll bestehen können. BACH bindet diese
Einheiten wieder an und entfernt danach die verstreuten Altteile.

Leitlinie:

1. Ein Bereich wird nur dann Modul, wenn er **allein sinnvoll** ist.
2. Sobald er Modul ist, wird dieses Modul die **eine Quelle der Wahrheit**.
3. BACH konsumiert das Modul über Adapter, statt Fork + Modul parallel zu pflegen.
4. Nach grünem Parallelbetrieb werden die alten verstreuten Teile archiviert oder entfernt.

### C) BACH lernt von seiner Umgebung (Endozytose)

BACH erhält die Fähigkeit, seine Umgebung aktiv zu scannen und zu bewerten:

1. Neue Inputs im System entdecken: Skills, Tools, Handler, Repos, Sidecars, Module,
   Connectoren, Workflows, Skripte.
2. Auf Anschlussfähigkeit prüfen: Überschneidung mit BACH-Domänen, Namensähnlichkeit,
   ähnliche Fähigkeiten, fehlende eigene Bausteine, erkennbare Qualitätsmerkmale.
3. Als **Nahrung oder Fremdkörper** klassifizieren:
   Nahrung = passt zu BACH, erweitert BACH sinnvoll oder deckt eine eigene Schwäche ab.
4. Daraus strukturierte Tasks erzeugen, die LLMs prüfen:
   vergleichen, testen, Adapter vorschlagen, Import vorbereiten, Risiken bewerten.
5. Nur gegatete Übernahmen akzeptieren:
   Parallelbetrieb, Tests, Rollback, dann erst Integration oder Extraktion als Modul.

Wichtig: Endozytose ersetzt keine Struktur. Ohne klare Grenzen würde BACH sonst nur neuen
Wildwuchs aufnehmen. Deshalb ist C ein **Lernmechanismus**, aber kein Ersatz für B.

### ✅ ENTSCHIEDEN [U 2026-07-03]: B + C — Rückspiegelung der Module

Der User hat sich der Empfehlung angeschlossen (Session 2026-07-03, nach Selbsterfahrungstests
ellmos-tests B/O/E 3.1/4.29/4.2 und Wartungslauf): **BACH bleibt nicht wie es ist (A), sondern
spiegelt zunehmend die modularisierten Komponenten in sich zurück** — B als Strukturstrategie,
C als Evolutionsstrategie. Begründung (empirisch belegt am 2026-07-03):

1. Monolith-Drift real: 5 gefixte Bugs waren interne Umstrukturierung ohne Referenz-Nachzug
   (maintain.py-Pfade, consolidate-Alias, Doku-Drift, Registry-Duplikate).
2. Rückspiegelung funktioniert: ellmos-tests (geerntet aus tools/testing) testete BACH heute
   als eigenständiges Modul erfolgreich.
3. Gatung bleibt Pflicht: Modul ersetzt Eigenteil erst bei Gleichwertigkeit, nach
   Parallelbetrieb mit grünen Tests; Altteil archivieren, nicht löschen. Core bleibt BACH.

**Historische Reihenfolge (am 28.08.2026 abgelöst):** ① clutch (Task 1150, am 2026-07-22 abgeschlossen) → ② tools/testing durch
ellmos-tests-Adapter ersetzen (BACH-Task 1181; dabei „upstream"-Widerspruch im ellmos-tests-SKILL.md auflösen)
→ ③ llmauto/notespace/market gemäß ease-Liste (`sovereign-private/ROADMAP.md`, Cluster-Report).

### BACH 2.0: gegateter Umsetzungstaskplan [U 2026-07-28]

**Status: ausschließlich vorbereitet.** Die produktive Umsetzung beginnt erst,
wenn der User den exakten Marker **`Wettbewerb beendet`** setzt und BACH-Task
**#1184** danach mit einer Audit-/Entscheidungsreferenz geschlossen wird. Ein
Datum, eine Gewinnerbekanntgabe oder das bloße Verstreichen von Zeit ersetzt
diesen Marker nicht.

Der Judging-Hold bleibt davon unabhängig bindend: Bis der User ihn ausdrücklich
aufhebt, gibt es keinen Push, keinen Remote-Schreibkontakt, keine Änderung an
Submission/Devpost/Video und keinen OneDrive-Mirror. Die folgende Kette war im
kanonischen BACH-Task-System als Kategorie `bach2` angelegt.

> **Stand 2026-09-12 (Review #1225):** Die Task-Kette #1184–#1195 existiert nicht
> mehr in der Task-DB — die IDs wurden am 2026-09-08 mit abgeschlossenen GUI-Tasks
> neu belegt (#1181 = Layout-Shift, #1184 = Präsenzstatus). Die Rueckspiegelung
> laeuft seit September 2026 stattdessen ueber den MODULRUECKTRANSFER-PLAN
> (`docs/architecture/MODULRUECKTRANSFER-PLAN.md`, BACH-Tasks 1217–1224) mit dort
> definierten Gates; Stufen 1–5 sind abgeschlossen. Gates und allgemeine Sicherheitsregeln dieser
> Sektion bleiben als Regelwerk gueltig (NACHTRAG 2026-09-27: Tagesvertrag auf Nutzerentscheid abgeschafft); bei Marker `Wettbewerb beendet` waere die
> Kette unter neuen IDs neu anzulegen.

| ID | Atomarer Task | Abhängigkeiten | Abschlussgrenze |
|---:|---|---|---|
| **1184** | `BACH20-00` Aktivierungsgate `Wettbewerb beendet` | — | nur mit explizitem Usermarker und Audit-Referenz |
| **1185** | `BACH20-01` Core-/Modul-Inventar und Datenflusskarte | 1184 | vollständige Klassifikation Core/Modul/Adapter/Daten/Legacy |
| **1186** | `BACH20-02` versioniertes Systemmanifest | 1185 | Schema, Beispiel und Validatorvertrag; vorhandene Manifestflächen wiederverwenden |
| **1187** | `BACH20-03` referenzieller Registry-ID-Vertrag | 1185, 1186 | Module-/Skill-/Policy-/Learning-IDs ohne Registry-Kopie |
| **1188** | `BACH20-04` Kandidatenregister und Scoring | 1185, 1187 | live belegte Eignung oder ehrliches `NO_OP`/`BLOCKED` |
| **1189** | `BACH20-05` seiteneffektfreier read-only Planer | 1186–1188 | null Session-/DB-/Log-/Sync-/Backup-/Scheduler-Mutation |
| **1190** | `BACH20-06` Baseline-/Contract-/Shadow-/Rollback-Gates | 1186–1188 | gleiche Contracts, single-writer Shadow, vollständiger Rollback |
| **1191** | `BACH20-07` atomarer Adapter-/Datenmigrationsvertrag | 1187, 1190 | idempotent, transaktional, crash- und rollbackfähig |
| **1192** | `BACH20-08` Source-of-Truth-Umschaltgate | 1189–1191 | Wechsel nacheinander; nächster erst nach grünem Nachweis (NACHTRAG 2026-09-27: Tageslimit entfallen) |
| **1194** | `BACH20-10` unabhängige Modulupdates | 1186, 1187, 1190, 1192 | Pin/Hash, staged Update, konsistenter Code-/Manifest-/Datenrollback |
| **1193** | `BACH20-09` Haltefrist-/Nullreferenz-/Removal-Gate | 1192, 1194 | recoverable Archivierung vor Entfernung; Daten/Credentials bleiben |
| **1195** | `BACH20-11` BACH-2.0-Reifegates | 1193, 1194 | unabhängige Zertifizierung aller in T-20260728-12 definierten Reifekriterien |

#### Allgemeine Sicherheitsregeln nach Aktivierung (NACHTRAG 2026-09-27: Tagesvertrag auf Nutzerentscheid abgeschafft)

1. Der read-only Planner aktualisiert keine Zustände und ermittelt den nächsten
   geeigneten Kandidaten, sobald der vorige abgeschlossen ist.
2. Locks, Ownerarbeit, Drift, fehlende Datenverträge oder rote Gates machen
   einen Kandidaten ungeeignet; es wird kein frischer Ersatz zur
   Quotenerfüllung gewählt.
3. Analyse mehrerer Kandidaten ist zulässig. Wechsel laufen nacheinander. Der
   nächste startet, sobald der vorige nachweislich grün ist (die Beschränkung
   auf höchstens einen Wechsel pro Kalendertag ist auf Nutzerentscheid entfallen).
4. Baseline, Contracttests, single-writer Shadowbetrieb und Rollback sind
   Vorbedingungen der atomaren Adapter-/Datenmigration.
5. Umschaltung, Modulupdate und Entfernung sind drei getrennte Ereignisse.
   Removal folgt erst nach Haltefrist, erfolgreichem Update-/Rollbackzyklus
   und repositoryweitem Nullreferenznachweis.

#### Dedupe und bestehende Belege

- **#1150 clutch** bleibt der abgeschlossene Referenzfall; kein neuer
  Clutch-Migrationstask.
- **#1181 ellmos-tests** bleibt der bestehende Kandidaten-/Adaptertask und ist
  an #1184 gebunden. Kein zweiter ellmos-tests-Task; Source-of-Truth-,
  Haltefrist- und Removal-Gates werden später über #1190–#1194 geprüft.
- **#1175 TASKPLAN-Cutover** bleibt ein eigener Task-System-Strang. BACH 2.0
  setzt dessen offene Source-of-Truth-Entscheidung nicht still voraus und
  baut keinen parallelen Taskstandard.
- Die Registry-Kopplung referenziert die Ergebnisse von
  `T-20260728-04` (PolicyRegistry) und `T-20260728-09`
  (Skill-/Learning-Control-Registry), statt deren Inhalte zu duplizieren.

### Empfohlene Richtung

Nicht A allein. Nicht B allein. Nicht C allein.

**Empfohlen ist: B als Strukturstrategie, C als Evolutionsstrategie.**

- B definiert den **Körperbau**: BACH Core + angebundene Module.
- C definiert den **Stoffwechsel**: BACH scannt, bewertet, erzeugt Prüf-Tasks und übernimmt
  nur das, was lokal wirklich passt.
- A bleibt als aktueller Betriebszustand legitim, ist aber keine überzeugende Langfristlinie.

### Zielbild

#### 1. BACH Core

Der Core behält alles, was BACH als Operating System ausmacht:
Session-/Startup-/Shutdown-Logik, Scheduler, SharedMemory, DB-Verträge, Handler-Registry,
`bach_api`, CLI/API-Grenzflächen, Upgrade/Restore/Paths/Secrets und die zentrale Verdrahtung.

#### 2. Membran

Die Membran ist die bewusste Grenze zwischen BACH und seiner Umgebung:

- scannt neue oder geänderte externe Bausteine
- erkennt Ähnlichkeiten und Anschlussstellen
- schützt vor blindem Import
- erzeugt stattdessen reviewbare Aufnahme-Tasks

#### 3. Endozytose-Pipeline

Standardfluss:

`scan -> match -> klassifizieren -> Task erzeugen -> LLM-Prüfung -> Adapter/Import/Modulisierung -> Parallelbetrieb -> Altteil entfernen`

#### 4. Exozytose / Export

BACH baut parallel seine Export-Fähigkeiten aus, damit gute interne Fähigkeiten sauber nach
außen gegeben werden können: bessere Skill-, Tool-, Workflow- und Modul-Exporte statt
roher Kopien. So wird BACH nicht nur aufnahmefähig, sondern auch **abgabefähig**.

#### 5. MasterBach (optional, spätere Stufe)

Wenn viele Systeme BACH nutzen, können **akzeptierte** Erkenntnisse, Module, Adapter,
Policies und Lessons in eine Art MasterBach gespiegelt werden. Nicht Rohzustände und nicht
private Nutzerdaten, sondern kuratierte, freigegebene, systemisch brauchbare Verbesserungen.

### Entscheidungsregel

Die Kernfrage lautet künftig nicht mehr: *"Muss BACH synchron bleiben?"*

Sondern:

1. Soll etwas **im Core** bleiben?
2. Soll es als **Modul** die eine Quelle der Wahrheit werden?
3. Oder soll BACH es zunächst nur **erkennen, prüfen und als Lernchance** behandeln?

Damit bleibt BACH lokal stark, muss aber nicht statisch bleiben. Es wird zu einem System,
das sich seiner Umgebung anpasst, ohne seine Identität oder Wartbarkeit zu verlieren.

---

## Vision

BACH definiert sich als **Personal Agentic Operating System**. Es entwickelt sich zu einem autonomen, lernfaehigen System mit:

- **Kognitives Memory-System** (menschliches Gedaechtnis als Vorbild)
- **Selbststaendige Sessions** (Headless AI ohne User-Interaktion)
- **Aktive Konsolidierung** (Lernen, Vergessen, Zusammenfassen)
- **Multi-Partner Delegation** (Claude, Gemini, Ollama, lokale Modelle)

---

## PROGRAMM: Modell-Backend = das Herz von BACH [U 2026-09-13]

> **Nutzer, 13.09.2026 (Originalwortlaut, maßgeblich):** „wichtigste Neuerung in Bach ist
> aktuell Modell backend und dessen verwaltung. Das wird das neue Herz von Bach. Sprich bach
> wird lebendig, wer spielt wann welche der Rollen und Agenten usw."

**Programmkopf. Hier docken alle Folgetickets zum Thema an.** Laufende Arbeiten sind damit
Teile *eines* Programms, nicht Einzelfälle: GUI-Menü „Models" unter „Agenten" und `/activity`
im GUI-Design (`T-20260913-660268706`), Fackel als Ressourcenseite (`T-20260913-253157668`,
`T-20260913-415211921`), `DEFAULT_TASK_ASSIGNEE = "OLLAMA"` als Zuweisungsseite (PR #46),
Buddha-Delegation und Telegram, der OLLAMA-Worker, `hub/scheduler.py` und clutch als
vorhandener Router.

**Phase 1 abgeschlossen (13.09.2026):** Bestandsaufnahme und Architekturkonzept liegen als
[`docs/MODELL-BACKEND-KONZEPT_2026-09-13.md`](docs/MODELL-BACKEND-KONZEPT_2026-09-13.md) vor —
gemessen gegen `origin/main` `1bb8fa4`, Mac-Live-Stand nur lesend. Kein Umbau.
Architektur-Zweitmeinung von Codex `gpt-5.6-sol` (Stufe `high`) eingeholt und eingearbeitet;
Auftrag und Antwort unter `_codex/`.

**Leitbegriffe des Programms** (nach Einarbeitung der Zweitmeinung — „Agent" allein ist
mehrdeutig, weil `agent_instances` den Begriff bereits belegt):

- **Rolle** = Vertrag (Fähigkeiten, Rechte, Werkzeuggrenzen, Budgetrahmen; versioniert) ·
  **Agentenprofil** = ausführbare Kombination aus Backend, Modellklasse und Host ·
  **Besetzung** = zeitlich begrenzte Bindung von Rolle, Profil, Auftrag und Platz ·
  **Lauf** = die Ausführung, mit dem *tatsächlich* verwendeten Modell ·
  **Platz** = Ausführungskontext (`buddha_chat`, `buddha_always_on`, `buddha_connector`).
  Bevorzugtes Modell und Backend gehören **nicht** an die Rolle, sondern an die Zuteilung;
  der Fackelbedarf gehört an den Lauf.
- **Zuteilung:** BACH bildet aus Rechten, Host, Compute-Lock, Fackeln und Budgetgrenzen die
  zulässige Kandidatenmenge, clutch wählt **darin**. Die Gates wirken vor der Auswahl, nicht
  als Veto danach — sonst lernt clutchs Lernschleife BACHs Vetos statt Modellqualität. Ein
  Gate-Ausschluss ist kein Modellergebnis.
- **Beobachtbarkeit:** append-only Ereignisstrom **und** abfragbare Besetzungstabelle, nicht
  beides in einem. „Akteur" ist zweigeteilt: Auslöser und ausführende Instanz.
- **Fackeln und Budget** bleiben zwei Achsen: momentane physische Zulässigkeit gegen
  kumulativen Verbrauch. Kein gemeinsames Konto, kein Register „hält N Fackeln".

**Gemessene Kernlücken (Belege im Konzeptdokument), nach Gefährlichkeit:**

1. **Kein atomarer Claim.** `worker.py` nimmt `offen[0]` und startet ohne Anspruch;
   `chat_tray.py` liest erst und markiert danach. Zwei Taktgeber können dieselbe Aufgabe mit
   Schreibrechten ausführen.
2. **Rechte werden am Executor nicht erzwungen.** `safe`/`full` setzen Slot, API und Prompt;
   kein zentraler Prüfpunkt. Ein Rechtefeld an der Rolle wäre ohne ihn bloße Dokumentation.
3. **Fünf unabgeglichene Modell-/Backend-Listen**; die Whitelist in
   `hub/agent_launcher.py:1395` schneidet alles außer Claude ab, und
   `_services/llm/model_backend.py` trägt zusätzlich das Startverhalten je CLI.
4. Rollen (`bach_agents`/`bach_experts`) tragen kein Modell-, Backend-, Rechte- oder
   Budgetfeld — die Frage des Nutzers ist heute nicht als Datum vorhanden.
5. Mehr als zwei Rollenwelten: DB ohne Modell, `slots_config.json` mit Modell als Prompt-Text,
   dazu `DEFAULT_ROLE_PROMPTS`, `PERSONA_MAP`, `AGENT_DELEGATIONS`, `agent_instances`,
   Persona-Frontmatter.
6. Das Aktivitätsprotokoll kennt keinen Akteur — deshalb war schon beim Fackel-Schalter nicht
   feststellbar, wer umgeschaltet hatte.
7. Die Control API prüft Herkunft, aber keine Berechtigung; über sie lassen sich Slots ändern,
   Vollmodus-Worker starten und die Fackel umschalten.

**Reihenfolge (Phase 2 ff.):** (1) **Zuteilungsgrenze für genau einen Pfad** — reicht die
Modellwahl unverändert durch, beansprucht aber atomar, prüft das Rollenrecht und protokolliert
Start und Ende. Strangler-Seam, löst zugleich die Doppelausführung. (2) Protokoll
vervollständigen. (3) Backend-Katalog vereinheitlichen, Adapterverträge getrennt halten.
(4) Seams ehrlich machen (stiller clutch-Fallback, Scheduler-Seam, Zugangsschutz der Control
API). (5) Rolle bekommt Vertragsfelder. (6) Zuteilung verdrahten. (7) Cockpit.

**Verbund und gemeinsames Herz mit OCEAN** (Nutzererweiterung vom selben Tag, Kapitel 9 und 10
des Konzepts): Das Cockpit ist ein Knoten, nicht das System. Gemessen: `PingPong` ist der
Transport, der nachweislich läuft; „Routing v2" ist der Ticket-Routing-Vertrag des ticket-master, kein Modell- oder Nachrichtentransport;
clutch kann per `CLUTCH_REMOTE_OLLAMA` einen fremden Ollama-Endpunkt ansprechen, kennt aber
weder das Systemregister noch Hostnamen. OCEAN hat für dieses Thema **nichts**, was BACH doppeln
würde — keine Modellverwaltung, kein Rollenmodell, keinen Tray, kein Cockpit, keinen Scheduler.
Das gemeinsame Herz ist deshalb keine Zusammenführung, sondern eine **Herauslösung aus BACH,
die OCEAN mitbenutzt** — dasselbe Muster wie bei `assistant-core` (`D-20260903-001`). Es gehört
**nicht** in den ControlRoom: der will ausdrücklich „kein Modul-Neubau, Backend = die Module".
Fackel wandert mit heraus; Muschelgrund und Trithon sind Anschlusspunkte, aber Entwurf
(`T-20260908-362639245` steht auf `USER/freigabe`) und werden nicht vorausgesetzt. Rücktransfer
aus FolderHome, SentinelFleet und NemoFold nach dem Präzedenzfall `T-20260913-744071825`:
Verfahren zurückholen, keine Fachlogik, Herkunft vermerken — zwei der drei stehen unter Sperre
und dürfen nur gelesen werden. Zusatzschritte: (8) Herz herauslösen, (9) OCEAN als zweiter
Konsument mit schlankem Anzeige-Tray, den BACH umbrandet.

> **NACHTRAG [C 2026-09-23, T-20260920-829000873, Entscheidung B vom 21.09.]:** Schritt (9)
> beschreibt hier noch die Herkunftsrichtung "OCEAN zuerst, BACH brandet um". Die spätere
> Nutzerrichtung dreht das um: die BACH-stämmige GUI/Tray wird als neutrales Modul herausgelöst
> und ist die Oberfläche der OCEAN-**Vollausprägung**; BACH konsumiert und brandet sie zurück
> (Muster wie `assistant-core`/`ellmos-chat`). `ellmos-unified-gui` bleibt als **Lite**-Schale
> für Teilinstallationen erhalten, kein Nachbau. Details und Folgestufen:
> Ticket `T-20260920-829000873` in `_control-center/_TICKETS/`; nach Ticket-ID über
> die Lebenszyklusordner auflösen.

> **Pointer-Korrektur [P 2026-09-30, T-20260920-829000873]:** Der Verweis oben ist
> lebenszyklusstabil nachgeführt. Die Richtung des Nachtrags vom 23.09. gilt
> unverändert; Folgetickets sind im Mutterticket registriert.

**Richtigstellung:** Die Seite „BACH Aktivitätsanzeige & Worker Dashboard" liegt entgegen einer
Ticketnotiz **in `origin/main`** (`telegram_chat.py:1519` Titel, `:1591` Überschrift, Fackel,
Always-On, Neuer Worker und Verlauf sämtlich vorhanden). Der Mac-Stand ist seit PR #52
(`e3db932`) vollständig eingemergt: `mac/certify-2026-09-13` ist null Commits vor `main`, und
der Diff im gesamten Chat-Modul ist leer. Das Konzept baut darauf auf.

**Zwei Nachmessungen korrigieren die Lückenanalyse** (Abschnitt 9.4): Das Systemregister ist
nicht zu dünn — seine Quelle `.SYNC/_inventory/systems/<slot>.json` trägt je Host rund 14 KB
mit Tailscale-Adresse, SSH-Schlüssel und offenen Ports; die schmale Registry ist eine bewusste
Ableitung (`systems_registry.py`, „DERIVED, never authored"), die genau diese Felder wegfiltert.
Und ein hostübergreifendes Besetzungsprotokoll existiert bereits:
`ticket-master/lib/routing_contract.py::_RECEIPT_FIELDS` (Z. 988-991) verlangt `executed_by`,
`actual_provider` und `actual_model` — das tatsächlich verwendete Modell, nicht das gewünschte —
und kennt `claimed` als Ledger-Zustand, während BACHs Worker ohne Anspruch startet. Es ist also
kein Format zu erfinden, sondern eines zu übernehmen.

**Wo das Herz lebt** ist die schwerere Frage hinter der Namensfrage. OCEANs Erhaltungsregel
(„extraction changes the bed, never the water"; „BACH stays supplied by consuming the same
modules as OCEAN", `open-ocean/README.md:69` und `:76`) spricht gegen ein BACH-internes
Bauteil. Die Extraktions-Roadmap führt im zuerst gezogenen Cluster 9 kein Modell-Backend-Paket;
LLM-Orchestrierung ist ausdrücklich Cluster 5. Empfehlung nach der zweiten Zweitmeinung:
**ein eng geschnittenes eigenes Modul (C\*)** — es besitzt nur Besetzung, Anspruch, Zulassung
und Protokoll. Modellkatalog, Bewertung, Budget und Lernschleife bleiben bei clutch; die
Ausführung beim agent-launcher; Hosts und Ressourcen beim Inventar plus lokalen Proben; Board
und Tray sind Klienten. **Der Backend-Katalog gehört ausdrücklich nicht hinein.** Die breite
Fassung wäre selbst der Monolith, den dieses Programm beklagt.

**Extraktionsreihenfolge, korrigiert:** Vor allen Bausteinen steht ein versionierter
Dispatch-Vertrag („contract before code" ist OCEANs eigene Regel). Dann Fackel als hostlokale
Ressourcenprobe — sie ist entgegen der ersten Fassung **nicht** unverändert extraktionsreif:
Sie importiert `hub._services.limits` und meldet bei nicht messbarer Kapazität **volle zehn
Fackeln** (fail-open), was im Verbund fremden Zuteilern Kapazität vortäuscht. Danach
Ereignisprojektion und beglaubigte Befehlsschnittstelle, dann das Board als deren Klient — es
liest nämlich nicht nur, es schaltet die Fackel und verwaltet Worker per POST. Der Tray
zuletzt, nach Entflechtung von Takt, Zuteilung und Ausführung (Abschnitt 10.8).

**Offene Nutzerentscheidungen** (vorgelegt als decision-shot `BH-2026-09-13-A` im Ticket
`T-20260913-896336887`): **Ort des Herzens**, Ort des Rollen-Registers, Form des
Backend-Katalogs und **Name des Herzens** — vier Fragen. Ein Zwischenstand legte acht vor;
die Zweitmeinung hat vier davon als Scheinfragen zurückgewiesen, weil sie im Konzept bereits
mit Begründung beantwortet sind — Zuteilungsstrategie, Zeitpunkt des Cockpits, GUI-Richtung und
die Quelle für Hosts und Modelle stehen jetzt als Feststellung in Abschnitt 7.1, nicht als
Wahl. Die Schritte 5 bis 9 bleiben bis zur Antwort gesperrt.

---

## Abgeschlossen: clutch als Routing-Engine übernommen (M8) [P 2026-07-22]

BACH betrieb ursprünglich einen **eigenen Fork** der clutch-Idee (`hub/_services/delegation/` +
`hub/clutch.py` + `hub/partner.py`). Das eigenständige Package **clutch**
(`.TOPICS/.AI/.MODULES/clutch`, `ellmos-ai/clutch`) ist zur state-of-the-art Routing-Anwendung
ausgebaut worden: Engine + Kimi (CLI/API/Ollama, **API live getestet**), zweck-/bildbewusstes
Routing, Modell-Discovery, CLI, Service-Layer (Sessions/Prompts/Profile/ChatRuntime), Web-UI,
Toolset-Permissions (default-deny), 230 Tests grün.

**Leitlinie:** clutch ist Vorrang/state-of-the-art, **BACH übernimmt** (eine Quelle der Wahrheit,
kein Feature-Sync mehr). BACH soll den Umgang mit dem Modul prüfen und seinen Fork ablösen.

- **Task:** `bach task show 1150` wurde nach Live-Readback am 2026-07-22 geschlossen.
- **Ergebnis:** Scorer, PartnerRegistry, Streckenanalyse, Gas/Bremse, Bordcomputer,
  Fahrschule und Fahrtenbuch laufen über das externe `clutch`; die bestehenden
  DB-Tabellen `clutch_fitness`/`clutch_fahrtenbuch`/`partners` bleiben Persistenz.
- **Gates:** `bach clutch migration` meldet Compat-Adapter und DB-Brücke `OK` sowie die
  Fork-Archivierung `ARCHIVED`. Der frühere Fork liegt nur noch als expliziter
  Notfall-Fallback unter `system/hub/_archive/delegation_legacy/`.
- **Verifikation:** Die fokussierten Clutch-/Delegations-/Partner-Regressionen liefen am
  2026-07-22 mit `36 passed`; der Live-Migrationsstatus meldete alle acht Quellen extern.
- **Nächster Modulschritt (Stand 2026-09-12: ERLEDIGT):** Die Rückspiegelung von
  `ellmos-tests` als Quelle der Wahrheit für `tools/testing` ist über den
  MODULRUECKTRANSFER-Plan Stufe 2 scharfgeschaltet (BACH-Task 1218; Rollback
  `BACH_TEST_ADAPTER=native`, Regressionstests + Live-Nachweis). Die frühere
  Task-Referenz #1181 ist obsolet (ID inzwischen mit einem GUI-Task belegt).
- **Doku-Nachlauf (Stand 2026-09-16: ERLEDIGT, BACH-Task 1228):** Die
  `clutch/docs/BACH_MIGRATION.md` steht im kanonischen Modul-Bus
  (`.TOPICS/.AI/.MODULES/.ORCHESTRATION/clutch/docs/`) und im lokalen Klon
  (`ellmos-ai/clutch`) auf dem Ist-Stand „ABGESCHLOSSEN“ (Cutover 2026-07-22,
  BACH-Task 1150); eine „vorbereitet“-Fassung existiert nicht mehr. Das Dokument
  bleibt als interne Doku bewusst nicht oeffentlich (clutch-.gitignore: interne
  Planungs-/Migrationsdocs mit BACH-Pfaden/Refs). Die frühere Task-Referenz
  #1182 ist obsolet (ID inzwischen mit einem GUI-Task belegt).

---

## Entwicklungsprinzip: Systemisch First

> **BACH wird als wiederverwendbares System entwickelt, nicht fuer einen einzelnen User.**

Jede Funktion muss fuer ALLE zukuenftigen User funktionieren. Die Entwicklung
folgt der Reihenfolge:

1. **Systemisch** - Wiederverwendbare Services, Agents, Workflows
2. **CLI First** - Alles ueber CLI steuerbar
3. **User-Daten** - Import/Test mit lokalen Entwicklerdaten

Der aktuelle Maintainer nutzt BACH aktiv und testet mit lokalen Daten.
Alle Workflows (Versicherungs-Import, Arztbericht-Scan, Steuer-Export)
müssen aber generisch sein und für jeden neuen User funktionieren.

**dist_type System** trennt System- von User-Daten:

- `0` = User-Daten (nicht mitgeliefert bei Installation)
- `1` = Template (zuruecksetzbar, Basis-Konfiguration)
- `2` = Core (System-intern, immer dabei)

Siehe: `../docs/WICHTIG_SYSTEMISCH_FIRST.md`

---

## GitHub-Veroeffentlichung (KOMPLETT)

Repo ist PUBLIC auf GitHub mit 14 Topics, Tags `v3.1.6`, `v3.3.0-peanut` und `v3.4.0-pizza`.

| Schritt | Status |
|---------|--------|
| Privates Repo erstellen & Push | KOMPLETT |
| Repo auf Public stellen | KOMPLETT |
| Tags setzen (v3.1.6, v3.3.0-peanut) | KOMPLETT |
| GitHub Topics (14 Stueck) | KOMPLETT |
| Release-Announcement | Ausstehend (Marketing) |

---

## Aktuelle Fokus-Bereiche

### TASKPLAN-Cutover: BACH-Task-Schreibpfade anbinden (TASKPLAN #299 / #300–#302)

**Status: OFFEN — Vorbereitungs- und Integrationsschnitt; kein automatischer Cutover.**

*(Review 2026-09-12: Die frühere BACH-Task-Referenz #1175 ist obsolet — die ID ist in
der Task-DB inzwischen ein Wegwerf-Test-Task; der Strang lebt allein in
TASKPLAN #299/#300–#302.)*

**TASKWRITER-Register | 2026-07-15**

- Gelesene Steuer- und Belegflächen: `AGENTS.md`, `CLAUDE.md`, `README.md`, `ROADMAP.md`, `CHANGELOG.md`, `MEMORY.md`, `system/hub/_services/taskplan_bridge.py`, `system/hub/task.py`, `system/bach_api.py` und `system/tests/test_task_handler.py`.
- Ist: BACH #1153 / TASKPLAN #298 liefert additiv `status/list/import`; `add/edit/done/reopen` schreiben weiterhin in die Legacy-`tasks`-Tabelle, und die BACH-Read-Surfaces lesen noch nicht kontrolliert aus TASKPLAN. Der bestehende Parallelbetrieb bleibt funktionsfähig.
- Geändert/persistiert: TASKPLAN-Parent #299 wurde mit `large/central` und dem Ist-/Soll-Kontext fortgeschrieben. Die Umsetzung wurde in fünf abhängige, zentrale Teilaufgaben gegliedert:
  - #300 Synchronisationsvertrag und Source-of-Truth-Entscheidung (`special/central`)
  - #301 feature-geflaggter Write-Adapter für `add/edit/done/reopen` (`large/central`), abhängig von #300
  - #302 kontrollierte TASKPLAN-Read-Surfaces (`large/central`), abhängig von #300 und #301
  - #303 Parallelbetriebs-, Fehler- und Rückfalltestmatrix (`medium/central`), abhängig von #300–#302
  - #304 gated Cutover-/Rollback-Entscheidung (`special/central`), abhängig von #300–#303
- Akzeptanzgrenze: Die Legacy-Tabelle bleibt bis zu einer dokumentierten grünen Testphase unverändert als Fallback. Keine automatische Löschung, Deaktivierung, Veröffentlichung, Freigabe oder Release-Aktion.
- Offene Nutzer-/Maintainer-Entscheidung: Mirror versus Write-through sowie Source-of-Truth, Konfliktregeln, Fehlerverhalten und Default des Feature-Flags müssen vor #301 verbindlich festgelegt werden. Erst nach grüner Testmatrix darf ein separater Cutover entschieden werden.
- Prüfstand dieses Schreibauftrags: TASKPLAN-Datenbank-Readback der Parent-/Child-Datensätze ist grün; keine Implementierung der Teilaufgaben wurde vorweggenommen.

### MODULRUECKTRANSFER: Rueckspiegelung der Module (Stufe 8 offen)

**Status: Stufen 1–7 ABGESCHLOSSEN (2026-09-11/12).** Umsetzung nach
`docs/architecture/MODULRUECKTRANSFER-PLAN.md` (Gates: Rollback-Umgebungsschalter,
Fail-Closed-Contract, Parallelbetrieb, Single-Source-of-Truth):

| Stufe | Modul/Inhalt | BACH-Task | Status |
|---|---|---|---|
| 1 | Inventar & Schnittstellenmatrix | 1217 | ABGESCHLOSSEN |
| 2 | ellmos-tests (Adapter für tools/testing) | 1218 | ABGESCHLOSSEN |
| 3 | ellmos-scheduler (Provider-Seam) | 1219 | ABGESCHLOSSEN |
| 4 | accounts-core Welle 3 (CAMT-Saldenimport) | 1220 | ABGESCHLOSSEN |
| 5 | system-explorer (Topologie-Audit) | 1221 | ABGESCHLOSSEN |
| 6 | memoryhooker/workflowhooker (Lifecycle-Hooks) | 1222 | ABGESCHLOSSEN |
| 7 | sqlite-transit-sync (Replikations-Seam Multi-Host) | 1223 | ABGESCHLOSSEN |
| 8 | SSOT-Zertifizierung + Fork-Archivierung | 1224 | OFFEN |

Betriebs-Nachläufe: argv-Konvertierung der 4 Scheduler-Produktivjobs vor
`scheduler external verify --apply`; Windows-Gegenproben (Plan-Regel 4.3);
echter 3-Host-Transitlauf fuer Stufe 7 (Seam + lokale 3-Wege-Simulation
bereits nachgewiesen, s. Plan Abschnitt Stufe 7).

### Priorität 1 - Security, Plugin-Härtung, Self-Heal (ab 2026-04-30)

Der OpenClaw-Abgleich vom 2026-07-19 bestätigt den nächsten BACH-Fokus
klar in Richtung sichere Erweiterbarkeit, robuste Agenten-Laufzeit und
saubere Steuer-/Statusoberflächen. Relevant sind nicht die breite
Messenger-Abdeckung, sondern manifest-first Plugin- und Provider-Metadaten,
fail-closed Tool-Setups, Scans vor der Installation von
Skills/MCP-Servern/Plugins, API-Parität für Agentenflächen, Checkpoint-
Steuerung und low-cardinality Telemetrie. Als Referenzstand gilt dabei:
GitHub markiert `openclaw 2026.7.1` als aktuelle Stable-Linie; auf der
GitHub-Releases-Seite ist `2026.7.2-beta.3`, veröffentlicht am
2026-07-18 um 23:16 UTC, jetzt das neueste sichtbare Prerelease.
Frisch relevant aus Stable und Beta sind zusätzlich Remote-Coding-Sessions
auf Gateway-/Node-Hosts, geführtes Control-UI-/Channel-Setup,
robustere Gateway-/Reply-/Cron-Recovery, sicherere Channel-Bedienung,
versionierte externe Supervisor-Restart-Handoffs und weiter die
GPT-5.6-Modellfamilien-Defaults. Für BACH passen davon
vor allem approval-geführte Setup-Flows, Provider-/Modell-Discovery mit
Budgetsicht, privacy-sichere Credential-Grenzen, supervised Restart-Handoffs,
Terminal-Resume auf dem owning host und recovery-sichere Runtime-/
Scheduler-Oberflächen. Die zuvor wichtigen Signale bleiben
ebenfalls relevant:
automatische Fast-Mode-Wechsel für kurze Turns, robustere Modell-Routen,
sicherere Session- und Channel-Zustände, erhaltene Trusted Policies bei
Hook-Komposition, reichhaltigere Telegram-/Slack-/Discord-Zustellung,
robustere Recovery in Agenten- und Session-Läufen, stärkere Codex-
Integration, explizite Opt-in-Defaults für Websuche mit Herkunftsspur
sowie härtere Secret-/Privacy-Scrubs.
Aus den aktuellen offiziellen Hinweisen erneut bestätigt sind
workspace-scoped Plugin-Metadaten-Snapshots auf Hot Paths,
Install-Hinweise für fehlende offizielle Erweiterungen, kollisionssichere
Session-Memory-Captures bei wiederholtem `/new` oder `/reset`,
Autorisierungs-Hooks für Inline-Tool-Dispatch, SecretRef-sichere
Runtime-Config-Snapshots, queue-unabhängiges Steering an sicheren
Checkpoints, maschinenlesbare Cron-/Run-Status und restriktivere Scopes für
globale Memory-Toggles. Neu sichtbarer geworden sind außerdem
lokalisierte Onboarding-/Setup-Flows, blockierendes `cron run --wait` für
Automationen, xAI-Grok-OAuth ohne API-Key für berechtigte Abos,
konfigurationsgebundenes Warm-Caching für `resolvedSkills`, Ambient-Turns für Gruppenräume, ACP- und
Subagent-Fallback-Semantik in isolierten Scheduler-/Cron-Läufen, per-Agent
scopte Codex-MCP-Server samt Approval-Defaults, das harte Ablehnen
fehlerhafter Extension-Metadaten, MIME-Sniffing vor agentensichtbarer
Dateiverarbeitung, robuste Config-Persistenz bei fehlerhaften Zuständen,
Windows-Sandbox-Blocklisten für `USERPROFILE`, klarere
Auth-/Onboarding-Flag-Weitergabe, Mid-Run-Steering per Queue, explizite
Gateway-Scopes für Browser-Steuerung, Heartbeat-Metadaten auf Agent-Events,
Session-Erzeugung vor dem ersten Agent-zu-Agent-Send sowie
package-installierte Docker-Validierungslanes. Neu seit dem letzten Abgleich
sind außerdem Exec-Approval-Härtung rund um Skill-Ladepfade, ein
gebündeltes Policy-Plugin für Doctor-Linting und policy-gestützte
Channel-Checks, per-Agent-`localModelLean`, providerweite OpenRouter-
Routing-Defaults, klarere Entscheidungen zur Pflege veralteter Tasks,
Browser-Dialog-Snapshots mit `blockedByDialog`, runtime-neutrale
APT-Build-Args für Container, Startup-Kostenattribution bei
Gateway-Neustarts, ein repo-lokaler Codex-Review-Workflow für Dirty-Work-
und PR-Closeout-Schleifen, ein expliziter i18n-Hardcoded-Copy-Report für
die UI, Grace-Window-Liveness-Dämpfung, erweiterte Bootstrap-Kontexte über
`AGENTS.md`, `TOOLS.md`, `USER.md` und `SOUL.md`, Voice-Run-Control mit
Status/Cancel/Steer/Follow-up während aktiver Consult-Sessions sowie neue
Meeting-Notes-Plugin-Flächen, damit Browser-/Gateway-Healthchecks beim
Kaltstart weniger Fehlalarm produzieren und Runtime-Control konsistenter
wird.
Den i18n-Punkt deckt BACH jetzt mit `bach lang report` ab: der Handler scannt
das aktuelle Layout (`docs/help`, `gui/templates`, `gui/static/js`, `agents/`,
`skills/workflows`, `tools/`), prüft die Release-Artefakte gegen das Manifest,
liefert Fundstellen mit Datei/Zeile/Typ und zeigt offene harte DE-Copy je
Namespace. Seit dem 2026-06-12 nutzt `bach lang scan --namespace gui`
dieselben gefilterten Hardcoded-Copy-Fundstellen wie `bach lang report`,
sodass Python-Docstrings, SQL-Schnipsel und ähnliches GUI-Rauschen nicht
mehr in die Release-Artefakte gelangen. Der aktuelle GUI-Live-Befund vom
2026-06-12 meldet 166 eindeutige GUI-DE-Strings bei 253 Fundstellen; alle
253 Fundstellen sind im Manifest und den Locale-Artefakten abgedeckt,
offene GUI-DE-Einträge gibt es aktuell keine mehr. Parallel wurden
sichtbare Oberflächen in `persoenlich`, `memory`, `steuer` und
`workflow_tuev` auf echte Umlaute gehoben und die Release-Artefakte auf
17.593 Übersetzungen aktualisiert.
Neu geschlossen ist außerdem die bisherige Restlücke bei der Workflow-
Frontdoor der Usecases: Zusätzlich zu `system/skills/workflows/software.md`
decken jetzt auch `assistent.md`, `care-modul.md`, `datenmodul.md`,
`dokumentenmodul.md`, `finanzen.md`, `gesundheit.md`, `haushalt.md`,
`karriere.md`, `reflection-status.md`, `selbstmanagement.md`,
`therapie.md` und `wissen.md` die früher manuellen Domänen ab. Der
Live-Resolver-Check vom 2026-06-17 zeigt damit 50 workflowgebundene und
0 manuelle Usecases statt 24 zu 26; für T01 verschiebt sich der Fokus damit
von fehlenden Workflow-Dateien auf echte Domänen-Retests und
Integrationsabdeckung.
Für BACHs eigene T01-Retest-Schiene ist außerdem jetzt wichtig:
`bach usecase run-all [workflow] [--dry-run]` bereitet Sammeltests
wirklich vor, kann ohne Workflow-Argument alle 50 Usecases abdecken und
markiert `last_tested` nur außerhalb von Dry-Runs.
Die erste Stufe der Cache-Invalidierung ist jetzt in BACHs Agent-Runtime
umgesetzt; für Skill-/Plugin-Reset-Hooks bleibt weitere Verdrahtung offen.
Neu bestätigt bleibt außerdem ein ergonomischer Workspace-/Pfadzugriff;
BACH deckt das mit `bach path` als strukturierter CLI-/API-Oberfläche ab.
Neu ergänzt ist außerdem eine maschinenlesbare Upgrade-Fläche:
`bach upgrade list/status/check --json` liefert strukturierte Versions-,
Release- und Drift-Payloads, sodass Release-Validierung und Dashboarding
nicht mehr auf Text-Scraping angewiesen sind.
Seit dem 2026-05-30 deckt `bach upgrade repair [--dry-run] [--version <tag>]`
nicht nur Manifest- und Datei-Versionen ab, sondern bootstrappt bei
leerem `distribution_releases` auch den aktuellen Release-Eintrag aus
README-/CHANGELOG-Metadaten. `bach upgrade check --json` liefert
`manifest_entries`, `release_entries`, `repair_recommended`,
`current_version` und `current_release_registered` jetzt konsistent auch
im normalen Drift-Pfad. Der Live-Check vom 2026-07-19 zeigt damit
4.792 geprüfte Dateien, 4.794 Manifest-Einträge, 2 Release-Einträge
und `current_release_registered=true` für `v3.13.0-bluesky`; 89
`missing_files` bleiben als getrennte Altlasten- und Distributionsspur sichtbar.
Neu nachgezogen ist außerdem, dass Scheduler-Doctor/Status/Jobliste und
der GUI-Daemon dieselbe kanonische BACH-Datenbank verwenden; der
Live-Check vom 2026-05-24 zeigt damit konsistent
`~/.bach/bach.db`.
Neu im Daily-Care-Lauf vom 2026-06-01 ist außerdem, dass weitere
Restpfade auf die kanonische `BACH_DB`-Oberfläche gehoben wurden:
`system/tools/mcp_server.py` nutzt jetzt dieselbe Shared-DB wie die
Handler, der DB-Viewer bevorzugt `BACH_DB` beziehungsweise
`~/.bach/bach.db`, und die verbleibenden Help-Texte benennen konsistent
`BACH_DB` statt `system/data/bach.db`.
Neu im Daily-Care-Lauf vom 2026-06-18 ist außerdem, dass jetzt auch der
Root-CLI-Vorpfad in `system/bach.py` dieselbe kanonische `BACH_DB`
nutzt: ActivityTracker, Session-Ticks, EOD-/Idle-Finalisierung und der
`folders`-Hilfspfad laufen nicht mehr gegen ein veraltetes
`system/data/bach.db`. Der Live-Retest zeigte danach wieder normale
Read-Only-Läufe für `bach task list --filter clutch`, `bach reflection
status`, `bach usecase run 50 --dry-run` und `bach --startup quick
--mode=silent --partner=codex`.
Neu im Daily-Care-Lauf vom 2026-06-19 ist zusätzlich, dass
`bach setup check` globale MCP-Installationen robuster über
`npm root -g` und direkte Paketpfade prüft, statt über langsamere
`npm list -g <paket>`-Aufrufe zu raten. Außerdem toleriert
`bach scheduler start --bg` jetzt deutlich langsamere Windows-/
OneDrive-PID-Erzeugung mit einer monotonic-basierten 12-Sekunden-
Deadline. Der heutige Retest bestätigte `test_setup_handler.py`,
`test_scheduler_handler.py`, `test_bach_paths.py`, den isolierten
Startup-Archivfilter, `bach setup check`, den kompletten
`test-agent`-Steuerzyklus sowie `task list --filter clutch`,
`reflection status` und `usecase run 50 --dry-run`.
Neu im Daily-Care-Lauf vom 2026-06-21 ist zusätzlich, dass
`system/hub/db_sync.py` ProSync-Transit-Backups aus OneDrive vor dem
Merge lokal unter `~/.bach/temp/prosync/` staged und problematische
Kandidaten nach Cloud-Timeouts oder `disk I/O error` für 30 Minuten in
`~/.bach/sync_state.json` deferiert. Dadurch blockieren fehlerhafte
Transit-Dateien Read-Only-CLI- und JSON-Befehle nicht mehr bei jedem
Startup erneut. Verifiziert wurden
`python -m pytest system/tests/test_db_sync_handler.py -q`
(`45 passed`), `python -m pytest system/tests/test_prosync_race.py -q`
(`3 passed`), ein echter `sync_on_start()`-Repro mit OneDrive-Timeout
sowie die anschließenden Smokes `python bach.py --startup quick
--mode=silent --partner=codex`, `python bach.py agent doctor test-agent
--json`, der vollständige `test-agent`-Steuerzyklus,
`python bach.py usecase run 50 --dry-run`, `python bach.py upgrade check
--json` und `python bach.py task list --filter clutch`.
Neu im Daily-Care-Lauf vom 2026-06-23 ist außerdem, dass der generische
Handler-Dispatch `dry_run` jetzt signatursicher statt per blindem
`TypeError`-Fallback weiterreicht, `bach --partner delegate --score`
die echte Scorer-Quelle (`clutch` vs. Legacy) aus dem Compat-Layer
meldet und der ProSync-Fail-soft-Pfad nur noch auf bekannte transiente
OneDrive-/SQLite-Fehler anspringt. Verifiziert wurden
`python -m pytest system/tests/test_core.py system/tests/test_partner_handler.py system/tests/test_startup_handler.py system/tests/test_db_sync_handler.py -q`
(`116 passed`) sowie die Smokes
`python bach.py --partner delegate "Migration pruefen" --score --dry-run`,
`python bach.py --startup --mode=text --dry-run` und
`python bach.py help partner`.
Etwas höher gerückt sind zudem deutlichere Recovery- und Startup-Hinweise
bei CLI-/Config-Fehlern sowie reproduzierbare Release-Validierung. Weiter
beobachtet, aber noch nicht priorisiert, sind vor allem
modellidentitätsbasierte Prompt-Injektion, bounded
`before_agent_finalize`-Retries und die Frage, welche Form von
Backend-Fallback-Semantik zu BACHs Multi-Partner-Architektur passt.

| ID | Thema | Status | Notiz |
|----|-------|--------|-------|
| SH-001 | CLI/API Self-Heal: `mem write`, `wiki read`, Task-ID bei `task add` | DONE | Implementiert und mit Unit-Tests abgesichert (2026-04-30) |
| SEC-PLUGIN-001 | Skill-/Plugin-/MCP-Install-Scanner | DONE (Stufe 1) | `skills install`, `plugins load` und lokale MCP-Config-Pfade scannen statisch, blockieren Code-Injection-Muster fail-closed und legen Quarantäne-Kopien mit `report.json` an |
| SEC-PLUGIN-002 | Manifest-first Plugin-Metadaten | TEILWEISE | `bach plugins inspect` liest Aktivierung, Capabilities, Provider-/Model-Catalogs und Setup-Metadaten ohne Runtime-Import; `plugins load` speichert diese Metadaten und blockiert fehlende Manifest-Dateireferenzen fail-closed |
| SEC-PLUGIN-003 | Fail-closed Tool-Setup-Checks | DONE | Plugin-Manifeste mit `shell`-/`desktop`-/`mcp`-Setupflächen brauchen jetzt `setup.fail_closed=true` plus passende `setup.checks`; `plugins inspect/load` blockieren unsichere Verträge vor Runtime-Code, und bestehende Claude Hook-/MCP-Config-JSONs werden vor Setup-Schreibzugriffen fail-closed validiert |
| SANDBOX-002 | Subprocess-Isolation | TEILWEISE | Capabilities/Allowlist (DONE): fail-closed Shell-Allowlist, DB-Persistenz, policy/allow/deny Ops, 72 Tests. Ressourcenlimit (offen, OS-spezifisch) |
| API-SURFACE-001 | Agent-/Prompt-API-Parität | DONE | `bach_api` exportiert jetzt die dokumentierten Module `agent`, `agents` und `prompt`; Agenten-Usecase per Regressionstest abgesichert |
| OPS-TELEM-001 | Low-cardinality Telemetrie | DONE | Implementiert 2026-09-16 (Task #1315): `core/telemetry.py` + Migration 041 + Handler `bach telemetry report/status/reset`. Counter: agent_starts/model_calls/tool_calls mit Label-Allowlist + Regex-Validierung (Fallback "other"), outcome ok/error/dummy/timeout, Tages-Aggregation, Serien-Cap 200/Tag, fail-silent, Opt-Out BACH_TELEMETRY_DISABLED=1. Hooks: AgentRuntime (_instantiate), Launcher (route), CLI Direct Execute (bach.py), Ollama (_ask). Keine Payloads/Prompts/Nutzerdaten |
| OPS-I18N-001 | i18n-Drift-Report & Layout-aware Scan | DONE | `bach lang report` prüft Manifest/Locale-Artefakte, liefert Fundstellen mit Datei/Zeile/Typ und scannt das aktuelle Layout inklusive HTML/JS/Markdown auf harte DE-Copy; `bach lang scan --namespace gui` nutzt jetzt dieselben gefilterten GUI-Fundstellen wie der Report, aktueller GUI-Live-Befund: 166 eindeutige Strings bei 253 Fundstellen und 0 offenen Einträgen (2026-06-12) |
| OPS-PATH-001 | Strukturierte Pfadoberfläche | DONE | `bach path` liefert kanonische System-/Workspace-/DB-Pfade, JSON-Ausgaben, Resolve-/Validate-Helfer und DB-Overrides für Operatoren, API und Automationen |
| OPS-CACHE-001 | Workspace-scoped Runtime-Cache-Invalidierung | DONE | `core.agent_runtime` trennt Registries jetzt pro `base_path`, lädt Agent-Module isoliert und invalidiert gecachte Instanzen automatisch bei Code-/Config-Änderungen |
| OPS-RECOVERY-001 | Agent-Preflight & Recovery-Hinweise | DONE | `bach agent doctor [name] [--json]` prüft Claude CLI, Laufzeitverzeichnisse, SKILL.md und stale PID-Dateien und liefert konkrete Start-/Recovery-Schritte |
| OPS-RECOVERY-002 | Scheduler-/Session-Preflight & Recovery-Hinweise | DONE | `bach scheduler doctor [--json]` und `bach scheduler session doctor [--json]` prüfen Skripte, PID-Zustand, DB-/Config-/Profil-Flächen, bereinigen stale PID-Dateien und liefern konkrete Start-/Recovery-Schritte |
| OPS-RUN-001 | Aktive Laufsteuerung langer Agenten-/Scheduler-Runs | TEILWEISE | `bach agent list/start/stop/pause/resume/checkpoint/steer/clear-steer/status --json` sowie `bach scheduler status/jobs/session status --json` liefern maschinenlesbare Operator-/Run-Status-Flächen ohne Idle-/EOD-Chatter; `bach chain pause/resume/steer` steuert llmauto-Ketten an sicheren Checkpoints, `bach agent pause/resume` ergänzt kooperative Pauseanforderungen für laufende Agenten mit verschachteltem `operator_control`-Snapshot (`pause_requested`, `pause_reason`, `pause_requested_at`, `pending_steer_count`, `latest_steer_message`, Dateipfade, `available_actions`) und direkter Spiegelung in `OPERATOR_NOTES.md`, `bach agent checkpoint` bestätigt sichere Agenten-Checkpoints jetzt explizit über `operator_checkpoint.json`, `last_checkpoint_at`, `last_checkpoint_message`, `latest_control_request_at` und `awaiting_checkpoint_ack`, `bach agent steer` kann Hinweise jetzt auch für gestoppte Agenten vormerken und spiegelt sie über `pending_operator_notes`, `latest_operator_note`, `queued_for_next_start` und `status=queued`, der nächste `bach agent start` übernimmt diese Queue bewusst weiter und injiziert vorgemerkte Hinweise direkt in die generierte Session-`CLAUDE.md`, `bach agent clear-steer` räumt veraltete Hinweis-Queues jetzt gezielt auf, `bach scheduler pause/resume/steer/clear-steer --json` ergänzt denselben Kontrollpfad jetzt scheduler-weit mit globaler Due-Job-Pause, Status-Snapshots und vorgemerkten Hinweisen für Job-/Chain-Läufe, llmauto importiert diese scheduler-weiten Hinweise beim echten Chain-Run jetzt aus `BACH_SCHEDULER_OPERATOR_STEER` in die reguläre Chain-Queue, sodass sie den nächsten sicheren Modell-Checkpoint wirklich erreichen, `bach scheduler session pause/resume/steer/clear-steer --json` liefert für profilbezogene Auto-Runs zusätzlich mutierende Kontrollantworten mit Queue-/Zeitstempel-Snapshots (`latest_steer_message`, `latest_steer_requested_at`), Agent-Starts tragen jetzt zusätzlich pro Lauf `permission_mode`, `allowed_tools` und `max_turns` als explizite Guardrails aus CLI oder SKILL-Frontmatter mit, und Doctor-/Status-Flächen markieren die veraltete pyautogui-Session-Automation jetzt sauber als deprecated samt `--force`-Guard; offen bleibt vor allem tieferes Active-Run-Steering innerhalb bereits laufender Scheduler- und Agenten-Innenschleifen sowie feinere per-Agent-Scope-Kontrolle |
| MEM-PROV-001 | Memory-/Wiki-Provenance Views | DONE | `bach memory provenance` und `bach wiki provenance` zeigen Quellen, Evidenzart, Personenbezug und Privacy-Hinweise; gemeinsame Heuristiken plus Smoke-/Self-Heal-Tests sichern das Verhalten ab |

---

### Prioritaet 1-3 — Alle erledigt (2026-03-02)

Alle Prio 1-3 Items wurden implementiert und in die "Abgeschlossene Bloecke" verschoben.

---

### Prioritaet 4 — Visionen & Experimente (nach Release)

| SQ | Thema | Status | Notiz |
|----|-------|--------|-------|
| SQ016 | Schwarm-LLM-Haiku-Experimente | DONE | Chain-Configs + Konzeptpapier (PIZZA v3.4.0) |
| SQ018 | Plan-Agent & Planungsprotokoll | DONE | JSON-Schema + CLI (PIZZA v3.4.0) |
| SQ028 | Multi-BACH (benannte Instanzen) | DONE | BACH_ROOT ENV, Pfade bereinigt (PIZZA v3.4.0) |
| SQ040 | Reminder-Injektor | DONE | DB + JSON-Fallback (PIZZA v3.4.0) |
| SQ042 | Meta-Feedback-Injektor | DONE | Pattern-DB Auto-Korrektur (PIZZA v3.4.0) |
| SQ044 | BACH-in-a-Database (Vision) | DONE | Konzeptpapier + Inventar (PIZZA v3.4.0) |
| SQ048 | Arbeitsmodi & 24h-Agent | DONE | 3 Modi + Session-Kontext (PIZZA v3.4.0) |
| SQ052 | Bridge Antwort-Modus & Server-Betrieb | DONE | FastAPI REST-API (PIZZA v3.4.0) |
| SQ054 | ResearchAgent BACH-Re-Integration | DONE | PubMed-API + Perplexity (PIZZA v3.4.0) |
| SQ055 | devSoftAgent fertigstellen | DONE | 6-Phasen, standalone (PIZZA v3.4.0) |
| SQ056 | llmauto Standalone finalisieren | DONE | pyproject.toml, BACH_AVAILABLE (PIZZA v3.4.0) |
| ENT-25 | _CHIAH + recludOS als Legacy veroeffentlichen | DONE | READMEs, RECLUDOS_ROOT eliminiert (PIZZA v3.4.0) |

---

## Softwareprojekt-Integrationen (KOMPLETT - 2026-03-01)

6 Integrations-Aufgaben aus der Analyse aller 11 Tools vs. BACH (73 Handler, 23 Experten, 25+ Services).

| Integration | Beschreibung | Status |
|-------------|-------------|--------|
| INT01 | LitZentrum -> `literatur.py` + Expert `literaturverwalter` | KOMPLETT |
| INT02 | HausLagerist V4 -> `haushalt.py` erweitern + Expert | KOMPLETT |
| INT03 | MediaBrain -> `media.py` + Expert `mediaverwalter` | KOMPLETT |
| INT04 | MasterRoutine -> Routine-Export-Skill | KOMPLETT |
| INT05 | UpToday -> Dashboard-Aggregator `bach today` | KOMPLETT |
| INT06 | ProFiler -> Dedup + Datenschutz-Ampel | KOMPLETT |

---

## Weitere abgeschlossene Bloecke (ehemals Prio 1-3)

| Block | SQ | Aufgabe | Status |
|-------|-----|---------|--------|
| — | SQ073 | Scheduler-Migration (Tables, ChainHandler, llmauto, GUI-Tabs) | KOMPLETT (95%) |
| — | SQ074 | marble_run -> llmauto portiert (7 Strategien, 13 Chain-Configs) | KOMPLETT |
| B27 | SQ014 | UC46 MediaBrain auf 100% gehoben | KOMPLETT |
| B28 | SQ017 | GUI: Scheduler-Tab + Chain-Tab im Dashboard | KOMPLETT |
| B29 | SQ038 | Inter-Instanz-Messaging (Registry + Messaging + Hook-Extension) | KOMPLETT |
| B31 | SQ047/SQ059 | Wissensindexierung / KnowledgeDigest | KOMPLETT |
| B33 | SQ051 | Stigmergy-API vollstaendig implementiert | KOMPLETT |
| B34 | SQ075 | USER.md Installer-Integration + bidirektionaler Sync | KOMPLETT |
| B35 | SQ076 | Secrets-Management Installer-Integration | KOMPLETT |
| B36 | SQ080 | ApiProber Timeout-Bug + Tests | KOMPLETT |
| B37 | SQ081 | n8n MCP-Server als optionale Installation | KOMPLETT |
| B38 | SQ010 | Foerderplaner-Extraktion (pdf_processor, ocr_service) | KOMPLETT |
| B40 | SQ027 | Alt-Tests in pytest portieren | KOMPLETT |
| — | SQ033 | BACH Mini (USMC-basiert) | KOMPLETT |
| — | SQ036 | Vernunftstests (12/12 bestanden) | KOMPLETT |
| — | SQ043 | Memory-Migration Stufe D (2046 Sessions + 1120 Triggers migriert, db.py Python-Support) | KOMPLETT |
| — | HQ8 | Installer: full-install Orchestrator + Pre-Flight-Checks | KOMPLETT |
| — | SQ014 | UC26/27: Overpass API + OSRM Routing-Integration (Score 50→75) | KOMPLETT |
| — | SQ011 | Pipeline-Framework: DB-Tabellen + Decision-Briefing Scanner + 2 Pipeline-Definitionen | KOMPLETT |
| — | — | ROADMAP-Konsolidierung (4 Dateien → 1) | KOMPLETT |
| B30 | SQ046 | Therapie-Skills: Trauma + Systemisch | DONE (Recherche, PIZZA v3.4.0) |
| B32 | SQ049 | Agenten autonomer machen | DONE (PortableAgent, PIZZA v3.4.0) |

---

## Abgeschlossene Phasen (BACH-internes Entwicklungsprotokoll)

### 0b.2 Release v3.2.0-butternut (KOMPLETT - 2026-02-28)

Grosse BUTTERNUT-Release mit Scheduler-Refactoring, Prompt-System, neuen Handlern und Portierungen.

**DB-Schema:**
- `daemon_jobs` -> `scheduler_jobs`, `daemon_runs` -> `scheduler_runs`
- 4 neue Tabellen: `prompt_templates`, `prompt_versions`, `prompt_boards`, `prompt_board_items`
- 8 Migrationen (012-020) nachgezogen

**Neue Handler:**
- `AgentLauncherHandler` (`bach agent`) - Agent-Ausfuehrung via CLI
- `PromptHandler` (`bach prompt`) - Prompt-CRUD mit Board-System

**SharedMemory-Erweiterungen:**
- `current-task`, `generate-context`, `conflict-resolution`, `decay`, `changes-since`

**Neue Infrastruktur:**
- `hub/_services/usmc_bridge.py` - USMC Bridge fuer Cross-Agent-Kommunikation
- bach:// URL-Resolution in llmauto-Prompts (`hub/url_resolver.py`)
- `tools/migrate_prompts.py` - 3-Quellen-Migration in DB

**Portierungen aus vanilla:**
- SharedMemoryHandler, ApiProberHandler, N8nManagerHandler, UserSyncHandler
- Stigmergy-Service

**Archivierungen:**
- marble_run -> `_archive/marble_run/`
- ATI SessionDaemon -> Ersetzt durch SchedulerService

### 0. Adaptionsfaehigkeit & Self-Extension (Phase 1-3 KOMPLETT, Phase 4 Stufe 2+3 GEPLANT)

**Phase 1: Quick Wins (KOMPLETT)**
- Registry Hot-Reload (`core/registry.py` reload-Methode)
- `bach skills create <name> --type <typ>` (5 Typen: tool, agent, expert, handler, service)
- `bach skills reload` (Hot-Reload ohne Neustart)

**Phase 2: Hook-Framework (KOMPLETT)**
- `core/hooks.py` - HookRegistry mit 14 Events
- `hub/hooks.py` - CLI-Handler (`bach hooks status/events/log/test`)

**Phase 3: Plugin-API (KOMPLETT)**
- `core/plugin_api.py` - PluginRegistry-Singleton
- `hub/plugins.py` - CLI-Handler (`bach plugins list/load/unload/tools/info/create`)

**Phase 4: Sandbox & Security - Stufe 1 Capability System (KOMPLETT)**
- `core/capabilities.py` - CapabilityManager mit 11 definierten Capabilities
- Trust-Level Enforcement: goldstandard/trusted/untrusted/blacklist

**Phase 4: Sandbox - Stufe 2 (KOMPLETT, 2026-09-12, Task #1071)**
- `core/sandbox.py` - SandboxLimits + run_isolated: Timeout mit
  Prozessgruppen-Kill, Memory-Limit zweischichtig (RLIMIT_AS im Kind +
  RSS-Watchdog im Elternprozess via psutil/`ps`-Fallback, weil macOS
  RLIMIT_AS nicht durchsetzt), RLIMITs fuer CPU/FSIZE/NPROC vorbereitet,
  Core-Dumps deaktiviert, Windows-Degradation auf Timeout-only
- `hub/sandbox.py` - alle Operationen (run/eval/test/shell) auf
  run_isolated umgestellt, neue Operation `limit [mb]`, Policy-Anzeige
  erweitert (Memory-Limit + Resource-Bounds)
- Nebenbefund gefixt: `_extract_base_command` Windows-Pfad-Parsing
  (shlex frass Backslashes; Test war auf POSIX pre-existing rot)
- Tests: `tests/test_core_sandbox.py` (21 Tests), 97/97 gruen

**Phase 4: Sandbox - Stufe 3 (OFFEN)**
- Stufe 3: Container-Isolation (Docker/chroot) — nicht begonnen
- Rollback bei fehlerhaften Erweiterungen

### Weitere abgeschlossene Phasen

| # | Phase | Bereich | Status |
|---|-------|---------|--------|
| 19 | Directory Restructuring v2.5 | agents/, connectors/, partners/ top-level | KOMPLETT |
| 1 | Zeit-System v1.1.83 | clock, timer, countdown, between, beat | KOMPLETT |
| 2 | Workflow-TUeV v1.1.83 | tuev status/check, usecase list/run | KOMPLETT |
| 3 | Memory-Konsolidierung | CONSOL_001-007, Code komplett, Tasks in DB | In Progress |
| 4 | GUI-Erweiterungen Phase 4 | 32 Templates, 16k+ LOC, Scheduler+Chain-Tabs | KOMPLETT |
| 5 | Steuer-Banking Integration | CAMT.053-Parser + CLBD-Saldenimport komplett (2026-09-12, MODULRUECKTRANSFER Stufe 4/Task 1220); Buchungs-Matching offen | PARTIAL |
| 6 | Data-Import-Framework | CSV/JSON Import, Schema-Erkennung | KOMPLETT |
| 7 | CLI-Handler Erweiterungen | contact, gesundheit, haushalt, steuer | KOMPLETT |
| 8 | Connector & Message-System v2.1 | Queue, Retry, Circuit Breaker, 3 Adapter | KOMPLETT |
| 9 | bach.py v2.0 Registry-Architecture | 1636->563 Zeilen, Auto-Discovery | KOMPLETT |
| 10 | MCP-Server v2.2.0 | 23 Tools, 8 Resources, 3 Prompts | KOMPLETT |

### Langfristige Ziele (P4)

**Headless AI-Sessions** — Tasks AI_001-AI_004 (KOMPLETT)
**Filesystem-Schutz** — Tasks FS_001-FS_004, Konzept: `../docs/CONCEPT_filesystem_protection.md`
**DB-Content-Sync** — Task SYNC_004 (in Progress), Konzept: `../docs/CONCEPT_db_content_sync.md`
**BACH als anbietbarer MCP-Server** — Bundle-Split + ControlCenter-Control-Plane (VISION/OFFEN), Detail-Sektion am Dokumentende

---

## Abgeschlossene Meilensteine

| Phase | Bereich | Abschluss |
|-------|---------|-----------|
| 1-3 | Autonomie, Funktionalitaet, Dashboard | 2026-01 |
| 4 | Session, Token, GUI, Prompt-Generator | 2026-01 |
| 5 | Integration Services | 2026-01 |
| 6.1-6.2 | Steuer Phase 1-2, Workflows | 2026-01 |
| 8 | Mail-Profil-System | 2026-01 |
| 10 | Dokumenten-Scanner/Inbox | 2026-01 |
| 11 | JSON-zu-DB Migration | 2026-01 |
| 12 | bach.py v2.0 Registry-Architecture | 2026-02 |
| 13 | Connector Runtime + Voice Service | 2026-02 |
| 14 | Message-System Upgrade (Queue, Retry, API) | 2026-02 |
| 15 | MCP-Server v2.2 (23 Tools, 8 Resources, 3 Prompts) | 2026-02 |
| 16 | BachFliege/BachForelle Analyse + Archivierung | 2026-02 |
| 17 | Email-Handler (Gmail API, Draft-Safety) | 2026-02 |
| 18.1 | Self-Extension Quick Wins | 2026-02 |
| 18.2 | Hook-Framework (14->16 Events) | 2026-02 |
| 18.3 | Plugin-API | 2026-02 |
| 18.4 | Capability System Stufe 1 | 2026-02 |
| 19 | Directory Restructuring v2.5 | 2026-02 |
| 20 | BUTTERNUT v3.2.0 | 2026-02 |
| INT01-06 | Softwareprojekt-Integrationen (6 Tools) | 2026-03 |
| B31 | KnowledgeDigest / Wissensindexierung | 2026-03 |
| B35 | Secrets-Management | 2026-03 |
| B38 | Foerderplaner-Extraktion | 2026-03 |
| B40 | Alt-Tests pytest-Portierung | 2026-03 |
| — | BACH Mini (USMC-basiert) | 2026-03 |
| SQ073 | Scheduler-Migration + ChainHandler | 2026-03 |
| SQ074 | marble_run -> llmauto (7 Strategien, 13 Configs) | 2026-03 |
| B27 | UC46 MediaBrain 100% | 2026-03 |
| B28 | GUI: Scheduler-Tab + Chain-Tab | 2026-03 |
| B29 | Inter-Instanz-Messaging | 2026-03 |
| B33 | Stigmergy-API | 2026-03 |
| B34 | USER.md Installer-Integration | 2026-03 |
| B36 | ApiProber Timeout-Fix + Tests | 2026-03 |
| B37 | n8n optionale Installation | 2026-03 |
| SQ036 | Vernunftstests (12/12) | 2026-03 |
| — | ROADMAP-Konsolidierung | 2026-03 |
| — | GitHub PUBLIC + Tags | 2026-03 |
| — | GUI Phase 4 (32 Templates) | 2026-03 |
| SQ043 | Memory-Migration Stufe D | 2026-03 |
| HQ8 | Installer Non-interaktiv | 2026-03 |
| SQ014 | UC26/27 Overpass + OSRM | 2026-03 |
| SQ011 | Pipeline-Framework + Decision-Briefing | 2026-03 |

~165+ Tasks abgeschlossen in Phase 1-20 + Post-Release-Bloecke.

### Abgeschlossene Release-Meilensteine (Strawberry v3.1.6)

| Meilenstein | Version | Status |
|-------------|---------|--------|
| HQ0 DB-Konsolidierung | — | 142 Tabellen |
| HQ1 Dateizuordnung (dist_type) | — | CORE/TEMPLATE/USER |
| HQ2 Distribution-System | — | distribution.py v1.0.0 |
| HQ3 Strawberry Build | v3.1.6 | 669 Dateien, 99.0% pytest |
| HQ4 Integritaet & PII | — | 0 PII-Leaks |
| HQ5 Nutzertest | — | 83.3% EXCELLENT |
| HQ6 Reset/Restore | — | 3 Varianten, 15/15 Tests |
| HQ7 Neuinstallation | — | 3 Varianten definiert & getestet |
| HQ8 Installer-Workflow | — | ENT-45 3D-Modell (Phase 1-2+4) |
| HQ9 GitHub-Vorbereitung | — | 7/7 Go-Kriterien erfuellt |
| SQ027 Testabdeckung | — | 390/391 (99.7%) |
| SQ014 Usecase-Coverage | — | 50/50 (100%), Score 80.0% |

> Vollständige Erledigungsliste: in dieser Roadmap und im `CHANGELOG.md` öffentlich zusammengefasst.

---

## Architektur-Uebersicht

```
                        BACH v2.5 GESAMTARCHITEKTUR
  ========================================================================

  USER-INTERFACES
    CLI (bach.py)  |  GUI (gui/server.py)  |  API (headless:8001)  |  MCP
  ========================================================================
                                |
  HUB LAYER (hub/*.py)
    System:    startup, shutdown, status, backup, tokens, inject, scan
    Domain:    steuer, abo, haushalt, gesundheit, contact, calendar, routine
    Data:      task, memory, db, session, logs, wiki, docs, inbox
    AI:        agent (launcher), partner, scheduler, ollama, ati
    Comm:      connector, messages (Queue, Retry, Circuit Breaker)
    Prompts:   prompt (templates, versions, boards) [NEU v3.2]
    Memory:    shared_memory + USMC Bridge [NEU v3.2]
  ========================================================================
              |                     |                      |
  AGENTS LAYER            TOOLS LAYER              DATA LAYER
    agents/ (ATI, 4+)      c_ocr_engine.py          bach.db (Unified DB)
    agents/_experts/ (14)  data_importer.py          prompt_templates [NEU]
    skills/_services/      folder_diff_scanner.py    scheduler_jobs [NEU]
     (daemon, connector,   doc_search.py             Dateisystem
     document, voice,      mcp_server.py             (../user/, memory/,
     mail, market,         migrate_prompts.py [NEU]   logs/, help/)
     stigmergy [NEU])      url_resolver.py [NEU]     Externe Ordner/Inbox
    skills/workflows/
     (.md)
  ========================================================================
              |                                        |
  PARTNER LAYER                             CONNECTOR LAYER
    partners/claude/                          connectors/ (3+)
    partners/gemini/                          Telegram, Discord
    partners/ollama/                          HomeAssistant
    USMC Bridge [NEU]                         (Signal, WhatsApp geplant)
  ========================================================================

  DATENFLUSS:  CLI/GUI/API --> Hub --> Agents/Skills/Tools --> DB/Files/Partners
  PRINZIPIEN:  CLI First | Systemisch | dist_type | Idempotent
```

> Detaillierte Architektur-Diagramme: `../docs/ARCHITECTURE_DIAGRAMS.md`

---

## Konzept-Index

| Bereich | Konzept-Datei |
|---------|---------------|
| Memory-Konsolidierung | `skills/docs/docs/docs/help/consolidation.txt` |
| Strategische Dokumente | `skills/docs/docs/docs/help/strategic.txt` |
| Drei Handler-Systeme | `../docs/CONCEPT_three_handlers.md` |
| DB-Content-Sync | `../docs/CONCEPT_db_content_sync.md` |
| Filesystem-Schutz | `../docs/CONCEPT_filesystem_protection.md` |
| Inbox-Scanner | `../docs/CONCEPT_inbox_folders_format.md` |
| Message-System Upgrade | `../docs/PLAN_MESSAGE_SYSTEM_UPGRADE.md` |
| Systemisch-First | `../docs/WICHTIG_SYSTEMISCH_FIRST.md` |
| Distribution-System | `data/schema_distribution.sql` |
| Architektur-Diagramme | `../docs/ARCHITECTURE_DIAGRAMS.md` |
| Policy-Entscheidungen | In ROADMAP-/CHANGELOG-Historie öffentlich konsolidiert; interne ENT-Details bleiben privat |
| BACH als MCP-Server (Machbarkeit) | ROADMAP-Sektion „BACH als anbietbarer MCP-Server" |

---

## Changelog (komprimiert)

| Version | Datum | Aenderung |
|---------|-------|----------|
| **4.3.63** | 2026-09-10 | **Daily Care & Dev Check: Test-Suite stabilisiert (123 passed in `test_self_heal_handlers.py`, `test_memory_working_cleanup.py`, `test_registry_watcher.py`, `test_smoke.py`), `BaseHandler` _canonical_db für Repo-Root/Tests gehärtet, `RestoreHandler` & `WikiHandler` gegen fehlende Manifest-/Artikel-Tabellen resilient gemacht. Agent-Doctor (`ati`, `entwickler`), Dry-Run-Start und Registry-Check verifiziert. Doku-Report erstellt (2102 Dokumente geprüft, 0 veraltet >60d); Memory-Analyse (146 Working-Einträge) und Decay-Smokes grün. Tasks 1199, 1201, 1202, 1212 abgeschlossen.** |
| **4.3.62** | 2026-07-19 | **Live-Release-Katalog auf `v3.13.0-bluesky` versiegelt: `bach upgrade repair --version v3.13.0-bluesky --json` hebt den aktiven Release-Katalog auf 2 Einträge und `bach upgrade check --json` meldet jetzt Stable/Latest `v3.13.0-bluesky`, `current_release_registered=true`, `repair_recommended=false` und `local_modifications=0`. Zusätzlich wurden `test-agent`-Doctor/Start-Dry-Run sowie Usecase 50 erneut verifiziert. OpenClaw wurde auf Stable `2026.7.1` und Prerelease `2026.7.2-beta.3` nachgezogen; besonders relevant bleiben owning-host Terminal-Resume, guided Setup, externe Supervisor-Handoffs und Recovery-Härtung.** |
| **4.3.61** | 2026-07-18 | **Task 1177 geschlossen: `memory session` speichert den Bericht einer offenen Session jetzt ohne `ended_at`; der nachfolgende Shutdown beendet dieselbe Zeile und vermeidet dadurch den reproduzierten `UNIQUE(session_id)`-Konflikt. Verifiziert wurden die fokussierte Memory-/Shutdown-Suite (`92 passed`), `test-agent`-Doctor und Start-Dry-Run sowie Usecase 50. OpenClaw bleibt bei Stable `2026.7.1`; das neue Prerelease `2026.7.2-beta.2` bestätigt MCP-Isolation, Task-Ledger, Remote-Worker und Recovery und ergänzt versionierte externe Supervisor-Handoffs sowie begrenzte Prozess-/Netzwerk-Cleanups.** |
| **4.3.60** | 2026-07-16 | **Geisterdatenbank-Tasks 1163/1167 nach Task-1165-Readback geschlossen: Die zentrale AST-Regel blockiert neue `bach.db`-Eigenkonstruktionen und die fokussierte Suite steht bei 63 grünen Tests; Agent-Doctor/Start-Dry-Run und Usecase 50 bleiben grün. OpenClaw auf Stable `2026.7.1` / Prerelease `2026.7.2-beta.1` abgeglichen; passende Beobachtungspunkte sind session-lokale MCP-Isolation, task-ledger-basierte Cron-Historie und Remote-Worker-Routing.** |
| **4.3.59** | 2026-07-13 | **Task 1165 nach unabhängiger Zertifizierung geschlossen: Rund 70 DB-Nutzer folgen jetzt der zentralen `hub.bach_paths`-Registry; die Pfadregressionen stehen bei 61 grünen Tests, Agent-Doctor/Start-Dry-Run und Usecase 50 sind grün. OpenClaw auf Stable `2026.6.11` / Prerelease `2026.7.1-beta.6` abgeglichen; Upgrade-Katalog für `v3.13.0-bluesky` bleibt bis zur Manifest-/Privacy-Bereinigung bewusst unversiegelt.** |
| 1.0-1.5 | 2026-01 | Phase 1-3 (Autonomie, Funktionalitaet) |
| 2.0 | 2026-01-24 | Phase 4-11 konsolidiert |
| 2.1 | 2026-01-25 | Erledigte Phasen zusammengefasst |
| 3.0 | 2026-01-25 | Transformation zu strategischem Dokument |
| 3.1 | 2026-01-28 | Systemisch-First Prinzip, Import-Framework, CLI-Handler |
| **3.2** | 2026-01-30 | **Zeit-System (Clock/Timer/Countdown/Between/Beat), Workflow-TUeV** |
| **3.3** | 2026-02-08 | **bach.py v2.0 Registry, Connector Runtime, Message-System v2.0** |
| **3.4** | 2026-02-08 | **MCP v2.2 (23 Tools), Email-Adapter, BachFliege/BachForelle archiviert** |
| **3.5** | 2026-02-13 | **Self-Extension: Skills Create/Reload, Hook-Framework (14 Events), Email-Handler** |
| **3.6** | 2026-02-13 | **Capability System Stufe 1: 11 Caps, Trust-Enforcement, Audit-Log** |
| **3.7** | 2026-02-13 | **Directory Restructuring v2.5** |
| **3.8** | 2026-02-28 | **BUTTERNUT v3.2.0: Scheduler, Prompt-System, USMC Bridge** |
| **4.0** | 2026-03-01 | **Konsolidierung: BACH_Dev/ROADMAP.md + Post-Release-Prios integriert, INT01-06 + B31/B35/B38/B40/BACH Mini als KOMPLETT markiert** |
| **4.1** | 2026-03-01 | **Verifizierung: Alle Items gegen Code geprueft. SQ073/074/036/051/075/080/081 + B27-29/33-34/36-37 als KOMPLETT. GitHub PUBLIC. GUI Phase 4 KOMPLETT.** |
| **4.2** | 2026-03-02 | **Prio 1-3 erledigt: SQ043 Memory-Migration (2046+1120 Datensaetze), HQ8 Installer (full-install+preflight), SQ014 UC26/27 (Overpass+OSRM), SQ011 Pipeline-Framework (DB+Scanner+Definitionen). Nur noch Prio 4 offen.** |
| **4.3** | 2026-04-30 | **Security-/Plugin-Härtung aus OpenClaw-Abgleich: Scanner, MCP-Allowlist, API-Parität als neuer Fokusblock.** |
| **4.3.1** | 2026-05-01 | **OpenClaw `2026.4.29` abgeglichen; SEC-PLUGIN-001 Stufe 1 mit Quarantäne-Reports abgeschlossen; OPS-RUN-001 und MEM-PROV-001 ergänzt.** |
| **4.3.2** | 2026-05-06 | **OpenClaw `2026.5.4` gegengeprüft; SEC-PLUGIN-003 mit fail-closed Setup-Guards für Shell/Desktop/MCP in Plugin-Manifests plus bestehende Claude-Config-Validierung abgeschlossen; `bach_api` für Editable-Install/Root-Import nachgezogen.** |
| **4.3.3** | 2026-05-07 | **Usecase-Runner gegen Kategorie-/Pfad-Lücken gehärtet (`bach usecase run` fällt bei fehlender Workflow-Datei nicht mehr hart aus); öffentliche Release-Planungsreferenzen bereinigt; OpenClaw-Abgleich auf `2026.5.5` aktualisiert.** |
| **4.3.4** | 2026-05-07 | **Registry-Watcher auf aktuelles Skills-/Tools-Layout und Startup-Selbstcheck ausgerichtet: rekursive Layout-Scans, Trennung von actionable vs. stale/historical Eintraegen und keine False-Positive-Warnung mehr bei sauberem Core-Bestand.** |
| **4.3.5** | 2026-05-07 | **Agent-Start loest Experten-Display-Names jetzt auch dann korrekt ueber `skill_path` auf, wenn DB-Name und Skill-Verzeichnis abweichen (`Theodor` -> `steuer`); Release-/QA-Notizen an den verifizierten Stand angepasst.** |
| **4.3.6** | 2026-05-08 | **`bach --maintain docs report` wieder funktionsfähig gemacht (Subcommand-Passthrough statt hartem `check`-Prefix), Regressionstest ergänzt und OpenClaw-Abgleich auf `2026.5.7` nachgezogen.** |
| **4.3.7** | 2026-05-08 | **MEM-PROV-001 abgeschlossen: `bach memory provenance` und `bach wiki provenance` liefern heuristische Quellen-/Privacy-Sichten; Task `#1119` geschlossen sowie CLI-Hilfe und Regressionstests ergänzt.** |
| **4.3.8** | 2026-05-09 | **Daily-Care-Verifikation und Control-Plane-Nachzug: strukturierte `bach_api`-/Provenance-Smokes gegen die Live-Instanz bestätigt, generischer CLI-Dispatch reicht `--dry-run` wieder korrekt an Handler weiter (`bach agent ... --dry-run`) und Agent-/Scheduler-Statusflächen liefern jetzt sauberes JSON (`bach agent ... --json`, `bach scheduler ... --json`).** |
| **4.3.9** | 2026-05-10 | **ATI-Scanner erweitert; Agent-Runtime-Caches jetzt pro `base_path` gescoped und bei Code-/Config-Änderungen invalidiert; `--json`-Ausgaben bleiben trotz ProSync sauber; `bach_api` nutzt für strukturierte Memory-Schreibpfade denselben kanonischen DB-Pfad wie die Reader; `bach seal status` funktioniert wieder; OpenClaw-Referenzstand auf GitHub Releases `2026.5.6` plus GHCR `2026.5.7-slim` präzisiert.** |
| **4.3.10** | 2026-05-11 | **`bach path` modernisiert: strukturierte JSON-/Resolve-/Validate-/Override-Oberfläche auf Basis der zentralen Pfad-Registry, runtime-saubere DB-Nutzung und OpenClaw-Abgleich plus `oc-path`/`openclaw path`-Ergonomie nachgezogen.** |
| **4.3.11** | 2026-05-11 | **Windows-Agentenstart auf langlebige Konsolen-PIDs umgestellt, damit Status/Stop echte Agenten-Sessions tracken; Agent-/Scheduler-JSON-Flächen um `available_actions`, Agenten zusätzlich um `runtime_seconds` erweitert; OpenClaw-Abgleich auf die reale Releases-/GHCR-/Beta-Divergenz nachgeschärft.** |
| **4.3.12** | 2026-05-11 | **OPS-RUN-001 auf llmauto-Ketten vertieft: `bach chain pause/resume/steer` steuert sichere Checkpoints, Status zeigt vorgemerkte Pause-/Steer-Anfragen, `bach path` ist im normalen CLI-Dispatch wieder fehlerfrei importierbar, und der OpenClaw-Abgleich wurde auf Stable `2026.5.7`, Beta `2026.5.10-beta.3` plus GHCR `2026.5.10-beta.2-slim` korrigiert.** |
| **4.3.13** | 2026-05-12 | **Registry-Watcher auf den kanonischen BACH-DB-Pfad gehärtet, damit `bach --maintain registry` im echten `system/`-Root nicht mehr gegen eine veraltete `system/data/bach.db` läuft; OpenClaw-Abgleich auf Stable `2026.5.7`, sichtbares Prerelease `2026.5.10-beta.5` und GHCR `2026.5.12-beta.1-slim` aktualisiert.** |
| **4.3.14** | 2026-05-13 | **Registry-Watcher dedupliziert doppelte `valid`-/`stale`-/`external`-Treffer aus mehrfachen DB-Zeilen, sodass `bach --maintain registry check --json` wieder realistische Stale-Zahlen liefert; Working-Memory-Cleanup bleibt über den historischen `cleanup()`-Pfad startup-kompatibel; `bach agent doctor [name] [--json]` ergänzt konkrete Agent-Preflights und Recovery-Hinweise; OpenClaw-Abgleich auf Stable `2026.5.7`, sichtbares Prerelease `2026.5.12-beta.4` und GHCR `2026.5.12-beta.4-slim` nachgezogen.** |
| **4.3.15** | 2026-05-14 | **Financial-Mail-Servicepfade auf das aktuelle `hub/_services`-Layout vereinheitlicht: GUI liest das Schema wieder vom echten Mail-Service, das Daemon-Profil startet `hub/_services/mail/mail_service.py`, die llmauto-Finanz-Mail-Chain verweist auf die aktuellen Kommandos und das Service-SKILL dokumentiert denselben Pfad konsistent.** |
| **4.3.16** | 2026-05-14 | **OpenClaw-Abgleich auf Stable `2026.5.7` plus paketverifiziertes GHCR `2026.5.12-beta.7-slim` aktualisiert; verbleibende Session-Daemon-/Mail-Service-Doku auf `hub/_services/...` nachgezogen; Startup-, Agent-Doctor-, Dry-Run-, Registry- und Financial-Mail-Regressions-Smokes sowie die gezielte pytest-Suite erneut grün verifiziert.** |
| **4.3.17** | 2026-05-14 | **Startup-Ressourcenübersicht auf das aktuelle Layout gehärtet: `hub/startup.py` zählt Agenten, Skills und Hilfe-Dateien jetzt wieder über `agents/`, `docs/help/` und die kanonische DB statt über veraltete `skills/_agents`-/`help`-Pfade; Live-Verifikation mit `bach --startup quick --mode=silent --partner=codex`, `bach agent doctor ati --json`, echtem `bach agent start ati`, `bach agent status --json`, `bach agent stop ati`, `bach upgrade docs --dry-run` und gezielter Self-Heal-Regression ist grün.** |
| **4.3.18** | 2026-05-15 | **Usecase-Runner verarbeitet Legacy-Klartext in `test_input`/`expected_output` wieder rückwärtskompatibel, sodass ältere Testfälle wie `#12 Irreguläre Kosten Vorschau` nicht mehr mit `JSON-Fehler` abbrechen; OpenClaw-Abgleich auf Stable `2026.5.12`, sichtbares Prerelease `2026.5.14-beta.1` und paketverifiziertes GHCR `2026.5.14-beta.1-slim` aktualisiert.** |
| **4.3.19** | 2026-05-15 | **Operator-Preflights auf Scheduler/Session erweitert: `bach scheduler doctor [--json]` und `bach scheduler session doctor [--json]` prüfen Skripte, PID-Zustand, DB-/Config-/Profil-Flächen, räumen stale PID-Dateien auf und liefern konkrete Recovery-/Start-Hinweise; README, Hilfe und Release-Planung auf den verifizierten OpenClaw-Stand plus die neuen Diagnoseschritte nachgezogen.** |
| **4.3.20** | 2026-05-15 | **`doc_update_checker.py` auf das aktuelle Layout gehärtet: `bach --maintain docs report` scannt jetzt auch `docs/help/*.txt`, `hub/_services/` und Root-Dokumente mit konsistenten Pfaden, erkennt veraltete `hub/handlers/*.py`- sowie `skills/_services/<service>/`-Referenzen ohne bereits korrekte `hub/_services/...`-Pfade zu beschädigen; ergänzend importiert `scheduler.py` `sqlite3` wieder explizit, und die verifizierte OpenClaw-Spitze wurde auf Stable `2026.5.12`, sichtbares Prerelease `2026.5.14-beta.1`, `latest`-Container `2026.5.12-slim` sowie GHCR-Versionsseite `2026.5.14-beta.2-slim` nachgezogen.** |
| **4.3.21** | 2026-05-16 | **Agent- und Session-Kontrollflächen für Automationen vertieft: `bach agent start/stop --json` liefern jetzt strukturierte Operator-Antworten inklusive Zielauflösung, Status und Laufzeit-Metadaten; `bach agent steer` bestätigt sich als Operator-Notiz-Bridge mit `pending_operator_notes`/`OPERATOR_NOTES.md`; neu ergänzt `bach scheduler session clear-steer` eine explizite Queue-Bereinigung für profilbezogene Auto-Runs, und fehlgeschlagene Session-Trigger verlieren vorgemerkte Steering-Hinweise weder im manuellen CLI-Pfad noch im Hintergrund-Daemon mehr. Hilfetexte, Smokes und Regressionstests wurden nachgezogen, und der OpenClaw-Abgleich wurde auf Stable `2026.5.12`, sichtbares Prerelease `2026.5.16-beta.1`, den Release-Feed `2026.5.12-beta.8`, die aktuelle Paket-/GHCR-Tag-Linie `2026.5.16-beta.1-slim` sowie die offizielle `beta -> latest`-Fallback-Regel mit zusätzlichen Signalen zu per-Agent-MCP-Scopes, MIME-Sniffing und Cron-Fallback-Semantik aktualisiert.** |
| **4.3.22** | 2026-05-17 | **Agenten- und Session-Steuerflächen nachgeschärft: `bach agent clear-steer [name] [--json]` bereinigt veraltete oder erledigte Operator-Hinweis-Queues jetzt explizit, Agent-JSON-Flächen exponieren zusätzlich `latest_operator_note` und `latest_operator_note_at`, und `bach scheduler session doctor/status/start/trigger/profiles` markieren die veraltete pyautogui-Session-Automation jetzt konsistent als deprecated samt `--force`-Guard und empfohlenen Ersatzpfaden. Hilfetexte, README, Smokes und Regressionstests wurden nachgezogen, und der OpenClaw-Abgleich wurde auf Stable `2026.5.12`, sichtbares Prerelease `2026.5.16-beta.4` sowie die aktuelle GitHub-Paket-/GHCR-Tag-Linie `2026.5.16-beta.4-slim` aktualisiert.** |
| **4.3.23** | 2026-05-18 | **`bach upgrade --check` ist jetzt produktiv: Der Handler trennt aktuelle Dateien, auf ältere bekannte Versionen zurückfallende Upgrade-Kandidaten, lokale Drift und fehlende versionierte Dateien sauber und degradiert bei leerem `dist_file_versions`-Bestand mit einer expliziten Info statt Platzhaltertext. Testsuite (`test_upgrade_handler.py`) und Agenten-Smokes (`agent doctor/start/status`) wurden erneut verifiziert, und der OpenClaw-Abgleich wurde auf Stable `2026.5.12`, sichtbares Prerelease `2026.5.16-beta.6` sowie die aktuelle GitHub-Paket-/GHCR-Tag-Linie `2026.5.16-beta.6-slim` nachgezogen.** |
| **4.3.24** | 2026-05-18 | **Session-Kontrollflächen für Automationen vervollständigt: `bach scheduler session pause/resume/steer/clear-steer --json` liefern jetzt strukturierte Antworten mit aktuellem Profil-Snapshot, `available_actions`, Queue-Länge sowie `latest_steer_message` und `latest_steer_requested_at`; Hilfetexte und READMEs wurden nachgezogen, gezielte Scheduler-/Self-Heal-Tests erneut grün verifiziert, und der OpenClaw-Abgleich wurde auf Stable `2026.5.12`, sichtbares Prerelease `2026.5.16-beta.7` sowie die aktuelle GitHub-Paket-/GHCR-Tag-Linie `2026.5.16-beta.7-slim` aktualisiert.** |
| **4.3.25** | 2026-05-18 | **Agentenstarts tragen jetzt explizite Laufzeit-Guardrails: `bach agent start` akzeptiert `--permission-mode`, `--allowed-tools` und `--max-turns`, liest dieselben Defaults optional aus `agent_runtime`-Frontmatter in `SKILL.md`, und Agent-JSON-/Statusflächen spiegeln die aktive Policy sowie Runtime-Defaults maschinenlesbar mit. Hilfetexte, README, gezielte Agenten-Usecases (`doctor/start/status/steer/clear-steer/stop`) und die Regressionstests wurden erneut grün verifiziert; der OpenClaw-Abgleich wurde auf Stable `2026.5.12`, sichtbares Prerelease `2026.5.16-beta.7` sowie die weiterhin um eine Beta hinterherlaufende GitHub-Paketlinie `2026.5.16-beta.6-slim` nachgezogen.** |
| **4.3.26** | 2026-05-19 | **`bach lang report` ergänzt eine explizite i18n-Driftfläche für Release-Artefakte und harte UI-Copy; der Report liefert jetzt auch `--surface`/`--limit`, konkrete Fundstellen mit Datei/Zeile/Typ sowie Occurrence-/Tracking-Zähler, und `bach lang scan` folgt dem aktuellen Layout (`docs/help`, `gui/templates`, `gui/static/js`, `agents/`, `skills/workflows`, `tools/`) inklusive HTML-, JS- und Markdown-Flächen. Regressionstests (`test_lang_handler.py` -> 106 grün, `test_smoke.py -k "lang_report or lang_list or agent_doctor_json or scheduler_session_doctor_json"` -> 4 grün) sowie Live-Smokes (`bach lang report --json`, `bach agent doctor ati --json`, echter Agent-Start/Steer/Clear/Stop-Zyklus für `ati`, `bach usecase run 12 --dry-run`) wurden verifiziert; der OpenClaw-Abgleich wurde auf Stable `2026.5.18`, sichtbares Prerelease `2026.5.19-beta.1`, Paketlinie `2026.5.19-beta.1-slim` und stabiles `latest=2026.5.18-slim` aktualisiert.** |
| **4.3.27** | 2026-05-20 | **`bach lang report` filtert im GUI-Surface jetzt technisches JavaScript-Rauschen wie DOM-IDs, API-Pfade und Console-Strings, extrahiert eingebettete HTML-Texte aus JS verlässlicher und erkennt `Allgemein` zusätzlich als deutschen UI-Begriff. Die gezielten Regressionen (`test_lang_handler.py` -> 108 grün, `test_smoke.py -k "lang_report or agent_doctor_json or scheduler_session_doctor_json"` -> 3 grün, `test_scheduler_handler.py -k "session_pause or session_resume or session_steer or session_clear_steer or session_doctor"` -> 20 grün, `test_agent_launcher_handler.py` -> 66 grün) sowie Live-Smokes (`bach lang report --json`, `bach lang report --surface gui --json`, `bach agent doctor ati --json`, echter `bach agent start ati --json` plus `status`/`steer`/`clear-steer`, `bach scheduler session doctor --json`, `bach upgrade check`) wurden erneut verifiziert. Der OpenClaw-Abgleich wurde auf Stable `2026.5.18`, sichtbares Prerelease `2026.5.19-beta.2`, Paketlinie `2026.5.19-beta.2-slim`, zusätzliche `2026.5.19-alpha.1-slim`-Builds und stabiles `latest=2026.5.18-slim` aktualisiert.** |
| **4.3.28** | 2026-05-20 | **Scheduler-weite Operator-Steuerung nachgezogen: `bach scheduler pause/resume/steer/clear-steer --json` liefert jetzt strukturierte Kontrollantworten samt `operator_control`-Snapshot, der GUI-Scheduler-Daemon respektiert globale Pausen für fällige Jobs und reicht vorgemerkte Hinweise über `BACH_SCHEDULER_OPERATOR_STEER` auch an Job-/Chain-Läufe weiter. Hilfe, README und Release-Planung wurden auf den verifizierten OpenClaw-Stand vom 2026-05-20 (Stable `2026.5.18`, sichtbares Prerelease `2026.5.19-beta.2`, zusätzliche Paketlinie `2026.5.19-alpha.1-slim`, `latest=2026.5.18-slim`) nachgezogen; gezielte Regressionen (`test_scheduler_handler.py`, `test_daemon_service.py`, `test_self_heal_handlers.py`, `test_smoke.py`) sowie Live-Smokes für Agent- und Scheduler-Controls, `bach usecase run 12 --dry-run` und `bach usecase run 41 --dry-run` liefen erneut grün.** |
| **4.3.29** | 2026-05-20 | **Agenten-Vorstart-Steering ergänzt: `bach agent steer` kann Hinweise jetzt auch für gestoppte Agenten vormerken, `bach agent list/status --json` spiegeln dafür `queued_for_next_start` und `status=queued`, und der nächste `bach agent start` übernimmt die Queue statt sie still zu löschen. Hilfetexte, README und Release-Planung wurden auf diese Kontrollfläche sowie den verifizierten OpenClaw-Stand mit Stable `2026.5.18`, sichtbarem Prerelease `2026.5.19-beta.2`, Paketlinie `2026.5.19-beta.2-slim` plus `-amd64`/`-arm64`, zusätzlicher `2026.5.19-alpha.1-slim`-Linie und stabilem `latest=2026.5.18-slim` nachgezogen; gezielte Regressionen (`test_agent_launcher_handler.py` -> 66 grün, `test_smoke.py -k "agent_steer_prelaunch_json or agent_start_dry_run_json or agent_doctor_json or agent_list_json"` -> 4 grün) sowie Live-Smokes (`clear-steer` -> `steer` -> echter `start` -> `status` -> `stop`) wurden erneut verifiziert.** |
| **4.3.30** | 2026-05-21 | **Agentenstarts übernehmen Vorstart-Hinweise jetzt nicht nur als Queue, sondern injizieren sie direkt in die generierte Session-`CLAUDE.md`; der Startprompt verweist außerdem explizit auf sichere Checkpoints für spätere `OPERATOR_NOTES.md`-Updates. Hilfe, README, CHANGELOG, ROADMAP und `NEXT_RELEASE` wurden auf diese Vertiefung sowie den verifizierten OpenClaw-Stand vom 2026-05-21 (Stable `2026.5.19`, sichtbares Prerelease `2026.5.20-beta.2`, sichtbare Paketlinie `2026.5.20-beta.1-slim`, stabiles `latest=2026.5.19-slim`) nachgezogen; gezielte Regressionen und Live-Smokes für Agenten-Start/Steer/Usecases wurden erneut gefahren.** |
| **4.3.31** | 2026-05-21 | **Upgrade-Flächen auf JSON-Parität gehoben: `bach upgrade list/status/check --json` liefern jetzt strukturierte Versions-, Release- und Drift-Payloads, inklusive sauberer Nullsummen wenn `dist_file_versions` leer ist. Hilfe, README, ROADMAP und `NEXT_RELEASE` wurden auf diese API-/Dashboard-Fläche sowie den verifizierten OpenClaw-Stand vom 2026-05-21 (Stable `2026.5.19`, sichtbares Release-Prerelease `2026.5.20-beta.2`, Paketlinie `2026.5.20-beta.1-slim`, `latest=2026.5.19-slim`) nachgezogen; Regressionen (`test_upgrade_handler.py` -> 31 grün) und Live-Smokes für `upgrade status/check --json`, `agent doctor/start/steer/stop/clear-steer/status --json` sowie `usecase run 12/41 --dry-run` wurden erneut verifiziert.** |
| **4.3.32** | 2026-05-21 | **Kooperative Agenten-Pause ergänzt: `bach agent pause/resume [name] [Grund] [--json]` schreibt und entfernt Pauseanforderungen für laufende Agenten, `agent list/status --json` exponieren dafür einen verschachtelten `operator_control`-Snapshot samt `pause_requested`, `pause_reason`, `pending_steer_count`, Dateipfaden und verfügbaren Aktionen, und `OPERATOR_NOTES.md` spiegelt aktive Pausewünsche direkt mit. Hilfetexte, README, CHANGELOG, ROADMAP und `NEXT_RELEASE` wurden auf diese Vertiefung sowie den verifizierten OpenClaw-Stand vom 2026-05-21 (Stable `2026.5.19`, sichtbares Release-Prerelease `2026.5.20-beta.2`, öffentliche Paketseite noch `2026.5.20-beta.1-slim`, GHCR-Manifest bereits `2026.5.20-beta.2-slim`, `latest=2026.5.19-slim`) nachgezogen; Regressionen (`test_agent_launcher_handler.py` -> 73 grün) und Live-Smokes für `agent pause/resume/steer/status/stop`, `usecase run 12/41 --dry-run`, `upgrade check` und `lang report --surface gui --json` wurden erneut verifiziert.** |
| **4.3.33** | 2026-05-22 | **Heutige Live-Verifikation nachgezogen: `bach --startup quick --mode=silent --partner=codex`, `bach agent doctor test-agent --json`, Vorstart-`steer`, echter `bach agent start test-agent --headless --json` plus `status`/`pause`/`resume`/`clear-steer`/`stop`, `bach usecase run 12/41 --dry-run`, `bach lang report --surface gui --limit 10 --json` sowie `bach upgrade status/check --json` liefen erneut grün. Zusätzlich bleibt `bach upgrade list --json` bei fehlendem oder unbekanntem Pfad jetzt maschinenlesbar, und die CLI-Smokes nutzen den dedizierten `test-agent`, damit laufende Live-Agenten wie `ati` die Regressionen nicht verfälschen. README, README.de, ROADMAP, CHANGELOG und `NEXT_RELEASE` wurden zugleich auf den verifizierten OpenClaw-Stand vom 2026-05-22 mit Stable `2026.5.20`, sichtbarem Prerelease `2026.5.20-beta.2`, stabiler `2026.5.20-slim`-Containerfamilie und zusätzlicher Alpha-Linie `2026.5.21-alpha.1-slim` nachgezogen.** |
| **4.3.34** | 2026-05-23 | **Agentenläufe können sichere Checkpoints jetzt explizit quittieren, und aktive Pauseanforderungen schlagen im Top-Level-Status konsistent als `pause-requested` bzw. `[PAUSE-REQ]` durch: `bach agent checkpoint [name] [Notiz] [--json]` schreibt `operator_checkpoint.json`, aktualisiert `OPERATOR_NOTES.md`, `agent list/status --json` zeigen dafür `last_checkpoint_at`, `last_checkpoint_message`, `latest_control_request_at`, `awaiting_checkpoint_ack` sowie die neue Kontrollaktion `checkpoint`, und laufende pausierte Agenten melden ihren Zustand jetzt nicht mehr nur verschachtelt unter `operator_control`. Hilfe, README, README.de, ROADMAP, CHANGELOG und `NEXT_RELEASE` wurden auf diese OPS-RUN-Vertiefung und den verifizierten OpenClaw-Stand vom 2026-05-23 (Stable `2026.5.20`, sichtbares Release-Prerelease weiter `2026.5.20-beta.2`, Paketlinie `2026.5.22-beta.1-slim`) nachgezogen; gezielte Regressionen (`test_agent_launcher_handler.py` -> `74 passed`) und Live-Smokes für `agent checkpoint`, `pause/resume/steer/status/stop`, `usecase run 12/41 --dry-run`, `scheduler doctor`, `lang report --surface gui` und `upgrade check --json` wurden erneut verifiziert.** |
| **4.3.35** | 2026-05-23 | **Usecase-Sammeltests sind jetzt produktiv: `bach usecase run-all [workflow] [--dry-run]` bereitet wahlweise alle oder workflowgefilterte Usecases wirklich vor, aktualisiert `last_tested` nur außerhalb von Dry-Runs und bevorzugt echte Markdown-Workflowdateien statt gleichnamiger Verzeichnisse. Hilfe, README, README.de, ROADMAP, CHANGELOG und `NEXT_RELEASE` wurden auf diesen T01-Fortschritt nachgezogen; gezielte Regressionen (`test_tuev_handler.py` + `test_smoke.py` -> `130 passed`) und der Live-Smoke `bach usecase run-all --dry-run` liefen erneut grün.** |
| **4.3.36** | 2026-05-24 | **Scheduler-DB-Pfade vereinheitlicht: `system/hub/scheduler.py` und `system/gui/daemon_service.py` nutzen jetzt dieselbe kanonische BACH-DB wie CLI und GUI-Server, sodass Doctor/Status/Jobs und der Hintergrunddienst nicht mehr gegen ein veraltetes `system/data/bach.db` laufen. README, README.de, ROADMAP, CHANGELOG und `NEXT_RELEASE` wurden auf den heutigen Live-Check (`--startup quick`, vollständiger `test-agent`-Headless-Lauf, `scheduler doctor/status --json`, `usecase run 12/41`, `usecase run-all --dry-run`, `lang report --surface gui --limit 5 --json`, `upgrade status/check --json`) sowie den verifizierten OpenClaw-Stand vom 2026-05-24 (Stable `2026.5.22`, sichtbares Prerelease `2026.5.22-beta.1`, Paketlinie `2026.5.22-slim` plus `2026.5.23-alpha.1`) nachgezogen; gezielte Regressionen (`test_scheduler_handler.py`/`test_daemon_service.py`) liefen erneut grün.** |
| **4.3.58** | 2026-07-11 | **Task-1154-Slice für die clutch-Migration geschlossen: `system/hub/_services/delegation/__init__.py` erkennt externe `clutch`-Checkouts jetzt auch unter `.MODULES/.ORCHESTRATION/clutch` und adaptiert `clutch.strecke`, `clutch.gas_bremse` sowie `clutch.bordcomputer` auf BACHs bestehende Signaturen und den kanonischen `bach.db`-Pfad. Damit meldet `bach clutch migration` jetzt sowohl `Compat-Adapter: OK` als auch `DB-Brücke: OK`, während die Fork-Archivierung bewusst blockiert bleibt. Verifiziert wurden `python -m pytest system/tests/test_delegation_adapter.py system/tests/test_clutch.py system/tests/test_partner_handler.py -q` (`36 passed`) sowie die Live-Smokes `python bach.py partner delegate "Externe clutch Adapter fuer Streckenanalyse, Gas Bremse und Bordcomputer pruefen" --score` und `python bach.py clutch analyse "Externe clutch Adapter fuer Streckenanalyse, Gas Bremse und Bordcomputer pruefen"`. Der OpenClaw-Stand wurde am 2026-07-11 erneut geprüft und bleibt bei Stable `2026.6.11`, während das neueste sichtbare Prerelease jetzt `2026.7.1-beta.5` vom 2026-07-11 10:36 UTC ist.** |
| **4.3.57** | 2026-07-11 | **Task-1152-Slice für die clutch-Migration geschlossen: BACHs Compat-Layer nutzt für Fahrtenbuch und Fahrschule jetzt externe `clutch`-APIs mit BACH-Signaturen und kanonischem `bach.db`-Pfad. Der Adapter schreibt parallel in externe `fahrten` sowie BACHs bestehende `clutch_fahrtenbuch`-/`clutch_fitness`-Kompatibilitätsflächen; `bach clutch migration` kann damit die DB-Brücke als `OK` melden. Legacy-Streckenanalyse/Gas/Bordcomputer und Fork-Archivierung bleiben bewusst unangetastet bis der Parallelbetrieb weiter grün ist.** |
| **4.3.56** | 2026-07-05 | **Task-1151-Slice für die clutch-Migration geschlossen: `system/hub/_services/delegation/__init__.py` baut jetzt eine `clutch`-gestützte PartnerRegistry aus BACH `partner_recognition`, und `system/hub/partner.py` legt darüber zusätzlich BACH `delegation_rules`, explizite `delegation_zones` und die sichtbare Routing-Quelle `clutch-partner-registry`. Damit respektieren Auto-Routing und explizite `--to=`-Delegationen sowohl clutch-Zonenökonomie als auch BACH-Allow-Lists, ohne den Legacy-Fork zu archivieren. Verifiziert wurden `python -m pytest system/tests/test_delegation_adapter.py system/tests/test_partner_handler.py -q` (`16 passed`) sowie API-Smokes für `partner delegate/list`, `agent doctor test-agent --json` und `usecase run 50 --dry-run`; der OpenClaw-Stand wurde am 2026-07-05 erneut geprüft und bleibt bei Stable `2026.6.11`, während das neueste sichtbare Prerelease jetzt `2026.7.1-beta.2` vom 2026-07-05 09:10 UTC ist.** |
| **4.3.55** | 2026-07-03 | **Skill-Source-Registry für `bach skills version bach` geschlossen: `system/hub/skills.py` liest kanonische Quellen und optionale Nutzerkopien jetzt aus `system/data/skill_sources.json`, löst relative Registry-Pfade robust auf, meldet den Repo-Root-Skill als echte kanonische Quelle statt `ZENTRAL: (nicht registriert)` und kann vorhandene Codex-/Claude-Kopien gegen diesen Stand vergleichen. Verifiziert wurden `python -m pytest system/tests/test_skills_handler.py -q` (`18 passed`), `python bach.py skills version bach`, `python bach.py agent doctor test-agent --json` und `python bach.py usecase run 50 --dry-run`; der OpenClaw-Stand wurde am 2026-07-03 erneut geprüft und bleibt bei Stable `2026.6.11` sowie sichtbarem Prerelease `2026.7.1-beta.1` vom 2026-07-02 07:25 UTC.** |
| **4.3.54** | 2026-07-02 | **Release-/Roadmap-Pflege auf aktuellen Daily-Care-Stand gehoben: README, README.de, ROADMAP, CHANGELOG und `NEXT_RELEASE` spiegeln jetzt den verifizierten OpenClaw-Stand mit Stable `2026.6.11` und sichtbarem Prerelease `2026.7.1-beta.1` sowie die daraus relevanten Signale zu GPT-5.6-Coverage, `openclaw attach`, Telegram-Codex-Steering, `on-exit`-Cron und gescopten Capability-Profilen. Der heutige Lauf verifizierte `python bach.py --startup quick --mode=silent --partner=codex`, `python bach.py agent doctor test-agent --json`, `python bach.py agent start test-agent --dry-run --json` und `python bach.py usecase run 50 --dry-run`; zusätzlich wurde ein Live-Drift im Upgrade-Katalog per `python bach.py upgrade repair --version v3.12.4-earth --json` wieder von `release_entries=0` auf `release_entries=1` gehoben und anschließend mit `python bach.py upgrade check --json` grün gegengeprüft.** |
| **4.3.53** | 2026-06-23 | **Dispatch-/Delegations-Härtung nachgezogen: `system/core/app.py` reicht `dry_run` jetzt signatursicher weiter, `bach --partner delegate --score` meldet dank Compat-Layer die echte Scorer-Quelle (`clutch` vs. Legacy), und `system/hub/db_sync.py` deferiert Pull-Kandidaten nur noch bei bekannten transienten OneDrive-/SQLite-Fehlern statt bei beliebigen Merge-Exceptions. Verifiziert wurden `python -m pytest system/tests/test_core.py system/tests/test_partner_handler.py system/tests/test_startup_handler.py system/tests/test_db_sync_handler.py -q` (`116 passed`) sowie die Smokes `python bach.py --partner delegate "Migration pruefen" --score --dry-run`, `python bach.py --startup --mode=text --dry-run` und `python bach.py help partner`.** |
| **4.3.52** | 2026-06-23 | **OpenClaw-Referenzstand für den laufenden Release-Service aktualisiert: Stable bleibt `2026.6.9`, während das neueste sichtbare Prerelease jetzt `2026.6.10-beta.2` ist. Für BACH relevant sind zusätzlich automatische Fast-Mode-Wechsel für kurze Turns, robustere Modell-Routen, sicherere Session-/Channel-Zustände und erhaltene Trusted Policies bei Hook-Komposition; die ProSync- und Release-Hygiene-Änderungen aus 4.3.51 bleiben dadurch fachlich unverändert.** |
| **4.3.51** | 2026-06-21 | **ProSync-Startup fail-soft gehärtet: `system/hub/db_sync.py` staged OneDrive-Transit-Backups jetzt lokal vor dem Merge und deferiert fehlerhafte Kandidaten nach Cloud-Timeouts oder `disk I/O error` für 30 Minuten in `~/.bach/sync_state.json`, damit Read-Only-CLI- und JSON-Befehle nicht mehr bei jedem Startup an derselben Transit-Datei hängen bleiben. Verifiziert wurden `python -m pytest system/tests/test_db_sync_handler.py -q` (`45 passed`), `python -m pytest system/tests/test_prosync_race.py -q` (`3 passed`), ein echter `sync_on_start()`-Repro mit OneDrive-Timeout sowie die anschließenden Smokes `python bach.py --startup quick --mode=silent --partner=codex`, `python bach.py agent doctor test-agent --json`, der vollständige `test-agent`-Steuerzyklus, `python bach.py usecase run 50 --dry-run`, `python bach.py upgrade check --json` und `python bach.py task list --filter clutch`. Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.6.9` und sichtbares Prerelease `2026.6.10-beta.1` aktualisiert; relevant bleiben vor allem Kanalzustellung, Agent-/Session-Recovery, Codex-Approval-Flows, Provider-Plugin-Pakete, Herkunftsspur für Suche/Skills und härtere Secret-/Privacy-Scrubs.** |
| **4.3.50** | 2026-06-19 | **Setup-/Scheduler-Health weiter gehärtet: `system/hub/setup.py` prüft globale MCP-Installationen jetzt über `npm root -g` und direkte Paketpfade statt über langsamere `npm list -g`-Aufrufe, und `system/hub/scheduler.py` wartet beim Hintergrundstart mit einer monotonic-basierten 12-Sekunden-Deadline robuster auf langsam erzeugte Windows-/OneDrive-PID-Dateien. Verifiziert wurden `python -m pytest system/tests/test_setup_handler.py system/tests/test_scheduler_handler.py system/tests/test_bach_paths.py -q` (`232 passed`), der isolierte Startup-Archivfilter (`1 passed`), `python bach.py setup check`, `python bach.py agent doctor test-agent --json`, der vollständige `test-agent`-Steuerzyklus, `python bach.py task list --filter clutch`, `python bach.py reflection status`, `python bach.py usecase run 50 --dry-run` sowie ein erfolgreicher `python bach.py scheduler start --bg` mit anschließend sauberem `scheduler stop`. Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.6.8` und sichtbares Prerelease `2026.6.9-beta.1` aktualisiert; relevant sind vor allem Telegram-Zustellung, Agent-/Session-Recovery, Codex-Integration, Provider-Plugin-Pakete, Herkunftsspur für Suche/Skills und härtere Secret-/Privacy-Scrubs.** |
| **4.3.49** | 2026-06-18 | **Der Root-CLI-Vorpfad nutzt jetzt dieselbe kanonische BACH-Datenbank wie die Handler: `system/bach.py` löst `DB_PATH` über `hub.bach_paths.BACH_DB` auf, und auch der `folders`-Hilfspfad reicht keine veraltete `system/data/bach.db` mehr weiter. Dadurch laufen Activity-Ticks, EOD-/Idle-Finalisierung und Session-Timestamps wieder gegen denselben Live-Stand wie `task`, `reflection`, `usecase` und `startup`. Verifiziert wurden `python -m pytest system/tests/test_bach_paths.py -q` (`58 passed`) sowie die Live-Smokes `bach task list --filter clutch`, `bach reflection status`, `bach usecase run 50 --dry-run` und `bach --startup quick --mode=silent --partner=codex`. Der OpenClaw-Referenzstand wurde am 2026-06-18 erneut geprüft und bleibt bei Stable `2026.6.8` sowie sichtbarem Prerelease `2026.6.8-beta.2`; relevant bleiben Kanalzustellung, Recovery, normalisierte Provider-/Modellrouten, SecretRef-nahe Auth-Logik und explizite Websuch-Defaults.** |
| **4.3.48** | 2026-06-17 | **Die T01-Workflow-Frontdoor ist jetzt vollständig: zwölf neue Domänen-Workflow-Dateien (`assistent`, `care-modul`, `datenmodul`, `dokumentenmodul`, `finanzen`, `gesundheit`, `haushalt`, `karriere`, `reflection-status`, `selbstmanagement`, `therapie`, `wissen`) schließen die restlichen manuellen Usecase-Kategorien, sodass ein direkter Resolver-Check nun 50 workflowgebundene und 0 manuelle Usecases sieht. Verifiziert wurden `bach usecase run 50 --dry-run`, die gezielte Resolver-Regression `test_tuev_handler.py -k "resolve_uppercase_category_to_lowercase_workflow_file or resolve_snake_case_category_to_kebab_case_workflow_file"` (`2 passed`), der vollständige `test-agent`-Steuerzyklus sowie `bach --startup quick --mode=silent --partner=codex` mit erfolgreichem Durchlauf in rund 58 Sekunden. Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.6.8` und sichtbares Prerelease `2026.6.8-beta.2` (beide 2026-06-16) aktualisiert; relevant bleiben daraus vor allem Kanalzustellung, Recovery, Provider-/Auth-Härtung und explizite Websuch-Defaults.** |
| **4.3.47** | 2026-06-13 | **Die offene SOFTWARE-Usecase-Lücke ist deutlich kleiner: Eine neue gemeinsame Workflow-Datei `system/skills/workflows/software.md` bindet jetzt die Usecases 41 bis 49 an eine reale Markdown-Workflowfläche statt an manuellen Fallback, und `system/skills/workflows/wiki-author.md` verweist wieder auf das aktuelle `wiki/`-Layout und `hub/_services/wiki/`. Verifiziert wurden `bach usecase run 41 --dry-run`, `bach usecase run-all --dry-run` (jetzt 24 workflowgebundene / 26 manuelle Usecases) sowie die gezielte Regression `test_tuev_handler.py -k "resolve_uppercase_category_to_lowercase_workflow_file"` (`1 passed`). Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.6.6` (2026-06-12) und sichtbares Prerelease `2026.6.7-beta.1` (2026-06-13) aktualisiert; relevant bleiben daraus vor allem härtere Auth-/Kontextgrenzen, robustere Recovery-Pfade und klarere Doctor-/Update-/QA-Signale.** |
| **4.3.46** | 2026-06-12 | **GUI-Lang-Scan auf Report-Parität gehärtet: `system/hub/lang.py` nutzt für `bach lang scan --namespace gui` jetzt dieselben gefilterten Hardcoded-Copy-Fundstellen wie `bach lang report`, sodass Python-Docstrings, SQL-Schnipsel und ähnliches GUI-Rauschen nicht mehr als DE-Copy in die Release-Artefakte gelangen. Der heutige Lauf bereinigte den versehentlichen Noisy-Scan, seedete anschließend 93 legitime GUI-DE-Schlüssel neu, hob sichtbare Oberflächen in `persoenlich`, `memory`, `steuer` und `workflow_tuev` auf echte Umlaute und aktualisierte die Release-Artefakte auf 17.593 Übersetzungen. `bach lang report --surface gui --limit 20 --json` steht damit bei 166 eindeutigen GUI-DE-Strings, 253 Fundstellen und 0 offenen Einträgen; verifiziert wurden außerdem `test_lang_handler.py -k "report_gui_js_ignores_technical_literals_but_keeps_ui_copy or test_scan_gui_uses_report_filters_for_runtime_copy"` (`2 passed`), `bach agent doctor test-agent --json`, der vollständige `test-agent`-Steuerzyklus, `bach usecase run 12/41 --dry-run`, `bach usecase run-all --dry-run` sowie `bach upgrade status/check --json`. Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.6.6` (2026-06-12) und sichtbares Prerelease `2026.6.6-beta.2` (2026-06-12) aktualisiert.** |
| **4.3.45** | 2026-06-06 | **GUI-i18n-Drift und sichtbare Umlaute weiter bereinigt: `system/hub/lang.py` filtert in JS-generiertem Markup jetzt zusätzlich technische `class`-/`id`-Tokens aus, sichtbare Oberflächen in ATI, Daemon, Financial, Denkarium und dem Skills Board verwenden wieder echte Umlaute, und 29 zusätzliche GUI-DE-Schlüssel wurden im `gui`-Namespace ergänzt. Die Release-Artefakte stehen damit bei 17.488 Übersetzungen, und `bach lang report --surface gui --limit 20 --json` zeigt nur noch 94 offene eindeutige GUI-DE-Einträge bei 111 offenen Fundstellen. Der Lauf vom 2026-06-06 verifizierte außerdem `bach agent doctor test-agent --json`, den vollständigen `test-agent`-Steuerzyklus, `bach usecase run 12/41 --dry-run`, `bach usecase run-all --dry-run`, `bach upgrade status/check --json` sowie die gezielten `test_lang_handler.py`-Regressionen (`3 passed`); Usecase 41 bleibt funktional, aber weiter im manuellen Fallback ohne verknüpfte Workflow-Datei. Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.6.1` (2026-06-03) und sichtbares Prerelease `2026.6.5-beta.1` (2026-06-06) aktualisiert.** |
| **4.3.44** | 2026-06-05 | **Daily-Care-Stand weiter verdichtet: zwanzig zusätzliche GUI-Schlüssel wurden im `gui`-Namespace ergänzt, die Release-Artefakte auf 17.459 Übersetzungen neu exportiert, und `bach lang report --surface gui --limit 40 --json` zeigt jetzt nur noch 124 offene eindeutige GUI-DE-Einträge bei 143 offenen Fundstellen. Der Lauf vom 2026-06-05 verifizierte außerdem `bach agent doctor test-agent --json`, den vollständigen `test-agent`-Steuerzyklus (`clear-steer` -> `steer` -> `start` -> `status` -> `pause` -> `checkpoint` -> `resume` -> `stop` -> `clear-steer`), `bach usecase run 12/41 --dry-run`, `bach usecase run-all --dry-run` sowie `bach upgrade status/check --json`; Usecase 41 bleibt funktional, aber weiter im manuellen Fallback ohne verknüpfte Workflow-Datei. Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.6.1`, sichtbares Prerelease `2026.6.2-beta.1` und die aktuelle Browser-/Slim-Betalinie aktualisiert, während stabile Alias-Tags weiter auf `2026.6.1` zeigen.** |
| **4.3.43** | 2026-06-03 | **GUI-i18n-Index weiter reduziert: fünf noch unindexierte Legacy-Texte aus `system/gui/ki-center.html` wurden dem `gui`-Namespace hinzugefügt, die Release-Artefakte auf 17.419 Übersetzungen neu exportiert, und `bach lang report --surface gui --limit 10 --json` zeigt jetzt nur noch 148 offene eindeutige GUI-DE-Einträge bei 192 offenen Fundstellen statt 153/239. Der heutige Daily-Care-Lauf verifizierte außerdem `bach agent doctor test-agent --json`, `bach usecase run 12 --dry-run`, `bach usecase run 41 --dry-run` und `bach upgrade check --json`; Usecase 41 bleibt dabei funktional, aber weiter im manuellen Fallback ohne verknüpfte Workflow-Datei. Der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.5.28`, sichtbares Prerelease `2026.6.1-beta.3` und die aktuelle Containerlinie `2026.6.1-beta.3-browser` plus `2026.6.1-beta.3-slim` nachgezogen.** |
| **4.3.42** | 2026-06-03 | **Langfristiges Ziel ergänzt: „BACH als anbietbarer MCP-Server" (Bundle-Split + ControlCenter-Control-Plane). Neue Detail-Sektion am Dokumentende, Eintrag unter „Langfristige Ziele (P4)" sowie Konzept-Index-Verweis auf diese ROADMAP-Sektion. Befund: `system/tools/mcp_server.py` v2.2 (8 Resources / 23 Tools / 3 Prompts) ist bereits ein lauffähiger MCP-Server; offen bleiben die Bundle-Aufteilung der ~807 Handler-Operationen, optionaler Streamable-HTTP-Transport/OAuth und Multi-Tenant-Datenisolation (Gesundheit/Steuer → Modell B „self-host" empfohlen). Reine ROADMAP-Ergänzung, kein Code-Change.** |
| **4.3.41** | 2026-06-01 | **Kanonische DB-Pfade weiter vereinheitlicht: `system/tools/mcp_server.py` nutzt jetzt `hub.bach_paths.BACH_DB`, `system/tools/bach_db_viewer.py` bevorzugt die lokale `~/.bach/bach.db`, der Steuer-Shared-Layer und mehrere Hilfsskripte hören auf, alte OneDrive-/Repo-DB-Pfade vorauszusetzen, und Hilfetexte sprechen konsistent von `BACH_DB` statt `system/data/bach.db`. Der heutige Daily-Care-Lauf verifizierte `python -m py_compile` auf den geänderten Laufzeitdateien, `test_bach_paths.py` = 56 grün, `beleg_vorfilter.py --dry-run`, `agent doctor test-agent --json`, den kompletten `test-agent`-Headless-Lauf, `usecase run 12/41`, `usecase run-all --dry-run`, `upgrade status/check --json` und `lang report --surface gui --limit 5 --json`; der OpenClaw-Referenzstand wurde zugleich auf Stable `2026.5.28`, sichtbares Prerelease `2026.5.31-beta.1` und die aktuelle Containerlinie `2026.6.1-beta.1-browser` plus `2026.6.1-beta.1-slim` nachgezogen.** |
| **4.3.40** | 2026-05-30 | **Release-Katalog-Recovery im Upgrade-Pfad geschlossen: `bach upgrade repair [--dry-run] [--version]` bootstrappt jetzt bei leerem `distribution_releases` den aktuellen Release-Eintrag aus README-/CHANGELOG-Metadaten, und `bach upgrade check --json` liefert `manifest_entries`, `release_entries`, `repair_recommended`, `current_version` und `current_release_registered` nun konsistent auch im normalen Drift-Pfad. Der heutige Daily-Care-Lauf verifizierte `--startup quick`, `task list`, `agent doctor test-agent --json`, den kompletten `test-agent`-Headless-Lauf, `usecase run-all --dry-run`, `usecase run 12/41/45 --dry-run`, `lang report --surface gui --limit 5 --json`, `upgrade repair/status/check --json` sowie die gezielten Regressionen (`test_upgrade_handler.py` = 38 grün, `test_smoke.py -k "upgrade_status or upgrade_check"` = 2 grün); die Live-Zahlen liegen jetzt bei 4.720 getrackten Dateien, 4.722 Manifest-Einträgen, 1 registrierten Stable-Release und 12 lokalen Änderungen. Zugleich wurde der OpenClaw-Referenzstand auf 2026-05-30 nachgezogen (Stable `2026.5.27`, sichtbares Prerelease `2026.5.28-beta.4`, hervorgehobene Containerlinie `2026.5.28-beta.4-slim`).** |
| **4.3.39** | 2026-05-28 | **Upgrade-Metadaten self-healen jetzt produktiv: `bach upgrade repair [--dry-run] [--version]` rekonstruiert `distribution_manifest` und `dist_file_versions` aus dem Live-Distributionsbaum, `bach upgrade status/check --json` liefern `manifest_entries`, `release_entries` und `repair_recommended`, und der Daily-Care-Lauf hat die kanonische DB damit von 0 auf 4.687 versionierte Dateien repariert. README, README.de, ROADMAP, CHANGELOG, `NEXT_RELEASE` und `bach help upgrade` wurden zugleich auf den verifizierten OpenClaw-Stand vom 2026-05-28 (Stable `2026.5.26`, sichtbares Prerelease `2026.5.27-beta.1`, hervorgehobene Containerlinie `2026.5.27-beta.1-slim`) sowie die heutigen Regressionen (`test_upgrade_handler.py`, `test_smoke.py -k "upgrade_status or upgrade_check"`) und Live-Smokes (`upgrade repair`, `upgrade status/check --json`, `seal repair/check`, `--startup quick`, kompletter `test-agent`-Headless-Lauf, `usecase run 12/41 --dry-run`) nachgezogen.** |
| **4.3.38** | 2026-05-27 | **Scheduler-weites Steering greift jetzt auch in llmauto-Ketten wirklich durch: `system/tools/llmauto/core/state.py` und `system/tools/llmauto/modes/chain.py` importieren `BACH_SCHEDULER_OPERATOR_STEER` beim echten Chain-Run in die reguläre llmauto-Queue, erhalten dabei den ursprünglichen Zeitstempel und übergeben die Hinweise am nächsten sicheren Checkpoint an den Modellprompt. README, README.de, ROADMAP, CHANGELOG und `NEXT_RELEASE` wurden zugleich auf den verifizierten OpenClaw-Stand vom 2026-05-27 (Stable `2026.5.22`, sichtbares Prerelease `2026.5.26-beta.2`, Paketlinie `2026.5.26-beta.2-slim` mit `amd64`/`arm64`) sowie die heutigen Regressionen (`test_chain_control.py`, `test_daemon_service.py`, `test_scheduler_handler.py`, gezielte Agent-Launcher-Kontrollsuite) und Live-Smokes (`test-agent`, `scheduler doctor/status --json`, `usecase run 12/41`, `usecase run-all --dry-run`, `lang report --surface gui --limit 5 --json`, `upgrade status/check --json`) nachgezogen.** |
| **4.3.37** | 2026-05-26 | **MediPlaner-Austausch integriert: `bach mediplaner export/import/help` ist jetzt nicht nur als Handler vorhanden, sondern auch über `bach help mediplaner`, CLI-/Feature-/Gesundheitsdoku und die Chat-Runtime-Hinweise systemweit auffindbar. README, README.de, ROADMAP, CHANGELOG und `NEXT_RELEASE` wurden zugleich auf den verifizierten OpenClaw-Stand vom 2026-05-26 (Stable `2026.5.22`, sichtbares Prerelease `2026.5.24-beta.1`, Paketlinie `2026.5.25-beta.1-slim` mit `amd64`/`arm64`) sowie den heutigen Live-Check (`help mediplaner`, kompletter `test-agent`-Headless-Lauf, `scheduler doctor/status --json`, `usecase run 12/41`, `usecase run-all --dry-run`, `lang report --surface gui --limit 5 --json`, `upgrade status/check --json`) nachgezogen; gezielte Regressionen (`test_scheduler_handler.py`, `test_daemon_service.py`, `test_mediplaner_handler.py`, `test_chat_runtime.py`) liefen erneut grün.** |

Detaillierte Historie: `CHANGELOG.md`
Archivierte Versionen: `../docs/_archive/ROADMAP_*.md`

---

## Verwandte Dokumente

- **Release-Pipeline:** öffentlich zusammengefasst in `CHANGELOG.md`, den Release-Meilensteinen dieser Roadmap und den Test-/Verifikationsnotizen.
  Beschreibt den Weg von Vanilla -> Strawberry -> GitHub-Veröffentlichung.
  Umfasst Hauptquests, Sidequests, Cluster und Abhängigkeitskarte auf öffentlicher Abstraktionsebene.
  Die ROADMAP beschreibt WAS BACH kann; interne Release-Checklisten beschreiben WIE wir releasen.

- **Nächste Aufgaben:** siehe Abschnitt „Noch offen" und die aktuellen OPS-/T-/ORG-Einträge dieser Roadmap.
  Konkrete Aufgaben für das nächste Release werden nur öffentlich sichtbar gemacht, wenn sie keine internen Planungsdetails enthalten.

- **Spätere Items:** siehe „Langfristige Ziele (P4)" und die offenen ORG-/Marketing-Blöcke.
  Nicht release-kritische Items bleiben hier als öffentliche Zusammenfassung.

- **Policy-Entscheidungen:** öffentlich konsolidiert über Roadmap-, Changelog- und Architekturhistorie.
  Interne ENT-Details bleiben außerhalb des öffentlichen Repos.

- **SKILL.md (Einstiegspunkt):** `../../SKILL.md`

---

*Konsolidiert am 2026-03-01 — BACH_Dev/ROADMAP.md und BACH/ROADMAP.md zu einem Dokument zusammengefuehrt*

---

## Persona-System & Skill-Architektur (2026-03-12)

### Phase 1: DB-Personas — KOMPLETT (SUGAR v3.8.0, Migration 034)

Das Persona-System ist seit SUGAR v3.8.0 in der Datenbank implementiert:

**DB-Schema:**
- `bach_agents.display_name` — Persona-Vorname (z.B. "Atlas", "Clara")
- `bach_agents.persona` — Charakter-Beschreibung (z.B. "Pragmatischer Handwerker...")
- `bach_experts.display_name` — Persona-Vorname (z.B. "Theodor", "Sophie")
- `bach_experts.persona` — Charakter-Beschreibung

**20 Default-Personas:**

| Typ | System-Name | Persona | Charakter |
|-----|-------------|---------|-----------|
| Agent | ati | Atlas | Pragmatischer Handwerker |
| Agent | bueroassistent | Clara | Strukturierte Organisatorin |
| Agent | finanz-assistent | Felix | Aufmerksamer Sparfuchs |
| Agent | gesundheitsassistent | Helena | Fuersorgliche Begleiterin |
| Agent | persoenlicher-assistent | Paul | Vielseitiger Allrounder |
| Expert | steuer-agent | Theodor | Peniler Steuerberater |
| Expert | financial_mail | Frieda | Mail-Detektivin |
| Expert | aboservice | Anton | Kuendigungskoenig |
| Expert | gesundheitsverwalter | Gustav | Archivar der Befunde |
| Expert | psycho-berater | Sophie | Einfuehlsame Zuhoererin |
| Expert | health_import | Hugo | Gewissenhafter Datenpfleger |
| Expert | haushaltsmanagement | Martha | Sparsame Hauswirtschafterin |
| Expert | foerderplaner | Florian | Foerdermittel-Experte |
| Expert | bewerbungsexperte | Benjamin | Karriere-Coach |
| Expert | data-analysis | Diana | Zahlenfluesterin |
| Expert | decision-briefing | Dietrich | Kuehler Stratege |
| Expert | report_generator | Rita | Effiziente Berichtsmaschine |
| Expert | mr_tiktak | Mr. TikTak | Strategischer Taktiker |
| Expert | transkriptions-service | Tristan | Geduldiger Zuhoerer |
| Expert | wikiquizzer | Wilhelm | Quizmaster |

**Implementierte Features:**
- `bach agent rename <name> <neuer-display-name>` — Display-Name aendern
- Multi-Strategie Namensaufloesung in `resolve_agent_name()`:
  Exakter Name → Display-Name → Substring → Fuzzy/Levenshtein
- Persona-Injektion in Agent-System-Prompt bei Start (`agent_launcher.py`)
- Display-Name-Anzeige in `bach agent list` (in Klammern)

### Phase 2: Konzeptionelle Weiterentwicklung — OFFEN

#### Kernidee: Drei getrennte Konzepte

```
PERSONA (wer)          SKILL (was)              SESSION (wie)
  Charakter + Stil       Faehigkeiten + Code      Laufzeitumgebung
  display_name + persona SKILL.md + scripts/      Context, Tools, Turns
```

**Persona:** Benannter Charakter mit Persoenlichkeit, Stil, Ethik-Grenzen.
Definiert WER die Arbeit macht und WIE kommuniziert wird.
Aktuell in DB-Spalten (`display_name`, `persona`), kuenftig auch als Dateien.

**Skill:** Faehigkeit mit Instruktionen, Code, Referenzen.
Definiert WAS getan werden kann. Standalone, exportierbar, portierbar (Anthropic-Standard).

**Session/Agent:** Laufzeitumgebung mit Context Window, Tool-Zugriff, Turn-Limit.
Definiert unter WELCHEN BEDINGUNGEN gearbeitet wird.

#### Geplante Dateistruktur (schrittweise Migration)

```
agents/
  personas/              # NEU: Eigenstaendige Persona-Dateien
    THEODOR.md           # Steuerberater-Persona (aus DB extrahiert)
    SOPHIE.md            # Psychologin-Persona
    TIKTAK.md            # Stratege-Persona

skills/
  steuererklaerung/      # Faehigkeit als eigenstaendiger Skill
    SKILL.md             # Anthropic-kompatibel
    scripts/             # beleg_extractor.py, steuer_sync.py...
    references/          # Workflows, Anleitungen
```

#### Interaktionsmodelle

```
# Direkt: Skill ohne Persona (schnell, sachlich)
User: "Mach die Steuererklaerung"
-> Skill STEUERERKLAERUNG wird geladen, LLM fuehrt aus

# Mit Persona: Skill + Charakter (persoenlich, stilsicher)
User: "Frag Theodor wegen der Steuer"
-> Persona Theodor (DB) + Skill wird geladen

# Session: Langfristige Arbeit (eigener Context)
User: "Starte eine Steuersession mit Theodor"
-> Agent-Session + Persona-Injektion + Skill
```

#### Kompatibilitaet mit Anthropic

| BACH-Konzept | Anthropic-Aequivalent | Portierbar? |
|-------------|----------------------|-------------|
| Persona (DB/Datei) | `.claude/agents/<name>.md` | Nein (proprietaer) |
| Skill (SKILL.md) | `.claude/skills/<name>/SKILL.md` | Ja (offener Standard) |
| Session-Config | Agent-Frontmatter (tools, model, maxTurns) | Nein (proprietaer) |

Skills sind das einzige portierbare Element. Personas und Sessions sind
BACH-/Claude-Code-spezifisch -- aber das ist akzeptabel, da sie die
Laufzeitumgebung definieren, nicht das Wissen.

#### Offene Fragen (Phase 2+)

- Persona-Dateien (agents/personas/) vs. DB-only: Braucht es beides?
- Sollen Personas eigenstaendige Skills referenzieren oder nur bestehende Expert-Ordner nutzen?
- Boss-Agent-Rolle: Entfaellt langfristig oder bleibt als interner Router?
- Wie interagieren mehrere Personas in einer Session?
- Migration: Schrittweise (bei Nutzung konvertieren) — User entscheidet Tempo

#### Naechste Schritte

| Prio | Aktion | Status |
|------|--------|--------|
| 1 | DB-Personas fuer alle Agenten/Experten | KOMPLETT (Migration 034) |
| 2 | Persona-Template erstellen (TEMPLATE_PERSONA.md) | KOMPLETT |
| 3 | Standard: Jeder Expert MUSS SKILL.md haben | KOMPLETT (22/22 Experts, 2026-03-12) |
| 4 | Persona-Dateien aus DB generieren (agents/personas/) | KOMPLETT (20 Dateien, 2026-03-12) |
| 5 | Proof-of-Concept: 1 Expert -> Persona + Skill konvertieren | KOMPLETT (Steuer/Theodor, 2026-03-12) |
| 6 | Export-Pipeline: `--format agent` fuer Claude Code Agents | KOMPLETT (Task #1261, 2026-08-10) |
| 7 | Boss-Agent-Rolle evaluieren (benoetigt? Router-Ersatz?) | Offen |

### Referenzen

- Migration 034: `data/schema/migrations/034_agent_personas.py`
- Agent-Launcher mit Persona-Injektion: `hub/agent_launcher.py`
- Namensaufloesung: `hub/agents.py` (`resolve_agent_name()`)
- Anthropic Skills Standard: https://agentskills.io
- Persona-Template: `skills/_templates/TEMPLATE_PERSONA.md`
- Help: `bach help skill_standards`, `bach help agents`

---

## Safe DB Access Layer — bach_api.db (2026-03-12)

> Status: KOMPLETT — core/safe_db.py + bach_api.db (2026-03-12)

### Problem

LLMs bevorzugen direkten DB-Zugriff (schnell, flexibel), aber direktes SQL
hat keine Validierung, keine Hooks, kein Audit-Log. Einmal gab es dadurch
Schaeden. Die bestehende bach_api (Handler) ist sicher, aber umstaendlich --
man muss Handler, Operation und Args kennen.

### Loesung: Validierte Schnellspur

Ein neues API-Modul `bach_api.db` das sich wie SQL anfuehlt, aber sicher ist:

```python
from bach_api import db

db.update("bach_experts", {"persona": "Neuer Text"}, where={"name": "mr_tiktak"})
db.insert("tasks", {"title": "Aufgabe", "priority": "high"})
db.delete("tasks", where={"id": 42})
db.select("bach_agents", where={"language": "de"})  # Read bleibt frei
```

### Sicherheitsschichten

1. **Tabellen-Whitelist** — nur bekannte BACH-Tabellen erlaubt
2. **Schema-Validierung** — Spalten gegen `PRAGMA table_info` pruefen
3. **Auto-Backup** — bei kritischen Tabellen (tasks, memory) vorher Snapshot
4. **Hook-Trigger** — `after_memory_write`, `after_task_create` etc. feuern
5. **Audit-Log** — wer (Partner), wann, was geaendert (monitor_* Tabelle)
6. **WHERE-Pflicht** — UPDATE/DELETE ohne WHERE wird geblockt

### Zugriffsebenen (von schnell zu sicher)

| Zugriff | Speed | Sicherheit | Wann |
|---------|-------|------------|------|
| `db.update(...)` | Schnell | Validiert + geloggt | **Standard fuer LLMs** |
| `task.add(...)` | Mittel | Voll (Handler-Logik) | Komplexe Operationen |
| `sqlite3.connect()` | Sofort | Keine | Nur Dev-Mode |
| `bach task add` (CLI) | Langsam | Voll | Menschen am Terminal |

### Implementierung

| Schritt | Beschreibung | Aufwand |
|---------|-------------|---------|
| 1 | `core/safe_db.py` — SafeDB-Klasse mit Whitelist + Schema-Check | KOMPLETT |
| 2 | `bach_api.db` — Modul-Wrapper fuer SafeDB | KOMPLETT |
| 3 | Hook-Integration — Events bei Schreibzugriffen ausloesen | KOMPLETT |
| 4 | Audit-Log — Aenderungen in `monitor_db_changes` loggen | KOMPLETT |
| 5 | Hook-Prompt anpassen — Empfehlung `bach_api.db` statt Block | Offen |

---

## Claude Code Hooks Distribution (2026-03-12)

> Status: PHASE 1 KOMPLETT — `bach setup hooks` implementiert

### Problem

BACH nutzt Claude Code Hooks (z.B. DB-Schutz-Hook in `PreToolUse:Bash`) fuer
Sicherheit und Workflow-Steuerung. Diese Hooks liegen in `~/.claude/settings.json`
und sind damit **lokal pro User** — sie werden NICHT mit dem Repo ausgeliefert.

Claude Code erlaubt keine Hooks in projektspezifischen `.claude/settings.json`
(nur `permissions`, `model` etc.) — das ist eine Sicherheitsentscheidung von Anthropic.

### Frage

Sollen bestimmte Hooks als Teil der BACH-Installation mitgeliefert werden?

### Optionen

| Option | Beschreibung | Pro | Contra |
|--------|-------------|-----|--------|
| A | Installer kopiert Hooks bei `bach install` | Automatisch, einheitlich | Greift in User-Settings ein |
| B | `bach hooks setup` als optionaler Befehl | User entscheidet | Muss aktiv aufgerufen werden |
| C | Hooks nur dokumentieren (Help) | Kein Eingriff | Jeder muss manuell einrichten |
| D | Hooks als Teil von SKILL.md mitliefern | Portabel | Anthropic unterstuetzt das (noch) nicht |

### Kandidaten fuer Distribution

| Hook | Typ | Zweck |
|------|-----|-------|
| bach-db-guard.sh | PreToolUse:Bash | Verhindert direkte DB-Schreibzugriffe ohne API |
| (geplant) | SessionStart | BACH-Startup bei Session-Beginn |
| (geplant) | PreToolUse:Edit | Schutz fuer BACH-Core-Dateien |

### Implementiert: Option B

`bach setup hooks` installiert empfohlene Hooks in die User-Settings:
- Kopiert Hook-Scripts aus `system/hooks/` nach `~/.claude/hooks/`
- Merged Hook-Config in `~/.claude/settings.json` (nicht-destruktiv)
- Ist Teil von `bach setup full-install`
- Erkennt bereits vorhandene Hooks und ueberspringt sie

### Offen

- ~~`bach hooks remove` — Hooks wieder entfernen (reversibel)~~ KOMPLETT (2026-03-12)
- Weitere Hooks (SessionStart, PreToolUse:Edit) bei Bedarf

### Referenzen

- Hook-Quellen im Repo: `system/hooks/bach-db-guard.sh`
- Installer: `hub/setup.py` (`_setup_hooks`, `CLAUDE_HOOKS`, `HOOK_FILES`)
- Claude Code Hooks-Doku: Settings > hooks
- BACH Hook-Framework (intern): `core/hooks.py`, `hub/hooks.py`

---

## BACH als anbietbarer MCP-Server: Bundle-Split & Control-Plane (2026-06-03)

> **Status-Einordnung (Nutzerentscheidung 2026-10-31):** Nachrangig gegenüber dem primären Endnutzer-Produkt (**installierbares BACH/Ocean mit GUI über den Windows Store**, das direkt mit lokalen und nicht-lokalen Modellen umgehen kann). Die MCP-Bündelung läuft bereits über `ellmos-controlcenter-mcp`; ein separater öffentlicher Monolith-MCP-Server hat keine Priorität.

### Ausgangslage

BACH **ist** bereits ein MCP-Server: `system/tools/mcp_server.py` v2.2.0 (FastMCP/Python, stdio) exponiert 8 Resources, 23 Tools und 3 Prompts über `bach_api.execute(handler, operation, args)`. Die Verwandlung ist damit empirisch belegt — offen ist, wie BACH als vollwertiger, *anbietbarer* MCP-Server skaliert.

### Problem

- **Tool-Bloat:** Die natürliche MCP-Oberfläche umfasst ~807 Handler-Operationen (105 Handler) plus 322 Script-Tools. Alle auf einmal zu exponieren sprengt jeden Host-Kontext (die 23 heutigen Tools = ~3 %).
- **Single-User-DNA:** Die DB enthält Gesundheit/Steuer/Finanzen — multi-tenant öffentlich anzubieten ist ohne strikte Mandanten-Isolation hochriskant (Art. 9 DSGVO).
- **Lokale Redundanz:** Für den lokalen Eigenzugriff (Claude ↔ BACH via Bash) ist MCP überflüssig (`wiki/mcp_toolstack.txt`). MCP zahlt sich nur in den dort genannten Ausnahmen aus — **Remote, Multi-Host, große Tool-Menge** — also genau im „anbieten"-Fall.

### Lösung (Zielbild): zwei „on demand"-Ebenen statt Monolith

```
  Ebene 1 (Host-Config):  ControlCenter  --aktiviert je Aufgabe-->  Capability-Bundle
                          (Control-Plane)                          (bach-core / -health / -tax / -dev)
  Ebene 2 (in-Server):    bach-mcp Bundle --Meta-Tool + Pagination-->  Long-Tail der Operationen
                          (auf core/registry.py)                     (tools/list cursor + listChanged)
```

1. **Bundle-Split:** `mcp_server.py` in thematische Capability-Server zerlegen (bach-core, bach-health, bach-tax, bach-dev …), generiert aus der Registry (`get_operations()`) statt 23 handverdrahteter Tools.
2. **Control-Plane (ControlCenter):** `ellmos-controlcenter-mcp` (lokal `.AI/.MCP/ellmos-controlcenter-mcp`, Alpha) als Orchestrator wiederverwenden — entdeckt lokale Server, gruppiert sie in Capability-Bundles (`capability-bundles.json` kennt bereits das Keyword `bach`), empfiehlt/aktiviert das passende Bundle pro Aufgabenkontext und schreibt die `--mcp-config`. Granularität = Server/Bundle (host-config-basiert), kein Per-Call-Loading; Auth/Gateway/Tool-Level-Rechte sind dort noch **nicht** gebaut → für fremde Nutzer (noch) keine Schutzschicht.
3. **In-Server-Lazy-Loading:** innerhalb eines Bundles den Long-Tail über Meta-Tools (`bach_search_tools` → `bach_run`) + `tools/list`-Pagination + `listChanged` exponieren — aufgesetzt auf BACHs **vorhandene** Auto-Discovery (`core/registry.py`, `core/plugin_api.py`). Das generische Plugin-Muster (vgl. `.AI/.MODULES/plugin_system_example`) ist hier bereits umgesetzt und NICHT erneut einzubauen (Duplikat-Vermeidung).

### Anbieter-Modelle

| Modell | Inhalt | Risiko | Eignung |
|---|---|---|---|
| A — Personal (stdio) | bestehenden Server vervollständigen + `bach mcp serve` | niedrig | Quick Win |
| **B — Open-Source-Paket** | `bach-mcp` (PyPI/uvx), jeder hostet eigene BACH-Instanz (1 Instanz = 1 Nutzer = 1 DB) | niedrig | **empfohlener Anbieter-Pfad** |
| C — Hosted Multi-Tenant | Streamable HTTP + OAuth 2.1 + echte Mandanten-Isolation | hoch (DSGVO) | nur mit Datenschutzkonzept |

### Plan (abhängigkeitsgetrieben, ohne Zeitangaben)

1. Bestehenden `mcp_server.py` als first-class `bach mcp serve` integrieren, in MCP-Profil eintragen, **eigene Tests** (heute keine für den Selbst-Server).
2. Registry-getriebene Tool-Generierung + Meta-Tool/Pagination (Tool-Bloat lösen).
3. Capability-Bundles definieren; ControlCenter als Control-Plane andocken.
4. `bach-mcp` als PyPI/uvx-Paket veröffentlichen (Modell B); ORG08-Distributions-Playbook auf den Python-Server anwenden.
5. Nur bei Bedarf: Modell C mit HTTP/Auth/Mandanten-Isolation und vorgeschaltetem Datenschutzkonzept.

### Referenzen

- Machbarkeitsanalyse: diese ROADMAP-Sektion
- Bestehender Server: `system/tools/mcp_server.py` (v2.2.0)
- Control-Plane: `ellmos-ai/ellmos-controlcenter-mcp` (lokal `.AI/.MCP/ellmos-controlcenter-mcp`)
- Plugin-Muster (bereits in BACH): `core/registry.py`, `core/plugin_api.py` (vgl. `.AI/.MODULES/plugin_system_example`)
- Gegenanalyse „lokal redundant": `wiki/mcp_toolstack.txt`
- Distributionshinweise: `system/skills/workflows/npm-mcp-publish.md` und diese ROADMAP-Sektion


---

## Cross-Source-Wissensindex (Notiz 2026-07-06) — ERLEDIGT durch `gardener`

> **Status (2026-10-31): KOMPLETT / ERLEDIGT durch `gardener` (`ellmos-ai/GARDENER`).** Gardener stellt über seine FTS5-Tabelle `everything` und die Dual-DB-Architektur (`~/.gardener/gardener.db` für Systemwissen + `~/.gardener/user.db` für Nutzerdaten, `find()` via `ATTACH`) genau diesen passiven, quellenübergreifenden Wissensindex für BACH, Rinnsal und Ocean bereit (siehe `SYSTEM-MANIFEST.md` §3.1).

Erkenntnis aus dem ctx-/n8n-manager-Strang (Luca King / ctxrs).

- **Befund:** BACH hat **keine echte Volltext-/FTS-Suche** — die Suche im
  DB-/Command-Layer ist substring-/prefix-/regex-basiert (kein SQLite FTS5,
  empirisch 2026-07-06 per Grep bestätigt).
- **Bedarf:** (a) Volltextsuche über das BACH-Gedächtnis; (b) — wichtiger —
  Anschluss an einen **quellenübergreifenden** Index, der BACH, Gardener,
  Rinnsal und optional Agent-Transkripte gemeinsam durchsuchbar macht.
- **Richtung:** NICHT pro System eigenes FTS nachbauen, sondern ein gemeinsames,
  **pull/passiv** arbeitendes Modul (indexiert, was da ist — Gardener/USMC-Lehre:
  push-Speicher bleiben leer). Konzept:
  `.AI/.MODULES/knowledge-index/KONZEPT.md`. BACH wäre dort **Quelle** (Adapter
  über `bach.db`) und **Nutzer** (Suche via Lib/CLI/MCP).
- **Referenz/Alternative:** `ctx` (ctxrs, Apache-2.0) als Vorbild; deckt aber nur
  Coding-Agent-Transkripte ab, nicht die BACH-DB. Eigenbau bevorzugt.

---

## Transferierter Funktions- & Skill-Katalog (Ticket T-20260929-797360984) [G 2026-09-29]

Vollständige, read-only Quell-Evaluation der vier internen Schwester-Repositories (`NemoFold`, `FolderHome`, `SentinelFleet`, `Roshambo`) zur Vermeidung von Doppelarbeit und zur Schließung bekannter Architektur-Lücken in BACH und OCEAN. Alle Quell-Komponenten wurden unter Erhalt der Lizenz- und Urheberrechts-Attribution (MIT / Apache-2.0) als isolierte Code-Kopien nach `system/imported_capabilities/` überführt und mit sauberen Adaptern sowie 100% grünen Regressionstests (`system/tests/test_imported_capabilities.py`) ausgestattet.

### 1. Kategorie 1: Gewünscht & bereits gelöst (Sofortige Lückenschließung)
- **CAP-1.1 (Task #1510, P1, `governance`): Atomare Distributed Leases & Work-Claiming**
  - *Quelle:* Roshambo (`roshambo/core/leases.py`, `models.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `coordination` (`ellmos-coordination-choice-bundle` / `lock-master`).
  - *Lückenschluss:* **Behebt BACH Kernlücke 1** („Kein atomarer Claim; worker nimmt offen[0] und startet ohne Anspruch; chat_tray liest erst und markiert danach", siehe Zeilen 677–679 oben).
  - *Adapter:* `imported_capabilities/category_1_solved_wanted/leases/adapter_bach.py` (`try_claim_task_atomic`, `renew_task_lease`, `release_task_lease`).
- **CAP-1.2 (Task #1511, P2, `memory`): Negatives Gedächtnis & Failure Trails**
  - *Quelle:* Roshambo (`roshambo/core/memory_trails.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `working_memory` (`ellmos-working-memory-bundle` / `session-checkpoint`).
  - *Nutzen:* Verhindert autonome Endlosschleifen von Hintergrund-Subagenten durch protokollierte Sackgassen und Kontextabgleich vor Werkzeugausführungen.
  - *Adapter:* `imported_capabilities/category_1_solved_wanted/failure_trails/adapter_bach.py`.
- **CAP-1.3 (Task #1512, P2, `features`): Vertrags- & Kündigungscockpit**
  - *Quelle:* FolderHome (`folderhome/services/contract_store.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `finance_assist` (`ellmos-finance-assist-bundle` / `accounts-core`).
  - *Nutzen:* Proaktives Fristenmanagement, Kündigungserinnerungen und Kostenübersichten für monatliche Fixkosten im modularen Finanz-Assistenten.
  - *Adapter:* `imported_capabilities/category_1_solved_wanted/contract_cockpit/adapter_bach.py`.

### 2. Kategorie 2: Überlegene Lösungen (Modernisierung bestehender Bausteine)
- **CAP-2.1 (Task #1513, P1, `security`): Zero-Trust Model Armor Interceptor**
  - *Quelle:* SentinelFleet (`sentinelfleet/armor/model_armor.py`, `gateway.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `K9-BOUNDARY` (Security Interceptor & Model Armor Gateway).
  - *Vorteil:* Robuste heuristische & regex-basierte Erkennung von Evasion-Mustern (Space-Padding, Delimiter-Manipulation) sowie automatische PII-Redaction (IBAN, API-Keys).
  - *Adapter:* `imported_capabilities/category_2_superior_solutions/model_armor/adapter_bach.py`.
- **CAP-2.2 (Task #1514, P2, `evaluation`): Inter-Rater-Reliabilität (Cohen's Kappa)**
  - *Quelle:* NemoFold (`nemofold/interrater.py`, `structured_codec.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `evaluation` (`skills` / `compare-race` & `ellmos-agents-bundle`).
  - *Vorteil:* Mathematisch fundierte Übereinstimmungsmessung bei Multi-Modell-Vergleichen (Claude vs. GPT vs. Gemini) statt simpler String-Gleichheit.
  - *Adapter:* `imported_capabilities/category_2_superior_solutions/interrater/adapter_bach.py`.
- **CAP-2.3 (Task #1515, P2, `core`): Reversibles Zwei-Phasen Action Journal**
  - *Quelle:* NemoFold (`nemofold/core/action_journal.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `K9-BOUNDARY` (Transaktionale Dateisystem-Schicht / FS-Journaling).
  - *Vorteil:* Transaktionales Dateisystem-Journaling mit SHA-256 Integritätsprüfung und vollständigem automatischem Rollback bei Fehlern oder Abstürzen.
  - *Adapter:* `imported_capabilities/category_2_superior_solutions/action_journal/adapter_bach.py`.
- **CAP-2.4 (Task #1516, P2, `features`): § 14 UStG Rechnungsprüfung & Dispute Loop**
  - *Quelle:* SentinelFleet (`sentinelfleet/compliance.py`, `dispute_loop.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `doc_handler` & `finance_assist` (`ellmos-doc-handler-bundle` / `ellmos-finance-assist-bundle`).
  - *Vorteil:* Validierung formaler Pflichtangaben auf Eingangsrechnungen und automatisierte Generierung rechtssicherer Bestreitungsschreiben bei Formfehlern.
  - *Adapter:* `imported_capabilities/category_2_superior_solutions/administrative_notice_engine/adapter_bach.py`.

### 3. Kategorie 3: Bereichernde Features (Mehrwert für BACH & OCEAN)
- **CAP-3.1 (Task #1517, P2, `gui`): Standalone Blueprint & Circuit SVG Generator**
  - *Quelle:* SentinelFleet (`sentinelfleet/blueprint_graph.py`) & NemoFold (`nemofold/chronicle_svg.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `ellmos-unified-gui` (Recipe & Topology Visualizer).
  - *Vorteil:* Erzeugt leichtgewichtige, interaktive SVG-Topologiediagramme ohne Abhängigkeit von schweren externen JS-Bibliotheken oder fehleranfälligen Mermaid-Renderern.
  - *Adapter:* `imported_capabilities/category_3_enriching_features/blueprint_graph/adapter_ocean_bach.py`.
- **CAP-3.2 (Task #1518, P3, `features`): Haushaltsinventar & Mindestbestands-Tracker**
  - *Quelle:* FolderHome (`folderhome/services/inventory_store.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `daily_life` (`ellmos-daily-life-bundle`).
  - *Adapter:* `imported_capabilities/category_3_enriching_features/inventory_store/adapter_bach.py`.
- **CAP-3.3 (Task #1519, P3, `features`): Medikationsplan & Einnahme-Logger**
  - *Quelle:* FolderHome (`folderhome/services/medication_store.py`)
  - *Zielmodul (Ocean):* `open-ocean` / `health_assist` (`ellmos-health-assist-bundle`).
  - *Adapter:* `imported_capabilities/category_3_enriching_features/medication_store/adapter_bach.py`.
- **CAP-3.4 (Task #1520, P2, `gui`, hängt von #1510 ab): Swarm Radar / GPS Dashboard**
  - *Quelle:* Roshambo & SentinelFleet
  - *Zielmodul (Ocean):* `open-ocean` / `ellmos-unified-gui` & `coordination` (`ellmos-coordination-choice-bundle`).
  - *Vorteil:* Hostübergreifende Live-Übersicht im Dashboard über aktive Agenten, Leases und abgewendete Arbeitskollisionen (ASUS-GEI, WORKSTATION-LG, Mac Studio).
  - *Adapter:* `imported_capabilities/category_3_enriching_features/swarm_radar/adapter_bach_gui.py`.
