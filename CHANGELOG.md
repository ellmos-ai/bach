# BACH Changelog

## Unreleased — Anonymisierer: einzelne Namensteile, Signatur-Logos, ungelesene Mail-Reste

- Von weiteren Personen (`weitere_namen`) werden Vor- und Nachname auch allein ersetzt, auch wenn sie zugleich gewöhnliche Wörter sind; der Rücktausch stellt den Text wieder her. Steht dasselbe Wort zusätzlich klein geschrieben im Text („wir warten lange“ neben „Frau Lange“), wird die Datei abgelehnt. Titelketten werden nie als Name ersetzt. Von der Titel-Ausnahme übersprungene Einträge werden gezählt gemeldet.
- `.eml`: Eingebettete Bilder werden samt Verweis entfernt und gezählt, statt die Mail abzulehnen. Ungelesene Kopfzeilen, Vor- und Nachspann werden entfernt; ein durch HTML-Tags geteilter Name lässt die Datei scheitern. `data:`-Bilder werden mit entfernt, der Fließtext bleibt unverändert. Titel brauchen eine Wortgrenze (Herrmann, Frauke); kleingeschriebene wortgleiche Namen lehnen keine Datei ab.
- Eindeutige Fachwörter (z. B. „Logopädie“, „Ergotherapie“, „Frühförderung“) neben einem erkannten Namen werden nicht mehr mit ihm gelernt und verschwinden deshalb nicht mehr aus der Akte. Jedes andere Wort bleibt am Treffer, denn es kann selbst ein Name sein. Ohne Anonymisierung wird ein eingebettetes Bild in einer Mail genannt.
- Die Namenserkennung greift nie über eine HTML-Tag-Grenze (vorher konnte sie das Markup zerstören). Aus dem Textteil verschwinden nur Klammern, die zu einem entfernten Bild gehören; `<object data=…>` zählt mit. Eine abgelehnte Datei nennt ihren Grund als Kategorie ohne den Namen.
- Der Weg ohne Anonymisierung nennt Dateien, aus denen nur der Text gelesen wurde; ausgenommene Ordner stehen als eine Zeile mit Anzahl in den Hinweisen, versteckte Ordner gar nicht.
- Die `.hinweise.txt` trennt „Ausgelassene Dateien“ von „Verarbeitet, aber bitte prüfen“ (entfernte Bilder je Mail). Bei Hinweisen bleiben die Ausgangsdateien erhalten.

## Unreleased — Anonymisierer meldet keinen Erfolg mehr, wenn etwas ungelesen blieb

- `.eml`/`.msg` mit Anhang, eingebettetem Bild oder angehängter Mail, PDF mit eingebetteter Datei und `.docx`/`.xlsx` mit fremden Teilen werden abgelehnt. Die Akte läuft ohne die Datei weiter und nennt sie mit Grund.
- Linkziele in `.xlsx` werden ersetzt. Die Rest-Prüfung liest zusätzlich die entkodierte Fassung (URL-Kodierung, HTML-Entities). Das Vorschaubild in `.docx` wird entfernt.
- Jede Datei, die nicht in den Bericht eingeht (unbekanntes Format, ausgenommener Ordner, außerhalb des Klientenordners, kein lesbarer Text), steht mit Dateiname und Grund in den Hinweisen.
- Ließ sich keine Datei lesen, bricht der Lauf mit dieser Liste ab und erzeugt keinen Bericht.

## Unreleased — Test für den Berichts-Starter läuft wieder und in der CI

- `test_control_main_passes_configured_dependencies_without_starting_other_work` scheiterte seit der Einführung von `_control_only_mode` mit einem NameError. Aufgefallen ist es nicht, weil `system/tests/test_report_host_loader.py` nicht in der CI-Liste stand; jetzt steht die Datei dort. Kein Produktcode geändert.

## Unreleased — Förderbericht: Nachweis der Rückübersetzung vor dem Cloud-Aufruf

- `BachDocumentAnonymizerPort` kennt `verify_restore_ready`. Der Förderplaner verlangt die Funktion im Cloud-Modus, bevor pseudonymisierter Text das Gerät verlässt. Der Anschluss prüft, dass Lauf, Quellen und Belege genau zu den ausgegebenen Fassungen passen, und fragt dann den Wirt, ob die lokale Zuordnung vollständig und umkehrbar ist. Jede Abweichung sperrt den Lauf.
- Die Funktion ist nur vorhanden, wenn der Wirt in der `anonymizer`-Konfiguration `restore_report` und das neue `verify_restore_ready` liefert. Sonst meldet der Förderplaner den Cloud-Modus sofort als nicht verfügbar, statt erst nach der Freigabe abzubrechen. Lokale und hybride Berichte brauchen sie nicht.
- Tests in `system/tests/test_report_restore_ready.py`.

## Unreleased — Förderbericht: Abschluss wartet bis zu 45 Minuten

- `FINISH_MAX_WAIT_DEFAULT` in `system/gui/api/report_provider.py` steigt von 900 auf 2700 Sekunden. Eine erfundene Akte mit 129.000 Zeichen brauchte mit dem lokalen Modell 804 Sekunden, mit einem Korrekturversuch 1273 Sekunden; nach 900 Sekunden meldete der Client „Ausgang unbekannt“, obwohl der Lauf weiterging. Das Warten endet wie bisher, sobald der Lauf abgeschlossen ist. `BACH_REPORT_FINISH_MAX_WAIT_SECONDS` gilt unverändert (30 bis 7200).

## Unreleased — Berichts-Leser: PDF mit Bildern, Scans, `.doc` ohne antiword

- `BachDocumentReaderPort` (`report_provider_adapter.py`) liest die Textebene eines PDF unverändert und hängt den OCR-Text eingebetteter Bilder an (auch in Form-XObjects). Ein Bild ohne erkennbaren Text (Logo) wird übersprungen. Eine Seite ohne Textebene und ohne extrahierbares Bild wird mit `pdftoppm` (ersatzweise optional PyMuPDF, nur wenn `pdftoppm` fehlt) gerendert und per OCR gelesen. OCR läuft über `tesseract stdin stdout -l deu+eng`, ohne Temp-Dateien. Bilddateien (png, jpg, tif) werden ebenfalls gelesen.
- Bleiben bewusst Ablehnungen: Bilder ohne tesseract (`ocr_unavailable`), fehlender Seitenrenderer (`ocr_render_unavailable`), Inline-Bilder auf Seiten mit Textebene, Formulare, eingebettete Dateien und jede Annotation außer einem `/Link` ohne Erscheinungsbild. Neue öffentliche Ablehnungscodes: `ocr_unavailable`, `ocr_render_unavailable`, `doc_converter_unavailable`.
- Sicherheitsgrenzen: tesseract bekommt nur von Pillow neu kodierte PNG-Bytes (Stdin-Daten, die kein Bild sind, würde tesseract als Dateiliste lesen); höchstens 50 Mio. Pixel, deklarierte Bildgröße wird vor dem Dekodieren geprüft, mehrseitige TIFF abgelehnt; je Dokument höchstens 60 OCR-Aufrufe und 300 s; Seitengröße inklusive `/UserUnit` begrenzt, `pdftoppm -scale-to`.
- `.doc`: antiword, sonst macOS `textutil` (`-format doc -noload`); die OLE-Signatur wird vor jedem Konverter verlangt (`unsupported_source` sonst). Ohne Konverter `doc_converter_unavailable`.
- Tests in `system/tests/test_report_provider.py`, darunter echte kleine PDFs und ein echter tesseract-Lauf (übersprungen, wenn tesseract mit deu+eng fehlt).

## Unreleased — Deploy-Werkzeuge für den Dienst-Host im Repo

- Neu: `system/tools/deploy/` mit `deploy.sh`, `workers_ctl.py` und `gui_dist_switch.sh`. Bisher lagen diese Werkzeuge nur ungetrackt auf dem Dienst-Host. Pfade und Dienste lassen sich über Umgebungsvariablen einstellen; das Skript enthält keine Hostnamen.
- `workers_ctl.py busy` zählt einen Worker als beschäftigt bei gebundener Task (`active_task_id`), aktiver Modellanfrage oder gehaltener Lease aus der Auswahlvorschau, auch wenn sie von einer toten Generation stammt. Eine unlesbare Antwort zählt ebenfalls als beschäftigt. Die frühere Fassung suchte `task_id` und übersah laufende Aufgaben.
- `deploy.sh` führt eine eingefrorene Kopie seiner selbst aus, weil der Fast-Forward die Arbeitskopie umschreibt. Nach dem Fast-Forward stellt es den öffentlichen Quellklon des neuen Stands bereit und prüft, dass neue Task-Worktrees von ihm ausgehen (`SOURCE_CLONE_OK`).
- Die Sicherung einer Phase gilt erst als fertig, wenn `snapshot.done` steht; die Marke wird als Letztes geschrieben. Bricht ein Lauf in der Sicherung ab, wiederholt der nächste Lauf sie ganz, statt ohne Datenbanksicherung und Worker-Liste weiterzumachen. Die alten Commit-Stände werden nur geschrieben, solange sie fehlen. Kurz vor dem Neustart fragt das Skript noch einmal, ob ein Worker arbeitet.
- `OO_WHEEL=1` (nur zusammen mit `OO_T`) baut das open-ocean-Wheel aus einem sauberen Export von `OO_T` und installiert es ins Dienst-venv. Enthält das Wheel noch `ocean_resources/`, bricht das Skript vor der Installation ab. Die Sicherung legt vorher die installierten open-ocean-Dateien als `prev-open-ocean-dist.tgz` ab, der Rückweg deinstalliert und entpackt sie wieder. Nach dem Neustart prüft das Skript, dass `ocean_resources` aus dem eigenen Paket lädt (`LOAD_VERIFIED_OK`).
- Tests in `system/tests/test_deploy_workers_ctl.py`, darunter ein Lauf gegen Wegwerf-Repos mit Stubs für `launchctl` und `curl`: Abbruch in der Sicherung, Abbruch nach Sicherung und Fast-Forward, zweiter Lauf. Der alte Commit-Stand bleibt erhalten und der Rückweg setzt den Klon wieder darauf zurück.

## Unreleased — Ticket-Lease-Marker sind keine Worker-Arbeit (T-20261129-475993187)

