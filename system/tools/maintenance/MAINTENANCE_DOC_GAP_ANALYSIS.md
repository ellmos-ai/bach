# Maintenance-Hilfe & Statusvertrag — Quellenbelegte Forensik (Task #4505, OCEAN PB-17)

**Stand:** 2026-12-02 · **Basis:** `origin/main` (`619a5af9`) · **Scope:** Abgleich zwischen `system/docs/help/tools/maintenance.txt`, `system/tools/maintenance/README.md`, den übrigen Hilfeverweisen und dem produktiven Code in `system/hub/_services/docs/maintenance_runtime.py`, `maintenance_cli.py`, `maintenance_dispatch.py`, `maintenance_recurring.py`, `maintenance_failure.py`, `system/tools/maintenance/scheduler_maintenance.py` sowie `system/hub/maintain.py` und `system/hub/scheduler.py`.

---

## 1. Behobene Lücken im Scope von Task #4505

| Bereich | Vorheriger Ist-Zustand (veraltet / falsch) | Verifizierter Code-Vertrag | Umsetzung in diesem Commit |
|---|---|---|---|
| `system/docs/help/tools/maintenance.txt` (+ `_en`, `_es`, `_ja`, `_ru`, `_zh`) | Listete nur `5` Skripte, nicht existierendes `bach --tools maintenance ...`, nicht existierende `bach maintain services\|tasks` und hatte `0` Infos zum produktiven `docs-maintenance`-Dienst. Sprachfehler (`header_merge` in `_ja`, übersetzte Python-Namen in `_ru`/`_es`/`_ja`/`_zh`). | `scheduler_maintenance.py` + `maintenance_cli.py` + `maintenance_runtime.py` (Schemas, Aktionen, Optionen, `STATES`, `TASK_STATES`, `PACKAGES`, `ROUTINES`, Limits). | Alle `6` Sprachfassungen 1:1 auf den echten Vertrag und `23` Python-Skripte aktualisiert; technische Identifier sprachinvariant gehalten. |
| `system/docs/help/tools/_index.txt` | `0` Treffer für `maintenance`, Zähler stand auf `67`. | `docs/help/tools/maintenance.txt` existiert regulär im Verzeichnis. | Eintrag `maintenance` ergänzt und Zähler auf `68` aktualisiert. |
| `system/tools/maintenance/README.md` | Listete nur `11` von `23` Python-Skripten (`scheduler_maintenance.py`, `resource_host.py`, Watchdog-Guards fehlten) und dokumentierte nur `bach --maintain scan|list`. | `23` `.py`-Skripte + `1` `.sh`-Skript im Verzeichnis; produktiver Einstieg über `bach scheduler maintenance`. | Vollständiges Inventar nach Kategorien, `bach scheduler maintenance`-Vertrag und Legacy-Abgrenzung zu `MaintainHandler` ergänzt. |

---

## 2. Verifizierter Code-Vertrag (Quellenbelege)

### 2.1 CLI-Einstieg & Optionen (`system/hub/scheduler.py`, `maintenance_cli.py`, `scheduler_maintenance.py`)
- **Handler-Routing:** `SchedulerHandler.get_operations()` (`system/hub/scheduler.py:89`) und `SchedulerHandler.handle()` (`system/hub/scheduler.py:101-103`) delegieren `maintenance` an `hub._services.docs.maintenance_cli.handle`.
- **Service-Wrapper:** `system/tools/maintenance/scheduler_maintenance.py` hat keinen eigenen `argparse`-Parser, sondern leitet `sys.argv[1:]` an `SchedulerHandler().handle("maintenance", ...)` weiter (`_serve_target()` prüft bei `serve` strikt `BACH_DB` sowie `--runtime-dir` und `--config` ohne `=`-Syntax, Z. 28-63).
- **Parser & Aktionen (`maintenance_cli.py:26-47`):** `argparse.ArgumentParser(add_help=False)` (kein `--help`), positionales `action` (`nargs="?"`, Default `"status"`, gültig: `status`, `plan`, `launch-plan`, `configure`, `tick`, `serve`, `provider-neutral`). Parse-Fehler liefern `(False, "Ungültige Wartungsoptionen")`.
- **Flags (`maintenance_cli.py:33-43`):** `--json`, `--config`, `--runtime-dir`, `--lock-tools-root`, `--protected-root` (wiederholbar), `--interval-seconds` (Default `300`), `--poll-seconds` (Default `60`), `--assigned-slot`, `--required-model`, `--wait-seconds`, `--enable`.
- **Schutzregeln (`maintenance_cli.py:55-62, 90-149, 151-170, 221-224`):** `configure`, `tick`, `serve`, `launch-plan` und `provider-neutral` erzwingen die kanonische Runtime unter `<user_db.parent>/maintenance` (`~/.bach/maintenance/`); `configure` verlangt `--lock-tools-root` (oder `BACH_LOCK_TOOLS_ROOT`) und `--protected-root` und überschreibt keine bestehende `config.json` (exklusives `open("x")`); Defaults: `min_available_mib = 512`, `max_state_db_bytes = 67108864`. Fehler beim Laufzeitstart liefern `(False, "Wartungsbetrieb nicht bestätigt; Konfiguration, Ownership und Provider prüfen")`.

