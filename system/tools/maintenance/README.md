# BACH Maintenance Tools

Interne Werkzeuge für den Doku-Wartungsdienst (`bach scheduler maintenance`), Ressourcen-/Watchdog-Schutz, Registry-/Skill-Pflege sowie Dokumentations- und Task-Hygiene.

> **Forensik & Lückenabgleich (Task #4505, PB-17):** Siehe [`MAINTENANCE_DOC_GAP_ANALYSIS.md`](MAINTENANCE_DOC_GAP_ANALYSIS.md).

## Produktiver Wartungsdienst (`bach scheduler maintenance`)

- **Service-Einstiegspunkt:** `scheduler_maintenance.py` (ohne `argparse`; übergibt `sys.argv[1:]` an `SchedulerHandler.handle("maintenance", ...)` in `system/hub/scheduler.py:101-103` → `system/hub/_services/docs/maintenance_cli.py`)
- **Laufzeit- & Statusvertrag:** `system/hub/_services/docs/maintenance_runtime.py` (`STATUS_SCHEMA = "bach.maintenance-status.v1"`, `CONFIG_SCHEMA = "bach.maintenance-config.v1"`, `service = "bach-docs-maintenance"`, `provider = "ellmos-scheduler"`, `JOB_ID = "bach.docs.delta"`, 4 `ROUTINES`, 5 `PACKAGES`)
- **CLI-Aktionen:** `status`, `plan`, `launch-plan`, `configure`, `tick`, `serve`, `provider-neutral`
- **Hilfeseite:** `system/docs/help/tools/maintenance.txt` (`bach help tools/maintenance`)

## Enthaltene Dateien (`23` Python-Skripte + `1` Shell-Skript)

### Service, Ressourcen & Watchdog-Guards
| Tool | Zweck |
|------|-------|
| `scheduler_maintenance.py` | Portabler Service-Einstiegspunkt für `bach scheduler maintenance serve` / CLI-Forwarding |
| `resource_host.py` | Expliziter Single-Authority-Ressourcen-Host mit geprüfter privater Konfiguration |
| `memory_pressure_unload_guard.py` | Koordiniert Watchdog-Ollama-Unload mit BACHs Host-Inferenz-Lock |
| `watchdog_unload_patch.py` | Erzeugt geprüften Watchdog-Unload-Patch ohne automatische Installation |

### Dokumentation, Pfade & Strukturpflege
| Tool | Zweck |
|------|-------|
| `doc_path_updater.py` | Dokumentations-Pfade aktualisieren (`.md`/`.txt`) |
| `header_migrate.py` | Datei-Header migrieren |
| `migrate_restructure.py` | Struktur-Migrationshilfen |
| `path_healer.py` | Historischer Pfadheiler (`bach_paths.py` ersetzt Laufzeit-Heilung) |
| `standard_fixer.py` | Standard-Fixes für Dateikonventionen |
| `translate_tools_en.py` | Englische Tool-Hilfe-Übersetzungen |
| `ordner_flattening_komplett.sh` | Shell-Skript zur Ordner-Abflachung |

### Skills, Registry & Tool-Erkennung
| Tool | Zweck |
|------|-------|
| `generate_skills_report.py` | Skills-Report generieren |
| `register_skills.py` | Skills in `bach.db` registrieren |
| `registry_watcher.py` | Registry-Konsistenz überwachen |
| `skill_health_monitor.py` | Skill-Gesundheit prüfen |
| `sync_registry.py` | Registry synchronisieren |
| `sync_skills.py` | Skills synchronisieren |
| `sync_utils.py` | Sync-Hilfsfunktionen |
| `tool_discovery.py` | Tools automatisch entdecken |
| `tool_registry_boot.py` | Tool-Registry beim Boot |
| `tool_scanner.py` | System nach CLI-Tools scannen |

### Tasks & Boot-Checks
| Tool | Zweck |
|------|-------|
| `archive_done_tasks.py` | Erledigte Tasks archivieren |
| `create_boot_checks.py` | `boot_checks`-Tabelle erstellen |
| `task_statistics.py` | Task-Statistiken auswerten |

## Legacy-Hinweis (`MaintainHandler`)

`system/hub/maintain.py` (`MaintainHandler`) ist mit `@deprecated_legacy_bach("system-gap-master")` markiert. Gültige Operationen laut `MaintainHandler.get_operations()`: `docs`, `duplicates`, `generate`, `export`, `health`, `pattern`, `scan`, `clean`, `json`, `heal`, `docs-paths`, `registry`, `skills`, `sync`, `headers`, `skill-help`, `workflows`, `nul`, `list`.