- `TaskLeaseClient.task_candidates` lässt Tasks mit genau dem Marker `ticket:<ID>:ticket-master` aus, lokal per SQL und remote als Filter, wie bisher die Review-Marker. Andere Ticket-Provenienz (`ticket:<ID>:<Erzeuger>`, Claim-Salt nach TASKDB-SALT-LEASE-VERTRAG-v1) bleibt gewöhnliche Arbeit. ticket-master legt sie über `POST /api/tasks` als Claim-Sperre über Hosts hinweg an (`ticket:<ID>:ticket-master`). Bisher nahmen die allgemeinen Worker sie als gewöhnliche Aufgabe auf und arbeiteten den Tickettitel ab (Task #4502 am 29.11.). Ein solches Ticket blieb dabei für alle ticket-master-Hosts gesperrt.
- Auch der Legacy-Pfad `offene_tasks` (`task_runner.py`, genutzt von `worker.py --category tickets|all`) lässt genau diesen Marker aus, in beiden Abfragen. Ein per `return` auf `pending` zurückgesetzter Marker wäre dort sonst wieder Arbeit gewesen. Schemata ohne `source`-Spalte bleiben unverändert. Tests in `system/tests/test_task_runner_ticket_lease_markers.py` (T-20261129-247807941, F3).
- Die Lease selbst bleibt erhalten: `POST /api/tasks/{id}/lease` prüft die Quelle nicht.
- Tests in `system/tests/test_native_lease_content.py` (lokal und remote).
- Die Neustart-Reconciliation persistenter Worker (`_persistent_worker_reconciliation_scan`) liest ihr Inventar mit `task_candidates(include_ticket_lease_markers=True)` und sieht Marker damit wieder. Lease oder Trace einer alten Worker-Generation auf einem Marker blockiert die Freigabe wie bei jeder anderen Task; bisher galt die Generation dann als `settled`. Die normale Abholung schließt Marker weiter aus. Der Quelltext von `task_candidates` gehört zum Tracevertrag, ältere Checkpoints enden deshalb fail-closed in `checkpoint_contract_mismatch`. Tests in `system/tests/test_persistent_worker_recovery.py` (T-20261129-247807941, F2).

## Unreleased — Migrationsbackup: Symmetrische Prüfung leerer WAL-Dateien

- `system/core/db.py`: `_same_source_state_with_empty_wal_transition()` akzeptiert nun symmetrisch zu `_same_source_state_for_backup_reuse()` auch den Übergang von einer leeren `0`-Byte-`-wal`-Sidecar-Datei zu `absent` bei unveränderter Datenbank-Identität, wie er nach `_mark_applied([])` auf WAL-Datenbanken beim Schließen des Read-Only-Backup-Handles auftreten kann. Nicht-leere WAL-Änderungen und ausgetauschte leere WAL-Inodes bleiben weiterhin strikt blockiert.
- Tests `system/tests/test_migration_backup.py`: Regressionstests für `empty -> absent`-WAL-Übergänge und `UpdateHandler._run_migrations` auf WAL-Datenbanken ergänzt.
- `system/hub/db_sync_readiness.py` (und die Standalone-Kopie `.MODULES/db_sync_readiness`): Quell-Pin `CORE_DB_SHA256` auf den geänderten Stand von `system/core/db.py` nachgezogen; ohne Nachpinnen lehnte `validate_native_db()` jede native DB mit `core-source-pin-mismatch` ab.

## Unreleased — Kredite und Umschuldung über credits-core

- Neuer Handler `bach kredit` (`import`, `list`, `ueberblick`, `vergleich --angebot ZINS/MONATE`) als dünner Adapter auf das Ocean-Modul `credits-core` (Finanzbündel `ellmos-finance-assist-bundle`). Fachlogik und Speicher liegen im Modul, BACH übersetzt nur das Format `umschuldung-state/1` und formatiert die Ausgabe.
- Migration `055_credit_contracts.sql` und `schema.sql` legen die Tabelle `credit_contracts` an (Nutzerdaten, `dist_type = 0`).
- `ocean_stack_bridge.load_credits_core_module()` lädt das Modul aus dem Nachbar-Repo oder der Installation.
- Tests `system/tests/test_kredit_handler.py` (13, nur künstliche Daten; werden übersprungen, wenn `credits-core` nicht installiert ist).

## [3.15.0-ocean-stack-m1] – BACH als gebrandeter Teil-OS-Stack von Ocean (2026-10-31)

- **Zentrale Ocean-Stack-Consumer-Brücke (`system/hub/_services/ocean_stack_bridge.py`):** Verbindet BACH direkt mit den herausgelösten und neuen Ocean-Modulen (`ocean-resources` `RAMDistributor`, `task-master` `TaskLeaseManager`, `open-ocean` `worker_worktree_policy`, `task_result_review_policy`, `escalation_ladder`, `persona_routing`, `learning_loop`, `agent_library`, `capability_views`, `governance_bridge`) und exponiert den Live-Bindungsstatus unter `GET /api/ocean/stack-bindings`.
- **Verbindlicher Deprecation-Mechanismus (`@deprecated_legacy_bach`):** BACH-interne Alt-Implementierungen (`OceanRamDistributor` in `ocean_resources_adapter.py`, `BundledTaskPlanClient` in `taskplan_bridge.py`) sind mit `@deprecated_legacy_bach("<canonical-ocean-module>")` dekoriert (`__bach_deprecated__ = True`, `DeprecationWarning`) und in `DEPRICATED.md` dokumentiert.
- **Vertragstests (`system/tests/test_ocean_stack_consumption.py`):** 8/8 Tests prüfen alle 10 produktiven Ocean-Seams, Lease-Lifecycle, RAM-Admission, konfigurierbare Review-Regeln, Eskalationsleiter und Deprecation-Signale.

## Unreleased — Sicherheit Homecontrol/Robotik (PB-13, #3996)

- Lese-Routen `/api/homecontrol/*` und `/api/robotics/*` bleiben ohne Grant erreichbar (Antworten tragen `demo`). Schreibende/aktorische Routen folgen der Rechtematrix (`smarthome_robotics`, Standard aus): ohne Grant HTTP 403 mit `{"error": "permission_required", "permission": "smarthome_robotics", "hint": ...}` statt fest verdrahtetem `True`.
- `POST /api/robotics/estop` setzt einen persistenten E-Stop (`~/.bach/robotics_estop.json`, überlebt Requests und Neustarts; kein Grant nötig). Solange er aktiv ist, lehnt die Robotik jede Aktorik/Navigation ab. Freigabe nur über das neue `POST /api/robotics/estop/reset` (Geräteanmeldung + Grant). Voraussetzung: `ellmos-robotics` mit `state_path` (PB-13-PR).
- Antworten mit Demo-Daten tragen `demo: true` (Nutzerentscheidung E3).
- `HomeAssistantConnector` (BACH-Kopie): `domain`/`service`/`entity_id`/`event_type` per Allowlist validiert, gefährliche Domains (`shell_command`, `hassio`, `rest_command`, ...) gesperrt – kein Pfad-Traversal/SSRF über die HA-REST-URL.

## Unreleased — Task-Leases: Ersteller-Vorrang konfigurierbar

- Neue Einstellung `task_lease_creator_priority.v1` (Schema `bach.task-lease-creator-priority.v1`) steuert einen befristeten Ersteller-Vorrang auf Task-Leases. Der Vorrang ist standardmäßig **aus**; ist er aktiv, gilt ein Fenster von 120 Sekunden (`DEFAULT_WINDOW_SECONDS`, Obergrenze 86400).
- Bedienung über den Handler `task-lease` mit den Operationen `task-lease.status` und `task-lease.set` (mit `dry_run`); Schreibvorgänge laufen als CAS über `configuration_version` und verlangen einen `actor`.
- Sequenzschritte behalten ihren Schutz von 600 Sekunden unverändert: für Tasks aus der Sequenzplanung (`created_by == "user"`) greift kein Ersteller-Fenster, es gilt weiterhin der Sequenzschritt.
- Die Umgebungsvariable `BACH_TASK_LEASE_CREATOR_WINDOW` bleibt als Override erhalten und wird von `LeaseConfig.from_env()` nur bei expliziter Angabe gelesen; ohne Env bleibt `creator_window_seconds` `None`.
- Verweigerungen im Ersteller-Vorrang werden als `creator_priority` mit HTTP 409 gemeldet; Ersteller selbst, `grant`-Delegationen und `review_authorized` sind ausgenommen.

## [3.15.0] – BACH fließt ins Meer – gemeinsame GUI (2026-10-31)

- Gemeinsame Frontendquelle: ellmos-system-gui; BACH behält seine nativen APIs und privaten Daten. GUI-Pin 0.2.29/a42adda6 ist über den Verbraucher-PR angebunden (`pinned_release`, gepinnt am 2026-10-26).
- Doku-Nachführung: der geplante Zwischenpin 0.2.27 war überholt; die Integritätstests verriegeln auf 0.2.29, ein Downgrade wird nicht durchgeführt. Mac-Deploy bleibt separat offen.
- Paketmetadaten und aktuelle README-Versionsangaben auf 3.15.0 vorbereitet. Abnahme, Mac-Deploy und Tag folgen erst nach den belegten Integrationsgates.
- Exakte GUI-Hashes, Releasekriterien und offene Ocean-/Installer-/Worker-Grenzen: [Meilensteinvertrag](docs/operations/BACH-3.15.0-MILESTONE.md).

## Unreleased — structured hook diagnostics

- Hook notices remain visible on stderr when a handler returns valid JSON. JSON payloads remain byte-identical; ordinary text responses keep their existing notices. This fixes the PromptBoard API parsing regression recorded in task #2105.

Alle wichtigen Änderungen an BACH werden hier dokumentiert.

Copyright (c) 2026 BACH Contributors. Alle Rechte vorbehalten.

## [Unreleased]

- **Modul-Paketmanager & Modularer Core Export (session, cache, scheduler) (Tasks #-36 & #-37, 2026-11-05):**
  - **Modularer Core Standalone-Export (Task #-36):**
    - 3 autarke Standalone-Module in `.MODULES/` erstellt und validiert:
      - `session` (`.MODULES/session/`): Eigenständiges Session-Lifecycle-Management, Dauer-Berechnung und Coaching-Nudges für Zwischen-Task-Prüfungen (`between_task_check`).
      - `cache` (`.MODULES/cache/`): Multi-Tier Key-Value Store mit TTL-Ablauf, Namespace-Isolation (`cache.namespace("...")`), `@cached` Funktionsdekorator mit Hash-Keys, Hit/Miss/Eviction-Telemetrie und JSON-Persistenz.
      - `scheduler` (`.MODULES/scheduler/`): Standalone periodische Job-Scheduling-Engine mit Intervallsteuerung, Error-Containment, Quittungs-Historie und Einzellauf-Erzwingung (`run_job`).
    - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_session_module()`, `load_cache_module()`, `load_scheduler_module()`; Alias-Mapping und In-Tree-Detection aktualisiert.
    - Standalone-Zähler in `ocean_modularized_services_status()` auf 24/24 gebundene Dienste erweitert (100.0% Standalone-Betrieb).
    - 10/10 Modultests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - **Modularer Core & Update-Zentrale Modul-Paketmanager (Task #-37):**
    - Neuer CLI/API Handler `ModulesHandler` (`system/hub/modules.py`):
      - CLI-Operationen: `bach modules list`, `bach modules status`, `bach modules check [name]`, `bach modules install <path|zip>`, `bach modules update [--dry-run]`, `bach modules export <name>`, `bach modules wire`, `bach modules help`.
      - SemVer-basierter Update-Scan gegen lokale Quellen und Checkouts.
    - Integration in `system/hub/update.py`: `bach update modules [--dry-run]` triggert automatisch den Modul-Update-Scan.
    - Web-GUI (`system/gui/server.py` & `system/gui/templates/index.html`):
      - Neue API-Endpunkte: `GET /api/modules/list`, `POST /api/modules/update`, `POST /api/modules/wire`.
      - Dashboard-Erweiterung: Neuer Button `📦 Auf Updates prüfen` mit Live-Feedback.
    - Testabdeckung: 7/7 Tests in `system/tests/test_modules_handler.py` erfolgreich durchgeführt.

- **Prompt-Runner mit Persona-Binding & Modularer Core Export (inbox, email_bridge, notify) (Tasks #-34 & #-35, 2026-11-05):**
  - **GUI & Web-Chat Prompt-Runner (Task #-35):**
    - `prompt-chat-draft.js`: Payload-Erweiterung für `store()` und `consume()` mit Metadaten (`autorun`, `agent_id`, `slot_id`, `persona`) bei voller Rückwärtskompatibilität zu String-Verbrauchern und unverletzter Einweg-Sicherheit.
    - Web-GUI (`prompt-library.html` & `index.html`): Neue Prompt-Runner-Aktionen `🚀 Direkt ausführen` in der Prompt-Bibliothek (für aufgelöste und rohe Templates) sowie im Dashboard Schnell-Prompt mit Ziel- und Persona-Vorauswahl (`#pl-chat-target`).
    - Chat-GUI (`chat.html`): Dynamische Bindung von `draftAgentId` an den Chat-Request (`/api/chat-control/chat`) und automatische Ausführung (`pendingPromptAutorun`) mit Composer-Freigabeprüfung.
    - Testabdeckung: 17/17 Tests in `test_prompt_chat_draft.py` erfolgreich durchgeführt.
  - **Modularer Core Standalone-Export (Task #-34):**
    - 3 autarke Standalone-Module in `.MODULES/` erstellt:
      - `inbox`: Eigenständiges Verzeichnis-Scanning, sichere Ausschlussfilter (Locks, temporäre Dateien, versteckte Verzeichnisse) und atomare Dateiaufnahme.
      - `email_bridge`: Two-Phase-Commit Entwurfssicherheit (Draft-First), Adressvalidierung und Outbox-Statusprüfung.
      - `notify`: Multi-Channel Benachrichtigungsrouter (Desktop, Console, Queue, Webhook), Tag-Präfixe und asynchrone Warteschlange.
    - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_inbox_module()`, `load_email_bridge_module()`, `load_notify_module()`; Alias-Mapping und Pfade integriert.
    - Standalone-Zähler in `ocean_modularized_services_status()` auf 21/21 gebundene Module erweitert (100% autarker Betrieb).
    - 16/16 Modultests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.

- **PromptBoard Zwei-Wege-Sync & Modularer Core Export (prompt, message_delivery, conversation_store) (Tasks #-32 & #-33, 2026-11-04):**
  - **PromptBoard Zwei-Wege-Sync (Two-Way-Sync) (Task #-33):**
    - `PromptHandler` (`system/hub/prompt.py`): Neue Methode `sync_promptboard(library_path, category, dry_run)` und CLI-Operation `bach prompt sync-promptboard [library.json] [--dry-run]` implementiert (bidirektionaler Abgleich von Templates, Versionsarchivierung bei Aktualisierung, Tag-Merging und atomare Speicherung).
    - Web-GUI (`system/gui/server.py` & `prompt-library.html`): Neue Endpunkte `GET /api/prompt-library/sync-promptboard/preview` und `POST /api/prompt-library/sync-promptboard` sowie Button `🔄 Zwei-Wege-Sync` mit Feedback-Handling und dynamischem List-Reload.
    - Tray-App (`chat_tray.py`): Neuer Menüeintrag `🔄 PromptBoard Zwei-Wege-Sync` mit Benachrichtigung im PromptBoard-Submenü integriert.
    - Testabdeckung: 36/36 Tests in `test_promptboard_import.py` und erweiterte Tray-Aktionstests in `test_connectors_and_tray.py` erfolgreich durchgeführt.
  - **Modularer Core Standalone-Export (Task #-32):**
    - 3 autarke Standalone-Module in `.MODULES/` erstellt:
      - `prompt`: Template- und Board-Verwaltung, Tag-Serialisierung und Zwei-Wege-PromptBoard-Synchronisation.
      - `message_delivery`: Atomare Nachrichtenzustellung, Multi-Partner-Routing (User, Claude, Gemini, Codex, Ollama) und Archivierung.
      - `conversation_store`: Transcript-Speicherung mit gehashten Session-IDs (`chat-runtime:v1:<sha256>`), Rollenvalidierung und Begrenzung von Max-Messages / Max-Content-Chars.
    - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_prompt_module()`, `load_message_delivery_module()`, `load_conversation_store_module()`; Alias-Mapping und Pfade in `detect_legacy_in_tree_services()` integriert.
    - Standalone-Zähler in `ocean_modularized_services_status()` auf 18/18 gebundene Module erweitert (100% autarker Betrieb).
    - 7/7 Modultests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.

- **Modularer Core: Export Dienstgruppe (telemetry, limits, worker_policy) & GUI Dashboard Update-Zentrale (Tasks #-30 & #-31, 2026-11-04):**
  - **Modularer Core Standalone-Export (Task #-30):**
    - 3 autarke Standalone-Module für `telemetry` (Low-Cardinality Counter Engine & SQLite/In-Memory Adapter), `limits` (Laufzeit-Limits & Timeout-Registry) und `worker_policy` (Fail-Soft Worker Review & Execution Policy) via `bach skills export-module` exportiert und validiert.
    - Synchronisation nach `.MODULES/` via `bach update modules --sync` und Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py` (`load_telemetry_module()`, `load_limits_module()`, `load_worker_policy_module()`).
    - Delegation in `system/hub/telemetry.py` und `system/hub/worker_policy.py` auf Standalone-Loader umgestellt; `system/hub/update.py` sucht Modul-Exporte in `exports/modules` und `system/exports/modules`.
    - `ocean_modularized_services_status()` auf 15/15 gebundene Standalone-Module erweitert (100% Standalone-Betrieb).
    - 8/8 Tests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - **GUI Dashboard Modul-Installations- & Update-Zentrale mit Live-Sync Button (Task #-31):**
    - Web-GUI (`system/gui/templates/index.html`): Neue interaktive Dashboard-Card „📦 Standalone-Module & Update-Zentrale“ integriert (Live-Badge `15/15 aktiv (Standalone)`, 15-Modul-Statusgrid mit Echtzeit-Indikatoren, 1-Click `🔄 Jetzt synchronisieren (Live-Sync)` via `POST /api/modules/sync` mit dynamischem Reload).
    - Tray-App (`chat_tray.py`): Dynamische Zählung aktiver Standalone-Module (`📦 Standalone-Module (15/15 aktiv)`) im Kontextmenü und bei Status-Benachrichtigungen.
    - 124/124 Tests in `test_connectors_and_tray.py` und `test_ocean_stack_consumption.py` vollständig grün.

- **Modularer Core: Export Dienstgruppe (token_budget, rate_limit_policy, audit_logger) & GUI/Tray Live-Status (Tasks #-28 & #-29, 2026-11-03):**
  - **Modularer Core Standalone-Export (Task #-28):**
    - 3 autarke Standalone-Module für `token_budget` (Token-Quota, Burn-Rate-Status & Soft-Gate), `rate_limit_policy` (429 Cooldowns, Retry-After Header Parser & Exponential Backoff) und `audit_logger` (Strukturierte Audit-Events & Fail-Soft System-Health Audit) via `bach skills export-module` exportiert und validiert.
    - Synchronisation nach `.MODULES/` via `bach update modules --sync` und Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py` (`load_token_budget_module()`, `load_rate_limit_policy_module()`, `load_audit_logger_module()`).
    - `ocean_modularized_services_status()` auf 12/12 gebundene Standalone-Module erweitert (100% Standalone-Betrieb).
    - Relative-Import-Fix in `session_checkpoint_adapter.py` zur nahtlosen autarken Ausführung.
  - **GUI & Tray Auto-Update Check & Status-Indikator (Task #-29):**
    - Neuer API-Endpunkt `GET /api/modules/status` (exponiert Standalone-Count 12, Gesamtübersicht, verbleibende Monolithen und Auto-Update-Bereitschaft) und `POST /api/modules/sync` in `system/gui/server.py` implementiert; `GET /api/status` um `modular_services` erweitert; Pfade in `EXEMPT_API_PATHS` registriert.
    - Tray-App (`chat_tray.py`): Neuer Menüeintrag `📦 Standalone-Module (12/12 aktiv)` mit Submenü (Status-Indikatoren aller 12 Module, 1-Click `🔄 Modul-Sync ausführen`, Smoke-Snapshot-Verdrahtung).
    - 8/8 Tests in `test_ocean_stack_consumption.py`, 116/116 Tests in `test_connectors_and_tray.py`, 30/30 in `test_skills_handler.py` und 61/61 in `test_update_handler.py` bestanden (Gesamtsuite 100% grün).

- **Tray & GUI Favoriten-Prompts Schnellzugriff, Auto-Vorschau und Modularer Core Auto-Detect (Tasks #-26 & #-27, 2026-11-03):**
  - **Favoriten-Prompts & Schnellzugriff (Task #-26):**
    - Neuer Endpunkt `POST /api/prompt-library/{prompt_id}/favorite` und Eigenschaft `is_favorite` in `server.py` implementiert; Filter `?favorites=1` hinzugefügt.
    - CLI & SDK Handler: `bach prompt favorite <id_oder_name> [--list]` in `system/hub/prompt.py` verankert.
    - Web-GUI (`prompt-library.html`): Schnellfilter `⭐ Favoriten`, 1-Click Inline-Favoritenstern in der Prompt-Liste und Favorit-Button in den Detailaktionen integriert.
    - Tray-App (`chat_tray.py`): Neuer Menübereich `⭐ Favoriten-Prompts (Schnellzugriff)` mit Auto-Vorschau (`🔍 "..."`), Text-Kopieren, Direkt-Senden und Chat-Entwurf.
    - 16/16 Tests in `test_prompt_chat_draft.py` und 114/114 Tests in `test_connectors_and_tray.py` erfolgreich durchgeführt.
  - **Modularer Core: Auto-Erkennung & Standalone-Umschaltung (Task #-27):**
    - `detect_legacy_in_tree_services()`: Automatischer Abgleich aller 151 In-Tree Hub-Dienste gegen Standalone-Pakete in `exports/modules/`, `.MODULES/` und Repositories implementiert.
    - `get_service_or_standalone()` & `auto_switch_to_standalone_modules()`: Dynamischer Resolver und automatisches Hot-Wiring verfügbarer Standalone-Module mit `@deprecated_legacy_bach` Fallback.
    - Export der nächsten 3 High-Readiness Module (`agent_process_provider`, `session_checkpoint_provider`, `db_sync_readiness`) via `bach skills export-module` und Hot-Wiring in `ocean_modularized_services_status()` (jetzt 9/9 Standalone-Module gebunden).
    - 8/8 Tests in `test_ocean_stack_consumption.py` und 61/61 Tests in `test_update_handler.py` erfolgreich durchgeführt.

- **Modularisierung: Export der Standalone-Module `domain_writer_gate`, `scheduler_provider` und `db_sync_adapter` (Task #-25, 2026-11-03):**
  - Standalone-Module für `domain_writer_gate`, `scheduler_provider` und `db_sync_adapter` mit `manifest.json`, `src/`, `tests/`, `README.md` und ZIP-Archiven via `bach skills export-module` exportiert und validiert.
  - Dynamische Seam-Loader (`load_domain_writer_gate_module()`, `load_scheduler_provider_module()`, `load_db_sync_adapter_module()`) und `ocean_modularized_services_status()` in `system/hub/_services/ocean_stack_bridge.py` verankert (6/6 Standalone-Module gebunden).
  - Smoke- und Validierungstests in allen drei Modulen sowie Integrationstests in `system/tests/test_ocean_stack_consumption.py` erfolgreich durchgeführt (100% grün).

- **PromptBoard Tray- & GUI-Integration, Modularer Skill-Export/Import und Update-Engine (`bach update`) (2026-11-02):**
  - **PromptBoard & Tray-App (Task #-6 & #-9):** Tray-Menü (`chat_tray.py`) um PromptBoard Web-Zugang und Chat-Draft-Aktion ("💬 Im Chat öffnen" mit Zwischenablage-Puffer und Weiterleitung an `/chat`) erweitert; Windows `.exe`-Starts via `os.startfile` entkoppelt; GET-Endpoint `/api/prompt-library/import-promptboard/preview` für Dry-Run Vorschau sowie Klick-Filterung via Tag-Pills in `prompt-library.html` hinzugefügt.
  - **Self-contained Modul- & Skill-Export/-Import (Task #-5):** `skills export` (`hub/skills.py`) exportiert nun strukturierte Verzeichnisse mit `manifest.json` (`selfcontained: true`), Tools und Workflows; `skills install` erlaubt In-Place-Upgrade bestehender Single-File-Skills mit automatischem Backup in `exports/_backups/`.
  - **Update-Engine & Multi-Agent Skill-Sync (Task #-7 & #-10):** `bach update` (`hub/update.py`) implementiert mit Subbefehlen `skills` (Versionsabgleich gegen `data/skill_sources.json`, Backup & In-Place-Update, `--sync-copies` für `~/.claude/skills` und `~/.codex/skills`), `modules` (Inventarisierung geteilter Module unter `.MODULES/.CONTROL/`) und `all` (gebündelter Check).


- **Gebundene Ergebnisabgabe, `complete=true/false` und Remote-Selbstcheck-Symmetrie (T-20261018-781567022, Task #2211):** Gebundene Worker-Ergebnisabgaben (`task_manage(action='submit_result'|'done')` und `bach_command task done|submit_result`) verlangen ausdrücklich `complete=true/false`, weisen `complete=true` nach einer Zerlegung im selben Lauf („Zerlegung ist kein Abschluss") sowie bei expliziter Selbstmeldung offener Pflichtarbeit im Ergebnistext ab und geben bei fehlendem `--complete` bzw. fehlendem Selbstcheck im CLI-Pfad gezielte Hinweise zurück. `TaskLeaseClient` behandelt HTTP 422 im Remote-Modus symmetrisch zum lokalen Pfad (`LeaseSelfCheckRequiredError` / `LeaseRequestRejectedError`), ohne die aktive Lease fälschlich zu deaktivieren. `_is_terminal_parked` prüft Nicht-Mapping-Eingaben fail-closed (`True`).

- **Dokumentation, Discoverability & Pfad B Marketing (Stand 2026-10-18):** GitHub-Repo-Beschreibung auf v3.15.0 synchronisiert; vollständige zweisprachige README-Parität (`README.md` & `README.de.md`) mit aktuellen Verifikations-Badges (Last Checked 2026-10-18, § 521 BGB Haftung, duale 48h Security Response SLA); zwei syntax-validierte Mermaid-Diagramme (System-Topologie und Zero-Egress Ausführungssequenz); programmatischer Python-Schnelleinstieg (`bach_api`); aktualisierter RAG-Kontext in `llms.txt` (Stand 2026-10-18); initiales lokales `MARKETING-LOG.txt` mit Pfad-B-Revisionsbericht und Handlungsempfehlungen; 5 neue automatisierte Vertragstests in `system/tests/test_marketing_metadata.py` (Version 3.15.0 eingefroren per T-20260920-167562623).

- **Offizieller, auditierter Setter für `tasks.tags` (Task #2065):** `tags` ist jetzt über den gemeinsamen Schreibpfad `apply_task_field_changes` schreibbar: im fenced `POST /api/tasks/{id}/lease/update` sowie per `PUT /api/tasks/{id}` und `PUT /api/v1/tasks/{id}`. Eingabe als Liste, JSON-Array oder komma-getrennter Text wird zu einem kompakten JSON-Array kanonisiert (höchstens 20 Tags, je 1–64 Zeichen, ohne Duplikate); `null` leert das Feld, ungültige Tags liefern HTTP 422 bzw. `LeaseValidationError` ohne Teilschreibung. Jede Änderung steht in `task_history`. Kein CLI-Parameter; Nachtrag bestehender Tasks erst nach Deployment des Leads. Vertrag: `docs/architecture/TASKDB-TASK-TAGS-v1.md`.

- **Session-Ownership in CLI, Library-API und MCP:** `mem session` und Shutdown akzeptieren Session-ID plus Partner und lehnen mehrdeutige oder fremde Zuordnungen vor Schreibzugriffen ab. Der vollständige Abschluss hält die gewählte Sitzung auch bei parallelem Sessionwechsel fest und speichert Bericht, Zeitfenster-Zähler und Fortsetzung atomar. Quick bleibt Pause; ein sekundärer Clock-out-Fehler erscheint als Warnung. Globale Bereinigung, Kompression, Exporte und gemeinsame Autolog-Auswertung wurden aus dem Session-Abschluss entfernt, damit keine fremden Sitzungen verändert werden. Directory-Scan und Auto-Snapshot bleiben erhalten.

- **Gepinnte Governance-Referenzen und Laufbindung (Task #2060, P05 3b + 3c):** Blueprints können in `governance.policy_refs` Einträge der `policy-registry` mit Version, sha256 und Rolle (`role`/`agent`) referenzieren und über `governance.inherits_from` von einer anderen Vorlage erben. BACH löst den Satz über den vorhandenen Registry-Adapter bei Save, Materialize und im Policy-Reader jedes Worker-Laufs exakt auf (wie `skill_refs`, auch bei `/api/workers/run`). Die Bindung setzt nur Materialize; Slot-Editoren und `POST /api/slots` können sie nicht ändern. Bei unbekannter Referenz, Hash-Abweichung, veraltetem Pin, unverifizierter Quelle, ungültiger Rolle oder dem Versuch, ein globales Verbot zu lockern, wird geschlossen abgewiesen; der Fehlercode bleibt stabil. Der hostlokale globale Mindestvertrag (`BACH_GOVERNANCE_GLOBAL_FILE`) steht über allen Schichten; fehlt er, ändert sich für bestehende Agenten nichts. Ein neuerer Policy- oder Vorlagenstand ändert aktive Agenten nicht still; der Wechsel geschieht per Save mit CAS und erneutem Materialize und wird in `governance.pin_log` protokolliert. `bach.worker-execution.v1` erhält additiv `governance_binding {effective_sha256, refs, legacy}` und `model_binding {chain_index 0, backend, model, switch_reason null}`. Blueprints ohne Refs laufen weiter und erscheinen als `legacy`. Vertrag: `docs/architecture/GOVERNANCE-BINDING-v1.md`.

- **Paketgelieferte Systemvorlagen und Provider-Capability (Task #2060, P05 3a + 3e):** Konfigurierte Provider (`BACH_TEMPLATE_PROVIDERS_FILE`) werden per explizitem Sync ohne Shell und mit Timeout aufgerufen. BACH prüft Schema, Version und einen nachgerechneten sha256 und speichert die Vorlage als Systemvorlage mit Provider, Version und Hash, eindeutig je (provider, id, version). Ein fehlender oder fehlerhafter Provider setzt die Vorlage auf `unavailable`; eine andere Version wird nur per expliziter Migration übernommen. Materialisierte Agenten bleiben unverändert. `/api/gui/capabilities` meldet je Provider die letzte echte Probe (`runtime_verified: false`, Provenienz nicht geprüft). Vertrag: `docs/architecture/SYSTEM-TEMPLATE-PROVIDERS-v1.md`.

- **Aufgaben für dynamische Workerprofile (Task #1954):** Der versionierte Zielkatalog berücksichtigt auch dynamische Profile mit authentifiziertem Statusnachweis. Die Zuweisung bindet Profil-ID, Anbieter und Modell; pausierte, fehlerhafte, abgelaufene und private Staffelprofile bleiben gesperrt. Die globale Konfigurationsprüfung umfasst Profiländerungen und bleibt bis zum Task-Commit gültig. Die gemeinsame GUI bietet den Einstieg bei Living- und Running-Profilen. Eine Zuweisung startet keinen Worker und ersetzt keine Task-Lease.

- **Worker-Fehler bleiben nach dem Task-Abschluss sichtbar (Task #1976):** Ollama-Fehler liefern einen begrenzten, strukturierten Fehlervertrag. Ein ausdrücklich gemeldetes Monatslimit erscheint verständlich; `Retry-After` wird nur aus einem gültigen Anbieter-Header übernommen. Providertexte, URLs und Credentials werden dabei nicht an die GUI weitergegeben. Das Ende einer fehlerhaften Task-Besetzung bleibt im Verlauf, überschreibt aber die Fehlerursache nicht. Ein ausdrücklich gestarteter neuer Workerlauf entfernt den alten Fehler. Kein automatischer Cloud-Neustart oder Ersatzmodell.

- **Begrenzte Lernquellen und Prüfkandidaten (Task #1999):** Session-, Hermes-Ledger- und native NemoFold-Voyage-Adapter prüfen Herkunft, Hashes und Verträge und erzeugen auf Anfrage inaktive, versionierte Review-Kandidaten. Analyse und Dry-Run bleiben Vorschau; Speichern aktiviert oder veröffentlicht nichts. Native Promotion sowie Installation und Lauf auf dem Mac Studio bleiben getrennte offene Gates.

### Changed

- **Gemeinsames Gedächtnis BACH = OCEAN aktiv (S2, T-20260920-823767362):** `043_memory_union.py` liegt jetzt in `data/schema/migrations/` und läuft über den Runner; Modul und Vertrag bleiben in `data/schema/memory_union/` (sonst wären sie selbst Migrationen). `schema.sql` trägt den Vertragsstand (memory_*, context_triggers, memory_consolidation, decay_config, Lesson-Nebentabellen, Indizes), weil frische DBs per `init_schema` + `baseline_migrations` alle Migrationen nur buchen. Laptop und Mac wurden am 2026-09-26 bereits direkt umgestellt; dort ist der Lauf ein No-op mit Buchung.

### Fixed

- **Report-Provider: lokaler Modellaufruf kürzt keine Akte mehr still:** Der lokale Modell-Port (`BachModelRoutePort.generate`) prüft vor dem Aufruf, ob Prompt und Systemprompt samt Antwortreserve in das Kontextfenster des Backends (`num_ctx`) passen. Ollama hätte einen zu langen Prompt sonst ohne Fehler von vorne abgeschnitten, also die Berichtsanweisungen und Teile der Akte verloren. Der Lauf endet stattdessen mit `source_extraction_incomplete`. Übernommen aus dem geschlossenen #240.
- **Template-Provider erhalten `TMPDIR` (Task #2060, P05):** Die Kindumgebung des Providers übernimmt jetzt `TMPDIR`. Auf macOS und Linux wich der Provider sonst auf `/tmp` aus, statt das Temp-Verzeichnis des Benutzers zu nutzen. Server-Secrets werden weiterhin nicht weitergegeben.
- **PromptBoard-Review (Task #2043):** Neue Tags werden in Import, CLI und GUI als JSON-Liste ohne leere Elemente gespeichert. Alte Komma-Strings und JSON-Listen bleiben ohne Datenmigration in der GUI bearbeitbar und auch mit Unicode-Tags durchsuchbar. Textänderungen bewahren die bisherigen Tags in der Versionshistorie. Die 404-Meldung nennt wieder Suchquellen und geprüfte Pfade; die sechs Prompt-Hilfen erklären `-n` als Vorschau-Alias.
- **PromptBoard-Import:** GUI, CLI und Library-API nutzen denselben Handler. Vorschau per `bach prompt import-promptboard --dry-run`, strikte Feldprüfung und atomare Transaktionen verhindern unbemerkte JSON-Konvertierungen und Teilimporte. Bestehende Vorlagen bleiben erhalten; die GUI zeigt übersprungene ungültige Einträge an.
- **Release-Hygiene und GUI-Build:** Astro-Manifest wieder mit dem bestehenden 7.3.5-Lockfile abgeglichen, `http-cache-semantics` auf 4.3.0 aktualisiert und ein unvollständiges JavaScript-Funktionsduplikat in der Agenten-Werkstatt entfernt. Persönliche Modul-/Lead-Vorgaben durch lokale Konfiguration bzw. Dokumentationsplatzhalter ersetzt; ein ausgefallener konfigurierter Lead wird nicht mehr durch unbekannte Fallback-Server ersetzt. Gitignore schützt zusätzliche SQLite-Begleitdateien, Credential-Verzeichnisse, verschachtelte Locks und bekannte Konfliktkopien. Nachweis und offene Release-Gates: `docs/operations/RELEASE-AUDIT-2026-10-07.md`.
- **Zwei nie gemergte Fixes aus Alt-Branches gerettet:** (1) `safe_shell` prüft bei `find` die Startpfade jetzt auch nach führenden Optionen (`-H/-L/-P/-O<n>/-D <arg>`); vorher rutschte z. B. `find -L ~ -name '*.pub'` am Secrets-Check vorbei (aus `fix/safe-exec-shell-injection`). (2) `worker.py`, `task_runner.py` und `plan_runner.py` setzen `runtime.max_tool_rounds` nicht mehr auf `0`, was den Hintergrundläufern sämtliche Werkzeuge entzog (aus `fix/worker-tools-budget-20261004`).
- **Mount-Pfade und CORS-Origin gehärtet (CodeQL 292, 334, 336–340):** `hub/mount.py` dämmt Quellpfade an genau einer Stelle ein (Expansion, `realpath`, separatorverankerter Präfixvergleich gegen die kanonischen Wurzeln), bevor ein Pfadobjekt oder Dateisystemzugriff entsteht; `_create_link` prüft die Quelle erneut und beschränkt das Link-Ziel auf `user/`. Die Control-API setzt `Access-Control-Allow-Origin` nur noch aus validierten Bestandteilen zusammen (Schema-Allowlist, IDNA-Host, komprimiertes IPv6, numerischer Port, keine Userinfo). Ersetzt die sich überschneidenden Autofix-PRs #220–#227.
- **Anonymizer: Geburtsdatum blieb in 1 von 300 Profilen unverändert:** `_generate_fake_date_same_age` zog den Datumsversatz aus `-150..+149` Tagen; bei `0` stand das echte Geburtsdatum (und jedes mit demselben Versatz verschobene Datum) im anonymisierten Dokument. Der Versatz liegt jetzt in `±1..150` Tagen. Aufgefallen durch einen sporadisch roten `test_e2e_text_anonymization_spared_officials`.
- **Idle-Worker übernimmt keine Tasks mit offenen Vorgängern mehr:** Der Chat-Tray überspringt im Leerlauf (Pickup-Filter, Standard-Assignees, Universal-Fallback) Tasks, deren `depends_on` noch nicht erfüllt ist. `/api/tasks` und `/api/tasks/{id}` setzen `is_blocked_by_dep` dafür jetzt auf jedem Task und fail-closed über `inspect_task_dependencies` (ungültige oder fehlende Vorgänger blockieren; vorher zählten Legacy-Labels wie `P1` als erfüllt). Fehlt das Feld (ältere API), fragt der Tray den Detail-Endpunkt und behandelt einen ungeklärten Status als blockiert. Aus dem Rescue-Stand #148 übernommen.
- **GUI-Dashboard: offene Tasks und Zuständigkeit (Task #1693):** Die Startseite lädt fünf offene Tasks mit Statusaliasen und zeigt den Gesamtwert vor der Pagination, statt abgeschlossene Tasks mitzuzählen oder den Backlog auf die erste Seite zu begrenzen. Zuständigkeit und hohe Prioritäten verwenden die API-Felder; Ladefehler werden mit einem erneuten Versuch sichtbar. Ältere APIs ohne Gesamtwert zeigen eine unbekannte Anzahl statt eines falschen Zählers.

- **Topologie-Audit & Stdlib-Beschattung in `upgrade check` behoben:** Redundante `sys.path.insert(0, str(HUB_DIR))` in `system/bach.py` (`_handle_upgrade`, `_handle_cookbook`, `_handle_pipeline`, restore, downgrade) entfernt, sodass Standard-Library-Pakete (`email`, `time`) nicht mehr durch gleichnamige Module im `hub/`-Verzeichnis überschattet werden. Zudem `_state_file` in `system/hub/explorer_provider.py` und `UpgradeHandler._topology_evidence_payload` auf den `base_path` der jeweiligen Instanz isoliert, wodurch Testläufe mit temporären Verzeichnissen keine unerlaubten Schreibzugriffe auf das Checkout-Datenverzeichnis mehr versuchen.
- **Task-Sicherheit bei Legacy-Abhängigkeiten und Rheingold-ID-Kollisionen (Task #1344):** Ein gemeinsamer Parser behandelt nichtnumerische oder fehlende `depends_on`-Ziele nun auf API-, CLI-, Session- und Chat-Runner-Pfaden fail-closed, statt Tasklisten abstürzen zu lassen oder Arbeit fälschlich freizugeben. Rheingold-Add, Draft-Promotion und Pull überschreiben bei kollidierenden positiven IDs keine lokalen Tasks mehr; sie brechen mit einem expliziten Kollisionsbefund ab und erhalten Draft-/Lokaldaten zur kontrollierten Reconciliation.
- **Einheitliche FERTIG-Erkennung:** `ist_fertig()` in `chat_runtime` prüft Anfang und Ende der Antwort; der `/auto`-Loop (`_auto_next`) und der Idle-Worker nutzen dieselbe Regel. Vorher las `_auto_next` nur die ersten 200 Zeichen und schob nach einem Abschlussbericht mit FERTIG am Ende weiter an.

### Added

- **LaunchAgent-Vorlagen für Chat-Tray und Telegram-Bot** (`system/launchd/`), hostagnostisch über `$HOME`, mit `OLLAMA_NUM_CTX=16384`. Wert und Speichermessung: `docs/operations/MAC-CHAT-LAUNCHAGENTS.md`.

### Added (vorbereitet, noch nicht aktiv)

- **Gemeinsames Gedächtnisschema BACH = OCEAN, Stufe S1 (T-20260920-823767362):** `system/data/schema/memory_union/` enthält den mit `ellmos-ai/usmc` geteilten Vertrag (`memory_union.py` + `memory_union.contract.json`, byte-identisch, SHA-Pins in `system/tests/test_memory_union.py`) und die Migration `043_memory_union.py`. Sie ergänzt `agent_id`, Namensraum/Sichtbarkeit, `session_id`/`related_to`, `current_task`/`handoff_notes`, `expires_at` und `decay_config` (aus `partner_memory_config`); `memory_working`, `memory_facts` und `context_triggers` werden nur dort neu aufgebaut, wo CHECK/UNIQUE es erzwingen, in einer Transaktion mit Zeilenzahl- und Vertragsprüfung. Bestehende BACH-Schreibpfade (ohne `agent_id`) behalten ihr OR-REPLACE/OR-IGNORE-Verhalten. Gegen eine Kopie der Laptop-`bach.db` gemessen: 0,22 s, alle Zeilen und IDs erhalten, 41 blockierte Trigger erhalten, Views intakt, zweiter Lauf No-op. **Bewusst nicht in `migrations/`**, weil der Runner neue Dateien dort beim nächsten Start jeder Bestands-DB automatisch ausführt; die Aktivierung (und der `schema.sql`-Endstand) gehört zu S2.
- **Gemeinsames Gedächtnisschema, Vertrag v2 mit Lesson-Schema v2 (S2a, T-20260920-823767362):** Vertrag und Modul erneut byte-identisch aus `ellmos-ai/usmc` übernommen (neue SHA-Pins). `043_memory_union.py` ergänzt `memory_lessons` additiv um Provenienz-, Idempotenz-, Feedback- und Zustellspalten und legt `memory_lesson_feedback`, `memory_lesson_delivery_batches` und `memory_lesson_deliveries` an. Gegen eine Kopie der Laptop-`bach.db` gemessen: 0,5 s, Zeilen und ID-Summen aller sechs Gedächtnistabellen gleich, 41 blockierte Trigger erhalten, `integrity_check` ok, zweiter Lauf No-op. Weiterhin **nicht in `migrations/`**; die Aktivierung folgt als eigener Schritt (S2b).

### Added

- **Daily Care & Dev Check (2026-10-08):**
  - **Main Branch Fast-Forward & PR-Integration:** Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (Integration von PR #190 bis #253: u. a. Native Sequences & Marblerun-Worker-Fencing aus PR #253, Shared GUI v0.1.4, Astro Static Assets Allowlist, Agenten-Werkstatt & Blueprints, Life Routinen & Kalender, Domänenkatalog-Manifeste, Salt-Lease-Vertrag v1 für Lead-TaskDB und CodeQL-Sicherheitsremediation).
  - **Session Lifecycle & Partner-Init:** Partner-Session `session_20261008_162204` für Partner Gemini erfolgreich initialisiert und via `session end` sauber beendet; Directory-Scan aktualisiert (6 Änderungen übernommen); Auto-Snapshot erstellt; Continuation-Context intakt; 0 offene Sessions.
  - **Test-Verifikation (100% grün):** Standard-Verifikationssuite (`test_setup_handler.py`, `test_maintain_handler.py`, `test_db_guard_hook.py`, `test_explorer_provider_wiring.py`) mit 138/138 Tests in 46.29s fehlerfrei bestanden.
  - **OpenClaw Competitive Watch (Stand v2026.9.8):** Aktuelle Version `v2026.9.8` (8. Oktober 2026) verifiziert (Multi-Agent Inter-Agent Reply Stabilität, Bereinigung von Session-Zuweisungen, Speicheroptimierung für Multi-Codex-Agentenläufe, Windows Updater-Retry-Logik und 20-Sprachen-Hilfetexte für Silence-Settings). Relevanz für BACHs Boss-Expert-Orchestrierung, Session-Continuation Snapshots, atomare Release- & Rollback-Grenzen (`distribution_releases` v3.14.0) und Task #1118 (OPS-RUN-001) bestätigt.
  - **Doctors, Governance & Health:** Agent Doctor für `ati` und `entwickler` jeweils 7/7 bestanden (`ready: true`, `can_start: true`); Agent Start Dry-Run fehlerfrei; Scheduler Doctor 7/7 bestanden (`ready: true`, 4/5 Jobs aktiv); Maintainer Registry Check 0 Actionable Issues (`healthy: true`); 50/50 Usecases via Dry-Run fehlerfrei durchlaufen (100% verknüpft mit Workflow-Dateien); Skills Health GESUND (30/30 Skills, 10/10 Agenten); 189 Working Memory Einträge auditiert (0 expired); Frisches Backup `userdata_2026-10-08_162846.zip` (0.81 MB) erstellt und 7 Backups rotiert; Dokumentationsbericht (`Doc_Update_Report_2026-10-08_16-25.md`, 2.101 Dokumente geprüft) und 30-Tage-Changelog (`2026-10_docs_report.md`, 138 Änderungen) aktualisiert; Memory-Notiz persistiert.

- **Daily Care & Dev Check (2026-10-03):**
  - **Main Branch Fast-Forward & PR-Integration:** Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (Integration von PRs #185-#189: Ocean GUI deployment, Agent Studio GET routes read only, honest session summaries, Compare-Race worker tree bounds & guarded SDK adapter).
  - **Session Lifecycle & Partner-Init:** Partner-Session `session_20261003_164801` für Partner Gemini erfolgreich gestartet und via `session end` beendet; Directory-Scan aktualisiert (7 Änderungen); Working Memory Cleanup ohne Expired-Einträge; Continuation-Context intakt.
  - **CI-Härtung & Regression-Fix:** Memory-Hook Assert in `test_hook_provider_wiring.py` an Profile-Guard-Bedingung angepasst; Test-Isolation in `conftest.py` gehärtet (`system_dir` Pfadkorrektur und Schema-Initialisierung), sodass `TestLibraryAPI` und In-Process-API-Tests 100% grün laufen.
  - **Test-Verifikation (100% grün):** Alle Testsuiten (Core-Suite inkl. TestLibraryAPI, Provider- & Wiring-Suite, Upgrade-Suite) mit 349/349 Tests in 251.44s fehlerfrei bestanden.
  - **OpenClaw-Abgleich (Stand v2026.9.7):** Version `v2026.9.7` (30. September 2026) verifiziert (Stabilität für lange Konversationen, OpenAI Agents API, "Sign in with ChatGPT" Beta, erweiterte Update-Backups mit Rollback-Schutz, Desktop/Mobile-Kontinuität). Relevanz für BACHs Session-Continuation Snapshots, atomare Release- & Rollback-Grenzen (`distribution_releases` v3.14.0) und Task #1118 (OPS-RUN-001) bestätigt.
  - **Doctors, Governance & Health:** Agent Doctor für `ati` und `entwickler` jeweils 7/7 bestanden (`ready: true`); Agent Start Dry-Run fehlerfrei; Scheduler Doctor 7/7 bestanden (`ready: true`, 4/5 Jobs aktiv); Maintainer Registry Check 0 Actionable Issues (`healthy: true`); 50/50 Usecases via Dry-Run bestanden; Skills Health GESUND (30/30 Skills, 10/10 Agenten); 182 Working Memory Einträge auditiert; Backup `userdata_2026-10-03_171021.zip` (0.81 MB) erstellt; Dokumentationsbericht (`Doc_Update_Report_2026-10-03_16-49.md`) erstellt; Tasks #1214, #1204, #1205, #1202 und #1134 verifiziert und abgeschlossen.

- **Daily Care & Dev Check (2026-10-01):**
  - **Main Branch Fast-Forward & PR-Integration:** Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (Integration von PR #180 expliziter geteilter Adapter mit geforderter Pinned-Source CI, PR #181 Capabilities: Härtung von Leases und Guarded Journals, PR #182 Seal: Identitäts-Update an verifizierten logischen Singleton gebunden, PR #183 Docs(T797): Feature-Vergleich an vollständige statische Paket-Closures gebunden, PR #184 T903: Native Readiness und Pinned Carrier CI gefordert).
  - **Session Lifecycle & Partner-Init:** Partner-Session `session_20261001_161927` für Partner Gemini erfolgreich gestartet; Directory-Scan aktualisiert; Working Memory Cleanup ohne Expired-Einträge; Continuation-Context intakt.
  - **Topologie- & Upgrade-Audit Reparatur:** Standard-Library Beschattung von `email` durch `system/hub/email.py` restlos beseitigt und `_state_file` isoliert; `bach upgrade check --json` liefert nun 100% fehlerfreie Topologie-Evidenz (260 Dateien, 286 Verzeichnisse, 1.733 Knoten, 1.765 Kanten, 0 Drift).
  - **Test-Verifikation (100% grün):** Core-Suite (124 passed in 285s), Provider-/Wiring-Suite (149 passed in 96s) und Upgrade-/Explorer-Suite (74 passed in 53s) fehlerfrei bestanden.
  - **OpenClaw-Abgleich (Stand v2026.9.7):** Neueste Version `v2026.9.7` (30. September 2026) verifiziert (Stabilität für lange Konversationen, OpenAI Agents API, "Sign in with ChatGPT" Beta, erweiterte Update-Backups mit Rollback-Schutz, Desktop/Mobile-Kontinuität). Relevanz für BACHs Session-Continuation Snapshots, atomare Release- & Rollback-Grenzen (`distribution_releases` v3.14.0) und Task #1118 (OPS-RUN-001) bestätigt.
  - **Doctors, Governance & Health:** Agent Doctor für `ati` und `entwickler` jeweils 7/7 bestanden (`ready: true`, `can_start: true`); Agent Start Dry-Run fehlerfrei; Scheduler Doctor 7/7 bestanden (`ready: true`, 4/5 Jobs aktiv); Maintainer Registry Check 0 Actionable Issues (`healthy: true`); 50/50 Usecases via Dry-Run fehlerfrei durchlaufen (100% verknüpft mit Workflow-Dateien); Skills Health GESUND (30/30 Skills, 10/10 Agenten); 179 Working Memory Einträge auditiert (0 expired); Backup `userdata_2026-10-01_155334` (0.80 MB) verifiziert; Dokumentationsbericht (`Doc_Update_Report_2026-10-01_16-30.md`, 2.099 Dokumente geprüft) und 30-Tage-Changelog (`2026-10_docs_report.md`, 148 Änderungen) erstellt; Tasks #1125, #1135, #1136, #1137 verifiziert und abgeschlossen.

- **Daily Care & Dev Check (2026-09-30):**
  - **Main Branch Fast-Forward & PR-Integration:** Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (Integration von PR #176 lokale S7-Fencing-Zustände, PR #177 Activity-Shell-Extraktion, PR #178 S4 Policy & neutrale Context-Hints und PR #179 Seal-Sampling & hermetische CI-Testdatenbank-Fixtures).
  - **Session Lifecycle & Partner-Init:** Partner-Session `session_20260930_161936` für Partner Gemini erfolgreich gestartet; Directory-Scan mit 2 neuen Dateien (`data/schema/migrations/migrate_unify_distribution.py`, `tests/test_migrate_unify_distribution.py`) und 1 bereinigten Migration aus PR #175 erfasst; Working Memory Cleanup ohne Expired-Einträge; Continuation-Context intakt.
  - **Test-Verifikation & CI-Härtung:** Alle Testsuiten (Core-Suite inkl. TestApp-Hermetik mit 53 Tests, 189 Provider-/Wiring-Tests, 87 Distribution-Migrationstests, 2 Dry-Run-Side-Effects-Tests) zu 100% grün.
  - **OpenClaw-Abgleich (Stand v2026.9.6):** Aktuelle Version `v2026.9.6` (September 2026) verifiziert (Support für neue Modelle wie Claude Opus 5.5, GPT-6 Sol/Luna, Grok 4.7; GitHub Reader für öffentliche Diffs/Discussions; Managed Updates & Work Recovery nach Restarts; 30-Tage-Usage-Reporting). Relevanz für atomare Release- & Snapshot-Grenzen in BACH (`distribution_releases` v3.14.0, Task #1118) und lokale Telemetrie (Task #1315) bestätigt.
  - **Doctors, Governance & Health:** Agent Doctor für `ati` und `entwickler` jeweils 7/7 bestanden (`ready: true`, `can_start: true`); Agent Start Dry-Run fehlerfrei; Scheduler Doctor 7/7 bestanden (`ready: true`, 4/5 Jobs aktiv); Maintainer Registry Check 0 Actionable Issues (`healthy: true`); 50/50 Usecases via Dry-Run fehlerfrei durchlaufen (100% verknüpft mit Workflow-Dateien); Skills Health GESUND (30/30 Skills, 10/10 Agenten); 175 Working Memory Einträge auditiert (0 expired); Backup `userdata_2026-09-30_155235` (0.80 MB) verifiziert; Dokumentationsbericht (`Doc_Update_Report_2026-09-30_16-25.md`) und 30-Tage-Changelog (`2026-09_docs_report.md`) erstellt.

- **Daily Care & Dev Check (2026-09-29):**
  - **Main Branch Fast-Forward:** Lokaler `main`-Branch synchronisiert auf den aktuellen Stand von `origin/main` (74 neue Commits integriert, inkl. PR #169 Importierte Fähigkeiten aus Kategorien 1-3, Trithon Phasen 2-5 Routing/Fencing, Device-Auth-Strategie, Task-Model-Binding, Safe-Exec-Härtung).
  - **Session Lifecycle & Partner-Init:** Frische Session `session_20260929_162252` für Partner Gemini gestartet; vorherige Session ordnungsgemäß mit Auto-Snapshot abgeschlossen; Directory-Scan und Continuation-Context intakt.
  - **OpenClaw-Abgleich (Stand v2026.9.6):** Neueste Version `v2026.9.6` (September 2026) analysiert (Managed Updates & Recovery unvollendeter Aufgaben nach Neustarts, verschärfte Befehlsguardrails gegen Shell-Injections und 30-Tage-Usage-Reporting). Relevanz für BACHs Release-Pinning (`distribution_releases` v3.14.0), Session-Continuation Context & Task #1118 (OPS-RUN-001) sowie `safe_exec.py` ohne Shell & Allowlist-Validierung (#137) bestätigt.
  - **Dokumentations-Pflege & Host-Neutralität:** `system/docs/help/health.txt` und `health_en.txt` auf kanonische, hostneutrale Pfade (`~/.bach/bach.db`, `system/hub/health.py`) und Version 1.1.0 gehoben.
  - **Doctors, Governance & Health:** Agent Doctor für `ati` und `entwickler` jeweils 7/7 bestanden (`ready: true`, `can_start: true`); Scheduler Doctor 7/7 bestanden (`ready: true`, 4/5 Jobs aktiv); Maintainer Registry Check 0 Actionable Issues (`healthy: true`); 50/50 Usecases via Dry-Run fehlerfrei durchlaufen (100% verknüpft mit Workflow-Dateien); Skills Health GESUND (30/30 Skills, 10/10 Agenten); 171 Working Memory Einträge auditiert (0 expired).

- **Daily Care & Dev Check (2026-09-24):**
  - **Session Lifecycle & Stale Session Rollover:** Verwaiste 192h-Session `session_20260916_161820` sauber via `bach.py session end` beendet (Auto-Snapshot `auto_20260924_162147` erstellt), frische Session `session_20260924_162242` (Partner: Gemini) initialisiert.
  - **OpenClaw-Abgleich (Stand v2026.9.6):** Aktuelle Version `v2026.9.6` (September 2026) analysiert (Managed-Update Outcomes, Work Recovery after Restarts und aggregiertes Usage Reporting). Relevanz für BACHs Release-Pinning (`distribution_releases` v3.14.0), Session-Continuation Context & Task #1118 (OPS-RUN-001) sowie lokales Low-Cardinality Telemetrie-Design (OPS-TELEM-001 / Task #1315) bestätigt.
  - **Test- & Health-Suite 100% grün:** 191 Core-Tests (inkl. `test_core.py`, `test_smoke.py`, `test_self_heal_handlers.py`, `test_memory_working_cleanup.py`, `test_registry_watcher.py`) in 214s und 187 Provider-/Wiring-Tests (inkl. `test_accounts_via_accounts_core.py`, `test_explorer_provider_wiring.py`, `test_hook_provider_wiring.py`, `test_scheduler_provider_wiring.py`, `test_scheduler_provider.py`, `test_transit_sync_provider_wiring.py`, `test_notify_via_assistant_core.py`, `test_bach_mcp_server.py`, `test_db_guard_hook.py`) in 108s ohne Fehler bestanden (gesamt 378/378 Tests grün).
  - **Doctors & Governance:** Agent Doctor für `ati` und `entwickler` jeweils 7/7 bestanden (`ready: true`, `can_start: true`); Maintainer Registry Check 0 Actionable Issues (`healthy: true`); 50/50 Usecases via Dry-Run fehlerfrei durchlaufen (100% verknüpft mit Workflow-Dateien); 2.110 Dokumente geprüft (`Doc_Update_Report_2026-09-24_16-30.md`, 0 veraltet >60d); 164 Working Memory Einträge auditiert.

- **Daily Care & Dev Check (2026-09-23):**
  - **Session Lifecycle & Stale Session Cleanup:** Verwaiste 52h-Session `session_20260921_121554` sauber via `bach.py session end` beendet (Auto-Snapshot `auto_20260923_163539` erstellt), frische Session `session_20260923_163545` (Partner: Gemini) initialisiert.
  - **OpenClaw-Abgleich (Stand v2026.9.5 LTS):** Aktueller Stand der "gateway-only extended-stable" LTS v2026.9.5 analysiert (Docker Image Pinning zur Absicherung von Produktivumgebungen, fortlaufende Channel-Plugin-Härtungen und Rolling Updates). Relevanz für BACHs Release-Pinning (`distribution_releases` v3.14.0) und Standalone-Isolation bestätigt.
  - **Test- & Health-Suite 100% grün:** 191 Core-Tests (inkl. `test_core.py`, `test_smoke.py`, `test_self_heal_handlers.py`, `test_memory_working_cleanup.py`, `test_registry_watcher.py`) und 187 Provider-/Wiring-Tests (inkl. `test_accounts_via_accounts_core.py`, `test_explorer_provider_wiring.py`, `test_hook_provider_wiring.py`, `test_scheduler_provider_wiring.py`, `test_scheduler_provider.py`, `test_transit_sync_provider_wiring.py`, `test_notify_via_assistant_core.py`, `test_bach_mcp_server.py`, `test_db_guard_hook.py`) in 388s ohne Fehler bestanden (gesamt 378 Tests grün).
  - **Doctors & Governance:** Agent Doctor für `ati` und `entwickler` jeweils 7/7 bestanden (`ready: true`, `can_start: true`); Scheduler Doctor 7/7 bestanden; Maintainer Registry Check 0 Actionable Issues (`healthy: true`); 50/50 Usecases via Dry-Run fehlerfrei durchlaufen; 2.110 Dokumente geprüft (0 veraltet >60d); 162 Working Memory Einträge auditiert.

- **Daily Care & Dev Check (2026-09-22):**
  - **Upgrade-Repair v3.14.0:** Lokaler Verteilungskatalog repariert und Live-Release `v3.14.0` registriert (`current_release_registered: true`, `repair_recommended: false`, 3 Releases im Katalog).
  - **OpenClaw-Abgleich auf v2026.9.5 gehoben:** Stable spiegelt Release `2026.9.5` (vom 2026-09-19); relevante Signale für BACH sind Atomic Updates mit Background-Staging und automatischem Rollback, Plugin Hot-Reloading, Conversation Sharing/Archives sowie Specialist Guided Setup.
  - **Test- & Health-Suite 100% grün:** 123 Core-Regressionstests, 161 Modulrücktransfer-Tests und 4 assistant-core Tests bestanden; 50/50 Usecases fehlerfrei; Agent-Doctors für `ati` und `entwickler` 7/7 grün; 2.110 Dokumente geprüft (0 veraltet >60d); Registry-Health 0 actionable issues.
  - **Test-Hygiene:** `system/tests/conftest.py` gehärtet gegen Bytecode-Generierung (`sys.dont_write_bytecode = True`) und `.pyc`/`__pycache__` im Runtime-Write-Waechter.

- **Authentifizierter Projektions-Preflight (T-20260915-486495819):**
  MediPlaner- und Routinika-Transitmanifeste werden vor jedem SQLite-Zugriff
  über geheimnisfreie OS-Keyring-Referenzen, HMAC, Dateigröße und SHA-256
  fail-closed geprüft. Der normale Consumer akzeptiert keinen direkten
  unauthentifizierten Datenbankpfad mehr. Nach dem Transit-Preflight werden die
  verifizierten Bytes erneut gegen Größe und Hash gebunden und ausschließlich
  aus einem privaten unveränderlichen Snapshot gelesen; ein adversarialer
  Austausch zwischen Prüfung und SQLite-Read schlägt fehl. Auth-, Transport-,
  Replay- und Commitfehler schreiben keinen Consumer-Checkpoint. Abhängigkeit:
  reproduzierbarer Pin auf den gemergten `sqlite-transit-sync`-Commit
  `d1509e5f25bbd35e6658d2889b9bfb9f1ff9b573`. Module und Scheduler bleiben
  standardmäßig deaktiviert; Live-Daten und Cutover sind nicht freigegeben.

- **Read-only MediPlaner-Consumer (T-20260822-624075478):** Der Daily Agent kann
  die ratifizierte `org.ellmos.mediplaner.reminder-projection@1.0.0` optional
  als deaktiviertes Briefing-Modul lesen. Der Consumer prüft eine exakte
  Tabellen-/Spalten-Allowlist, Vertrag, Provenienz, Checkpoint, UTC-Zeiten,
  Tombstone-Aufbewahrung und Dateigeschlossenheit; er zeigt ausschließlich
  opake Fälligkeits- und Warnreferenzen. Der Lesepfad verändert die Projektion
  nie und Dry-runs bleiben auch in BACH read-only; nur ein erfolgreicher realer
  Briefing-Lauf schreibt seinen Consumer-Checkpoint in die BACH-Konfiguration.
  Produktionssync, Scheduler und Ocean-Cutover bleiben gesonderte Gates.
- **OPS-TELEM-001: Low-cardinality Telemetrie (Task #1315, ROADMAP Security-Prio-1):**
  Neues Kernmodul `system/core/telemetry.py` — OpenTelemetry-inspiriert, lokal & privacy-first:
  Model-Calls, Tool-/Befehlsausfuehrungen, Agentenstarts und Fehler werden ausschliesslich als
  aggregierte Zaehler erfasst — ohne Payloads, Prompts, Pfade oder Nutzerdaten.
  Low-Cardinality-Design: Counter-Allowlist (agent_starts/model_calls/tool_calls),
  Label-Validierung per Regex mit Fallback "other", fixe outcome-Menge
  (ok/error/dummy/timeout), Tages-Aggregation per UPSERT und Serien-Cap 200/Tag mit
  Overflow-Bucket. Fail-Silent in allen Kernpfaden, Opt-Out via BACH_TELEMETRY_DISABLED=1.
  Neue Migration `data/schema/migrations/041_telemetry.py` (Tabelle telemetry_counters,
  additiv/idempotent; vom Migrations-Runner automatisch erkannt und angewandt), neuer
  Handler `bach telemetry report/status/reset` (`system/hub/telemetry.py`), Hooks in
  `core/agent_runtime.py` (_instantiate), `core/launcher.py` (route), `system/bach.py`
  (CLI Direct Execute) und `hub/ollama.py` (_ask). 11 neue Regressionstests
  (`tests/test_telemetry.py`); Baseline-Beweis per git-stash: keine zusaetzlichen
  Testfehler (10 pre-existing Failures in test_ollama_stream/test_agent_launcher_handler
  bleiben unveraendert).

- **TRANSFER-08: Reife-Zertifizierung & Nullreferenznachweis (Task #1224, MODULRUECKTRANSFER
  Stufe 8):** Abschlusspruefung aller 8 Modulruecktransfers. Ergebnis:
  7/8 Module pin-konform (Checkouts arbeitssauber), 225 Waechter-Tests gruen auf
  mac-studio. Nullreferenznachweis bestanden: kein toter Modul-Altcode
  (`hub/prosync.py` existiert nicht, ProSync-Strings = aktives Legacy-Verfahren;
  `hub/daemon.py` = dokumentierter Dauer-Kompat-Wrapper). Feststellung:
  Archivierung der Fallback-Pfade derzeit kontraindiziert (Haltefrist §1.3 nicht
  abgelaufen, Pfade sind Rollback-Ziele der Env-Schalter §4.1,
  Windows-Gegenproben §4.3 offen) → Folgetask TRANSFER-09 (#1340) mit Gates.
  **Befund B1:** assistant-core-Checkout auf mac-studio nicht pin-konform
  (v0.1.0 statt 444a1fff/v0.2.0; fetch braucht interaktive Credentials) →
  Fix-Task #1341. Zertifikat: `docs/architecture/MODULRUECKTRANSFER-ZERTIFIKAT-2026-09-12.md`.

- **TRANSFER-07: sqlite-transit-sync Replikations-Seam (Task #1223, MODULRUECKTRANSFER
  Stufe 7):** Neuer Provider-Seam `system/hub/transit_sync_provider.py` nach
  Explorer-Muster (find_spec-Probe, fail-closed Contract gegen
  SyncConfig/TransitSync/MergeReport/Snapshot, Rollback
  `BACH_USE_EXTERNAL_TRANSITSYNC=0`). `ExternalTransitSyncEngine` mappt den
  ProSync-Lebenszyklus auf verifizierte Delta-Snapshots (push/pull/pending/
  sync/cleanup, Namespace `bach`, Merge-State ausserhalb des Transits).
  `DBSyncManager.sync_on_start/sync_on_exit/sync` routen lazy ueber die
  Engine, wenn das Modul installiert ist; Vertragsbruch wird in
  `get_status()` sichtbar statt still zu degradieren. Nachweise: LWW-
  Konfliktloesung, Secrets-Ausschluss, State-Gate (kein Replay) und lokale
  3-Wege-Simulation (WORKSTATION-LG/ASUS-GEI/mac-studio) mit konfliktfreier
  Konvergenz. 26 neue Tests in `tests/test_transit_sync_provider_wiring.py`
  (inkl. AST-Waechter); Legacy-ProSync-Tests pinnen den Rollback-Schalter
  per autouse-Fixture. Pin `sqlite-transit-sync@40e9926` in
  requirements.txt. Offener Betriebs-Nachlauf: echter 3-Host-Lauf inkl.
  Windows-Gegenprobe (Plan-Regel 4.3).
- **Sandbox Stufe 2: Subprocess-Isolation (Task #1071, ROADMAP Phase 4):**
  Neues Core-Modul `system/core/sandbox.py` mit `SandboxLimits` und
  `run_isolated()`. Zweischichtige Durchsetzung des Memory-Limits, weil macOS
  RLIMIT_AS fuer VM-Allokationen nicht durchsetzt: (1) rlimits im Kindprozess
  via preexec (RLIMIT_AS/CPU/FSIZE/NPROC, RLIMIT_CORE=0; wirkt unter Linux),
  (2) Memory-Watchdog im Elternprozess, der den RSS des Prozessbaums misst
  (psutil, POSIX-Fallback per `ps`-Aufruf) und die Prozessgruppe killt.
  Timeout killt jetzt die komplette Prozessgruppe (SIGTERM, Grace, SIGKILL)
  statt nur dem Direktkind — keine verwaisten Enkelprozesse mehr.
  Windows degradiert sauber auf Timeout-only. `hub/sandbox.py` nutzt
  `run_isolated` fuer run/eval/test/shell; neue Operation
  `bach sandbox limit [mb]` (persistiert in system_config), `policy` zeigt
  Memory-Limit und Resource-Bounds-Status. Limits auch laden/speichern via
  `load_limits_from_db` (Keys sandbox.timeout_sec / sandbox.memory_limit_mb).
  21 neue Tests in `tests/test_core_sandbox.py`; der fruehere
  subprocess.run-Mock-Test wurde durch einen echten Verhaltenstest ersetzt.
  Help-Docs `docs/help/sandbox.txt` v1.1.0.

- **Service-Doku vervollstaendigt: 6 neue Service-SKILLs (Task #1325):**
  Die aus der Anschlussanalyse (#1321) als dokumentationslos identifizierten
  Services erhielten je ein SKILL.md nach der Service-Vorlage
  (`hub/_services/help/SKILL.md`): **dashboard** (DailyOverview INT05,
  Tagesaggregation aus User-DB, Integration via haushalt.py),
  **delegation** (Compat-Layer fuer Delegations-Bausteine, externer
  clutch-Scorer bevorzugt, Env-Schalter BACH_CLUTCH_PATH/
  BACH_DISABLE_EXTERNAL_CLUTCH, Integration via clutch.py/partner.py),
  **delivery** (Delivery Engine v1.0.0, 6 Kanaele, Modes parallel/only —
  Status `ready`, da noch von keinem Handler importiert),
  **llm** (Model-Backend-Abstraktion mit 6 Backends: Ollama/OpenAI/
  LMStudio/Hermes/Anthropic/CLI, Integration via chat/telegram),
  **mail** (Financial Mail Service v1.1 + email_sender mit
  Draft-zuerst-Prinzip, account_manager, mail_setup, abo_sync),
  **stigmergy** (Pheromon-basierte Schwarm-Koordination SQ051, API
  deposit/sense/evaporate/get_best_path, Integration via
  tools/schwarm/stigmergy_pattern.py). Je Sektionen Zweck/API/Abhaengigkeiten
  mit Integrationsnachweisen aus Codeanalyse (grep-Referenzen).
  **Begleitender Checker-Fix:** `_check_required_sections` im
  `tools/doc_update_checker.py` erwartete bisher Agenten-Sektionen
  (CLI-Befehle/Dateien) auch fuer Service-SKILLs — kein einziges der 16
  bestehenden Service-SKILLs erfuellt diese (Service-Konvention ist
  Zweck/Beschreibung/Uebersicht). Neue Service-Regel: nur noch eine
  Zweck-Sektion (Zweck|Beschreibung|Uebersicht) wird erwartet.
  Fehlalarme 43 → 3 (document/voice/market nutzen abweichende Titel-Stile
  und bleiben als echte Hinweise sichtbar). Verifikation: --json-Lauf,
  6 neue Dateien 0 Issues/0 outdated, 0 ungueltige Pfade.

### Fixed

- **Setup-Preflight respektiert den kanonischen Runtime-Pfad:**
  `bach setup preflight` prüft das Elternverzeichnis der über `BACH_DB`
  aufgelösten Datenbank und legt nicht mehr still `system/data` im
  Quell-Checkout an. Die Windows-Gegenprobe deckte den Pfaddrift über den
  Source-Runtime-Write-Guard auf; ein Regressionstest pinnt den kanonischen
  DB-Pfad.

- **BACH-Taskstatus nachzertifiziert:** Die im Code und Zertifikat bereits
  abgeschlossenen Tasks #1071 und #1219–#1224 wurden nach Windows-Gegenprobe
  auf `done` gesetzt. Die verbleibenden Archivierungs- und Pin-Gates laufen
  unter #1340 (TRANSFER-09, frühestens 2026-10-12) und #1341 (assistant-core).

- **Strukturierte Task-API erkennt Rheingold-Erfolg:** `task.add()` akzeptiert
  neben der lokalen Antwort `Task N erstellt` jetzt auch die erfolgreiche
  Lead-Antwort `Task #N via … erstellt`. Ein remote angelegter Task wird damit
  nicht mehr fälschlich als „erstellt, aber nicht wiedergefunden“ gemeldet.

- **MCP-SDK-Import gegen BACH-Handler-Shadowing gehaertet (Task #1284):**
  `system/tools/mcp_server.py` blendet beim SDK-Import gezielt den Legacy-
  `sys.path`-Eintrag `system/hub` aus. Dadurch wird `hub/mcp.py` in langen
  Pytest-Prozessen nicht mehr faelschlich als Top-Level-Paket `mcp` geladen;
  die urspruengliche Pfadreihenfolge wird unmittelbar wiederhergestellt.
  Ein Subprozess-Regressionstest reproduziert exakt die verschmutzte
  Importreihenfolge.

- **Test-Fail-Soft in `test_hook_provider_wiring.py` (Daily Care 2026-09-16):**
  In `test_fail_soft_on_backend_error` wird `SessionState(session_start_shown=True)`
  vorab gesetzt, damit der einmalige `session_start_message`-Hinweis bei Backend-Verfuegbarkeit
  den Test nicht ueberlagert und das isolierte Fail-Soft-Verhalten der Prompt-Evaluierung
  bei Backend-Ausfall exakt verifiziert wird. 161 Provider- und Modulruecktransfer-Tests gruen.

- **Task-DB bereinigt (Daily Care 2026-09-16):**
  Zehn verbliebene Wegwerf-Test-Tasks #1166–#1175 („ich teste ob du antwortest…“)
  in der Live-Datenbank als erledigt (`done`) markiert; offener Task-Bestand auf 11 bereinigt.
- **Working Memory: Archivierung nach Systemregel (Task #1320):**
  SQ043-Cleanup durchgefuehrt (`bach mem working set-expires` +
  `cleanup`): 31 von 131 Working-Memory-Eintraegen archiviert
  (Soft-Delete `is_active=0`, reversibel) — 29 automatische
  Chat-Session-Notizen erledigter Tasks (#1127/#1153/#1203) aus 07.–10.09.,
  2 Eintraege >14d (Testmarker INTEGTEST_1788060874, Lerncockpit-Chat-Duplikate
  03.09., kein offener Task referenziert). Alle 31 hatten Prioritaet 0; alle
  131 Eintraege hatten expires_at=NULL, daher Expires retroaktiv gesetzt
  (100 frisch → +7d, 31 alt → sofort). Backup vorher:
  `logs/backup/memory_working_backup_20260917.json` (131 Eintraege, JSON).
  Status danach: 131 → 100 aktive; alle verbleibenden KEEP (<7d), inkl. der
  Review-Notizen von heute (#1319/#1321/#1323/#1324/#1325). **Werkzeugfix:**
  `tools/memory_working_cleanup.py` `analyze_stats()` zaehlte ohne
  `is_active=1`-Filter archivierte Eintraege weiter mit (Cleanup-Report
  zeigte nach Archivierung fälschlich GESAMT 131 statt 100) → WHERE-Klausel
  ergaenzt, konsistent mit `cleanup_soft()`. Verifiziert per Direktaufruf
  (GESAMT 100/KEEP 100); die langlaufenden Daemon-Prozesse (telegram_chat,
  gui/server, seit 13.09.) halten noch die alte Modulversion im Import-Cache
  — CLI-Analyze zeigt korrekte Zahlen nach naechstem Daemon-Restart.

- **System-Anschlussanalyse: Registry- & Help-Integration (Task #1321):**
  5-Schritte-Workflow (`skills/workflows/system-anschlussanalyse.md`)
  vollstaendig durchlaufen. (1) Registry: 3 stale `skill_path`-Eintraege in
  `bach_agents` (kanonische DB `~/.bach/bach.db`) zeigten auf nicht mehr
  existierende Flat-Files (`agents/<name>.txt`), waehrend die echten
  `agents/<name>/SKILL.md` existieren → auf die SKILL.md-Pfade korrigiert
  (persoenlicher-assistent, gesundheitsassistent, bueroassistent); DB-Backup
  vorher angelegt (`logs/backup/bach_db_pre_agentpath_fix_20260917.db`).
  Registry-Watcher danach: Stale 3 → 0, Agents OK 4 → 7, Status HEALTHY.
  (2) Help-Luecken: Von 110 Registry-Handlern hatten 9 keine per
  `bach --help <handler>` erreichbare Doku. Neue Help-Dateien fuer
  `notespace`, `security`, `telemetry` (aus Modul-Docstrings). Fuer 6
  Namens-Mismatches (Handler-Name ≠ Modul-Help-Datei: api→apibook,
  apiprober→api_prober, dbsync→db_sync, healthcheck→health, msg→messages,
  shared-mem→shared_memory) neues `TOPIC_ALIASES`-Mapping in `hub/help.py`
  (`_show_topic`), statt Stub-Dateien (keine Doppelstruktur).
  (3) `hub/api_prober.py`: `profile_name = "api-prober"` war ein totes
  Klassen-Attribut (Registry prueft nur Property/_profile_name, fiel auf
  Klassennamen `apiprober` zurueck; `HandlerAdapter` als einziger
  Attribut-Leser ist unbenutzt) → als echte Property mit dem effektiven
  Namen `apiprober` implementiert; Registry nach Verifikation unveraendert
  (110 Handler). (4) `docs/help/practices.txt` (REGELWERK-INDEX) inhaltlich
  validiert — Index-Ziele und 7 Architektur-Prinzipien weiterhin korrekt,
  ueberfaelliges Pruefdatum aktualisiert (2026-08-08 → 2026-09-17, naechste
  Pruefung 2027-03-17). Offene Punkte als Tasks #1325 (6 Services ohne
  Doku) und #1326 (TO-DECIDE: --maintain heal deprecation) erfasst.

- **Agenten-SKILL-Pflege: 25 Warn-Faelle aus Doc-Report 2026-09-17 (Task #1324):**
  Alle 25 als veraltet gemeldeten Dateien inhaltlich geprueft. Ergebnis: 20
  inhaltlich gueltig (reine mtime-Veraltung), 4 Handlungsbedarfe behoben:
  (1) `agents/hq5-test-agent/` war ein nie fertiggestelltes Self-Extension-
  Template (TODO-Marker, keine aktiven Referenzen) → nach
  `agents/_archive/hq5-test-agent/` archiviert. `test-agent` bleibt aktiv
  (Referenz-Agent in `tests/test_smoke.py`). (2) `agents/entwickler/SKILL.md`
  nannte das Zielsystem noch „RecludOS" (BACH-Vorgaengername) in Description
  und Body → auf BACH korrigiert; historische Quellenvermerke in `agents/ati/`
  („Portiert von RecludOS") bewusst unangetastet. (3) `agents/research/SKILL.md`
  Datums-Inkonsistenz (YAML 2026-02-04 vs. Markdown-Zeile 2026-01-22)
  → auf 2026-09-17 synchronisiert. (4) `agents/README.md` beschrieb die
  pra-BACH-Struktur `skills/_agents/` und nur 3 Boss-Agenten → komplett auf
  aktuellen Zustand aktualisiert (10 Agenten inkl. Fach-/Test-Agenten,
  `tools/agents/agent_cli.py`-Pfade, Archiv-Struktur, SKILL-Header-Konvention).
  updated-Felder der gepflegten SKILLs auf 2026-09-17 gesetzt.

- **Doc-Update-Checker: Pfad-Migrationen & mtime-False-Positives (Task #1323):**
  Routine `docs report` auf 2101 Doku-Dateien. (1) 15 ungueltige Pfade
  (`scripts/` → `tools/`) in 14 Dateien via `doc_update_checker.py auto-update`
  automatisiert korrigiert (docs/help/*, skills/_services/*, wiki/*); Re-Check:
  0 ungueltige Pfade. (2) Age-Check-False-Positives eleminiert: wiki-READMEs
  tragen eigene inhaltsbasierte Kuratierung ("Zuletzt validiert"/"Naechste
  Pruefung", meist 2027-02-05) oder sind Struktur-Platzhalter ("STRUKTUR
  ANGELEGT") — mtime ist kein Aktualitaetssignal. Neue Exempt-Regel in
  `_check_age` (doc_type readme + Pfadpraefix `wiki/`), konsistent mit dem
  help/guide-Exempt aus Task #1305: "Veraltet" faellt von 141 auf 25 echte
  Warn-Faelle (aktive Agenten-/Service-SKILLs, 67d, keine critical).
  Finaler Report: `system/logs/Doc_Update_Report_2026-09-17_20-42.md`.

- **`_extract_base_command` Windows-Pfad-Parsing (Task #1071, Nebenbefund):**
  shlex im POSIX-Modus frass Backslashes (`C:\Windows\System32\cmd.exe` →
  `c:windowssystem32cmd`); Windows-Pfade werden jetzt vor shlex erkannt.
  Der zugehoerige Test war auf POSIX-Hosts pre-existing rot.

### Added

- **memoryhooker & workflowhooker in-process verdrahtet (TRANSFER-06 / Task 1222):**
  Stufe 6 des Modulruecktransfers. `system/hub/memory_hook_provider.py` haengt
  memoryhooker an `ChatRuntime.process` (Session-Start-Hinweis einmalig je chat_id,
  `evaluate_prompt` im Modus remember+search mit Session-Cap/Cooldown, fail-soft);
  `BachMemoryBackend` implementiert das MemoryBackend-Protocol read-only (`mode=ro`)
  gegen BACH_DB und liefert damit die „documented read-only API" fuer den reservierten
  `bach`-Backend-Slot des Moduls (Termmatch x Curation-Ranking, normalisiert auf (0,1]).
  Audit-Trail: jede Kontextinjektion als JSONL in `~/.bach/memoryhooker_audit.jsonl`.
  Rollback: `BACH_USE_EXTERNAL_MEMORYHOOKS=0`. `core/hooks.py` erhaelt einen generischen
  Interceptor-Slot (`register_interceptor`, laeuft in `emit()` vor den Listenern,
  Meldungen zusaetzlich in `last_interceptor_results`); `system/hub/
  workflow_hook_provider.py` installiert den `ExternalWorkflowInterceptor` idempotent
  beim hub-Paketimport (Checks via `cli._run_active_checks` des Moduls — Budget,
  Cooldown und Idle-Selbstabschaltung bleiben dort; State persistiert; Events:
  after_command/after_task_done, before_command optional zuschaltbar). Meldungen
  (z. B. Abschluss-Gate bei uncommitteten Aenderungen) werden in `core/app.py`
  (after_command) und
  `hub/task.py` (after_task_done) an die Ausgabe angehaengt; Listener-Rueckgaben
  bleiben still. Rollback: `BACH_USE_EXTERNAL_WORKFLOWHOOKS=0` (live). Der
  Injektor-Pfad (`_get_bach_context`) und der Subprozess-Transport
  (`hub/_services/chat/hooks.py`, chat_hooks.json) bleiben unberuehrt. Pins:
  `memoryhooker@94611c2`, `workflowhooker@6d2b190`. Waechter:
  `tests/test_hook_provider_wiring.py` (51 Tests).

- **system-explorer Topologie- & System-Audit verdrahtet (TRANSFER-05 / Task 1221):**
  Native Preflight-Audits in `system/hub/system_audit.py` (unabhaengig vom externen Modul):
  Ports 8000 (GUI-Server) und 8081 (BACH_CONTROL_PORT) mit connect-Test und
  Besitzer-Identifikation (psutil mit lsof-Fallback fuer macOS ohne Root), Zombie-Prozesse
  (defunct + BACH-Marker) und Lock-/PID-Dateien (live/stale/foreign/unparseable; int- und
  JSON-PIDs). Provider-Seam `system/hub/explorer_provider.py` nach scheduler_provider-Muster:
  Rollback `BACH_USE_EXTERNAL_EXPLORER=0`, Scan-Budget `BACH_EXPLORER_SCAN_BUDGET` (Default
  10s), fail-closed Vertragspruefung, begrenzter Topologie-Scan in temporaeren Store mit
  Cleanup. Verdrahtet in `bach setup preflight` (opt-in Topologie-Sektion, fail-soft) und
  `bach upgrade --check` (JSON-Feld `topology`, Text-Sektion, Drift gegen
  `data/explorer_state/last_topology.json`). Nachweise (mac-studio): Preflight klassifiziert
  die Live-Ports korrekt, Topologie-Scan 251 Dateien/9 Registries, Rollback-Matrix gruen,
  Drift-Monitoring funktionsfaehig (280→281 erkannt, danach 0). Regressionstests:
  `tests/test_explorer_provider_wiring.py` (31 Tests, deterministisch: Lock-Klassifikation
  via _pid_bach_states-Stub, Upgrade-JSON-Pfad gegen isoliertes dist-Schema statt Skip).

- **ellmos-Scheduler Provider-Seam verdrahtet (TRANSFER-03 / Task 1219):**
  `system/hub/scheduler_provider.py` ist jetzt vollstaendig mit dem installierten
  `ellmos-scheduler` (v0.3.3, Pin 296b6f5 in requirements.txt) verdrahtet: Rollback-Schalter
  `BACH_USE_EXTERNAL_SCHEDULER=0` (Plan-Regel 4.1) in Probe/Doctor, Adapter-Factory
  `create_external_scheduler_adapter` mit fail-closed Vertragspruefung. Neue CLI-Gruppe
  `bach scheduler external status|jobs|verify [--apply]`: read-only Verify der Legacy-Jobs
  (Quelle via SQLite mode=ro), idempotente Praemigration mit Provenienz `bach:<id>` in den
  isolierten State-Store `system/data/scheduler_external/state.db`. Der Legacy-Job-Store
  bleibt unberuehrt als Fail-Closed-Fallback. Nachweise (mac-studio): Daemon-Lauf mit
  Lease-Claim und Run-Receipts, Produktiv-Verify 4 Jobs/0 ready/4 skipped mit dokumentierten
  Gruenden (Bare-Commands ohne PATH-Executable; Shell-Semantik wird bewusst nicht emuliert),
  Rollback-Gate live verifiziert. Regressionstests:
  `tests/test_scheduler_provider_wiring.py` (28 Tests inkl. AST-Waechter und Tick-Ausfuehrung).

### Fixed

- **CAMT-Saldenimport scharfgeschaltet (TRANSFER-04 / Task 1220, accounts-core Welle 3):**
  Die delegierte Saldenpersistenz (Welle 2, `AccountStore.persist_camt_balances`) war tot,
  weil ihr Produzent fehlte: Der D-013-Fix `CamtParser.parse_balances()` (9ff3df2) existierte
  nur in der gitignorierten Betriebsinstallation; im oeffentlichen Baum degradierte
  `_import_camt` via `hasattr`-Fallback lautlos zu „keine Salden". Zusaetzlich fehlte die in
  requirements.txt deklarierte Abhaengigkeit `defusedxml` im BACH-Venv (Importfehler).
  Behoben: `parse_balances()` im oeffentlichen `tools/steuer/camt_parser.py` implementiert
  (Contract exakt wie accounts-core dokumentiert; nur CLBD — OPBD bewusst nicht; DBIT
  negiert; DtTm → Datumsteil; ohne IBAN → `UNKNOWN`-Sentinel mit Warnung beim Konsumenten),
  `hub/steuer.py` ruft direkt auf (hasattr-Fallback entfernt), `defusedxml>=0.7.1` ins Venv
  installiert. End-to-End verifiziert: UPDATE-Pfad (IBAN-normalisiert, Kontoname bleibt),
  INSERT-Pfad (`CAMT-Import ****3000`), Dry-Run zeigt Salden und schreibt nichts; beide
  Produktiv-DBs haben 0 Konten (keine Datenbetroffenheit). Regressionswaechter ausgebaut:
  `tests/test_accounts_via_accounts_core.py` 9 → 23 Tests inkl. tote-Kette-Waechter
  (`parse_balances` muss existieren, steuer.py ruft direkt, camt_parser.py bleibt reiner
  XML-Produzent ohne sqlite/bank_accounts und in GUARDED_FILES aufgenommen).

- **ellmos-tests-Adapter scharfgeschaltet (TRANSFER-02 / Task 1218):** `system/hub/test.py`
  war wegen ungueltiger String-Konkatenation (3 Stellen) nicht importierbar — der Adapter war
  implementiert, aber tot. Nach dem Fix laeuft `bach --test` bevorzugt ueber das externe
  `ellmos-tests` (Geschwister-Checkout oder `ELLMOS_TESTS_PATH`), `ELLMOS_PROFILES` entspricht
  jetzt dem Contract von `run_external.py` (QUICK/STANDARD/FULL), `--dry-run` simuliert in
  allen Pfaden (self/run/compare) ohne Ausfuehrung und `--native`/`--legacy` rollt
  unterbrechungsfrei auf den legacy `test_runner.py` zurueck. Regressionstests:
  `tests/test_test_handler_adapter.py` (15 Tests). Nachweise: QUICK via Adapter (B001 5.0)
  und Legacy-Rollback (5.0/5.0) vom 2026-09-12.

### Docs

- **Countdown-Help-Sprachvarianten synchronisiert (Task #1336, 2026-09-18):**
  Die 5 Sprachvarianten countdown_en/es/ja/ru/zh.txt wurden 1:1 mit der in
  Task #1332 forensisch verifizierten deutschen Quelle countdown.txt
  synchronisiert: (1) Header um Version 1.0.0 ergaenzt, Validierungsdatum
  2026-09-18 gesetzt, naechste Pruefung 2027-03-18 wie Quelle; (2) neue
  Sektion Dauer-Formate (HH:MM:SS, MM:SS, Xs/Xm/Xh) in allen 5 Sprachen;
  (3) Auto-Start-Kurzform "bach countdown <Dauer>" (v1.1.84) ergaenzt;
  (4) AUSGABE-FORMAT auf die live-verifizierte Form korrigiert (Start/Pause/
  Resume/Stop/List, Warnmarker hinten "[!]", ABGELAUFEN/EXPIRADO);
  (5) Footer v1.1.83 auf v1.1.84 aktualisiert inkl. Quellenangabe und
  Verweisen auf --help clock/timer/between/beat. Zusaetzlich gefundene und
  mitbehebte faktische Fehler der maschinellen Uebersetzung (gleiche Klasse
  wie #1332/#1335: Doku widerspricht Implementierung): uebersetzte
  JSON-Keys der Persistenz-Datei ("sesion"/«сессия»/"倒计时" -> literale
  "countdowns"/"session"-Keys), uebersetzte CLI-Literale (--después de,
  --ayuda reloj, --ヘルプタイマー, --帮助计时器, --helpbeat, --help победить
  -> --after/--help clock/timer/between/beat), uebersetzte Countdown-Namen
  in Beispielen ('sesion'/'セッション'/«сеанс»/"会话" -> 'session'/'focus'),
  es "datos/" -> "data/", defekte Anfuehrungszeichen. Verifikation: git diff
  betrifft exakt die 5 Dateien (+240/−147), v1.1.84 in allen 5 vorhanden,
  0 Rest-Treffer der alten Ausgabe-/Flag-Muster.

- **Sektions-Pruefung kalibriert: 428 False-Positives aufgeloest, 0 echte Luecken
  (Task #1337, 2026-09-18):** Vollstaendige Klassifikation der 428 gemeldeten
  "fehlenden Sektionen" (236 Dateien) aus dem Doku-Frische-Report: ALLE 428 sind
  Template-False-Positives, keine echte Inhaltsluecke. Evidenz: README-Template
  (Installation/Usage) traf auf 0/124 Dateien — Wiki-README.txt sind kuratierte
  Inhaltsartikel (gleiche Klasse wie die Alters-Exemption #1323), interne
  Ordner-READMEs sind Ueberblicks-Doku; Guide-Template (Einleitung/Schritte) traf
  auf 0/97 Dateien — Workflows (SCHRITT N), Personas, Architektur-Doku usw.
  haben eigene etablierte Strukturen; Agent-SKILLs erfuellten das exakte
  Uebersicht/CLI-Befehle/Dateien-Template 0/12-mal, haben aber ausnahmslos
  YAML-Frontmatter-Beschreibungen (Anthropic-SKILL-Format, alle 12 verifiziert,
  109-355 Zeichen). Fix (bewusst KEIN blindes Ergaenzen von Sektionen, nur
  Kalibrierung von tools/doc_update_checker.py v1.2.0→v1.2.1): (1) README-
  Sektionscheck nur noch fuer Root-README (echte Software-README), (2) Guide-
  Template entfernt (0/97 Treffer), (3) Agenten-SKILLs: Pruefung auf YAML
  description >=30 Zeichen statt Heading-Zwang (Stilverbreite ASCII-Banner vs.
  ##-Headings ist etabliert), (4) Service-Zweck-Liste um gelebte Aequivalente
  ergaenzt (Funktionen/Features/Module; 16/16 Services bestehen). Verifikation:
  Report logs/Doc_Update_Report_2026-09-18_05-56.md — Veraltet 0, Ungueltige
  Pfade 0, Fehlende Sektionen 0 (vorher 428). Negativtest per Fehlerinjektion
  im isolierten Temp-Baum: skelettartiger Agenten-SKILL ohne description,
  Service ohne Zweck-Heading und Root-README ohne Installation/Usage werden
  weiterhin erkannt (4/4 Befunde, Negativkontrollen unbeanstandet) — die Pruefung
  bleibt scharf fuer echte kuenftige Verstoesse.

- **Help-Forensik countdown.txt (Task #1332, 2026-09-18):** Vollpruefung von
  docs/help/countdown.txt gegen Implementierung (system/tools/time_system.py,
  system/hub/time.py). Funktionalitaet komplett bestaetigt (start/stop/pause/
  resume/list, --after-Trigger, Persistenz data/.countdown_state — Struktur exakt
  identisch; Live-Test inkl. Cleanup). Korrekturen: (1) Dauer-Formate MM:SS und
  Xs/Xm/Xh waren implementiert, aber nur HH:MM:SS dokumentiert → DAUER-FORMATE-
  Sektion ergänzt (VERBESSERUNG); (2) Auto-Start-Kurzform "bach countdown <Dauer>"
  (v1.1.84) dokumentiert; (3) AUSGABE-FORMAT an Realitaet angepasst ("'name'
  gestartet:", "Aktive Countdowns:", Warnung "name: MM:SS [!]" statt "[!] name:
  Nur noch"); (4) toter Verweis auf nicht existierende docs/CONCEPT_time_system.md
  entfernt (betroffen: auch beat_*, clock_zh — Follow-up-Task #1335); (5) Status
  v1.1.83 → v1.1.84, Validierung 2026-09-18 gesetzt (war seit 2026-08-08 faellig).
  Bericht: system/logs/help_forensic/REPORT_2026-09-18_countdown.md. Offen:
  Uebersetzungen countdown_en/es/ja/ru/zh nachziehen (Follow-up-Task #1336).

- **Tote CONCEPT_time-Verweise bereinigt (Task #1335, 2026-09-18):** Ausgehend von der
  Help-Forensik countdown.txt (#1332) wurden saemtliche toten Verweise auf die nicht
  existierenden Dateien docs/CONCEPT_time_system.md und docs/_archive/con4_CONCEPT_time_
  system_90.md (docs/_archive/ existiert nicht) aus den Help-Dateien entfernt. Betroffen
  waren 17 Dateien: beat_*.txt (de/en/es/ja/ru/zh), clock_*.txt (de/en/es/ja/ru/zh) und
  countdown_en/es/ja/ru/zh (countdown.txt bereits in #1332 bereinigt). Ersetzt durch je
  zwei Zeilen am Dateiende (sprachspezifisch): echte Quellenangabe (system/tools/
  time_system.py mit Modul: TimeManager fuer beat, ClockModule fuer clock, CountdownModule
  fuer countdown; system/hub/time.py als Handler) plus kurzer Hinweis mit Forensik-
  Referenz. Verifikation: grep ueber alle 1125 Help-Dateien — keine Siehe-/See-/Ver-/
  参照-/См.-/请参阅-Verweise auf CONCEPT_time mehr vorhanden. Nebenbefund (nicht Scope,
  an #1334/#1336 gemeldet): 41 weitere Help-Dateien verweisen generisch auf CONCEPT-Doku;
  beat/clock-Familien tragen noch Status "Implementiert (v1.1.83)".

- **Dokumentations-Frische: 18 veraltete Dateien verifiziert & aktualisiert (Task #1334, 2026-09-18):**
  `bach --maintain docs report` (2109 gepruefte Dokumente) meldete 18 Dokumente >60 Tage
  (alle exakt 67 Tage — Bulk-mtime vom 2026-07-12). Verifikationsmethodik: Git-Delta-Analyse
  (kein Commit seit 2026-07-12 in agents/, hub/_services/, skills/_services/ — der
  beschriebene Code ist seither stabil), inhaltliche Stichproben (help-/wiki-SKILL,
  test-agent: plausibel, referenzierte Workflows verifiziert existent) und Referenz-Audit
  ueber alle 18 Dateien. Zwei tote Verweise gefunden und gefixt (gleiche Klasse wie #1335):
  (1) agents/_experts/bewerbungsexperte/SKILL.md verwies auf nicht existierendes
  docs/CONCEPT_Bewerbungsexperte.md → ersetzt durch das real existierende CONCEPT.md im
  Agent-Ordner (Rename-Nachfolger); (2) skills/_services/README.md verwies auf nicht
  existierendes docs/SKILL_ARCHITECTURE.md → ersetzt durch system/ARCHITECTURE.md
  (deckt Skill-System-Bereich Arbeitsablaeufe/Registry ab). Danach YAML-Feld
  `updated: 2026-09-18` in allen 18 Dateien gesetzt (13 mit Header per grep bestätigt).
  Abschlussverifikation per Report-Neulauf: Veraltete 18 → **0**, ungültige Pfade 0,
  Vorschläge 0. Berichte: system/logs/Doc_Update_Report_2026-09-18_05-47.md (Ausgang)
  und _05-48.md (nach Fix, verifiziert). Nebenbefund (nicht Scope): 428 "Fehlende
  Sektionen" — strukturelles Template-Thema der SKILL.md-Dateien, zur Separatbehandlung
  als eigener Task vorgemerkt.

- **Wiki-Autor: Neuer Artikel schadenmanagement.txt (Task #1331, 2026-09-18):**
  Agent `versicherungen` (v1.1.0) ausgewaehlt (kein Wiki-Author-Log-Eintrag, Domain
  unbedeckt). Gap-Analyse des Ordners wiki/finanzen_versicherungen/ (9 Bestandsartikel):
  Kernkompetenz 3 des Agenten (Schadensmanagement: Meldung, Ansprueche, Eskalation) hatte
  keinerlei Wiki-Unterfuetterung → Prioritaet HOCH. Web-Recherche ausschliesslich gegen
  Primärquellen (live verifiziert 2026-09-18): § 31 VVG (Auskunftspflicht), § 14 VVG
  (Faelligkeit + Abschlagszahlungen ab 1 Monat nach Anzeige + Unwirksamkeit des
  Verzugszins-Ausschlusses), § 195 BGB (Verjaehrung 3 Jahre), Versicherungsombudsmann
  (VSBG-Schlichtungsstelle, verbindliche Entscheidung bis 10.000 EUR Beschwerdewert,
  darueber Empfehlung). Zwei verbreitete Missverstaendnisse per Gesetzestext korrigiert
  und im Artikel als Warnung dokumentiert: (1) § 12 VVG regelt NICHT die Verjaehrung
  (dort steht die Versicherungsperiode; die 2-Jahres-Regel war VVG 1908), (2) Ombudsmann-
  Hoechstbetrag ist 10.000 EUR (nicht veraltete 100.000 EUR). Neuer Artikel
  schadenmanagement.txt (5-Phasen-Ablauf, Obliegenheiten, 3-Stufen-Eskalationsplan,
  Fristen-Schnellreferenz, BACH-Integration mit Mapping auf die Agent-Kompetenz,
  Haftungshinweis), Ordner-Index _index.txt ergaenzt. Report:
  logs/wiki_author/REPORT_2026-09-18_versicherungen_schadenmanagement.md.
  Offene Folgeluecken dokumentiert: Kuendigungsfristen/Sonderkuendigungsrecht (M),
  Gutachterwesen (N), Bestandsartikel-Pruefungen teils ueberfaellig.

- **user.db-Doku-Konsolidierung nachgezogen (Nebenbefund aus Anschlussanalyse #1321, 2026-09-17):**
  Die v1.1.84-Konsolidierung (Task 772, "user.db in bach.db") war im Code vollstaendig
  umgesetzt, aber 6 Dokumentstellen beschrieben noch Tabellen "in user.db" — inklusive
  agents/README.md (Sektion "user.db"), 3 Agenten-SKILLs (gesundheitsassistent,
  persoenlicher-assistent, bueroassistent) und ATI.md (2 Stellen). Verifikation vor Fix:
  saemliche Expert-Tabellen (health_*, psycho_*, assistant_*, household_*, steuer_*)
  liegen nachweislich in bach.db mit Live-Daten (health_contacts: 15 Zeilen,
  steuer_posten: 794). ATI.md: "Task-DB (bach.db, user.db)" → "(bach.db, unified)"
  (laengengleich, Box-Ausrichtung erhalten); veraltete Referenz "user.db/scanned_tasks"
  → "bach.db/ati_scan_runs" (tabelle scanned_tasks existiert nirgends mehr; aktueller
  Scanner-Tracking ist ati_scan_runs, genutzt von hub/ati.py und hub/scan.py).
  Zusaetzlich 0-Byte-Artefakt data/user.db entfernt (Papierkorb): kein Code-Verweis
  (grep-Beweis), erzeugt bei Einmal-Config-Wechsel am 12.09. 01:21 (gleichzeitige
  Artefakte .clock_state 2, ollama_config.json.qwen35bak), kein wiederkehrender Job.
  Bewusst unangetastet: Legacy-Variablennamen user_db_path (abo/contact/gesundheit/
  cv_generator — alle zeigen auf die kanonische DB) und translations-Lesson-Inhalte
  (historische Aufzeichnungen). Nebenbefund: verwaiste Tabelle health_symptoms in
  bach.db ohne jeden Code-Verweis; data/.clock_state 2 = Transfer-Duplikat.
- **Wiki-Index-Luecke word_automation.txt geschlossen (Hintergrundworker-Lauf 2026-09-17, Nebenbefund Tasks #1318/#1327):**
  Der Artikel (Stand 2026-01-24, Methodenvergleich Word-Berichtsvorlagen mit LLM)
  war unindiziert und ohne Metadaten-Header — damit fuer Fristpruefungen unsichtbar
  (gleiches Versagensmuster wie word_template_service.txt vor Task #1318).
  Metadaten-Header nach #1327-Konvention ergaenzt (Portabilitaet UNIVERSAL,
  Status Ungeprueft) und Index-Eintrag in wiki/_index.txt (Sektion ENTWICKLUNG,
  direkt neben der technischen Referenz word_template_service.txt) gesetzt.
  Inhalte bewusst nicht geprueft — das uebernimmt der naechste regulaere
  wiki_author-Lauf (Modus A, faellig 2026-09-21).
- **Wiki-Stichprobe word_template_service.txt (Task #1318, wiki_author recurring, Modus C — Rotation A→B→C):**
  Fakten-Stichprobe (12 Fakten, Zufallsauswahl) gegen Produktionscode und
  externe Quellen verifiziert: 4 korrekt, 1 praegisiert, 7 veraltet/falsch
  (33–42 %) → gem. Workflow-Konsequenz "<50 %: Ueberarbeitung markieren,
  Task erstellen": Metadaten-Header ergaenzt (fehlte komplett — der Artikel
  erschien dadurch nie in Faelligkeits-Auswertungen), Status-Marker
  "UEBERARBEITUNG NOETIG", verkuerzte Prueffrist 2026-09-24, neuer
  Vollrevisions-Task #1327 mit konkreter Fehlerliste (fill_template
  existiert nicht — real load_template()+save(); fill_table/filter_icf_sections
  unbenannt — real fill_table_rows/filter_table_rows; vMerge-Sektion ohne
  Codebasis; Foerderziel-{{Z1_*}}-Schema veraltet — real Header-basierte
  Spaltenerkennung; Namespace-Typo http:/schemas → http://schemas).
  Fehlender Wiki-Index-Eintrag unter ENTWICKLUNG ergaenzt. Bestaetigt
  korrekt: Run-Fragmentierung, Platzhalterformat, SDT-Checkbox-Abschnitt
  (python-docx 1.2.0 weiterhin ohne Content-Control-API; w14:checked
  val=0/1 + zusaetzliches Symbol-Update). Report:
  system/logs/wiki_author/REPORT_2026-09-17_word_template_service.md
- **Wiki-Vollrevision word_template_service.txt (Task #1327, Folgetask aus Modus-C-Stichprobe #1318):**
  Komplette Neuauflage der technischen Referenz gegen Code v1.1.0 (vollstaendig
  gelesen, 15 Methoden). Alle 7 Stichproben-Fehler behoben: Phantom-Methoden
  entfernt (fill_template, fill_table, filter_icf_sections, clone_row, remove_row)
  und durch reale Pendants ersetzt (load_template+save, fill_table_rows,
  filter_table_rows, fill_foerderziele_table, fill_icf_placeholders_and_cleanup,
  set_cell_text, find_table_row_by_text, activate_textblock/remove_textblock,
  remove_table_row, get_table_data); vMerge-Sektion gestrichen und als explizite
  Warnung dokumentiert (Code hat keinerlei vMerge-Logik, per grep verifiziert);
  Namespace-Typo korrigiert (http://schemas.microsoft.com/office/word/2010/wordml,
  Code Z.263); set_checkbox-Parameter korrekt als label_contains dokumentiert
  (sucht ausschliesslich in Tabellenzellen); Foerderziel-Abschnitt auf
  Header-basierte Spaltenerkennung umgestellt ({{Z1_*}}-Schema existierte nie
  im Code; fill_icf_placeholders_and_cleanup nutzt bewusst EINFACHE Klammern
  {CODE-Ziel}); Ersetzungsbereiche dokumentiert (XML-Iteration erfasst auch
  Textboxen/SDT, zusaetzlich Header/Footer je Section). Metadaten: validiert
  2026-09-17, Prueffrist auf regulaeres Intervall 2027-03-17 zurueckgesetzt,
  Wiki-Index-Status aktualisiert. Revisions-Report:
  system/logs/wiki_author/REPORT_2026-09-17_word_template_service_REVISION.md
- **M8-Doku-Nachlauf clutch abgeschlossen (Task 1228, ROADMAP-Bullet nachgezogen):**
  Verifiziert, dass `clutch/docs/BACH_MIGRATION.md` in beiden kanonischen Kopien auf
  dem Ist-Stand steht: Modul-Bus `.TOPICS/.AI/.MODULES/.ORCHESTRATION/clutch/docs/`
  („ABGESCHLOSSEN", Cutover 2026-07-22) und lokaler Klon `ellmos-ai/clutch`
  (gleicher Ist-Stand, heute aufgefrischt). Eine „vorbereitet"-Fassung existiert
  nicht mehr; die ROADMAP-M8-Prämisse vom 2026-09-12 war ueberholt. Das Dokument
  bleibt als interne Doku bewusst nicht oeffentlich (clutch-.gitignore: interne
  Planungs-/Migrationsdocs mit BACH-Pfaden/Refs). ROADMAP-M8-Bullet auf ERLEDIGT
  (Task 1228) gesetzt; obsolete Task-Referenz #1182 (ID neu belegt) damit endgueltig
  abgeloest. Kein Push (Judging-Hold), lokaler Commit only.
- **Help-Sprachvarianten scheduler nachgezogen (Task 1227):** Alle 5 Sprachvarianten
  scheduler_{en,es,ja,ru,zh}.txt auf den Stand der deutschen Vorlage v1.1.0
  (2026-09-12) gebracht: neuer Abschnitt „Externer Scheduler (ellmos-scheduler)"
  je Sprache uebersetzt (external status/jobs/verify [--apply], Rollback
  BACH_USE_EXTERNAL_SCHEDULER=0, Fail-Closed, isolierter State-Store
  data/scheduler_external/, Verify-Skip fuer Bare-Commands), CLI-Liste um
  `external ...` ergaenzt, Ressourcen-Header um hub/scheduler_provider.py und
  scheduler_external erweitert, beide toten CONCEPT_daemon_policy.md-Verweise
  je Datei entfernt (Policy + SIEHE AUCH), Stand-Daten auf 2026-09-12/2027-03-12
  aktualisiert; EN erhaelt zusaetzlich `# Version: 1.1.0` (Konvention der _en-Varianten).
  Render-Verifikation: `bach --help scheduler` laedt scheduler_en.txt fehlerfrei
  (Sprache en, danach zurueck auf de). 10 CONCEPT-Vorkommen auf 0 reduziert.
- **Help-Forensik scheduler.txt (Task 1226):** Die in TRANSFER-03 (Task 1219) eingefuehrte
  CLI-Gruppe `bach scheduler external status|jobs|verify [--apply]` war in der deutschen
  Help nicht dokumentiert → neuer Abschnitt „Externer Scheduler" inkl. Rollback
  `BACH_USE_EXTERNAL_SCHEDULER=0`, Fail-Closed-Verhalten, isoliertem State-Store
  (data/scheduler_external/) und Verify-Skip-Regel fuer Bare-Commands. Toter Verweis
  `docs/CONCEPT_daemon_policy.md` entfernt (Datei existiert nirgends im Repo, nirgends
  referenziert). Stand/Validierung aktualisiert auf 2026-09-12. Forensik-Bericht:
  logs/help_forensic/REPORT_2026-09-12_scheduler.md
- **Roadmap-Review 2026-09-12 (Task 1225):** Review-Abschnitt in ROADMAP.md erneuert:
  MODULRUECKTRANSFER-Stufen 1–5 (Tasks 1217–1221) als erledigt nachgetragen inkl. neuer
  Fokus-Sektion für die offenen Stufen 6–8 (Tasks 1222–1224); obsolete Task-Referenzen
  (#1175, #1181, #1184–#1195) additiv korrigiert, deren IDs in der Task-DB zwischenzeitlich
  mit GUI- bzw. Test-Tasks neu belegt wurden; Steuer-Banking-Phase 5 auf „Saldenimport
  komplett" aktualisiert; zwei überflüssige Merge-Konflikt-Marker-Zeilen im
  v3.14.0-Changed-Block entfernt; Stand/Review-Header auf 2026-09-12 (Task #1225) gesetzt.

## [v3.14.0] - 2026-09-11

### Added

- **Routinika-Fälligkeiten im Daily-Agent-Briefing:** Das standardmäßig
  deaktivierte Modul `routinika_briefing` konsumiert geschlossene
  `org.ellmos.routinika.reminder-projection`-v1-Projektionen strikt read-only.
  Exakte Tabellen-/Spalten-Allowlist, Provenienz, UTC-Fenster, Tombstones und
  Hash-Readback schlagen geschlossen fehl; `--dry-run` kann eine synthetische
  Projektion samt nicht personenbezogenen Receipt-Metadaten prüfen, ohne BACH-
  oder Projektionszustand zu verändern.
- **Optionale Unified-GUI-Konsole:** BACH kann `ellmos-unified-gui` über den
  reproduzierbar gepinnten Installations-Extra `.[console]` und die expliziten
  Host-Schalter `BACH_GUI_CONSOLE_ENABLED`/`BACH_GUI_CONSOLE_PREFIX` unter
  `/control` einbinden. Der lazy Mount degradiert ohne Paket oder bei einem
  Mount-Fehler, ohne eine zweite Authentifizierung oder Unified-GUI-
  Konfigurationsquelle einzuführen.
- **Gemeinsame Startspine (`start/startspine.py`) als einziger Startpfad:** `start`, `status`,
  `stop` und der Windows-Autostart laufen über eine Spine mit Prozess-Lease, Empfangsbestätigungen
  je Dienst und einer Discovery-Datei. Der Start ist eine **Transaktion**: Schlägt ein Schritt fehl
  — Portauflösung, Spawn, Readiness, Statuspersistenz — werden ausschließlich die in genau diesem
  Lauf gestarteten Dienste zurückgerollt (Vergleich der `launch_id`); wiederverwendete Dienste aus
  früheren Starts bleiben unberührt. Prozesseigentum wird über PID **und exakte Erstellungszeit**
  geprüft, damit eine recycelte PID nie einen fremden Prozess trifft. Der Windows-Autostart läuft
  mit `/rl limited` statt `highest`. `start/bach.bat` und `start/bach.sh` rufen nur noch die Spine
  auf; der frühere `netstat`/`taskkill`-Helfer `:kill_if_bach_gui` entfällt ersatzlos, weil der
  Schutz fremder Portinhaber jetzt in der Spine liegt (siehe Fixed-Eintrag unten) und ein zweiter
  Kill-Pfad die Prozesszuordnung nur wieder aufweichen würde.
- **Persistenter GUI-Chatverlauf (FABLE-SOL 1.2.4):** Der ChatRuntime speichert
  vollständige Modellkontexte jetzt als eigenen Snapshot-Typ in der bereits
  kanonischen `bach.db`. Gehashte Chat-IDs, atomare Aktualisierungen und ein
  expliziter Persistenzstatus halten den Verlauf über Runtime-Neustarts hinweg
  verfügbar, ohne eine zweite Datenbank oder ein neues Schema einzuführen.
- **Adaptives BACH–OCEAN-Nachfolgeprogramm:** Die ROADMAP verankert OCEAN als funktionale
  Nachfolgerlinie, OCEAN Full Dev als vollständige lokale Entwicklungs- und Testkomposition,
  OCEAN Public als freigabepflichtige Community-Projektion und BACH als konvergierende
  Kompatibilitäts-, Referenz- und Rückfalllinie. Architekturdiagramm, parallele Spuren,
  Wissens-/Policy-Ritual, Sprachstrategie, Laufabschlussflächen und Lebenszyklusgate bilden einen
  selbststeuerbaren Rahmen ohne feste fachliche Modulreihenfolge.
- **Migrierbare Programmaufgaben angelegt:** BACH #1208 (`BOC-PROGRAM-001`) steuert den
  Programmrahmen, #1209 (`OCEAN-FULL-DEV-001`) den Ausbau von OCEAN Full Dev und #1210
  (`OCEAN-PUBLIC-001`) die gegatete öffentliche Projektion. #1210 hängt von #1209 ab; stabile
  Quell-IDs und `bach:<ID>` werden beim späteren Task-Master-Cutover idempotent erhalten.
- **Claude-Code-Agent-Export (Task 1261):** `bach export agents --format agent` und `python tools/agents_export.py --format agent` erzeugen deterministische `.claude/agents/*.md`-Dateien aus aktiven `bach_agents`-/`bach_experts`-Zeilen. Frontmatter bleibt Claude-Code-kompatibel; Persona- und Skill-/Pfadbezug stehen im Body. Dry-Run, Readback, Unicode- und Konflikt-Guards verhindern das Überschreiben fremder Dateien.
- **Dashboard-Themes zentral konfigurierbar (Task 1126):** `bach theme status|set`, `bach_api.theme`, `/api/settings/theme` und die neue GUI-Seite `/settings` teilen sich jetzt dieselbe validierte Einstellung in `data/user_config.json`. Dark, Light, Warm und Custom sind dashboardweit verfügbar; Custom-Farben akzeptieren ausschließlich `#RRGGBB`, während der bisherige Browserwert `colorful` kompatibel auf Custom abgebildet wird.

### Changed

- **Self-Heal- und Test-Suite-Härtung (2026-09-10):** `system/hub/base.py` erkennt jetzt auch das Unterordner-Layout `self.base_path / "system" / "data" / "bach.db"`, wenn `base_path` die Repo-Wurzel ist (etwa in isolierten Temp-Verzeichnissen), und schließt das Produktions-Root aus. `RestoreHandler.restore_by_category` und `WikiHandler._fetch_article_metadata` fangen fehlende Tabellen (`distribution_manifest`, `wiki_articles`) per `sqlite3.OperationalError` fail-safe ab und fallen transparent auf leere Manifeste bzw. Datei-Lookup zurück. Die Testsuite (`test_memory_working_cleanup.py`, `test_registry_watcher.py`, `test_self_heal_handlers.py`, `test_smoke.py`) besteht wieder vollständig mit 123/123 grünen Tests.
- **Notify-Fachkern nach `assistant-core` ausgelagert (Welle 3):** Queue-Orchestrierung
  und die neutralen Webhook-, Discord-, Slack- und E-Mail-Sender liegen jetzt im
  eigenständigen Modul. BACH behält mit `BachNotifyStorage` die Hoheit über
  `connections` und `connector_messages`; `bach notify send/test` sowie die
  bestehenden Presse- und Zeitungsaufrufe bleiben kompatibel. Der Review-Pin
  verweist bis zum Modul-Release reproduzierbar auf Commit `444a1ff`.
- **Konten-Fachkern nach `accounts-core` ausgelagert (D-20260903-003 = A, Welle 2):** Die vier `/api/financial/bank-accounts`-Endpunkte in `gui/server.py` und der CAMT-Saldenimport (`hub/steuer.py::_persist_camt_balances`) rufen jetzt `accounts_core.AccountStore` statt eigenes SQL gegen `bank_accounts`. Verhalten bleibt gleich (identische JSON-Form, identische UPSERT-Logik); ein neuer Regressionswaechter (`tests/test_accounts_via_accounts_core.py`) scannt beide Dateien statisch und schlaegt fehl, sobald wieder rohes `SELECT/INSERT/UPDATE/DELETE ... bank_accounts` eingefuegt wird. `accounts-core` ist per `requirements.txt`-Pin auf `v0.1.0` fixiert. `credits` bleibt eine eigene, unveraenderte Domaene.

- **Codex-Security-Scan-Skills aus dem BACH-Ablauf entfernt:** Der blockierte externe Scanpfad ist
  kein Bestandteil der verbindlichen Skill-Kette mehr. BACH behält stattdessen lokal ausführbare,
  deterministische LOCK-, Secret-/PII-, Pfad-, Provenienz-, Abhängigkeits-, statische Analyse- und
  Diff-Gates; eine spätere Wiederaufnahme erfordert eine neue ausdrückliche Nutzerentscheidung.
- **Modularisierungsrichtung präzisiert:** Module und Bundles gelten im Regelfall als bereits
  extrahiert. BACH wird jetzt durch den Einsatz derselben kanonischen Bausteine wie OCEAN und die
  kontrollierte Abkopplung seiner Altbereiche modularer. Neu auftauchende BACH-Unikate durchlaufen
  ein Wert-, Eigenständigkeits-, Privacy-, Test- und Wartbarkeitsgate und bleiben die Ausnahme.
- **Start- und Remotehinweise fail-closed ausgerichtet:** QUICKSTART EN/DE führt Serverdienste
  ausschließlich über die Startspine und empfiehlt keine direkte `0.0.0.0`-Freigabe mehr.
  `start/README.md` trennt lokale Control-Readiness von Telegram-Verifikation und bindet einen
  Remote-Tray an eine separat abgesicherte Netzwerkstrecke und Authentifizierungsentscheidung.
- **Sechssprachige Help-Flächen nachgezogen:** `bach_chat` und `install` sind in DE, EN, ES,
  JA, RU und ZH auf Startspine, generische Hostbeispiele und die neue Remote-Sicherheitsgrenze
  synchronisiert. API-Feldnamen, Konfigurationsschlüssel, Pfade und Befehle bleiben dabei über
  alle Sprachen maschinenlesbar invariant. Der Release-Export wird aus dem bestehenden Snapshot
  plus genau diesen zwölf Live-DB-Zeilen materialisiert, damit keine unabhängige
  Sprachdatenbank-Drift einfließt.
- **QUICK-Selbsttest fachlich präzisiert (Task 1146):** B001 bewertet ein
  erfolgreich erstelltes Inventar konsistent statt es als Score 0 zu führen.
  O001 verwendet für BACH nun einen vollständigen Task-Lebenszyklus über die
  produktive Task-API gegen eine temporäre, per `BACH_DB` isolierte Datenbank. Die
  Ergebnisartefakte erläutern den Geltungsbereich von Gesamt- und Teilwertungen.
- **clutch-Rückspiegelung abgeschlossen (Task 1150):** BACH bezieht Scorer, PartnerRegistry, Streckenanalyse, Gas/Bremse, Bordcomputer, Fahrschule und Fahrtenbuch jetzt aus dem externen `clutch`; der frühere interne Fork liegt nach grünem Parallelbetrieb nur noch als expliziter Notfall-Fallback unter `system/hub/_archive/delegation_legacy/`. Die Roadmap führt `ellmos-tests` als nächsten gegateten Modulschritt unter Task 1181.
- **Doku- & Discoverability-Wartung (2026-07-27):** Automatische Repository-Sichtbarkeits- und Doku-Pflege (Pfad B). llms.txt Last-checked-Datum auf 2026-07-27 aktualisiert, README-Indexing-Hinweis (> [!NOTE]) für LLM-Crawler ergänzt, Testsuite-Sanity (140 Testdateien in system/tests/) bestätigt.
- **Prompt-Hilfe forensisch nachgezogen (Task 1205):** `system/docs/help/prompt.txt` dokumentiert jetzt neben dem weiterhin verifizierten CLI-Handler auch `bach_api.prompt`, die gemeinsame Web-GUI `/prompt-library`, ihre REST-Endpunkte, den idempotenten PromptBoard-Import und die Speicherreihenfolge des System-Trays.
- **Memory-Provenienz ergänzt (Task 1174):** Die additive Migration `039_memory_session_provenance.py` verankert neue Working-Memory-Einträge, Facts und Lessons automatisch in der aktiven BACH-Session und führt Ersteller- sowie letzte Bearbeiter-Session getrennt. Altdaten werden nicht heuristisch einem Agenten zugeschrieben; `bach memory provenance` zeigt sie ehrlich als unbekannt.
- **Build-Week-Abschlussprüfung mit GPT-5.6:** Die README-Dateien und Devpost-Angaben trennen jetzt belegbar zwischen Codex als Laufzeit-Backend, früheren Codex-Beiträgen, den seit 2026-07-21 auf `gpt-5.6-terra` gerouteten BACH-Automationen und dem finalen Audit mit `gpt-5.6-sol`.
- **Web-Scraper gegen Netzwerk-Umgehungen gehärtet:** HTTP(S)-Abrufe binden jeden Host und Redirect an die vorab geprüfte öffentliche IP, behalten die TLS-Prüfung gegen den ursprünglichen Hostnamen bei, ignorieren Umgebungs-Proxys, begrenzen Redirects und Antwortgrößen und schließen unsichere Screenshot-Navigationen aus. Screenshots rendern nur noch den bereits sicher abgerufenen Inhalt bei blockiertem Browser-Netzwerk und deaktiviertem JavaScript.
- **Release-Katalog für `v3.13.0-bluesky` live versiegelt:** `bach upgrade repair --version v3.13.0-bluesky --json` hat den aktuellen Stable-Release in den Live-Katalog eingetragen; `bach upgrade check --json` meldet jetzt `stable/latest=v3.13.0-bluesky`, `release_entries=2`, `current_release_registered=true`, `repair_recommended=false` und `local_modifications=0`.
- **OpenClaw-Abgleich auf 2026-07-19 gehoben:** Stable bleibt `2026.7.1`, neuestes sichtbares Prerelease ist `2026.7.2-beta.3` vom 2026-07-18 23:16 UTC. Für BACH neu besonders passend sind owning-host Terminal-Resume, guided Control-UI-/Channel-Setup, externe Supervisor-Restart-Handoffs und weiter gehärtete Gateway-/Session-Recovery.
- **Session-Memory-/Shutdown-Doppelabschluss behoben (Task 1177):** `memory session` aktualisiert bei einer offenen Session nur noch deren Bericht; `shutdown` bleibt allein für `ended_at` zuständig. Damit schließt die dokumentierte Folge `memory.session(...)` → `session.shutdown(...)` dieselbe DB-Zeile ohne `UNIQUE(session_id)`-Konflikt. Die fokussierte Memory-/Shutdown-Suite steht bei `92 passed`.
- **OpenClaw-Abgleich auf 2026-07-18 gehoben:** Stable bleibt `2026.7.1`, neuestes sichtbares Prerelease ist `2026.7.2-beta.2` vom 2026-07-17 08:38 UTC. Die bereits erfassten Signale zu MCP-Isolation, Task-Ledger, Remote-Workern und Recovery werden bestätigt; zusätzlich passend sind versionierte externe Supervisor-Handoffs und begrenzte Prozess-/Netzwerk-Cleanups.
- **Geisterdatenbank-Queue bereinigt (Tasks 1163/1167):** Der Task-1165-Rollout hatte die tatsächliche Ursache — verzählte `parents[]`-Ketten und andere lokale `bach.db`-Eigenkonstruktionen — bereits auf den Runtime-Flächen beseitigt. Nach Readback gegen die zentrale AST-Regel wurden die zwei überholten Queue-Einträge geschlossen; offen bleiben die getrennten Tasks 1168–1171.
- **OpenClaw-Abgleich auf 2026-07-16 gehoben:** Stable ist jetzt `2026.7.1`, neuestes sichtbares Prerelease `2026.7.2-beta.1` vom 2026-07-15 18:48 UTC. Für BACH werden session-lokale MCP-Isolation, task-ledger-basierte Cron-Historie, Remote-Worker-Routing und festhängungsresistente Gateway-/Session-Recovery als passende Signale weiterverfolgt; breite Mobile-/Channel-Parität wird nicht übernommen.
- **TASKPLAN-Cutover-Status maschinenlesbar gemacht:** `bach task taskplan status --json` liefert jetzt echte JSON-Daten statt Textausgabe, und die TASKPLAN-Bridge meldet ihren aktuellen `write_policy`-Vertrag explizit: Legacy-Tasks bleiben autoritativ, TASKPLAN ist derzeit nur manueller Spiegel, und `add/edit/done/reopen` bleiben bis zur Source-of-Truth-/Konfliktentscheidung für TASKPLAN #300 bzw. BACH #1175 gegatet.
- **TASKPLAN-Bridge für BACH-Tasks eingeführt (Task 1153):** `bach task taskplan status|list|import` und `bach_api.task.taskplan_status()`/`taskplan_import()` spiegeln ausgewählte Legacy-Tasks additiv in das externe `taskplan`-Modul. Die Bridge nutzt den konfigurierten TASKPLAN-DB-Pfad, unterstützt `BACH_TASKPLAN_DB`/`--db` für Tests und Staging, fällt ohne installiertes Modul auf ein kompatibles Minimal-Schema zurück und synchronisiert bestehende Spiegel beim erneuten Import auf den aktuellen BACH-Status.
- **Kanonischen DB-Pfad breit durchgesetzt (Task 1165):** Rund 70 Laufzeit-, Agenten-, Connector-, GUI- und Service-Flächen beziehen den Live-DB-Pfad jetzt aus `hub.bach_paths` statt ihn über veraltete `parents[]`-Ketten oder lokale `system/data/bach.db`-Annahmen selbst zu konstruieren. Die neue zentrale Regression `system/tests/test_db_path_central.py` verhindert neue Eigenkonstruktionen und hält die verbleibende Altschuld explizit schrumpfend.
- **OpenClaw-Abgleich auf 2026-07-13 gehoben:** Stable bleibt `2026.6.11`; das neueste sichtbare Prerelease ist `2026.7.1-beta.6` vom 2026-07-13 01:38 UTC. Für BACH neu besonders passend sind SecretRef-Klartext erst an der Provider-Grenze, chunk-robuste Token-Redaktion, begrenzte Response-Größen, recovery-sichere Startup-Migrationen sowie belastbarere Agent-Wait-/Subagent-Abschlusszustände.
- **clutch-Datenbrücke weiter gespiegelt:** `system/hub/_services/delegation/__init__.py` nutzt für BACHs Fahrtenbuch-/Fahrschule-Oberflächen jetzt externe `clutch.fahrtenbuch`-/`clutch.fahrschule`-APIs, sobald das Modul verfügbar ist. Der Adapter behält die bestehenden BACH-Signaturen und schreibt während des Parallelbetriebs weiter in die kanonische `bach.db` inklusive `clutch_fahrtenbuch`-/`clutch_fitness`-Kompatibilitätsflächen; `bach clutch migration` kann die DB-Brücke dadurch als `OK` ausweisen, ohne den Legacy-Fork zu archivieren.
- **clutch-Runtime-Compat bis zur Streckenlogik erweitert:** `system/hub/_services/delegation/__init__.py` erkennt externe `clutch`-Checkouts jetzt auch unter `.MODULES/.ORCHESTRATION/clutch` und legt `clutch.strecke`, `clutch.gas_bremse` sowie `clutch.bordcomputer` auf BACHs bestehende Signaturen und den kanonischen `bach.db`-Pfad ab. Damit kann `bach clutch migration` jetzt neben der DB-Brücke auch den Compat-Adapter als `OK` melden, sobald die verbleibenden Runtime-Flächen extern gespiegelt sind; die Fork-Archivierung bleibt weiter bewusst blockiert.
- **OpenClaw-Abgleich auf 2026-07-11 gehoben:** README, README.de, ROADMAP und `NEXT_RELEASE` spiegeln jetzt Stable `2026.6.11` sowie das neueste sichtbare Prerelease `2026.7.1-beta.5` vom 2026-07-11 10:36 UTC mit den für BACH relevanten Signalen zu conversational onboarding, approval-geführtem Setup, gebündelter ClawRouter-Modell-/Budgetsicht, Crash-Loop-Recovery und den weiter gültigen GPT-5.6-/Attach-/Telegram-/Capability-Fortschritten.

### Fixed

- **CLI `bach task` (edit/done/block/unblock/reopen) und Chat-`task_manage` (done)
  schreiben jetzt ebenfalls `task_history` (T-20260906-833218904 +
  T-20260906-382894453, Folgefunde zu T-20260906-985973908):** Reviewer-Fund beim
  Merge von PR #21 -- `system/hub/task.py` (CLI) und `system/hub/_services/chat/
  chat_runtime.py` änderten Task-Status per Direkt-SQL, vorbei am neuen Audit-Pfad.
  Alle fünf Statuspfade in `task.py` sowie `chat_runtime.py`'s `task_manage("done")`
  rufen jetzt `hub/task_audit.py::apply_task_field_changes` auf. Vokabular-Entscheidung
  `'done'` (CLI/Chat/Headless) vs. `'completed'` (GUI-Server): **gemappt statt
  vereinheitlicht** -- `COMPLETED_STATUSES = {"completed", "done"}` behandelt
  beide als Abschluss, ohne die produktive `tasks.status`-Spalte oder bestehende
  Statusfilter migrieren zu müssen. `apply_task_field_changes` bekam dafür zwei
  Härtungen aus dem PR-#22-Review: eine Spalten-Allowlist (Feldnamen landen per
  f-string im SQL -- Verteidigung in der Tiefe für künftige Aufrufer) und einen
  `clear_fields`-Parameter (`_reopen` muss `completed_at` beim Wiederöffnen wieder
  auf `NULL` setzen können, die Funktion konnte vorher nur Zeitstempel setzen).
- **Rescue-Nacharbeit (T-20260906-370804159, aus T-20260906-519428014): fs_protection-
  Bündel nachgezogen, Übersetzungs-Exporte reproduziert, QA-Skripte einsortiert.**
  `system/tools/fs_protection.py` bevorzugt jetzt `hub.bach_paths.BACH_DB` statt eines
  fest verdrahteten `DATA_DIR/bach.db` (Standalone-Fallback bleibt), eine neue
  `_resolve_manifest_path()` löst gemischte Legacy-Manifestpfade (mit/ohne
  `system/`-Präfix) korrekt auf, und `_heal_all()` bricht fail-closed ab, statt bei
  fehlenden Snapshots still nichts zu tun. `hub/fs.py` reicht `self.base_path` (von
  `BaseHandler` normalisiert) statt des rohen Konstruktor-Arguments durch. Main hatte
  diese Dateien seit `84df2cd` (2026-07-22) nicht bewegt -- konfliktfreie Übernahme.
  `system/tools/help_docs_generator.py` erhielt denselben Pfad-Fix (dadurch aus
  `test_db_path_central.py::KNOWN_OFFENDERS` entfernt). `fs_manifest.json` bewusst
  NICHT übernommen (Laufzeit-Cache eines fremden Hosts, wird von
  `FSProtection.check_integrity()` automatisch neu angelegt) -- stattdessen zur
  `.gitignore` hinzugefügt. Acht Übersetzungs-QA-Skripte aus dem Repo-Root nach
  `system/tools/translations/` einsortiert (byte-identisch, README ergänzt).
  Übersetzungs-Exporte (`system/exports/translations/*`) per
  `tools/release_language.py` gegen die reale `bach.db` neu erzeugt statt aus dem
  Rescue-Branch übernommen: 18.369 -> 18.402 Übersetzungen (+33, alle
  Namespace `help_doc`, 0 verloren), `default_language` en -> de (Live-DB-Stand).
  Ausdrücklich ausgeklammert: `hub/steuer.py`s CAMT-Import (Rescue-Version nutzt einen
  inzwischen verworfenen Importpfad, `9ff3df2`/`e9096c9`/`4af39b3` haben die
  CAMT-Persistenz längst über `accounts-core` neu gebaut; zusätzlich blockiert das
  offene USER-Gate T-20260902-162225801 jede CAMT-Annahme ohne echte Datei),
  `headless.py` und die Rescue-Fassung von `test_db_path_central.py` (main dort
  bereits weitergelaufen).
- **O001-Roundtrip-Testinfrastruktur schloss `task_history`-Schema-Lücke und härtet
  Cleanup gegen Exceptions:** `system/tools/testing/o_tests/O001_task_roundtrip.py`s
  isolierte Test-DB hatte keine `task_history`-Tabelle -- nach der obigen Änderung warf
  das eine `OperationalError` mitten im Roundtrip, die (ohne `finally`) sowohl die
  `bach_paths.BACH_DB`-Rückstellung als auch das Cleanup-`gc.collect()` übersprang und
  dadurch zwei unabhängige Testdateien mitriss (`test_testing_selftest.py`,
  `test_upgrade_handler.py::TestCategoryRouting`, 10 Fälle). Tabelle ergänzt,
  Rückstellung/Cleanup in `finally` verschoben.
- **Headless-API (Port 8001) teilt sich jetzt den `task_history`/`started_at`-Schreibpfad
  mit dem GUI-Server (T-20260906-240256515, Folgefund zu T-20260906-985973908):**
  `system/gui/api/headless.py` betreibt einen separaten REST-Server (`/api/v1/tasks`) mit
  derselben Lücke wie zuvor `system/gui/server.py` -- kein `task_history`-Schreibpfad,
  `started_at` nie gesetzt. Statt die Logik ein zweites Mal zu kopieren, liegt sie jetzt
  zentral in `hub/task_audit.py` (`apply_task_field_changes`); beide `update_task`-Handler
  rufen dieselbe Funktion auf. Die Statuswortschätze bleiben bewusst getrennt (GUI:
  `completed`, Headless: `done`) -- keiner wird umbenannt, beide zählen als Abschluss.
- **`task_history`-Audit-Trail und `started_at` werden jetzt geschrieben (T-20260906-985973908):**
  `task_history` (Schema vorhanden, MCP-`db_query`-Whitelist) hatte systemweit 0 Zeilen,
  weil `update_task` (PUT `/api/tasks/{id}`) nie hineinschrieb; `started_at` wurde beim
  Wechsel auf `in_progress` nie gesetzt. Live-Beleg: drei reale Tasks der Abnahme
  T-20260906-404584043 mit `started_at NULL` und leerer History trotz mehrerer
  Statuswechsel. `update_task` protokolliert jetzt jedes geänderte Feld als
  `task_history`-Zeile (Statuswechsel gesondert markiert) und setzt `started_at` einmalig
  beim ersten Übergang auf `in_progress`; der Tray-Idle-Worker weist sich dabei explizit
  als `changed_by="idle-worker"` aus.
- **Token-Zone bleibt ohne aktuelle Telemetrie unbekannt (Task 1209):** Der
  Monitor liest nun aus der kanonischen `BACH_DB`. Fehlt die Tabelle, ein
  Messwert oder ist der jüngste Wert standardmäßig älter als eine Stunde,
  melden Startup und Direktaufruf weder erfundene `0,0 %` noch „Alle Partner verfügbar“.
  Automatische Delegationen bleiben dann gesperrt; Operator-Overrides werden
  strikt auf die Zonen 1–4 begrenzt.
- **Privater Absender als DB-Default entfernt (After-Care 2026-09-02):**
  `system/data/schema/schema.sql` legte `email_drafts.sender_email` mit der privaten
  Mailadresse des Maintainers als `DEFAULT` an. Die Quelle
  `system/hub/_services/mail/email_sender.py` war bereits auf `your-email@example.com`
  bereinigt — nur der Schema-Dump wurde nach der Bereinigung nie neu erzeugt. Auf den
  Wert der Quelle angeglichen; `schema.sql` bleibt vollständig ausführbar (161 Tabellen).
  *Präzisierung zur Commit-Nachricht von `be06234`:* Sie nennt `c915557`
  („kanonischer Migrationspfad `data/schema`") als bereits wirksam — dieser Commit ist
  zum Zeitpunkt der Korrektur **noch nicht in `main`**, sondern liegt im offenen PR #10.
  Der bereinigte Default gilt also ab dem Merge dieses PRs auch für den kanonischen
  Migrationspfad, nicht schon vorher.
- **Doku-Zahlen und `llms.txt`-Links auf den Repo-Stand gebracht (After-Care 2026-09-02):**
  Version in `README.es/ja/ru/zh.md` von `v3.12.4-earth` auf `v3.13.0-bluesky` nachgezogen
  (EN/DE/`llms.txt` waren am 2026-07-19 gehoben worden, die vier Übersetzungen nicht);
  GitHub-Repo-Beschreibung ebenso. Workflow-Angabe präzisiert: 71 gilt für eine laufende
  Installation, das Repository liefert 42 (`analysis/`, `dev/`, `integration/`, `system/`
  sind gitignored). Die `llms.txt`-Verweise auf `CHAINS.md`, `MEMORY.md` und `OLLAMA.md`
  zeigten auf generierte, gitignorierte Dateien und liefen auf GitHub in 404 — auf die
  getrackten Templates bzw. `system/docs/help/ollama_en.txt` umgebogen.

- **`start/bach.bat` beendet auf Port 8000 nur noch den eigenen GUI-Server:** die beiden `netstat`/`taskkill`-Schleifen killten jeden Listener auf :8000, auch fremde Programme (gemessen auf ASUS-GEI: `run_web.py`). Neue Subroutine `:kill_if_bach_gui` prueft die Kommandozeile auf `gui\server.py`; Fremdprozesse werden gemeldet, nicht beendet.
- **`start/bach.bat` beendet auf Port 8000 nur noch den eigenen GUI-Server:** die beiden `netstat`/`taskkill`-Schleifen killten jeden Listener auf :8000, auch fremde Programme (gemessen auf ASUS-GEI: `run_web.py`). Neue Subroutine `:kill_if_bach_gui` prueft die Kommandozeile auf `gui\server.py`; Fremdprozesse werden gemeldet, nicht beendet. **Abgelöst im selben Unreleased-Stand:** Die Subroutine ist entfernt, ihre Schutzwirkung liegt jetzt in der Startspine (`_listener_owner`/`_resolve_port` melden fremde Portinhaber und weichen auf einen freien Port aus, statt zu beenden). Der Eintrag bleibt stehen, weil er den Ausgangsfehler dokumentiert.

- **Vor-Umbau-Baseline reproduzierbar stabilisiert:** Der Headless-Fallback nutzt wieder die
  kanonische Benutzer-Datenbank unter `~/.bach/bach.db`. Ein expliziter `BACH_CLUTCH_PATH` bildet
  jetzt eine fail-closed Provenienzgrenze: kollidierende oder gemischte gecachte Paketpfade werden
  vollständig verworfen, fehlende Komponenten nicht mehr unbemerkt aus einem anderen installierten
  `clutch` ergänzt und stattdessen auf den BACH-Kompatibilitätsadapter zurückgeführt.
  `bach mem working|decay` lädt Werkzeuge direkt
  aus den kanonischen Dateien unter `system/tools`, bevor fremde Suchpfade Code ausführen können.
  Setup-Sprachtests isolieren ihren prozessglobalen Übersetzungszustand; externe MCP-/Upgrade-Smokes
  erhalten belastbare, weiterhin begrenzte Zeitfenster.
- **Chat-Backend-Readiness statt Konfigurationsschein:** OpenAI- und Anthropic-Backends prüfen
  authentifiziert und zeitlich begrenzt ihr Modellinventar; Claude- und Codex-CLI bestätigen den
  lokalen Anmeldestatus. Das Backend-Inventar prüft parallel, nutzt einen kurzen Cache und gibt
  CLI-Starts ausreichend Zeit. Fehlertexte aus CLI-Backends werden nicht länger als erfolgreiche
  HTTP-Chatantworten ausgegeben.
- **Lokale Control-API fail-closed gehärtet:** Die API bindet standardmäßig nur an Loopback und
  weist nicht authentifizierte Non-Loopback-Binds zurück. Browserzugriffe erhalten CORS nur für
  Loopback-Origins; Cross-Site-, Nicht-JSON- und JSON-Nichtobjekt-POSTs werden vor
  Zustandsänderungen kontrolliert abgewiesen. JSON-Antworten deklarieren ihre vollständige Länge;
  bei regulär gerahmten Requests verwerfen abgewiesene POSTs den angelieferten Body vor dem
  Schließen. Der reproduzierte Windows-TCP-Reset blieb damit in `20/20` Wiederholungen aus.
  Eigene Größen- und Zeitgrenzen für unvollständige oder übergroße Bodies bleiben ein Hardening-
  Nachlauf innerhalb von Task #1207.
  Das Windows-Startmenü enthält keinen persönlichen Standardhost mehr und verlangt `BACH_HOST`
  ausdrücklich.
- **CAMT.053-Dry-run wieder lauffähig und XML-gehärtet:** Der Steuer-Handler
  bezieht seinen CAMT-Parser nicht mehr aus dem gitignorierten privaten
  Expertenbaum, sondern aus `system/tools/steuer`. Der wiederhergestellte
  MIT-Parser nutzt `defusedxml`, unterstützt verschachtelte Statements und
  mehrere Transaktionsdetails und weist externe XML-Entities zurück.
- **CLI-Start ohne stille OneDrive-Hänger:** `bach --version`, allgemeine und
  befehlsspezifische Hilfe sowie globale Dry-runs umgehen jetzt AutoLogger,
  ProSync und Activity Tracking. Normale Befehle melden den ProSync-Pull vor
  Beginn mit Flush, führen ihn in einem hart begrenzten Hilfsprozess aus und
  registrieren nach Fehler oder Zeitüberschreitung keinen Exit-Push. Activity
  Tracking beginnt erst nach erfolgreicher Befehlsannahme; unbekannte Befehle
  schreiben keine Aktivität mehr.
- **Upgrade-Repair gegen private Release-Katalog-Altlasten gehärtet:** `bach upgrade repair` entfernt jetzt User-, Host-, Credential-, Runtime-, Cache- und generierte `dist`-Pfade aus `distribution_manifest` und `dist_file_versions`; fehlende, nicht mehr im aktuellen Distributionsscan enthaltene Versionszeilen werden beim Repair ebenfalls bereinigt. Dadurch tauchen lokale User-Dokumente, Maschinen-Mirrors, DB-/Cache-Dateien und archivierte Fork-Dateien nicht mehr als Release-`missing_files` auf.
- **`upgrade repair --dry-run` wirklich trocken gemacht:** Die `upgrade`-CLI-Brücke reicht `--dry-run`/`-n` jetzt an den `UpgradeHandler` weiter; der Repair-Pfad erkennt das Flag zusätzlich selbst, sodass ein JSON-Dry-Run keine Distributions-Metadaten mehr schreibt.
- **Verwaistes FileCommander-npm-Lockfile entfernt:** Der nicht mehr paketierte `system/tools/mcp/bach-filecommander`-Snapshot enthielt nur noch ein leeres `package-lock.json`; die unnötige npm-Manifest-Surface wurde entfernt und der offene `adm-zip`-Dependabot-Alert dadurch geschlossen.
- **ActivityTracker-Mirror-Export rekursionsfrei gemacht:** Auto-Finalize exportiert `AGENTS.md`, `PARTNERS.md`, `USECASES.md`, `CHAINS.md` und `WORKFLOWS.md` jetzt direkt über die Exporter-Klassen statt über `bach.py export ...`-Subprozesse. Dadurch kann ein stale `system_activity`-Idle-Fall bei kurzen CLI-Befehlen wie `python bach.py skills version bach` keine rekursive Export-/Auto-Finalize-Kette mehr starten.
- **Root-Release-Metadaten synchronisiert:** `README.md`, `README.de.md` und `llms.txt` zeigen jetzt die veröffentlichte `v3.13.0-bluesky` statt des alten `v3.12.4-earth`-Badges; lokale Mac-/Host-Fixtures in Tests wurden durch repo-relative bzw. generische Werte ersetzt.

### Verified

- **Vor-Umbau-Baseline vollständig grün:** Die fokussierte Clutch-, Memory-, Partner-, Activity-
  und DB-Pfad-Regressionssuite lief mit `70 passed`; Chat-Control und Delegation anschließend mit
  `25 passed`, der zuvor fluktuierende Nicht-JSON-POST zusätzlich in `20/20` Wiederholungen grün.
  Die abschließende vollständige Systemsuite erreichte `4723 passed, 6 skipped, 9 warnings` in
  456,09 Sekunden. Die Warnungen beschränken
  sich auf die bekannte Starlette-Deprecation sowie
  vorhandene Escape-Sequenzen in Testskripten. Der Befund belegt den Branch; er ersetzt weder
  Review und Integration noch die gesonderte Freigabe für Release und Tag.
- **Release-Katalog-Privacy-Repair verifiziert:** `python -m pytest system\tests\test_upgrade_handler.py -q` lief mit `43 passed`; `python system\bach.py upgrade repair --version v3.13.0-bluesky --json` bereinigte die lokale Runtime-DB auf `manifest_entries=3446` und `dist_file_versions=6861`. Das anschließende `upgrade check --json` meldete `repair_recommended=false`, `upgrade_candidates=0`, `missing_files=0`, `unreadable_files=0`; gezielte DB-Scans auf `user/%`, Hostnamen, personenbezogene Pfadfragmente sowie DB-/Cache-/`dist`-Artefakte standen bei 0.
- **clutch-Abschlusszertifizierung:** `python -m pytest system\tests\test_delegation_adapter.py system\tests\test_clutch.py system\tests\test_partner_handler.py -q` lief mit `36 passed`; `python bach.py clutch migration` meldete alle acht Quellen extern, Compat-Adapter und DB-Brücke `OK` sowie den Legacy-Fork `ARCHIVED` im Standby.
- **Build-Week-/Web-Scrape-Slice zertifiziert:** Neun fokussierte Web-Scrape-Regressionstests, insgesamt 41 Web-/Plugin-Sicherheitstests, Ruff (unter Beibehaltung der historisch erforderlichen Importpfad-Ausnahme), `py_compile`, Diff-/Credential-Scan und ein realer HTTPS-Header-Smoke liefen erfolgreich.
- **Upgrade-/Agenten-Smokes auf 2026-07-19 erneuert:** `python bach.py upgrade repair --version v3.13.0-bluesky --dry-run --json`, `python bach.py upgrade repair --version v3.13.0-bluesky --json`, `python bach.py upgrade check --json`, `python bach.py agent doctor test-agent --json`, `python bach.py agent start test-agent --dry-run --json` und `python bach.py usecase run 50 --dry-run` liefen ohne Fehler; der aktuelle Upgrade-Befund steht bei `manifest_entries=4794`, `release_entries=2`, `current_release_registered=true`, `repair_recommended=false` und `local_modifications=0`.
- **Release-Hygiene verifiziert:** `python -m pytest system\tests\test_upgrade_handler.py -q` lief mit `40 passed`; `python system\bach.py upgrade repair --version v3.13.0-bluesky --dry-run --json` meldete `dry_run=true` und unveränderte DB-Zähler. Gitignore-/Privacy-/Secret-Scans blieben ohne neue Treffer; GitHub Dependabot #26 steht nach Lockfile-Entfernung auf `fixed`.
- **Geisterdatenbank-/Agenten-Slice verifiziert:** `python -m pytest system/tests/test_bach_paths.py system/tests/test_db_path_central.py -q` lief mit `63 passed`; `python bach.py agent doctor test-agent --json`, `python bach.py agent start test-agent --dry-run --json` und `python bach.py usecase run 50 --dry-run` blieben grün. Task-Readback bestätigt `1163` und `1167` als erledigt.
- **TASKPLAN-Bridge verifiziert:** `python -m py_compile system\hub\_services\taskplan_bridge.py system\hub\task.py system\bach_api.py system\tests\test_task_handler.py` und `python -m pytest system\tests\test_task_handler.py -q` liefen grün (`72 passed`). Zusätzlich wurden API-Smokes mit isolierter `BACH_TASKPLAN_DB` sowie `python bach.py task taskplan status`, `python bach.py task taskplan status --json`, `python bach.py task taskplan list --limit 3` und `python bach.py task taskplan import 1153 1175` gegen den konfigurierten TASKPLAN-Pfad geprüft.
- **DB-Pfad-/Agenten-Slice verifiziert:** `python -m pytest system/tests/test_db_path_central.py system/tests/test_bach_paths.py -q` lief mit `61 passed`; `python bach.py agent doctor test-agent --json`, `python bach.py agent start test-agent --dry-run --json` und `python bach.py usecase run 50 --dry-run` blieben grün. `bach upgrade check --json` meldet den neuen Release-Katalog bewusst noch als unversiegelt (`current_release_registered=false`, `repair_recommended=true`); ein Repair wurde wegen der noch offenen Manifest-/Privacy-Bereinigung nicht erzwungen.
- **ActivityTracker-Regressionspfad verifiziert:** `python -m pytest system\tests\test_activity_tracker.py system\tests\test_core.py -q` lief mit `50 passed`; der Live-Smoke `python bach.py skills version bach` finalisierte eine stale Session und meldete danach `MIRRORS 5/5` sowie `Version aktuell: v3.9.1`, ohne `bach.py export ...`-Kindprozesse zu hinterlassen.

## [3.13.0-bluesky] - 2026-07-11

### Added

- **Prompt-Bibliothek in der Web-GUI:** Neue Seite `/prompt-library` (Nav: Wissen → Prompts) auf BACHs eigenem DB-Prompt-System (`prompt_templates`/`prompt_versions`, identisch zu `bach prompt`): Suche, Kategorien, Editor mit echter Versionierung (Speichern archiviert den Altstand), REST-API `/api/prompt-library` (CRUD + Versionen) sowie idempotenter **Import aus PromptBoard** (`library.json` über dieselbe Kandidaten-Kaskade wie der System-Tray). Der deprecatete `/prompt-generator` leitet dorthin um.

### Fixed

- **Tool-/Skill-Sprachduplikate entfernt (Task 1149):** tools/skills existieren pro Sprache (`UNIQUE(name, language)`, de+en); Suche, Statistiken, Startup-Zähler und Referenz-Generatoren zeigten alles doppelt („BACH OCR Engine 2x", 579 statt 306 Tools). Queries deduplizieren jetzt sprachbewusst (`COUNT(DISTINCT name)`, `GROUP BY name` mit Sprachpräferenz); `docs`/`help`/`steuer` nutzen die kanonische DB statt des veralteten `data/bach.db`-Spiegels.
- **Inspektions-Sweep (5 NameError + Launcher):** fehlende Imports in `hub/multi_llm_protocol.py` (sqlite3) und `hub/setup.py` (sys); undefiniertes `result` in `chat_runtime._tool_loop`; undefiniertes `bd` im claude_bridge-`reload_config` (500); fehlender `date`-Import in der GUI-Finanzen-Route. `start/bach.bat`: Agent-Menü listete nicht existente `agents/*.json` und ignorierte die Agentenwahl — listet jetzt echte Agent-Ordner und bindet die gewählte SKILL.md in den Prompt ein.
- **GUI-Daemon-Status 500 behoben:** `os.kill(pid, 0)` wirft auf Windows bei veralteter PID generischen `OSError` (WinError 87) — wird jetzt abgefangen.
- **`hub/prompt.py`-Crash behoben:** `sqlite3.Row.get()` existiert nicht (Listenausgabe bei leerem `updated_at`).
- **`hub/mount.py`-Crash behoben:** `resolve(strict=True)` warf bei fehlender Mount-Quelle eine unbehandelte `FileNotFoundError`.
- **`tools/inbox_watcher.py`** ist ohne installiertes watchdog wieder importierbar (Fallback-Basisklasse).
- **Morgen-Briefing im Quick-Start repariert:** Redundante Funktions-Imports in `system/hub/startup.py` überschreiben `sqlite3` und `hashlib` nicht mehr als lokale Variablen. Dadurch kann der Morgen-Zweig auch dann auf SQLite zugreifen, wenn der Kernel-Hash-Check im Quick-Modus übersprungen wird; ein zeitfixierter Regressionstest deckt den Pfad ab.

### Changed

- **MCP-Server-Metadaten und Dokumentation aktualisiert:** `README.md`, `llms.txt` und Hilfedokumente auf CodeCommander `v1.3.14` (21 Tools) sowie FileCommander `v1.9.1` (46 Tools) synchronisiert; `llms.txt` Last-checked auf `2026-07-06` gesetzt.
- **clutch-Migration sichtbar gemacht:** `bach clutch migration` zeigt jetzt, welche Delegationskomponenten bereits externe `clutch`-Quellen nutzen und welche Legacy-/DB-Brücken vor einer Fork-Archivierung noch offen sind.
- **clutch-PartnerRegistry gegen BACH-Regeln gespiegelt:** `system/hub/_services/delegation/__init__.py` baut jetzt eine `clutch`-gestützte PartnerRegistry aus BACH `partner_recognition`, und `system/hub/partner.py` legt darüber zusätzlich `delegation_rules` sowie explizite `delegation_zones`. Dadurch respektieren sowohl Auto-Routing als auch explizite `--to=`-Delegationen die BACH-Allow-Lists und die externe clutch-Zonenökonomie; die aktive Routing-Quelle wird als `clutch-partner-registry` ausgewiesen.
- **OpenClaw-Abgleich auf 2026-07-05 gehoben:** README, README.de, ROADMAP und `NEXT_RELEASE` spiegeln jetzt Stable `2026.6.11`, das neueste sichtbare Prerelease `2026.7.1-beta.2` sowie die daraus relevanten Signale zu ClawRouter-Modell-Discovery, Device-Approval-/Plugin-Install-Recovery und den weiter gültigen GPT-5.6-/Attach-/Telegram-/Capability-Fortschritten.
- **Skill-Source-Registry für `bach skills version bach` ergänzt:** `system/hub/skills.py` liest kanonische Quellen und optionale Codex-/Claude-Kopien jetzt aus `system/data/skill_sources.json`, löst relative Registry-Pfade robust auf und meldet den Repo-Root-Skill wieder als echte kanonische Quelle statt `ZENTRAL: (nicht registriert)`.
- **OpenClaw-Abgleich auf 2026-07-03 erneut bestätigt:** README, README.de, ROADMAP und `NEXT_RELEASE` markieren den unveränderten Stand mit Stable `2026.6.11` und sichtbarem Prerelease `2026.7.1-beta.1` jetzt explizit als am 2026-07-03 erneut verifiziert.
- **OpenClaw-Abgleich auf 2026-07-02 gehoben:** README, README.de, ROADMAP und `NEXT_RELEASE` spiegeln jetzt Stable `2026.6.11`, das neueste sichtbare Prerelease `2026.7.1-beta.1` sowie die daraus relevanten Signale zu GPT-5.6-Coverage, `openclaw attach`, Telegram-Codex-Steering, `on-exit`-Cron und gescopten Capability-Profilen.
- **Daily-Care-Planung auf heutigen Upgrade-Befund nachgezogen:** Release-Doku und Roadmap dokumentieren jetzt ausdrücklich, dass `bach upgrade repair --version v3.12.4-earth --json` den Live-Drift im Release-Katalog am 2026-07-02 erneut von `release_entries=0` auf `release_entries=1` zurückgesetzt hat.
- **Handler-Dispatch reicht `dry_run` jetzt signatursicher weiter:** `system/core/app.py` prüft die `handle(...)`-Signatur vor dem Aufruf, statt interne `TypeError`-Fehler versehentlich als Legacy-Fallback ohne `dry_run` zu verschlucken.
- **Delegations-Compat-Layer meldet die echte Scorer-Quelle:** `system/hub/_services/delegation/__init__.py` und `system/hub/partner.py` exponieren für `bach --partner delegate --score` jetzt korrekt, ob der externe `clutch`-Scorer oder der Legacy-Fallback aktiv ist.
- **ProSync-Fail-soft enger begrenzt:** `system/hub/db_sync.py` deferiert Pull-Kandidaten nur noch bei bekannten transienten OneDrive-/SQLite-Fehlern wie Cloud-Timeout oder `disk I/O error`, nicht mehr bei beliebigen Merge-Exceptions.
- **ProSync-Startup wird fail-soft:** `system/hub/db_sync.py` staged OneDrive-Transit-Backups vor dem Merge lokal und merkt Pull-Kandidaten, die mit Cloud-Timeouts oder `disk I/O` scheitern, für rund 30 Minuten in `sync_state.json` vor. Dadurch blockiert ein einzelnes unlesbares Transit-Backup nicht mehr jede CLI-/`--json`-Abfrage erneut.
- **PromptBoard-Storage-Erkennung harmonisiert:** Der BACH-Tray sucht `library.json` jetzt nach `BACH_PROMPTBOARD_LIBRARY` zuerst im aktuellen PromptBoard-Desktop-Standard `~/.promptboard/` und nutzt `%APPDATA%/PromptBoard/` nur noch als Legacy-Fallback.
- **Quick-/Silent-Startup entschärft:** Der Skill-Health-Monitor wird bei Quick- und Silent-Starts übersprungen, damit Automationen und kurze Smokes nicht durch den breiten Skill-Scan ausgebremst werden; Workstation-spezifische Memory-Mirrors sind zusätzlich ignoriert.
- **Domänen-Workflows vervollständigt:** Zwölf neue Workflow-Dateien (`assistent`, `care-modul`, `datenmodul`, `dokumentenmodul`, `finanzen`, `gesundheit`, `haushalt`, `karriere`, `reflection-status`, `selbstmanagement`, `therapie`, `wissen`) decken jetzt die bisher manuellen Usecase-Kategorien ab.
- **Workflow-Katalog auf 71 Vorlagen erhöht:** README und Workflow-Spiegel referenzieren die neue Gesamtzahl nach dem Ausbau der Usecase-Frontdoor.
- **OpenClaw-Abgleich auf 2026-06-16 gehoben:** README, README.de, ROADMAP und `NEXT_RELEASE` spiegeln jetzt Stable `2026.6.8` sowie das neueste sichtbare Prerelease `2026.6.8-beta.2` mit Fokus auf Kanalzustellung, Recovery, Provider-/Auth-Härtung und explizite Websuch-Defaults.
- **Software-Usecases an echten Workflow gebunden:** Eine neue gemeinsame Datei `system/skills/workflows/software.md` deckt jetzt die Software-Usecases 41 bis 49 ab, sodass `bach usecase run` und `bach usecase run-all` diese Gruppe nicht mehr im manuellen Fallback behandeln müssen.
- **Wiki-Author-Workflow auf aktuelles Layout gehoben:** `system/skills/workflows/wiki-author.md` verweist wieder konsistent auf `wiki/` und `hub/_services/wiki/` statt auf veraltete `skills/wiki`- und `skills/_services/wiki`-Pfade.
- **OpenClaw-Abgleich auf 2026-06-13 gehoben:** README, README.de, ROADMAP und `NEXT_RELEASE` spiegeln jetzt Stable `2026.6.6` vom 12. Juni 2026 sowie das neueste sichtbare Prerelease `2026.6.7-beta.1` vom 13. Juni 2026 mit Fokus auf Recovery, Auth-/Kontextgrenzen, Doctor-/Update-Fortschritt und QA-Evidenz.
- **GUI-Scan auf Report-Filter gehärtet:** `system/hub/lang.py` nutzt für `bach lang scan --namespace gui` jetzt dieselben gefilterten Hardcoded-Copy-Fundstellen wie `bach lang report`, sodass Python-Docstrings, SQL-Schnipsel und ähnliches GUI-Rauschen nicht mehr als DE-Copy in die Release-Artefakte gelangen.
- **GUI-i18n-Stand weiter verdichtet:** Nach dem bereinigten Re-Scan und zusätzlichen sichtbaren Umlaut-Korrekturen in `persoenlich`, `memory`, `steuer` und `workflow_tuev` stehen die Release-Artefakte jetzt bei 17.593 exportierten Übersetzungen.
- **OpenClaw-Abgleich auf 2026-06-12 gehoben:** README, README.de, ROADMAP und `NEXT_RELEASE` spiegeln jetzt Stable `2026.6.6` vom 12. Juni 2026, das neueste sichtbare Prerelease `2026.6.6-beta.2` vom 12. Juni 2026 sowie die daraus relevanten Signale zu abgesicherten Zustandsmigrationen, Recovery und Release-/Test-Helfern.
- **Discoverability-Metadaten nachgezogen:** README nennt jetzt den kanonischen Suchstring `ellmos-ai/bach`, verlinkt `llms.txt` als maschinenlesbaren Crawler-Kontext, korrigiert die prominente Workflow-Zahl auf 59 und synchronisiert die MCP-npm-Versionen auf `ellmos-codecommander-mcp` 1.3.10 sowie `ellmos-filecommander-mcp` 1.8.0.
- **Crawler-Frische markiert:** `llms.txt` enthält jetzt `Last-checked: 2026-06-11`.
- **Discoverability-Kontext nachgezogen:** README, README.de und `llms.txt` benennen BACH jetzt klarer als local-first LLM-Betriebssystem, grenzen das Repo von Bach-Musik, Bash-Testframeworks und gehosteten Agent-SaaS ab und synchronisieren `llms.txt` auf `v3.12.4-earth`.
- **Öffentliche Planungsreferenzen bereinigt:** Roadmap und Installer-Hilfe verweisen nicht mehr auf private, ignorierte Release-Planungsdateien, sondern auf öffentliche Roadmap-/Changelog-Zusammenfassungen.
- **GUI-i18n-Report geschärft und Oberfläche bereinigt:** `bach lang report` filtert in JS-generiertem Markup jetzt zusätzlich technische `class`-/`id`-Tokens aus, damit der GUI-Drift-Report keine CSS-/DOM-Reste mehr als DE-Copy zählt.
- **GUI-Texte auf echte Umlaute gehoben:** Sichtbare Oberflächen in `ATI`, `Daemon`, `Financial`, `Denkarium` und dem `Skills Board` verwenden jetzt wieder echte Umlaute statt `ae/oe/ue` oder HTML-Entity-Resten.
- **GUI-i18n-Exports weiter reduziert:** Neunundzwanzig zusätzliche GUI-DE-Schlüssel wurden im bestehenden `gui`-Namespace ergänzt; die Release-Artefakte (`languages_translations.release.json`, `languages_seed.release.sql`, `locales/*.json`, `manifest.release.json`) stehen dadurch jetzt bei 17.488 exportierten Übersetzungen.
- **Lokale Pfad-Defaults redigiert:** Backup-Ziele, ATI-Scan-Defaults und lokale Variant-/Report-Datenpfade nutzen jetzt `BACH_BACKUPS_DIR`, `BACH_SOFTWARE_ROOT`, `BACH_VARIANT_DB` oder `BACH_REPORT_ARCHIVE` statt getrackter maschinenspezifischer Windows-Pfade.
- **OpenClaw-Abgleich aktualisiert:** README, README.de und ROADMAP spiegeln jetzt Stable `2026.6.1` vom 3. Juni 2026, das neueste sichtbare Prerelease `2026.6.5-beta.1` vom 6. Juni 2026 sowie den QA-Befund vom 2026-06-06.

### Verified

- **Skill-Source-Registry live verifiziert:** `python -m pytest system/tests/test_skills_handler.py -q` lief mit `18 passed`; zusätzlich wurden `python bach.py skills version bach`, `python bach.py agent doctor test-agent --json` und `python bach.py usecase run 50 --dry-run` am 2026-07-03 gegen den neuen Registry-Pfad geprüft.
- **Daily-Care-Smokes auf 2026-07-02 erneuert:** `python bach.py --startup quick --mode=silent --partner=codex`, `python bach.py agent doctor test-agent --json`, `python bach.py agent start test-agent --dry-run --json` und `python bach.py usecase run 50 --dry-run` liefen erneut grün; `python bach.py upgrade check --json` zeigte zuerst `release_entries=0`, und der vorgesehene Self-Heal `python bach.py upgrade repair --version v3.12.4-earth --json` stellte den Release-Katalog anschließend wieder mit `release_entries=1` und `repair_recommended=false` her.
- **Delegations-/Dispatch-Regressionen erweitert:** `python -m pytest system/tests/test_core.py system/tests/test_partner_handler.py system/tests/test_startup_handler.py system/tests/test_db_sync_handler.py -q` lief mit `116 passed`; zusätzlich wurden `python bach.py --partner delegate "Migration pruefen" --score --dry-run`, `python bach.py --startup --mode=text --dry-run` und `python bach.py help partner` gegen den aktuellen Stand verifiziert.
- **ProSync-Deferral-Regressionspfad verifiziert:** `python -m pytest system/tests/test_db_sync_handler.py -q` lief mit `45 passed`, `python -m pytest system/tests/test_prosync_race.py -q` mit `3 passed`. Zusätzlich wurde am 2026-06-21 ein echter OneDrive-Transitfehler (`[WinError 426] Der Cloudvorgang wurde nicht vor Ablauf der Zeitüberschreitungsperiode abgeschlossen`) reproduziert; danach blieben `python bach.py agent doctor test-agent --json`, `python bach.py --startup quick --mode=silent --partner=codex`, `python bach.py usecase run 50 --dry-run`, `python bach.py upgrade check --json`, `python bach.py task list --filter clutch` sowie ein vollständiger `test-agent`-Steuerzyklus wieder schnell und grün.
- **PromptBoard-Tray-Pfadsmoke verifiziert:** `python -m pytest system\tests\test_connectors_and_tray.py -q` lief mit `72 passed`; `python system\hub\_services\chat\chat_tray.py --smoke-promptboard` findet `~/.promptboard/library.json` nun vor dem AppData-Fallback.
- **Startup-Skip-Regressionspfad ergänzt:** `system/tests/test_startup_handler.py` deckt ab, dass Quick-/Silent-Starts den Skill-Health-Monitor nicht aufrufen und volle interaktive Starts ihn weiterhin ausführen.
- **Resolver-Abdeckung für Restkategorien verifiziert:** `python -m pytest system/tests/test_tuev_handler.py -q -k "resolve_uppercase_category_to_lowercase_workflow_file or resolve_snake_case_category_to_kebab_case_workflow_file"` lief mit `2 passed`.
- **Usecase-Workflow-Abdeckung jetzt vollständig:** Ein direkter Resolver-Check sieht 50 workflowgebundene und 0 manuelle Usecases; `bach usecase run 50 --dry-run` löst `skills\workflows\reflection-status.md` sauber auf.
- **Startup- und Agenten-Smokes auf 2026-06-17 erneuert:** `bach --startup quick --mode=silent --partner=codex` lief in rund 58 Sekunden erfolgreich durch, und der vollständige `test-agent`-Steuerzyklus (`clear-steer`, `steer`, `start`, `status`, `pause`, `checkpoint`, `resume`, `stop`, `clear-steer`) blieb erneut grün.
- **SOFTWARE-Workflow-Regressionspfad verifiziert:** `python -m pytest system/tests/test_tuev_handler.py -q -k "resolve_uppercase_category_to_lowercase_workflow_file"` lief mit `1 passed`.
- **Usecase-Workflow-Abdeckung sichtbar verbessert:** `bach usecase run 41 --dry-run` löst jetzt `skills\workflows\SOFTWARE.md` statt eines manuellen Fallbacks auf; `bach usecase run-all --dry-run` steht damit bei 24 workflowgebundenen und 26 manuellen Usecases.
- **GUI-Scan/Report-Regressionspfad verifiziert:** `python -m pytest system/tests/test_lang_handler.py -q -k "report_gui_js_ignores_technical_literals_but_keeps_ui_copy or test_scan_gui_uses_report_filters_for_runtime_copy"` lief mit `2 passed`.
- **Daily-Care-Smokes auf 2026-06-12 erneuert:** `bach agent doctor test-agent --json`, der vollständige `test-agent`-Steuerzyklus (`clear-steer`, `steer`, `start`, `status`, `pause`, `checkpoint`, `resume`, `stop`, `clear-steer`), `bach usecase run 12 --dry-run`, `bach usecase run 41 --dry-run`, `bach usecase run-all --dry-run`, `bach upgrade status/check --json`, `bach lang scan --namespace gui` und `bach lang report --surface gui --limit 20 --json` erneut verifiziert.
- **GUI-i18n-Befund bereinigt:** Der GUI-Report liegt jetzt bei 166 eindeutigen Strings und 253 Fundstellen, jeweils mit 0 offenen GUI-DE-Einträgen; Usecase 41 bleibt weiter im manuellen Fallback, aber ohne Fehler.
- **Daily-Care-Smokes erneuert:** `python -m pytest system/tests/test_lang_handler.py -q -k "report_gui_js_ignores_technical_literals_but_keeps_ui_copy or test_extract_script_strings_skips_dom_ids_and_paths or test_extract_script_strings_skips_markup_class_and_id_tokens"` (`3 passed`), `bach agent doctor test-agent --json`, der vollständige `test-agent`-Steuerzyklus (`clear-steer`, `steer`, `start`, `status`, `pause`, `checkpoint`, `resume`, `stop`, `clear-steer`), `bach usecase run 12 --dry-run`, `bach usecase run 41 --dry-run`, `bach usecase run-all --dry-run`, `bach upgrade status/check --json` und `bach lang report --surface gui --limit 20 --json` erneut verifiziert.
- **GUI-i18n-Befund verbessert:** Der GUI-Report liegt jetzt bei 94 offenen eindeutigen Einträgen und 111 offenen Fundstellen; Usecase 41 bleibt weiter im manuellen Fallback, aber ohne Fehler.

## [3.12.4-earth] - 2026-05-17

### Added

- **Mehrsprachige README-Oberfläche:** Root-READMEs für EN/DE/ES/RU/JA/ZH ergänzt und die englische sowie deutsche README um einen sichtbaren Sprachindex erweitert.
- **Crawler-freundliche Spracheinstiege:** Jede aktivierte Sprache erhält zusätzlich einen eigenen `docs/i18n/<lang>/README.md`-Einstieg.

### Changed

- **Release-Codename:** Version auf `v3.12.4-earth` gehoben, passend zur global sichtbaren Mehrsprachigkeit.

## [3.12.3-coffee] - 2026-05-17

### Privacy

- **Legacy-Pfade bereinigt:** Restliche getrackte Windows-/OneDrive-Pfade in Wiki, Help, Workflow-Dokumenten, historischen Testartefakten und Hilfsskripten durch portable Platzhalter oder Home-/Env-basierte Defaults ersetzt.

### Fixed

- **Legacy-Session-Policy geschärft:** `system/hub/scheduler.py` markiert die veraltete pyautogui-Session-Automation in `bach scheduler session doctor/status` jetzt explizit als deprecated, entfernt irreführende Start-Empfehlungen, blockiert `session start/trigger` ohne bewusstes `--force` und listet empfohlene Ersatzpfade plus bereinigte Profilhilfe für Operatoren.

## [3.12.2-coffee] - 2026-05-17

### Added

- **i18n-Release-Snapshot erweitert:** Sprach-Artefakte auf 14.655 Übersetzungen aktualisiert und weitere Help-Übersetzungen für EN/ES/JA/RU/ZH ergänzt.

### Fixed

- **Übersetzungsbatch robuster:** `translate_skills_batch.py` verarbeitet wieder alle aktiven Skills und fällt bei leerem Google-Translate-Ergebnis auf den Ursprungstext zurück.
- **Release-Version synchronisiert:** Packaging und README-Dateien auf `v3.12.2-coffee` nachgezogen.
- **Windows-Subprocess-Ausgaben stabilisiert:** GUI-, Compiler-, Lizenz- und XLSX-Recalc-Aufrufe dekodieren Prozessausgaben explizit als UTF-8 mit Ersatzzeichen.

### Privacy

- **Release-Manifest neutralisiert:** `manifest.release.json` enthält wieder den neutralen `runtime_db`-Hinweis statt eines lokalen Benutzerpfads.
- **Lokale Pfade bereinigt:** Release-Exports, Skill-Spiegel und Help-Beispiele ersetzen lokale Windows-/OneDrive-Pfade durch portable Platzhalter.
- **Compiler-Pfad portable gemacht:** `universal_compiler.py` nutzt `BACH_SOFTWARE_DIR` oder den Home-basierten Standardpfad statt eines festen lokalen OneDrive-Pfads.
- **User-spezifische Artefakte aus Tracking entfernt:** Bereits ignorierte dist_type-0 Experten-/Steuer-Dateien werden aus dem Git-Index entfernt; lokale Kopien bleiben erhalten.
- **Lokales Finalizer-Skript ignoriert:** `wait_and_finalize.py` ist als temporäres Release-Hilfsskript eingestuft und wird nicht veröffentlicht.

## [3.11.1] - 2026-05-17

### Fixed

- **GUI: implicit window.event in 5 templates:** Functions called via `onclick` used `event` without receiving it as parameter (fails in strict mode). Fixed in `prompt-generator.html`, `inbox.html`, `daemon.html`, `messages.html`, `skills-board.js` by passing event explicitly.
- **Cross-platform Popen detachment in 4 handlers:** `claude_bridge.py`, `ati.py`, `daily_agent.py`, `watcher.py` used Windows-only `CREATE_NO_WINDOW` unconditionally. Now uses platform-conditional kwargs dict with `start_new_session=True` on Unix.
- **extensions.py subprocess:** Console window suppression on Windows for plugin subprocess fallback.

### Added

- **Test: test_claude_bridge_handler.py** (8 tests) — startup, shutdown, status, cross-platform Popen.
- **Test: test_watcher_handler.py** (8 tests) — start, stop, status, cross-platform Popen.
- **Test: test_daily_agent_handler.py** (6 tests) — start, stop, schedule, cross-platform Popen.
- **Test: test_ati_handler.py** (+2 tests) — cross-platform Popen verification.
- **Test: test_plugins_handler.py** (8 tests) — plugin installation, listing, removal.

---

## [3.11.0-coffee] - 2026-05-16

### Added

- **3241 Tests:** Comprehensive test suite with 63 new test files covering handlers, services, GUI, MCP servers.
- **MCP Cross-Platform Tests:** `test_mcp_servers.py` validates FileCommander/CodeCommander discovery, initialization, capabilities on Windows/macOS/Linux.
- **Linux Support Verified:** BACH core installs and runs on Ubuntu 24.04 (321/332 smoke tests pass, only GUI-desktop tools skip on headless).
- **GUI Interactivity Audit:** 8 critical templates audited, 3 runtime bugs fixed, all data endpoints verified populated (32/32).

### Fixed

- **GUI: memory.html addLesson/addFact crash:** Removed references to non-existent `lesson-category`/`fact-category` elements that threw TypeError on click.
- **GUI: memory.html Dev Mode buttons:** Implemented missing `refreshDevData()` and `cleanupOrphanedMemory()` functions that threw ReferenceError.
- **GUI: kontakte.html non-functional:** Fixed `escapeHtml` load order — inline `esc()` function instead of referencing `nav.js` before it loads.
- **GUI: tools.html apostrophe crash:** Escape single quotes in tool names for `onclick` handlers.
- **GUI: scan_config SQL query:** Removed non-existent `category` column from scanner config endpoint.
- **GUI: PromptGenerator import path:** Corrected service path from `skills/_services/` to `hub/_services/`.
- **Encoding: scheduler.py subprocess calls:** Added `encoding="utf-8", errors="replace"` to 3 subprocess.run calls that crashed with cp1252 UnicodeDecodeError on Windows.
- **Connection leaks:** Fixed unclosed DB connections in health, fs, restore, setup, startup, agents, db_sync handlers.
- **Cross-platform:** `subprocess.CREATE_NO_WINDOW` instead of magic constant, Edge PDF detection for macOS, font fallback in chat_tray.
- **Contact handler:** Fixed `r['mobile']` → `r['phone_mobile']` column name mismatch.
- **Linux: hub/test.py:** Fixed invalid escape sequences causing SyntaxWarning on Python 3.12.
- **Help files:** Added missing operations: agent rename, setup hooks/hooks-remove/lang, skills export-agent.
- **Schema:** Marked `schema_user_v2.sql` as deprecated (dead artifact, not used by code).
- **Version sync:** Updated pyproject.toml, setup.py, bach.bat, README.md/de.md to v3.11.0.
- **Gitignore:** Added generated `analysis_results.json` to .gitignore, removed from tracking.

---

## [Unreleased]

- **Modul-Paketmanager & Modularer Core Export (session, cache, scheduler) (Tasks #-36 & #-37, 2026-11-05):**
  - **Modularer Core Standalone-Export (Task #-36):**
    - 3 autarke Standalone-Module in `.MODULES/` erstellt und validiert:
      - `session` (`.MODULES/session/`): Eigenständiges Session-Lifecycle-Management, Dauer-Berechnung und Coaching-Nudges für Zwischen-Task-Prüfungen (`between_task_check`).
      - `cache` (`.MODULES/cache/`): Multi-Tier Key-Value Store mit TTL-Ablauf, Namespace-Isolation (`cache.namespace("...")`), `@cached` Funktionsdekorator mit Hash-Keys, Hit/Miss/Eviction-Telemetrie und JSON-Persistenz.
      - `scheduler` (`.MODULES/scheduler/`): Standalone periodische Job-Scheduling-Engine mit Intervallsteuerung, Error-Containment, Quittungs-Historie und Einzellauf-Erzwingung (`run_job`).
    - Hot-Wiring in `system/hub/_services/ocean_stack_bridge.py`: `load_session_module()`, `load_cache_module()`, `load_scheduler_module()`; Alias-Mapping und In-Tree-Detection aktualisiert.
    - Standalone-Zähler in `ocean_modularized_services_status()` auf 24/24 gebundene Dienste erweitert (100.0% Standalone-Betrieb).
    - 10/10 Modultests in `.MODULES/*/tests/` und 8/8 Tests in `test_ocean_stack_consumption.py` erfolgreich durchgeführt.
  - **Modularer Core & Update-Zentrale Modul-Paketmanager (Task #-37):**
    - Neuer CLI/API Handler `ModulesHandler` (`system/hub/modules.py`):
      - CLI-Operationen: `bach modules list`, `bach modules status`, `bach modules check [name]`, `bach modules install <path|zip>`, `bach modules update [--dry-run]`, `bach modules export <name>`, `bach modules wire`, `bach modules help`.
      - SemVer-basierter Update-Scan gegen lokale Quellen und Checkouts.
    - Integration in `system/hub/update.py`: `bach update modules [--dry-run]` triggert automatisch den Modul-Update-Scan.
    - Web-GUI (`system/gui/server.py` & `system/gui/templates/index.html`):
      - Neue API-Endpunkte: `GET /api/modules/list`, `POST /api/modules/update`, `POST /api/modules/wire`.
      - Dashboard-Erweiterung: Neuer Button `📦 Auf Updates prüfen` mit Live-Feedback.
    - Testabdeckung: 7/7 Tests in `system/tests/test_modules_handler.py` erfolgreich durchgeführt.

### Added

- **Strukturierte Pfadoberfläche:** `system/hub/path.py` liefert jetzt eine moderne `bach path`-CLI mit JSON-Ausgaben, Runtime-Root-Spiegelung, `resolve`-/`validate`-Helfern und DB-Overrides über die kanonische BACH-Datenbank.
- **i18n-Drift-Report:** `system/hub/lang.py` ergänzt `bach lang report` als explizite Prüfung für Release-Manifest, Locale-Dateien, Export-Counts und harte DE-Copy pro Namespace.
- **Maschinenlesbare Upgrade-Flächen:** `system/hub/upgrade.py` liefert für `bach upgrade list/status/check --json` jetzt strukturierte Versions-, Release- und Drift-Payloads für Automationen und Dashboards und zeigt `manifest_entries`, `release_entries`, `repair_recommended`, `current_version` sowie `current_release_registered` jetzt konsistent auch außerhalb des Leerfalls.
- **Upgrade-Metadaten-Reparatur:** `system/hub/upgrade.py` ergänzt `bach upgrade repair [--dry-run] [--version]`, um `distribution_manifest` und `dist_file_versions` aus dem aktuellen Distributionsbaum wieder aufzubauen, bei leerem `distribution_releases` den aktuellen Release-Eintrag aus README-/CHANGELOG-Metadaten zu bootstrapen und die kanonische Upgrade-Basis vollständig wiederherzustellen.
- **MediPlaner-Austausch:** `system/hub/mediplaner.py` ergänzt `bach mediplaner export/import/help` für den JSON-Austausch zwischen BACH-Gesundheitsdaten und MediPlaner; CLI-Hilfe, Gesundheitsdoku und Chat-Runtime kennen den Handler jetzt ebenfalls.
- **Safe-Checkpoint-Steering für Ketten:** `llmauto` und `bach chain` unterstützen jetzt `pause`, `resume` und `steer`, sodass Operator-Hinweise zwischen Modellläufen vorgemerkt, angezeigt und am nächsten sicheren Checkpoint übernommen werden.
- **Agent Doctor:** `system/hub/agent_launcher.py` ergänzt `bach agent doctor [name] [--json]` als Preflight-Diagnose für Claude CLI, Laufzeitverzeichnisse, SKILL.md und stale PID-Dateien inklusive konkreter Recovery-/Start-Hinweise.
- **Agent-Start-Policies:** `bach agent start` akzeptiert jetzt `--permission-mode`, `--allowed-tools` und `--max-turns`, kann dieselben Defaults optional aus `agent_runtime`-Frontmatter in Agent-`SKILL.md` laden und spiegelt aktive Policy plus Runtime-Defaults in den JSON-Statusflächen.
- **Scheduler Doctor:** `system/hub/scheduler.py` ergänzt `bach scheduler doctor [--json]` und `bach scheduler session doctor [--json]` als strukturierte Preflight-Diagnosen für Scheduler-/Session-Skripte, PID-Zustand, DB-/Config-/Profil-Flächen und konkrete Recovery-Schritte.
- **Maschinenlesbare Agent-Kontrollantworten:** `system/hub/agent_launcher.py` liefert jetzt auch bei `bach agent start/stop/steer/clear-steer/status --json` strukturierte Operator-Antworten inklusive Zielauflösung, Status, PID-, Laufzeit- und Queue-Metadaten.
- **Explizite Agent-Steering-Bereinigung:** `bach agent clear-steer [name] [--json]` leert vorgemerkte oder veraltete Operator-Hinweis-Queues jetzt gezielt und spiegelt den bereinigten Queue-Stand maschinenlesbar zurück.
- **Agent-Vorstart-Steering-Queue:** `bach agent steer [name] [--json]` kann Hinweise jetzt auch für gestoppte Agenten vormerken; `list/status --json` spiegeln dafür `queued_for_next_start`, und der nächste `bach agent start` übernimmt die Queue bewusst weiter.
- **Vorstart-Hinweise jetzt im Initialkontext:** `bach agent start` injiziert vorgemerkte Operator-Hinweise direkt in die generierte Session-`CLAUDE.md` und verweist dort explizit auf sichere Checkpoints für spätere `OPERATOR_NOTES.md`-Updates.
- **Kooperative Agenten-Pause:** `system/hub/agent_launcher.py` ergänzt `bach agent pause/resume [name] [Grund] [--json]`; laufende Agenten exponieren dazu einen verschachtelten `operator_control`-Snapshot mit Pause-, Queue- und Dateipfad-Metadaten, und `OPERATOR_NOTES.md` spiegelt aktive Pausewünsche direkt mit.
- **Explizite Agenten-Checkpoint-Quittierung:** `system/hub/agent_launcher.py` ergänzt `bach agent checkpoint [name] [Notiz] [--json]`; laufende Agenten schreiben damit `operator_checkpoint.json`, aktualisieren `OPERATOR_NOTES.md` und exponieren `last_checkpoint_at`, `last_checkpoint_message`, `latest_control_request_at` und `awaiting_checkpoint_ack` in `operator_control`.
- **Explizite Session-Steering-Bereinigung:** `bach scheduler session clear-steer [--profile NAME]` leert vorgemerkte Profil-Hinweise jetzt gezielt, und `session status --json` listet die neue Control-Action maschinenlesbar mit aus.
- **Session-Control-JSON-Parität:** `bach scheduler session pause/resume/steer/clear-steer --json` liefert jetzt strukturierte Kontrollantworten mit aktuellem Profil-Snapshot, `available_actions`, Queue-Länge sowie `latest_steer_message` und `latest_steer_requested_at`.
- **Scheduler-Run-Control-JSON-Parität:** `bach scheduler pause/resume/steer/clear-steer --json` liefert jetzt dieselbe Operator-Steueroberfläche auch für fällige Scheduler-Jobs inklusive globalem `operator_control`-Snapshot.

### Changed

- **Heutige Release-Verifikation nachgezogen:** README, README.de, ROADMAP und Release-Planung spiegeln jetzt die Live-Smokes vom 2026-06-01 (`python -m py_compile`, `test_bach_paths.py`, `beleg_vorfilter.py --dry-run`, `bach agent doctor test-agent --json`, kompletter `test-agent`-Headless-Lauf, `usecase run 12/41`, `usecase run-all --dry-run`, `bach upgrade status/check --json`, `bach lang report --surface gui --limit 5 --json`) sowie den verifizierten OpenClaw-Stand mit Stable `2026.5.28`, sichtbarem Release-Prerelease `2026.5.31-beta.1` und der aktuell hervorgehobenen Containerlinie `2026.6.1-beta.1-browser` plus `2026.6.1-beta.1-slim`.
- **Root-README Upgrade-Syntax präzisiert:** Die Upgrade-Bullets nennen jetzt explizit `bach upgrade list <path> --json` sowie `status/check --json`, damit Dateipflicht und maschinenlesbare Fehlerpfade für Automationen klar bleiben.
- **Scheduler-Hilfe und READMEs nachgezogen:** Session-Control-Befehle dokumentieren die neuen `--json`-Antworten jetzt konsistent in Scheduler-Hilfe, README und Release-Planung.
- **Scheduler-Daemon respektiert Operator-Steuerung:** Globale Pausen blockieren fällige Jobs im echten Loop, und vorgemerkte Hinweise werden an Script-, Shell- und Chain-Läufe via `BACH_SCHEDULER_OPERATOR_STEER` weitergereicht.
- **Agent-Hilfe und Release-Planung nachgezogen:** Hilfe, README, ROADMAP, CHANGELOG und `NEXT_RELEASE` dokumentieren jetzt die Vorstart-Steuerung mit `queued_for_next_start`, `status=queued`, Queue-Persistenz über den nächsten Agentenstart, die direkte `CLAUDE.md`-Injection, kooperative `pause`/`resume`-Anfragen sowie explizite `checkpoint`-Quittierungen mit verschachteltem `operator_control`.
- **Upgrade-Hilfe und Root-READMEs nachgezogen:** Hilfe, README und README.de dokumentieren jetzt `bach upgrade list/status/check --json` plus `bach upgrade repair` als maschinenlesbare Drift-, Repair- und Release-Fläche für Automationen.

### Fixed

- **Kanonische DB-Pfadoberflächen weiter vereinheitlicht:** `system/tools/mcp_server.py` nutzt jetzt dieselbe `BACH_DB`-Quelle wie die Handler, `system/tools/bach_db_viewer.py` bevorzugt `BACH_DB` beziehungsweise `~/.bach/bach.db`, und getrackte Help-Texte sprechen konsistent von `BACH_DB` statt `system/data/bach.db`.
- **Scheduler-Steering erreicht llmauto-Ketten jetzt wirklich:** `system/tools/llmauto/core/state.py` und `system/tools/llmauto/modes/chain.py` importieren globale Scheduler-Hinweise aus `BACH_SCHEDULER_OPERATOR_STEER` jetzt beim echten Chain-Run in die reguläre llmauto-Steering-Queue, erhalten den ursprünglichen Zeitstempel und übergeben die Hinweise am nächsten sicheren Checkpoint an den Modellprompt.
- **Sprach-Scan auf aktuelles Layout gehärtet:** `bach lang scan` folgt jetzt `docs/help`, `gui/templates`, `gui/static/js`, `agents/`, `skills/workflows` und `tools/` statt veralteten Pfaden und erkennt zusätzlich HTML-, JS- und Markdown-Flächen.
- **Pause-Statusflächen konsistent gemacht:** `system/hub/agent_launcher.py` leitet aktive Pauseanforderungen für laufende Agenten jetzt auch im Top-Level-Status und im Textstatus als `pause-requested` bzw. `[PAUSE-REQ]` ab, statt sie nur verschachtelt unter `operator_control` zu zeigen.
- **Legacy-Usecases laufen wieder:** `system/hub/tuev.py` akzeptiert bei `bach usecase run` jetzt neben JSON auch ältere Klartext-Payloads in `test_input` und `expected_output`, sodass bestehende Testfälle wie `#12 Irreguläre Kosten Vorschau` nicht mehr mit `JSON-Fehler` abbrechen.
- **Usecase-Sammeltests aktiviert:** `system/hub/tuev.py` führt `bach usecase run-all [workflow] [--dry-run]` jetzt wirklich für alle oder workflowgefilterte Usecases aus, aktualisiert `last_tested` nur außerhalb von Dry-Runs und bevorzugt echte Markdown-Workflowdateien statt gleichnamiger Verzeichnisse.
- **Docs-Report auf aktuelles Layout gehärtet:** `system/tools/doc_update_checker.py` scannt jetzt `docs/help/*.txt`, `hub/_services/` und Root-Dokumente mit konsistenten Pfaden, erkennt veraltete `hub/handlers/*.py`- sowie `skills/_services/<service>/`-Referenzen am realen Layout und beschädigt dabei keine bereits korrekten `hub/_services/...`-Pfade mehr.
- **Scheduler-Doctor DB-Check repariert:** `system/hub/scheduler.py` importiert `sqlite3` wieder explizit, sodass Stale-PID- und Datenbankdiagnosen im JSON-Doctor gemeinsam sauber funktionieren.
- **Scheduler nutzt jetzt die kanonische BACH-DB:** `system/hub/scheduler.py` und `system/gui/daemon_service.py` greifen für Doctor/Status/Jobliste und den Hintergrunddienst jetzt auf dieselbe kanonische BACH-Datenbank zu, statt auf einem veralteten `system/data/bach.db`-Pfad auseinanderzulaufen.
- **Registry-Reports entdoppelt:** `system/tools/maintenance/registry_watcher.py` dedupliziert `valid`, `stale_db_entries`, `relocated_entries`, `historical_entries`, `external_entries` und `orphan_files` jetzt stabil, sodass mehrfach vorhandene DB-Zeilen die Health-Reports nicht mehr künstlich aufblasen.
- **Upgrade-Kategorien vervollständigt:** `system/hub/upgrade.py` routet jetzt auch `agents`, `connectors`, `partners`, `docs` und `gui` sauber in die kategorie-basierte Restore-/Upgrade-Logik, statt diese Namen fälschlich wie Dateipfade zu behandeln.
- **Restore-Kategorien erweitert:** `system/hub/restore.py` erkennt dieselben zusätzlichen Kategorien jetzt nativ über ihre Manifest-Pfadpräfixe, sodass Dry-Runs und selektive Upgrades konsistent bleiben.
- **Upgrade-Hilfe korrigiert:** `system/docs/help/upgrade.txt` beschreibt wieder die echte CLI-Syntax inklusive `list`, Dry-Run-Form und der unterstützten Kategorien.
- **Upgrade-Metadaten-Self-Heal ergänzt:** `system/hub/upgrade.py` erkennt leere oder unvollständige Upgrade-Metadaten jetzt explizit, empfiehlt `bach upgrade repair --dry-run`, rekonstruiert bei Bedarf `distribution_manifest` und `dist_file_versions` aus dem aktuellen Distributionsbaum und liefert in `status/check --json` zusätzlich `manifest_entries`, `release_entries` und `repair_recommended`.
- **Release-Katalog-Recovery ergänzt:** `bach upgrade repair` bootstrappt jetzt auch den aktuellen `distribution_releases`-Eintrag inklusive Datum/Kanal aus lokaler Versionsmetadatenlage, und `bach upgrade check --json` hält die Release-/Repair-Felder im normalen Drift-Pfad konsistent.
- **GUI-i18n-Report präzisiert:** `system/hub/lang.py` filtert in JavaScript-Fundstellen jetzt technisches Rauschen wie DOM-IDs, API-Pfade und Console-Strings heraus, extrahiert eingebettete HTML-Texte verlässlicher und erkennt `Allgemein` zusätzlich als deutschen UI-Begriff.
- **Daemon-Pfade in Doku nachgezogen:** Restliche Hilfs- und Service-Texte referenzieren für Session-Profile jetzt konsistent `hub/_services/daemon/...` statt des alten `skills/_services/daemon/...`-Pfads.
- **Session-Steering bleibt bei Fehlern erhalten:** fehlgeschlagene manuelle oder Hintergrund-Trigger löschen vorgemerkte Profil-Hinweise nicht mehr vorzeitig; die Queue wird erst nach erfolgreichem Session-Start geleert.
- **Working-Memory-Cleanup wieder startup-kompatibel:** `system/tools/memory_working_cleanup.py` stellt den bisherigen `cleanup()`-Aufruf jetzt rückwärtskompatibel wieder bereit, sodass `startup.py` die automatische Bereinigung nicht still verliert.
- **Financial-Mail-Servicepfade vereinheitlicht:** GUI, Daemon-Profil, llmauto-Chain und Service-SKILL referenzieren den Mail-Service und sein Schema jetzt konsistent unter `hub/_services/mail/...` statt auf dem veralteten `skills/_services/...`-Layout.
- **Startup-Ressourcenblock wieder korrekt:** `system/hub/startup.py` zählt Agenten, Skills und Help-Dateien jetzt wieder über das aktuelle Layout (`agents/`, `docs/help/`) und die kanonische DB statt über veraltete `skills/_agents`-/`help`-Pfade, sodass der Startup-Block im Live-System keine falschen Nullwerte mehr meldet.
- **Windows-Agenten wieder sauber trackbar:** `system/hub/agent_launcher.py` startet interaktive Agenten auf Windows jetzt in einer langlebigen eigenen Konsole statt nur über den kurzlebigen `start`-Launcher, sodass `bach agent status` und `bach agent stop` dieselbe Session-PID sehen.
- **Run-Statusflächen konkretisiert:** `bach agent list/status --json` liefern jetzt auch `runtime_seconds`, `window_title` und `available_actions`; `bach scheduler status --json` sowie `bach scheduler session status --json` exponieren ebenfalls maschinenlesbare `available_actions`.
- **Agent-Steering-JSON konsistent gemacht:** `clear-steer`-Antworten und Statusflächen spiegeln Queue-Länge, `latest_operator_note` und `latest_operator_note_at` jetzt konsistent, auch bei Dry-Runs und bereits geleerten Queues.
- **Agent-Statusflächen um Queue-Metadaten erweitert:** `bach agent list/status/start/stop/steer/clear-steer --json` zeigen jetzt zusätzlich `latest_operator_note` und `latest_operator_note_at`, sodass Operator-Dashboards veraltete Hinweis-Queues gezielt erkennen und bereinigen können.
- **Agent-Queue-Persistenz gehärtet:** Gestoppte Agenten mit vorgemerkten Hinweisen melden jetzt `status=queued`, `available_actions` inklusive `start`/`clear-steer` und einen kanonischen Temp-Pfad auch ohne laufende PID; unbekannte Agenten werden bei `bach agent steer` nicht mehr stillschweigend als Queue-Ziel akzeptiert.
- **OpenClaw-Referenzstand aktualisiert:** Doku und Release-Planung erfassen jetzt den verifizierten Stand vom 2026-05-30 mit GitHub-Stable `2026.5.27`, sichtbarem Release-Prerelease `2026.5.28-beta.4`, hervorgehobener Containerlinie `2026.5.28-beta.4-slim` und den daraus erneut bestätigten Beobachtungspunkten rund um Runtime-Recovery, strengere Browser-/Channel-Grenzen, Workboard-Handoffs, schnellere Startup-Hot-Paths, `cron.maxConcurrentRuns` und härtere Release-Validierung.
- **ATI-Scanner erweitert:** `system/agents/ati/scanner/task_scanner.py` erkennt jetzt neben `AUFGABEN.txt` auch `TODO.md`, `AUFGABEN.md`, `ROADMAP.md` und `DONE.md`, zählt Tools bei Multi-Datei-Projekten korrekt nur einmal, speichert echte Zeilennummern für Rücksyncs und liest offene ROADMAP-Tabellenzeilen direkt als ATI-Tasks ein.
- **Agent-Runtime-Cache gehärtet:** `system/core/agent_runtime.py` scoped Registries jetzt pro `base_path`, lädt Agent-Module isoliert und invalidiert gecachte Instanzen automatisch bei Code- oder Config-Änderungen.
- **JSON-Smokes wieder stabil:** `system/bach.py` unterdrückt ProSync-Start/Exit-Chatter bei `--json`, sodass `bach agent ... --json` und `bach scheduler ... --json` sauber maschinenlesbar bleiben.
- **Kanonischer DB-Pfad vereinheitlicht:** `system/bach_api.py` schreibt strukturierte `memory`-Einträge wieder in dieselbe Datenbank, die Reader und Handler verwenden.
- **Seal-Status repariert:** `system/hub/seal.py` löst `BACH_DB` wieder robust auf; `bach seal status` läuft im CLI-Smoke erneut grün.
- **Path-Handler wieder importierbar:** `system/hub/path.py` platziert `from __future__ import annotations` wieder an einer gültigen Modulposition, sodass `bach path ...` im normalen CLI-Dispatch nicht mehr als Syntaxfehler herausfällt.
- **Upgrade-JSON-Parität ergänzt:** `system/hub/upgrade.py` unterstützt jetzt `--json` für `list`, `status` und `check`; leere `dist_file_versions` degradieren dabei auch maschinenlesbar sauber auf Nullsummen statt auf Text-Parsing.
- **Upgrade-Listenfehler bleiben maschinenlesbar:** `bach upgrade list --json` gibt bei fehlendem Pfad oder unbekannter Datei jetzt strukturierte JSON-Fehler mit `error_code`, `message`, `file_path` und `hint` zurück, statt den JSON-Modus in Klartext zu verlassen.
- **Smoke-Agent entkoppelt:** `system/tests/test_smoke.py` nutzt für Dry-Run- und Vorstart-Steering-Smokes jetzt den dedizierten `test-agent` samt Queue-Cleanup, damit laufende Live-Sitzungen wie `ati` die Regressionen nicht verfälschen.

---

## [3.9.1-tiramisu] - 2026-05-10

### Fixed

- **Secrets-Handler-Rename abgeschlossen:** CLI-/Setup-Imports auf `hub.secrets_handler` umgestellt, damit der alte `hub/secrets.py`-Name nicht mehr die Python-Stdlib `secrets` shadowt.
- **Packaging-Version synchronisiert:** `setup.py`, `pyproject.toml`, Root-Docs und LLM-Skill-Header auf `3.9.1` nachgezogen.
- **ProSync-Kompatibilität:** `BaseHandler._canonical_db` bevorzugt bei explizitem Fremd-`base_path` dessen lokale `data/bach.db` und nutzt sonst die zentrale `BACH_DB`.
- **Gitignore-Screening:** ASUS-GEI-Sync-Artefakte werden jetzt für Python- und Root-Memory-Dateien ignoriert.
- **Privacy-Hygiene:** Personenbezug im generierten User Manual neutralisiert.
- **Lokale Pfade redigiert:** Hardcodierte OneDrive-/Gesundheits-/Wissensdatenbank-Pfade in Schema, Hilfe und Wartungstools durch Platzhalter bzw. Umgebungsvariablen ersetzt.
- **GUI-Routen bereinigt:** Doppelte Legacy-Routen entfernt, bestehende Dashboard-Routen bleiben über die späteren Handler registriert.
- **Handler-Testisolation:** `BaseHandler` nutzt temporäre Testdatenbanken wieder lokal, während echte Systemläufe weiter auf `bach_paths.BACH_DB` gehen.
- **Privacy-Hygiene:** Private DNA-/Arztsachen-Dateipfade aus Analyse-Tools entfernt; lokale Pfade kommen jetzt aus Environment-Variablen.

---

## [3.9.0-tiramisu] - 2026-05-10

### Highlights

Multi-System-Integration: BACH läuft jetzt synchronisiert auf Laptop und Mac Studio.
ProSync hält lokale Datenbanken über OneDrive-Transit konsistent. Buddha (Telegram-Bot)
nutzt 13 Tools inkl. Web-Search, Wartung und Förderbericht-Pipeline. 5 Backends
(Ollama, Claude CLI, Codex, Claude API, OpenAI) sind über /backend switchbar.

### Neu

- **ProSync DB-Sync:** Lokale DB pro System (`~/.bach/bach.db`), OneDrive-Transit-Hub für Cross-System-Sync. 137 syncbare Tabellen, Schema-Drift-sicher, Pull-at-Start + Push-at-Stop + atexit-Hook
- **`_canonical_db` Handler-Migration:** 55 Handler von hardcoded `data/bach.db` auf `self._canonical_db` migriert — DB-Standort ist jetzt location-independent via `bach_paths.BACH_DB`
- **Buddha Chat Services:** Multi-Backend Telegram-Bot mit 5 Backends (Ollama, Claude CLI, Codex, Claude API, OpenAI), Control API (:8081), Web Dashboard, cross-platform System Tray
- **13 Buddha Tools (TOOLS_SAFE):** web_search, task_manage, maintain, delegate, foerderbericht, memory_search, fact_store, lesson_store, wiki_search, system_status, help_search, calendar, notes
- **Förderbericht-Pipeline:** DSGVO-konforme Anonymisierung (Phase 1) als Buddha-Tool, ICF-Prompt-Generierung, synthetische Testdaten
- **Model-Switching & Delegation:** Claude/Codex→Buddha via `/api/chat`, Buddha→Claude/Codex via `delegate`-Tool mit Rekursionsschutz (max Depth 2)
- **Cross-Platform Launcher:** `start/bach.sh` mit 4 Subkommandos (chat, gui, status, stop), Server-Modus via `BACH_HOST` env
- **Installer ProSync-Setup:** `bach setup prosync` mit `--multi-system`/`--single-system` Flags, Config-gesteuert
- **Schwarm-Muster komplett** (SQ016): Alle 5 Muster aktiv (Hierarchie, Stigmergy, Spezialist)
- **5 neue Therapie-Skills** (B30/SQ046 Phase 2): ACT, DBT, Stabilisierung, Trauma-Psychoedukation, Expositionsbegleitung
- **Agent-Personas & Name-Resolution** (Migration 034): Multi-Strategie Namensauflösung, Display-Names, Persona-Injection, 20 Default-Personas
- **Security Gate für Erweiterungen:** Code-Injection-Scan bei `plugins load` und `skills install`, Quarantäne, Manifest-first Plugin-Prüfung, Fail-closed Setup-Guards
- **MCP-Setup-Härtung:** Allowlist-Validierung bei `bach setup mcp` und `bach setup n8n`
- **Editable-Install für `bach_api`:** `pip install -e .` funktioniert jetzt aus dem Repo-Root
- **Strukturierte `bach_api`-Kernmodule:** `task`/`memory` mit echten Methoden, `dir(...)` discoverbar
- **Memory-/Wiki-Provenance Views:** Heuristische Quellen-/Evidenz-/Privacy-Analyse
- **Maschinenlesbare Status-Flächen:** `--json` für Agent-/Scheduler-Status

### Entfernt

- **Legacy Prompt-Manager (PyQt6):** 2283 Zeilen Desktop-App entfernt — Web-basierter Prompt-Generator bleibt verfügbar
- **Deprecated Scanner:** Tote `/scanner`-Route und Template entfernt
- **OneDrive Lock-Artefakte:** 10 `.lock.user`-Dateien aus Tracking entfernt, Pattern in `.gitignore`

### Bugfix

- **`hub/secrets.py` → `secrets_handler.py`:** Stdlib-Shadow aufgelöst — ddgs-Import für Web-Search repariert
- **system_prompt_buddha.txt Pfad:** Von hardcoded `~/services/bach/...` auf `bach_paths.DATA_DIR` umgestellt
- **GUI Server Version:** Auf 1.1.8 synchronisiert (nav.js + server.py)
- **Registry-Watcher:** Trennt Core-Dateien von historischen/stale DB-Einträgen, keine False Positives mehr
- **Usecase-Runner:** Fallback auf manuellen Datenmodus bei fehlender Workflow-Datei
- **Self-Heal CLI/API:** `bach mem write/read`, `bach wiki read`, `bach task add` ID-Ausgabe
- **CLI-Dry-Run:** `--dry-run` wird im generischen Handler-Dispatch durchgereicht
- **JSON-CLI-Ausgaben:** `--json` unterdrückt Idle-/EOD-Chatter
- **Git-Hygiene:** `.gitignore` für SQLite-Sidecars und Doc_Update_Reports
- **agent_launcher.py:** cp1252 Encoding-Fix, Experten-Display-Name-Resolution
- **Fail-closed Setup-Configs:** Ungültige Claude-JSON-Dateien brechen Setup ab statt Überschreibung

### Dokumentation

- **Release-Verweise** und **NEXT_RELEASE** bereinigt
- **OpenClaw-Abgleich:** Zweimal verifiziert (2026-05-08, 2026-05-09)
- **Agent-Hilfe** und **Provenance-Dokumentation** aktualisiert
- **Versionierung:** Bump auf v3.9.0-tiramisu

---

## [3.8.0-sugar] - 2026-03-08

### Neu

- **ClaudePermissionsHandler** (`hub/claude_permissions.py`): Permission-Profile fuer Claude Code
  - Befehl: `bach permissions`
  - Zwei Default-Profile: `normal` (Standard) und `remote_control` (alle Tools freigeschaltet)
  - Profile in BACH-DB gespeichert (system_config, Kategorie: claude_permissions)
  - Automatischer Backup/Restore von ~/.claude/settings.json bei Profil-Wechsel
  - 10 Operationen: list, show, set, remove, activate, deactivate, sync, reset, status, init
- **Remote Control Starter** (`start/_internal/claude_remote_control.py`)
  - Aktiviert Remote-Control-Profil, startet Claude Code, stellt Normal-Profil wieder her
  - atexit-Handler als Fallback bei Ctrl+C
  - Desktop-Shortcut: `Claude_RemoteControl.bat`
  - BACH Boot Menu: Taste [P] unter CLAUDE SPEZIAL
- **Schwarm-Handler** (`hub/schwarm.py`): CLI-Integration fuer Schwarm-Operationen (SQ016)
  - Befehl: `bach schwarm`
  - Operationen: list, run, translate, summarize, benchmark, status
  - 4 Schwarm-Muster: Epstein (Parallel), Hierarchie (Boss+Worker), Stigmergy (Pheromon), Konsensus (Mehrheit)
  - Automatisches Muster-Routing via Entscheidungsbaum
- **Konsensus-Schwarm** (`tools/schwarm/consensus.py`): Muster 4 -- Mehrheitsentscheid
  - Mehrere LLM-Runs beantworten dieselbe Frage, Konsens wird ermittelt
  - Konfigurierbar: Anzahl Voter, Modell, Similarity-Threshold
- **Kosten-Tracking**: Token-Zaehler pro Schwarm-Run in DB (`schwarm_runs` Tabelle)
- **Schwarm-Tools portiert** aus BACH_Dev nach system/tools/schwarm/:
  - translate_swarm.py, summarize_chunks.py, runner.py, benchmark.py
- **5 neue Therapie-Skills** (B30/SQ046 Phase 1):
  - Systemische Fragetechniken (Zirkulaere Fragen, Skalierung, Wunderfrage)
  - Problemloese-Training (6-Schritte-Modell)
  - Gewaltfreie Kommunikation (GFK nach Rosenberg, 4 Schritte)
  - Motivierende Gespraechsfuehrung (OARS-Techniken, Prochaska)
  - Verhaltensaktivierung (Aktivitaetenplanung, Stimmungs-Tagebuch)

### Schema

- **Migration 033:** `schwarm_runs` Tabelle fuer Schwarm-Kosten-Tracking (pattern, tokens, cost, duration)

### Dokumentation

- **schwarm.txt:** Neue Help-Datei fuer Schwarm-CLI und Muster-Uebersicht
- **permissions.txt:** Neue Help-Datei fuer Permission-Profile und Remote Control Workflow
- **claude-code.txt:** BACH Permission-Profile Verweis ergaenzt
- **claude-code-automatisierung.txt:** Abschnitt 11 "Remote Control" hinzugefuegt
- **settings.txt:** Verweis auf claude_permissions Kategorie und permissions.txt
- **Version Bump:** Alle Root-Dokumente auf v3.8.0-sugar aktualisiert

---

## [3.6.0-spaghetti] - 2026-03-04

### Qualitaetssicherung

- **Help-Expert-Review:** 192+ Help-Dateien validiert, 6 Strukturfixes, 64 neue Help-Dateien per Haiku-Schwarm generiert
- **Root-Docs-Review:** Zwei-Experten-Pipeline (Leser + Fixer), 31 Issues gefunden, 25 korrigiert, 10 Dateien angepasst
- **docs/README.md:** Zentrale Doku-Referenz erstellt (~110 Handler + ~80 Tools)
- **exports.txt:** Neue Help-Datei fuer DB-Export-Scripts
- **FEATURES.md Rewrite:** Komplett neu geschrieben (v2.1.0 → v3.6.0), korrekte Zahlen (138 Tabellen, 109+ Handler, 373+ Tools, 932+ Skills)
- **Kataloge regeneriert:** AGENTS.md, CHAINS.md, PARTNERS.md, WORKFLOWS.md, USECASES.md via Export-Scripts

### Neu

- **Drei-Ausbaustufen-Dokumentation (E02):** USMC → Rinnsal → BACH als aufeinander aufbauende Stufen
  - README.md: Neue Sektion "Ausbaustufen" mit Tabelle und Links
  - SKILL.md: Verweis auf Ausbaustufen in der Architektur-Sektion
  - Landingpage (index.html): Drei-Stufen-Badge-Cards mit GitHub-Links
- **version_bump.py:** Automatisches Version-Bump-Tool fuer Releases (10 Ersetzungen in 6 Dateien)
- **Englisch-Uebersetzung (E03, 1. Durchlauf):** German Scanner auf Hub-Layer ausgefuehrt, 300+ deutsche Strings identifiziert

### Dokumentation

- **NEXT_RELEASE.md:** Marketing-Sektion nach THE_RELEASE_AFTER.md verschoben
- **Version Bump:** Alle Root-Dokumente auf v3.6.0-spaghetti aktualisiert (README, QUICKSTART, SKILL, BACH_USER_MANUAL, ARCHITECTURE, features.txt)

---

## [3.5.0-milk] - 2026-03-04

### Neu

- **Wiki-in-Database mit FTS5 (SQ044):** 263 Wiki-Artikel als BLOBs in bach.db mit FTS5-Volltext-Suche
  - `bach_blobs` Tabelle mit Checksummen, Kategorien, Metadaten
  - `bach_blobs_fts` Virtual Table fuer schnelle Volltextsuche mit Snippets
  - `bach_blob_history` fuer Aenderungsverfolgung
  - Wiki-Handler nutzt FTS5 fuer Suche, DB-Lookup fuer Artikel-Anzeige, Dateisystem als Fallback
- **Therapie-Skills (B30/SQ046):** 3 neue Skills + 8 Wiki-Artikel + Ethik-Policy
  - Skills: PMR/Autogenes Training, Psychoedukation, Positive Psychologie
  - Wiki: Verhaltenstherapie, Tiefenpsychologie, Analytische Psychotherapie, Systemische Therapie, EMDR, Schematherapie, DBT, ACT
  - ETHICS.md: Grenzen digitaler Therapie-Unterstuetzung, Verbotsliste, Notfall-Verweis
- **Schwarm-LLM Parallele Worker (SQ016):** Echte parallele Ausfuehrung in llmauto
  - `ClaudeRunner.run_parallel()`: ThreadPoolExecutor-basierte Multi-Prompt-Ausfuehrung
  - `run_parallel_workers()`: Parallele Worker in Chain-Ketten (aktiviert via `parallel_workers: true`)
  - Benchmark-Script: 20 Tasks in 4 Kategorien, Vergleich sequentiell vs. parallel

### Schema

- Migration 032: `bach_blobs` + `bach_blobs_fts` + `bach_blob_history` Tabellen
- Gesamt: 138 Tabellen

### Fixes

- email_sender.py: Robusterer Zugriff auf attachment_path in Row-Objekten

---

## [3.4.0-pizza] - 2026-03-02

### Neu

- **Agent Portability Framework (B32/SQ049):** PortableAgent-Basisklasse -- Agenten funktionieren standalone ohne BACH
- **Plan-Agent (SQ018):** Strukturierte Planungsprotokolle mit JSON-Schema und CLI
- **Bridge Server Mode (SQ052):** FastAPI REST-API fuer server-deployable Bridge (POST /api/message, GET /api/status, POST /api/control)
- **Reminder-Injektor (SQ040):** LLM-Selbsterinnerung vor jedem Call, DB + JSON-Fallback
- **Meta-Feedback-Injektor (SQ042):** Auto-Korrektur wiederkehrender LLM-Ticks mit Pattern-DB
- **Arbeitsmodi & 24h-Agent (SQ048):** Session-Kontext-Persistenz, Tageswechsel-Logik, Modi focused/assistant/autonomous
- **Schwarm-LLM-Haiku (SQ016):** Chain-Configs fuer Haiku-Worker-Schwarm mit Sonnet-Coordinator

### Verbessert

- **ResearchAgent (SQ054):** Echte PubMed-API-Integration (NCBI E-Utilities), optionale Perplexity-API
- **EntwicklerAgent (SQ055):** 6-Phasen-Architektur verifiziert, standalone-faehig, robuste Imports
- **llmauto Standalone (SQ056):** pyproject.toml, BACH_AVAILABLE Flag, Chains laufen ohne DB
- **Multi-BACH Vorbereitung (SQ028):** BACH_ROOT ENV, _KNOWN_USER_HOMES eliminiert, hardcodierte Pfade bereinigt

### Dokumentation

- **BACH-in-a-Database Vision (SQ044):** Konzeptpapier mit Inventar (1.819 Dateien) und Architekturvorschlag
- **Therapie-Skills Recherche (B30/SQ046):** 25 Methoden inventarisiert, Gap-Analyse, Implementierbarkeitsbewertung
- **Legacy (ENT-25):** CHIAH + recludOS Publikations-Vorbereitung, READMEs erstellt, RECLUDOS_ROOT eliminiert
- **Schwarm-Haiku Konzeptpapier (SQ016):** Architektur, Kosten-Analyse, Benchmark-Plan
- **Bridge Deployment-Doku:** SSH-Tunnel + Systemd-Service Anleitung

### Schema

- Migration 030: `reminders` + `meta_feedback_patterns` Tabellen
- Migration 031: `session_context` Tabelle
- Gesamt: 135 Tabellen

### Tests

- 248/249 Tests bestanden (99.6%), 1 vorbestehender Fehler
- 109/109 Handler importierbar
- PII-Scan: Keine neuen Findings in PIZZA-Dateien
- Migration-Integritaet: Schema auf frische DB fehlerfrei

---

## [3.3.0-peanut] - 2026-03-01

### Breaking Changes

- **MCP-Server aus Repo entfernt:** `system/tools/mcp/bach-codecommander/`, `bach-filecommander/`, `n8n-manager-mcp/` sind nicht mehr im Repo enthalten. Stattdessen: `bach setup mcp` oder `npm install -g ellmos-codecommander-mcp ellmos-filecommander-mcp`
- **--max-turns entfernt:** Einzel-Sessions haben kein festes Turns-Limit mehr. Loop-Sessions behalten Sicherheitslimits.

### Neue Handler

- **NEU:** `SetupHandler` (`hub/setup.py`)
  - Befehl: `bach setup mcp` - MCP-Server global installieren und Claude Code konfigurieren
  - Befehl: `bach setup check` - Abhaengigkeiten pruefen
  - Befehl: `bach setup secrets` - Secrets-Datei synchen

### Datenbankschema

- **NEU:** 6 Shared-Memory-Tabellen (Migration 023, SQ043 Stufe D):
  - `shared_memory_facts`, `shared_memory_lessons`, `shared_memory_sessions`
  - `shared_memory_working`, `shared_memory_consolidation`, `shared_context_triggers`
- **NEU:** TTL-Support (expires_at) fuer `shared_context_triggers`
- **NEU:** Migration 024: Idempotente Daten-Migration von alten memory_* Tabellen
- **NEU:** Performance-Indizes fuer alle shared_* Tabellen

### Bug-Fixes

- **FIX:** `&`-Zeichen im Pfad `KI&AI` brach Agent-Start und andere .bat-Operationen
  - Alle `set`-Zuweisungen in .bat-Dateien verwenden jetzt Anfuehrungszeichen
- **FIX:** Telegram Bridge fand keinen Bot-Token in Strawberry
  - Secrets von `~/.bach/bach_secrets.json` in DB gesyncht
  - Telegram-Connection in connections-Tabelle angelegt
- **FIX:** Feste --max-turns Werte aus Einzel-Sessions entfernt (waren 50-200)

### Bereinigung

- `.gitignore` um USER-spezifische Experten und Skills erweitert (dist_type 0, nie veroeffentlicht)
- `directory_truth.json` Config aktualisiert

### Installer

- `setup.py` erweitert: `--non-interactive`, `--quiet`, `check` Subcommand
- Python-Migrations-Support (`.py` neben `.sql`)

### Dokumentation

- `YOUR_USERNAME` Platzhalter durch `lukisch` ersetzt (7 Dateien)
- MCP-Installationsanleitung im README hinzugefuegt

---

## [3.2.0-butternut] - 2026-02-28

### Datenbankschema

- **UMBENENNUNG:** `daemon_jobs` → `scheduler_jobs` (klarere Bezeichnung)
- **UMBENENNUNG:** `daemon_runs` → `scheduler_runs` (konsistent mit scheduler_jobs)
- **NEU:** Tabelle `prompt_templates` - Zentrale Prompt-Verwaltung
  - Felder: id, name, content, version, tags, created_at, updated_at
- **NEU:** Tabelle `prompt_versions` - Versionsverlauf fuer Prompts
  - Felder: id, template_id (FK), content, version_note, created_at
- **NEU:** Tabelle `prompt_boards` - Sammlungen von Prompts (Boards)
  - Felder: id, name, description, created_at
- **NEU:** Tabelle `prompt_board_items` - Zuordnung Prompt → Board
  - Felder: id, board_id (FK), template_id (FK), position, added_at
- **NEU:** 8 Schema-Migrationen nachgezogen (Migrationen 012 bis 020)

### Neue Handler

- **NEU:** `AgentLauncherHandler` (`hub/handlers/agent_launcher.py`)
  - Befehl: `bach agent`
  - Startet, stoppt und verwaltet Agent-Ausfuehrungen
  - Unterstuetzt llmauto-Ketten und direkte Agent-Runs
- **NEU:** `PromptHandler` (`hub/handlers/prompt.py`)
  - Befehl: `bach prompt`
  - CRUD fuer prompt_templates und prompt_boards
  - Operationen: list, add, edit, delete, show, board-create, board-add, board-list

### SharedMemory-Erweiterungen

- **NEU:** Operation `current-task` - Aktuellen Task im Shared Memory speichern/abfragen
- **NEU:** Operation `generate-context` - Automatische Kontext-Generierung aus Working Memory + Facts
- **NEU:** Operation `conflict-resolution` - Konflikterkennung bei gleichzeitigem Multi-Agent-Zugriff
- **NEU:** Operation `decay` - Zeitbasierter Relevanz-Abbau fuer Working-Memory-Eintraege
- **NEU:** Operation `changes-since` - Delta-Abfrage: Alle Aenderungen seit Zeitstempel T

### ChainHandler

- **NEU:** Operation `create` fuer ChainHandler - Neue Chain aus YAML/JSON-Definition anlegen
- **ERWEITERUNG:** llmauto-Ketten neben klassischen Toolchains unterstuetzt
  - llmauto-Ketten koennen Claude-Prompts als Chain-Steps definieren
  - Konfiguration via `chain_type: llmauto` in Chain-Definition

### SchedulerService

- **NEU:** `job_type='chain'` im SchedulerService
  - Ketten koennen als zeitgesteuerte Jobs registriert werden
  - `bach scheduler add --type chain --chain-id <id> --cron "0 8 * * *"`

### USMC Bridge

- **NEU:** `hub/_services/usmc_bridge.py` - USMC Bridge (United Shared Memory Client)
  - Verbindet SharedMemory-Handler mit externen Agenten und Services
  - Protokoll: JSON-basiert, unidirektional oder bidirektional
  - Unterstuetzt: local, tcp, file-based Transport

### bach:// URL-Resolution

- **NEU:** bach:// URL-Schema in llmauto-Prompts
  - `bach://memory/facts/key` → laedt Fact direkt in Prompt
  - `bach://task/current` → injiziert aktuellen Task
  - `bach://skill/help/topic` → laedt Help-Text fuer Thema
  - Resolution via `hub/url_resolver.py`

### Prompt-Migration

- **NEU:** `tools/migrate_prompts.py` - Einmalige Migration aller Prompt-Quellen in DB
  - Quelle 1: `partners/claude/prompts/` (Partner-spezifische Prompts)
  - Quelle 2: `skills/_services/*/prompts/` (Service-Prompts)
  - Quelle 3: `data/prompt_templates/` (Legacy Dateisystem-Prompts)
  - Ergebnis: Alle Prompts in `prompt_templates` DB-Tabelle, Versionierung erhalten

### Portierungen von Vanilla

- **PORT:** `SharedMemoryHandler` aus vanilla portiert
  - Vollstaendige Implementierung mit allen 5 neuen Operationen (s.o.)
- **PORT:** `ApiProberHandler` aus vanilla portiert
  - Befehl: `bach api-probe` - Testet HTTP-Endpoints
- **PORT:** `N8nManagerHandler` aus vanilla portiert
  - Befehl: `bach n8n` - Verwaltet n8n-Workflows via REST-API
- **PORT:** `UserSyncHandler` aus vanilla portiert
  - Befehl: `bach user-sync` - Synchronisiert User-Profile zwischen Instanzen
- **PORT:** Stigmergy-Service aus vanilla portiert
  - `hub/_services/stigmergy/` - Indirektes Koordinationssystem fuer Agenten
  - Pheromon-basiertes Signal-Routing

### Archivierungen

- **ARCHIV:** `marble_run` in `_archive/marble_run/` verschoben
  - Ersetzt durch llmauto-Integration im ChainHandler
- **ARCHIV:** ATI SessionDaemon (`agents/ati/session_daemon.py`) archiviert
  - Ersetzt durch SchedulerService mit job_type='chain'

### Geaendert

- **UPDATE:** `core/registry.py` - AgentLauncherHandler und PromptHandler registriert
- **UPDATE:** `hub/shared_memory.py` - 5 neue Operationen implementiert
- **UPDATE:** `hub/chain.py` - create-Operation + llmauto-Support
- **UPDATE:** `hub/daemon.py` (→ Scheduler) - job_type='chain' + Umbenennung DB-Tabellen
- **UPDATE:** `db/schema.sql` - 4 neue Tabellen, Umbenennung daemon_* → scheduler_*

---

## [2.2.0] - 2026-02-08

### Hinzugefuegt

- **NEU:** MCP Server v2.2.0 - Vollstaendige MCP-Integration
  - **Refactoring v1.1 → v2.0:** Komplett auf bach_api umgestellt (kein direkter SQLite mehr)
  - **19 Tools** via Handler-Logik: task (4), memory (6), lesson, backup (2), steuer, contact, msg (3), notify, healthcheck, db_query
  - **8 Resources:** tasks/active, tasks/stats, status, memory/lessons, memory/status, skills/list, contacts, version
  - **3 MCP Prompts:** daily_briefing, task_review, session_summary (alle drei MCP-Primitives!)
  - **v2.1 → v2.2:** +4 Tools (session_startup, session_shutdown, partner_list, partner_status)
  - **db_query Table-Whitelist:** 110 erlaubte Tabellen, blockiert mail_accounts und connections (Credentials)
  - **23 Tools** gesamt, Konformitaet 95%
  - Doku: `../docs/_archive/con4_MCP_CONFORMITY_60.md`

- **NEU:** Email-Adapter in NotifyHandler (`hub/notify.py`)
  - `notify setup email smtp.gmail.com --token=APP_PASSWORD --email=user@gmail.com`
  - SMTP_SSL Versand (Port 465), Self-Notification
  - Portiert aus BachForelle email.py

- **NEU:** BachFliege + BachForelle Analyse und Archivierung
  - Beide Projekte systematisch mit BACH v2 verglichen
  - Wertvolle Patterns dokumentiert (Knowledge Graph Triple-Store, modulare FastAPI)
  - Email-Adapter aus BachForelle bereits portiert
  - Doku: `../docs/_archive/con5_BACHFLIEGE_BACHFORELLE_ARCHIV.md`

### Geaendert

- **UPDATE:** `tools/mcp_server.py` - Komplett neugeschrieben (v1.1 → v2.2)
- **UPDATE:** `hub/notify.py` - Email-Channel hinzugefuegt (_setup, _dispatch, _send_email)
- **UPDATE:** `../docs/_archive/con4_MCP_CONFORMITY_60.md` - Status 95%, 23 Tools dokumentiert

---

## [2.1.0] - 2026-02-08

### Hinzugefuegt

- **NEU:** Message-System Upgrade - Zuverlaessige Zustellung (v2.0)
  - Queue-Processor (`hub/_services/connector/queue_processor.py`) mit:
    - `poll_all_connectors()` - Automatisches Polling aller aktiven Connectors
    - `route_incoming()` - Routing mit ContextInjector + context_triggers Tagging
    - `dispatch_outgoing()` - Versand mit exponentiellem Backoff (30s-480s)
    - `ensure_daemon_jobs()` - Idempotente Daemon-Job-Registrierung
  - Retry/Backoff: 5 Versuche, Dead-Letter-Queue, manuelles Recovery
  - Circuit Breaker: 5 Fehler → 5 Min Sperre, Auto-Reset nach Cooldown

- **NEU:** Schema-Migration `001_connector_queue_upgrade.sql`
  - connector_messages: +retry_count, max_retries, next_retry_at, status, updated_at
  - connections: +consecutive_failures, disabled_until (Circuit Breaker)
  - Indizes fuer Retry-Scheduling und Outbound-Dispatch
  - Backfill bestehender Daten basierend auf processed/error

- **NEU:** Messages REST-API (`gui/api/messages_api.py`)
  - `POST /api/v1/messages/send` - Nachricht in Queue einreihen
  - `GET /api/v1/messages/queue` - Queue-Status (pending/failed/dead)
  - `GET /api/v1/messages/inbox` - Inbox lesen (Paginierung, Filter)
  - `POST /api/v1/messages/route` - Routing manuell ausloesen

- **NEU:** ConnectorHandler Queue-Management Operationen
  - `bach connector setup-daemon` - Daemon-Jobs registrieren
  - `bach connector queue-status` - Queue-Statistiken anzeigen
  - `bach connector retry <id|all>` - Dead-Letter zuruecksetzen

- **NEU:** Help-Datei `docs/docs/docs/help/connector.txt` - Vollstaendige Connector-Dokumentation
- **NEU:** `connectors/SKILL.md` - Connector Skill-Dokumentation

### Geaendert

- **UPDATE:** `gui/api/headless.py` - Messages-Router eingebunden (4 Endpoints)
- **UPDATE:** `hub/connector.py` - 3 neue Operationen, Help-Text erweitert
- **UPDATE:** `db/schema.sql` - Kanonische Definitionen fuer Neuinstallationen
- **UPDATE:** `docs/docs/docs/help/messages.txt` - Connector-Integration, REST-API Sektion
- **UPDATE:** `docs/docs/docs/help/daemon.txt` - Connector-Jobs dokumentiert

---

## [2.0.0] - 2026-02-06

### Hinzugefuegt

- **NEU:** bach.py v2.0 Registry-Based Architecture
  - Auto-Discovery via `core/registry.py` (563 Zeilen statt 1.636)
  - Library-API `bach_api.py` (task, memory, backup, status, steuer, lesson)
  - Dual-Init BaseHandler (Path und App)
  - 50 Tests (test_core + test_smoke) bestanden

- **NEU:** Connector Runtime Bridge
  - `_instantiate()` - Erstellt echte Connector-Instanzen aus DB-Config
  - `_poll()` - Einmal pollen: connect → get_messages → store → disconnect
  - `_dispatch()` - Ausgehende Queue: connect → send each → mark → disconnect

- **NEU:** Voice Service (skeleton → beta)
  - STT (Whisper/Vosk), TTS (pyttsx3 mit Voice-Selection), Wake-Word
  - Portiert aus BachForelle voice.py + ears.py

- **NEU:** Telegram Connector Upgrades
  - Owner-Filter (`owner_chat_id`), `poll_loop()`, `poll_threaded()`

- **NEU:** Discord Connector Upgrades
  - Incremental Polling (`_last_message_id`), Bot-Filter, `poll_loop()`

### Geaendert

- **REFACTOR:** Log-Pfade konsolidiert → `system/data/logs/`
- **REFACTOR:** `partners/` konsolidiert → `system/partners/`

---

## [1.2.0] - 2026-02-01

### Hinzugefuegt

- **NEU:** Pfad-Konsolidierung - Neue Ordnerstruktur
  - `system/` Ordner fuer System-Kern (bach.py, hub/, gui/, data/, skills/)
  - `user/` auf Root-Ebene fuer User-Daten (isoliert)
  - `docs/`, `system/system/system/system/exports/`, `extensions/` auf Root-Ebene
  - Klare Trennung System vs. User-Daten

- **NEU:** GitHub-Kompatibilitaet
  - `.gitignore` schuetzt User-Daten und Laufzeit-Dateien
  - `README.md` mit Projekt-Dokumentation
  - `SKILL.md` auf Root-Ebene als Einstiegspunkt

- **NEU:** Hierarchische Pfad-Konfiguration in `bach_paths.py`
  - `BACH_ROOT` = Repository Root
  - `SYSTEM_ROOT` = system/ Ordner
  - `HUB_DIR` = system/hub/
  - Alle Pfade relativ und portabel

- **NEU:** Skills-Konsolidierung unter `system/skills/`
  - `tools/` - Python-Tools (~70 Scripts)
  - `docs/docs/docs/help/` - Hilfe-Texte
  - `_agents/`, `_experts/`, `partners/`, `_workflows/`, `_services/`

- **NEU:** User-Dokumente Struktur
  - `user/documents/persoenlicher_assistent/` (finanzen, gesundheit, steuer)
  - `user/documents/foerderplaner/`
  - `user/documents/production_studio/`
  - `user/documents/data-analysis/`

### Geaendert

- **UPDATE:** `system/hub/bach_paths.py` - Komplette Neustrukturierung
- **UPDATE:** `system/bach.py` - Pfad-Konstanten angepasst
- **UPDATE:** `system/hub/help.py` - help_dir auf skills/docs/docs/docs/help/
- **UPDATE:** `system/hub/tools.py` - tools_dir auf skills/tools/

### Dokumentation

- **Migrationsplan:** `docs/_archive/MIGRATION_PLAN_v1.2_20260201.md`
- **Migrationsbericht:** `docs/_archive/MIGRATION_REPORT_v1.2_20260201.md`

---

## [1.1.73] - 2026-01-28

### Hinzugefuegt

- **NEU:** Direkte Nachrichten-Injektion im Startup (v1.1.73)
  - Partner sehen beim Start VOLLSTAENDIGE Nachrichten an sie
  - Zeigt: ID, Absender, Uhrzeit, Body (erste 3 Zeilen)
  - Keine Nachrichten mehr verpassen bei Komprimierung!
- **NEU:** Lesebestaetigung mit `--ack` Flag
  - `bach msg read 60 --ack` - Lesen UND Bestaetigung senden
  - Automatische ACK-Nachricht an Absender
- **NEU:** Ordner-Locks zusaetzlich zu Datei-Locks
  - `bach llm lock <ordner>` - Sperrt ganzes Verzeichnis
  - Lock-Datei: `<ordner>/.dirlock.<agent>`
- **NEU:** Live-Status zeigt aktuelle Locks aus DB
  - `bach llm status` zeigt FILE/DIR Locks
- **NEU:** Chat-System fuer Multi-LLM Kommunikation
  - `bach msg ping --from <partner>` - Einmalig Nachrichten zeigen
  - `bach msg watch --from <partner>` - Polling alle 10s (Chat-Modus)
  - `bach --startup --watch` - Auto-Watch beim Start
  - TimeInjector prueft Nachrichten bei jedem Timebeat
- **NEU:** Erster erfolgreicher Multi-LLM Shared-File Test!
  - Claude + Gemini haben gemeinsam SHARED_TEST.md bearbeitet
  - Lock-Koordination und Chat funktionieren

### Geaendert

- **FIX:** Message-Sender war immer "user" statt Partner-Name
  - Auto-Detect aus partner_presence DB
- **UPDATE:** hub/startup.py - Nachrichten-Injektion, --watch Flag, Chat-Hinweis
- **UPDATE:** hub/messages.py - ping, watch, --ack, --from Parameter
- **UPDATE:** hub/multi_llm_protocol.py - Ordner-Locks, DB Live-Status
- **UPDATE:** skills/tools/injectors.py - TimeInjector mit Nachrichten-Check
- **UPDATE:** bach.py - --watch Parameter bei Startup

---

## [1.1.71] - 2026-01-28

### Hinzugefuegt

- **NEU:** Stempelkarten-System fuer Partner-Awareness
  - DB-Tabelle `partner_presence` (status, clocked_in, clocked_out, heartbeat)
  - Automatisches Clock-In bei `--startup --partner=NAME`
  - Automatisches Clock-Out bei `--shutdown`
  - Crashed Sessions werden bei Restart erkannt und bereinigt
- **NEU:** Partner-Awareness im Startup-Output
  - Zeigt online Partner mit aktuellem Task
  - Empfiehlt Protokoll V3 bei mehreren Partnern
- **NEU:** Neue Partner registrieren
  - `--partner=simonAI` - Mit eigenem Namen
  - `--partner=new` / `--partner=nameless` - Generiert auto-ID (partner_HHMMSS)
- **NEU:** Between-Task Injektor erweitert um Partner-Check

### Geaendert

- **UPDATE:** hub/startup.py - Clock-In Logik, Partner-Awareness Sektion
- **UPDATE:** hub/shutdown.py - Clock-Out Logik
- **UPDATE:** skills/docs/docs/docs/help/startup.txt - Stempelkarten-System dokumentiert
- **UPDATE:** skills/docs/docs/docs/help/multi_llm.txt - Richtiger Start mit Stempelkarte
- **UPDATE:** SKILL.md - Multi-LLM Sektion mit Startup-Anleitung

---

## [1.1.70] - 2026-01-27

### Hinzugefuegt

- **NEU:** `bach task edit <id>` - Tasks nachtraeglich bearbeiten (Titel, Beschreibung, Kategorie)
  - Optionen: `--title/-t`, `--description/-d`, `--category/-c`
- **NEU:** `bach lesson edit <id>` - Lessons nachtraeglich bearbeiten
  - Optionen: `--title/-t`, `--solution/-s`, `--category/-c`, `--severity`
  - Validierung gegen erlaubte Kategorien und Severities
- **NEU:** `bach lesson deactivate <id>` - Lessons deaktivieren
  - Optionen: `--reason/-r` fuer Begruendung
  - Prueft ob existiert und ob bereits inaktiv
- **NEU:** `bach task edit <id> --assigned <name>` - Tasks zuweisen
  - Weist Task an Partner zu (claude, gemini, user)
  - Lesson #58: CLI-Varianten aus Fehlversuchen uebernehmen
- **NEU:** `bach llm` - Multi-LLM Protocol Handler (Protokoll V3)
  - `bach llm presence` - Anwesenheit signalisieren
  - `bach llm check` - Andere Agenten erkennen
  - `bach llm lock/unlock` - Dateisperren verwalten
  - `bach llm handshake` - Auto-Detection starten
  - `bach llm status` - Multi-LLM Status anzeigen
- **NEU:** hub/multi_llm_protocol.py - Protokoll-Implementation (545 Zeilen)
- **NEU:** skills/docs/docs/docs/help/multi_llm.txt - Protokoll-Dokumentation (192 Zeilen)
- **NEU:** Lesson #53 erweitert: CLI-First-Prinzip mit Regeln, Checkliste und Ausnahmen
- **NEU:** 4 neue Lessons (#54-57):
  - #54: Vor neuen Datenstrukturen Anschlussfaehigkeit pruefen
  - #55: Neue Aufgaben aus Analysen als Tasks erfassen
  - #56: Multi-LLM Task-Zuweisung und Progress-Status
  - #57: Grosse Aufgaben zerlegen und Fortschritt dokumentieren
- **NEU:** Multi-LLM Spielwiese: ../user/_spielwiese/multi_llm_test/

### Dokumentation

- **NEU:** `../docs/analyse/DATA_JSON_INTEGRATION_ANALYSE.md` - Bewertung aller 10 JSON-Dateien in data/
  - 1x DB-Integration empfohlen (skills_hierarchy.json)
  - 7x als JSON behalten (Configs, Cache, System)
- **NEU:** `../docs/analyse/STEUER_DB_INKONSISTENZEN.md` - Analyse ID-Feld Chaos und Template/Export/DB Benennungen
- **NEU:** `../user/steuer/studium_ausgaben_info.txt` - Erst- vs Zweitstudium Steuerregeln
- **NEU:** `../user/steuer/versicherungen_lohnt_sich_analyse.txt` - Wann lohnen sich Versicherungen steuerlich

### Gefixt

- **BUGFIX:** BUG-013 - BAT-Pfadfehler in ../user/steuer/2025/Werbungskosten (FINANZAMT.bat, SYNC.bat)
  - Falscher relativer Pfad korrigiert (3 -> 4 Level up)

### Geaendert

- **UPDATE:** skills/docs/docs/docs/help/tasks.txt - Dokumentation fuer task edit ergaenzt
- **UPDATE:** Steuer-Templates: "Nr" -> "PostenID"/"BelegNr" fuer Konsistenz mit Exports
- **AUDIT:** Lessons-Audit - 4 Lessons deaktiviert (#21 test, #29 recludOS veraltet, #30 Duplikat, #33 in #32 integriert)
- **TEST:** Multi-LLM Parallelarbeit (Task #529) - Getrennte Workspaces OK, Shared Files haben Race Conditions

---

## [1.1.69] - 2026-01-27

### Hinzugefuegt

- **NEU:** Skills-Board DB-Synchronisation (`sync_skills.py`) - Automatische Erfassung von Workflows und Skills aus DB und Filesystem.
- **NEU:** Memory Dev-Mode - Loesch-Optionen und DB-Struktur-Ansicht in der GUI.
- **NEU:** Financial Report Generator - PDF/JSON Export von Finanzdaten in der GUI.

### Geaendert

- **UPDATE:** Tasks Board: HTML5 Drag & Drop fuer Status-Updates und visuelles Feedback.
- **UPDATE:** Tasks Board: Voller Edit-Mode mit klassischer Eingabemaske fuer Tasks.
- **UPDATE:** Maintenance Seite: Konsolidiertes Layout, bessere Daemon-Status-Anzeige.
- **UPDATE:** Wiki & Help: Bessere Trennung von Content-Typen in der Sidebar.

---

## [1.1.68] - 2026-01-26

### Hinzugefuegt

- **AI_001 (Multi-Job Daemon):** session_daemon.py zu Multi-Job Scheduler erweitert (Task #472)
  - Unterstützt Liste von Jobs in `config.json`
  - Individuelle Intervalle und Profile pro Job
  - Tracking von `last_run` pro Job

- **OLLAMA_005 (Offline Fallback):** Automatische Umschaltung auf lokale AI bei Delegierung (Task #299)
  - `bach partner delegate --fallback-local` Flag
  - DNS-basierter Connectivity-Check (`_is_network_available`)
  - Automatischer Wechsel zu Ollama wenn Offline

- **MEM_001 (Kognitive Memory):** Relevanz-basiertes Memory-Retrieval (Task #473)
  - `bach mem search` nutzt jetzt Keyword-Overlap-Scoring statt Substring-Match
  - Sortierung nach Relevanz (Score)

- **AG_001 (Deep Expertise):** Spezialisierte Agenten via Prompt-Generator (Task #474)
  - Neues Template `templates/agents/specialist.txt`
  - CLI: `bach prompt session specialist --expertise="THEMA"`
  - Dynamische Injection von Fachwissen in den System-Prompt

- **AI_003/004 (Headless Sessions):** Verbesserte Autonomie (Task #457/458)
  - Strikte Zeitbudget-Anweisungen im Prompt-Generator
  - Erzwungener `bach --shutdown "REPORT"` Aufruf am Session-Ende

### Korrigiert

- **SYNC_003 (Bugfix):** SQL-Constraint Fehler behoben (Task #471)
  - Fehlende `type` und `category` Spalten im INSERT Statement ergänzt
  - Hash-Berechnung (`_compute_hash`) implementiert

---

### Hinzugefuegt

- **SYNC_003 (KOMPLETT):** sync.py Handler voll implementiert
  - `_sync_skills()` - Skills von Dateisystem in DB laden
  - `_sync_tools()` - Tools aus skills/tools/ scannen und DB aktualisieren
  - `_status()` - Zeigt geaenderte/neue/fehlende Eintraege
  - Hash-basierte Aenderungserkennung (SHA256, 16 chars)
  - Statistik-Ausgabe fuer alle Operationen
  - Task #435 erledigt

---

## [1.1.66] - 2026-01-25

### Hinzugefuegt

- **SYNC_003 (Grundgeruest):** sync.py Handler erstellt (130 Zeilen)
  - `bach --sync skills` - Skills synchronisieren (TODO)
  - `bach --sync tools` - Tools synchronisieren (TODO)
  - `bach --sync status` - Sync-Status anzeigen (TODO)
  - `--dry-run` und `--force` Optionen vorbereitet
  - Handler in bach.py Registry registriert

### Geaendert

- **ROADMAP.md:** SYNC_002 als ERLEDIGT markiert (Schema komplett)
- **ROADMAP.md:** SYNC_003 als IN PROGRESS markiert

---

## [1.1.65] - 2026-01-25

### Hinzugefuegt

- **SYNC_001:** DB-Schema erweitert (Phase 7 Start)
  - `skills.content` - Aktueller Datei-Inhalt
  - `skills.content_hash` - SHA256 fuer Aenderungserkennung
  - `tools.template_content` - Fuer Reset
  - `tools.content` - Aktueller Datei-Inhalt
  - `tools.content_hash` - SHA256 fuer Aenderungserkennung
  - 5 ALTER TABLE erfolgreich, Task #434 done

### Geaendert

- **ROADMAP.md:** SYNC_001 als ERLEDIGT markiert

---

## [1.1.64] - 2026-01-25

### Hinzugefuegt

- **INBOX_008:** GUI-Einstellungen komplett (Phase 10 FERTIG!)
  - inbox.html bereits vollstaendig implementiert
  - Ordner-Liste mit Add/Remove/Refresh
  - Sortier-Regeln Editor
  - Settings-Panel
  - Review-Queue Anzeige
  - Tasks 432 + 433 als done markiert

### Geaendert

- **ROADMAP.md:** Phase 10 (Dokumenten-Scanner) 100% komplett (8/8 Tasks)

---

## [1.1.63] - 2026-01-25

### Hinzugefuegt

- **INBOX_006:** OCR-Integration komplett (Phase 10)
  - `extract_text_from_file()` - Hauptfunktion fuer Textextraktion
  - `_ocr_image()` - pytesseract fuer Bilder (PNG, JPG, etc.)
  - `_ocr_pdf()` - pdf2image + pytesseract fuer PDFs
  - Content-Pattern-Matching jetzt aktiv in `_auto_sort()` und `process_scan()`
  - Deutsche + Englische Sprachunterstuetzung (deu+eng)
  - Performance-Optimierung: OCR nur bei Bedarf

- **inbox_watcher.py:** Version 0.6.0

### Geaendert

- **ROADMAP.md:** INBOX_006 als ERLEDIGT markiert (v2.0.26)

---

## [1.1.62] - 2026-01-25

### Hinzugefuegt

- **inbox_watcher.py:** Version 0.5.0 - Daemon-Integration (INBOX_003 komplett)
  - Neuer `--process` Modus fuer periodische Scans
  - Scannt und sortiert Dateien (nicht nur dry-run)
  - Standalone `_create_review_task_standalone()` fuer process_scan
  - Daemon-Job 'inbox-scan' registriert (ID 3, alle 30 Min)

### Geaendert

- **ROADMAP.md:** INBOX_003 als ERLEDIGT markiert

---

## [1.1.61] - 2026-01-25

### Hinzugefuegt

- **inbox_watcher.py:** Version 0.4.0
  - Dry-run Modus implementiert (`--dry-run`)
  - Scannt alle Watch-Ordner und zeigt was passieren wuerde
  - Statistiken: Dateien, sortiert, manuell
  - TODO: Daemon-Integration

---

## [1.1.60] - 2026-01-25

### Hinzugefuegt

- **INBOX_005:** Sortier-Regeln Engine implementiert (Phase 10)
  - `_auto_sort()` Methode mit Regex-Pattern-Matching
  - Regeln nach Prioritaet sortiert
  - Zielverzeichnis-Aufloesung mit {year} Platzhalter
  - Automatische Verzeichnis-Erstellung

- **INBOX_007:** Manuelle Review-Queue implementiert (Phase 10)
  - `_create_review_task()` erstellt BACH-Tasks fuer Dateien ohne Match
  - Subprocess-Aufruf von `bach task add`
  - Integration in Transfer-Zone Workflow

- **inbox_watcher.py:** Version 0.3.0
  - Sortier-Engine + Task-Integration komplett
  - TODO: dry-run Modus + Daemon-Integration

---

## [1.1.59] - 2026-01-25

### Hinzugefuegt

- **INBOX_001 + INBOX_002:** Dokumenten-Scanner/Inbox-System Grundlagen (Task Phase 10)
  - `../docs/CONCEPT_inbox_folders_format.md` - Format-Spezifikation fuer inbox_folders.txt
  - `data/inbox_folders.txt` - Template mit Watch-Ordner-Definition
  - `../docs/CONCEPT_inbox_config_schema.md` - JSON-Schema fuer inbox_config.json
  - `data/inbox_config.json` - Template-Konfiguration mit Sortier-Regeln
  - Vorbereitung fuer automatische Dokumenten-Sortierung (INBOX_003-008)

---

## [1.1.58] - 2026-01-25

### Hinzugefuegt

- **STEUER_005:** DATEV CSV-Export implementiert (Task 378)
  - `steuer export --format datev` fuer DATEV Buchungsstapel-Format
  - `steuer export --format csv` fuer einfaches Excel-CSV
  - SKR04 Konten-Mapping (6800=Arbeitsmittel, 6820=Gemischte)
  - CP1252 Encoding fuer DATEV-Kompatibilitaet
  - None-Handling fuer robuste Datenexporte
  - Export-Verzeichnis: `../user/steuer/{jahr}/export/`

---

## [1.1.57] - 2026-01-25

### Hinzugefuegt

- **PORT_006:** MarketService Klasse implementiert (Task 412)
  - `skills/_services/market/__init__.py` - MarketService Klasse erstellt
  - `skills/_services/market/config.py` - Konfiguration fuer Market-Service
  - Agent-Zugriff auf Market-Daten ermoeglicht
  - Roadmap Phase 5.2 PORT_006 erledigt

---

## [1.1.56] - 2026-01-25

### Hinzugefuegt

- **PORT_003b:** `skills/_services/household/schema_household.sql` erstellt
  - 8 Tabellen: products, scan_log, shopping_list, clients, medications, medication_entries, medication_log
  - 3 Views: v_household_low_stock, v_household_medication_status, v_household_client_plan
  - Kombiniert HausLagerist (Inventory) + MediPlaner (Health) in einem Schema
  - Tasks 410, 411 erledigt

- **PORT_004 (teilweise):** FinancialProof Streamlit-Migration in core/
  - `core/data_provider.py`: `import streamlit` entfernt
  - Neuer `ttl_cache()` Decorator als Ersatz fuer `@st.cache_data`
  - 5 Decorator-Stellen migriert (get_market_data, get_ticker_info, etc.)
  - Service-Layer (core/, analysis/, indicators/, jobs/) jetzt streamlit-frei
  - PORT_001 Migration kann fortgesetzt werden

- **GUI_002:** `gui/sync_service.py` erstellt - TXT-DB-Synchronisation
  - Parser fuer Beleg-TXT und Posten-TXT Dateien
  - Change Detection via MD5-Hash
  - Integration mit file_watcher.py via Callback
  - Export-Funktion DB -> TXT
  - Roadmap Phase 4.3 GUI_002 erledigt

### Gefixt

- **Task #379:** ATI Scanner Duplikaterkennung implementiert
  - `agents/ati/scanner/task_scanner.py` v1.2.1
  - Vor INSERT: Prueft ob task_text bereits fuer selbes tool_name existiert
  - Duplikate werden uebersprungen mit Log-Meldung
  - Verhindert mehrfaches Einfuegen gleicher Tasks

- **AGENT_002:** `skills/tools/production_agent.py` Output-Pfad korrigiert
  - Von `User/services_output/production/` auf `../user/production_studio/`
  - Konsistent mit AGENT_001 Ordnerstruktur

---

## [1.1.55] - 2026-01-25

### Gefixt

- **BUG-011:** `doc_update_checker.py` auf dateibasierte Pruefung umgestellt
  - `_get_all_docs()` verwendet jetzt glob statt nicht-existente DB-Tabellen
  - `update_timestamps()` als no-op markiert (Alters-Check direkt per mtime)
  - `bach --maintain docs` funktioniert wieder (65 Dokumente gefunden)

- **BUG-008:** Task-Titel Sanitization in `hub/handlers/task.py`
  - Neue Methode `_sanitize_title()` entfernt unbalancierte Anfuehrungszeichen
  - Normalisiert mehrfache Leerzeichen
  - Verhindert defekte Titel wie `"JSON_001` in der DB

---

## [1.1.53] - 2026-01-24

### Hinzugefuegt

- **TOKEN_001:** Auto-Shutdown Warnung bei 95%+ Token-Verbrauch
  - `skills/tools/token_monitor.py` neue Funktion `check_emergency_shutdown()`
  - `hub/handlers/startup.py` ruft Emergency-Check bei Startup auf
  - Visuelle Notfall-Box bei kritischem Token-Budget
  - Roadmap Phase 4.2 als erledigt markiert

### Geaendert

- **DEPRECATE_002:** `hub/hub.py` nach `hub/_archive/DEPRECATED_hub.py` archiviert
  - Keine externen Referenzen mehr gefunden
  - Task 316 erledigt

---

## [1.1.52] - 2026-01-24

### Geaendert

- **JSON_001-003 Migration:** Partner-System auf reine DB-Nutzung umgestellt
  - `hub/handlers/partner.py` handle() liest jetzt aus DB statt JSON
  - `skills/tools/maintenance/registry_watcher.py` partner_registry.json aus EXPECTED_JSON_FILES entfernt
  - `data/partners/partner_registry.json` nach `_archive/deprecated/` verschoben
  - Fallback auf JSON nur wenn DB leer (Hybrid-Schutz)

---


---

*Aeltere Versionen (1.0.0 - 1.1.49): Siehe _archive/CHANGELOG_archive_20260129.md*