### 2.2 Status-, Config- & Fehlervertrag (`maintenance_runtime.py`, `maintenance_dispatch.py`, `maintenance_recurring.py`, `maintenance_failure.py`)
- **Schemas:** `CONFIG_SCHEMA = "bach.maintenance-config.v1"` (`maintenance_runtime.py:32`), `BINDING_REQUEST_SCHEMA = "bach.maintenance-worker-binding-request.v1"` (`Z. 33`), `BINDING_ACK_SCHEMA = "bach.maintenance-worker-binding-ack.v1"` (`Z. 34`), `STATUS_SCHEMA = "bach.maintenance-status.v1"` (`Z. 35`), `FAILURE_SCHEMA = "bach.maintenance-failure.v1"` (`maintenance_failure.py:13`), `STATE_SCHEMA = "bach.docs-maintenance.v1"` (`maintenance_dispatch.py:16`).
- **Identität & Takte:** `service = "bach-docs-maintenance"` (`maintenance_runtime.py:571`), `provider = "ellmos-scheduler"` (`Z. 584`), `JOB_ID = "bach.docs.delta"` (`Z. 36`), `HEARTBEAT_INTERVAL_SECONDS = 15` (`Z. 37`), `LOCK_SCAN_BUDGET_SECONDS = 20` (`Z. 77`), `LOCK_WAIT_BUDGET_SECONDS = 1800` (`Z. 78`), `poll_seconds` gültig in `5..300` (`Z. 577`), Frischefenster `0 <= age <= 2 * poll_seconds + 30` (`Z. 632`).
- **Zustände:** `STATES` (`7` Werte, `Z. 39-40`): `running`, `busy`, `backoff`, `storage_budget`, `storage_reserve`, `stopped`, `waiting_for_lock`. `TASK_STATES` (`9` Werte, `Z. 41-51`): `pending`, `open`, `in_progress`, `review`, `done`, `completed`, `cancelled`, `blocked`, `archived`.
- **Pakete & Routinen:** `PACKAGES` (`5` Keys, `maintenance_dispatch.py:20-34`): `workers`, `scheduler`, `memory`, `governance`, `gui` (plus optional `"root"` in `documentation.packages`, `maintenance_runtime.py:694`). `ROUTINES` (`4` Werte, `maintenance_recurring.py:12`): `help_forensic`, `roadmap_review`, `doc_freshness`, `docs_changelog_review`.
- **Public-Projektion & Limits (`maintenance_runtime.py:527-537, 635-728`):** `status.json <= 65536` Bytes (`read` `65537`), `runs <= 10` (`Z. 657`), `documentation.packages <= 6` & `documentation.routines <= 6` (`Z. 691`), `jobs <= 5` (`Z. 708`), `semantic_review_completed` wird hart auf `False` gesetzt (`Z. 655`), optional `last_failure` (`Z. 726-727`), bei Fehler Fail-Closed `empty_status("maintenance_receipt_unverified")` (`Z. 730`).

---

## 3. Weitere verifizierte Doku-Abweichungen (außerhalb dieses engen Hilfedatei-Fixes, als Folgereferenz)

1. **`system/docs/help/scheduler.txt` (+ 5 Übersetzungen):** Dokumentiert `bach scheduler maintenance` bisher noch nicht.
2. **`system/docs/help/cli.txt:90` / `system/docs/help/cli_en.txt:89`:** Beschreibt `maintain` unzutreffend als `(db optimize, logs clean)`; `MaintainHandler.get_operations()` (`system/hub/maintain.py:49-70`) hat stattdessen `19` Operations-Keys (`docs`, `duplicates`, `generate`, `export`, `health`, `pattern`, `scan`, `clean`, `json`, `heal`, `docs-paths`, `registry`, `skills`, `sync`, `headers`, `skill-help`, `workflows`, `nul`, `list`) und ist `@deprecated_legacy_bach("system-gap-master")` (`system/hub/maintain.py:31`).
3. **`system/docs/help/ati.txt:168` (`+ _en/_es/_ja/_ru/_zh`):** Verweist auf `bach --help maintain` (ohne Ziel-Syntax bzw. veraltete Pfadheilungs-Beschreibung).
4. **`system/docs/help/bach_paths.txt:140` (`+ _en/_es/_ja/_ru/_zh`):** Nutzt `bach --maintain docs-paths` (existiert als Operation `docs-paths` im deprecated `MaintainHandler`, nicht in `maintenance_cli.py`).
5. **`system/docs/README.md:225` & `system/FEATURES.md:231`:** Führen `maintain` (`bach help maintain` / `MaintenanceHandler`) ohne Hinweis auf den produktiven `bach scheduler maintenance`-Dienst und die Deprecation von `MaintainHandler`.
6. *(Hinweis zum Vorlauf-Befund)* `system/docs/help/identity_en.txt:64` verweist auf `docs/help/maintain.txt` — diese Datei existiert tatsächlich im Repository (inkl. `_en/_es/_ja/_ru/_zh`, Stand `2026-10-05`), veraltet ist dort lediglich der inhaltliche Stand gegenüber `scheduler maintenance`.
