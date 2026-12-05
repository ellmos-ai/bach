# MAC-ZWISCHENDEPLOY UND DEPLOY-GATE

Verbindliche Betriebsdefinition für (a) **regelmäßige, sichere Mac-Zwischendeploys** und (b) das **Deploy-Gate**, das vor jedem Deploy/Release verpflichtend ist. Historischer Erstellungsbezug: Worktree `task-3752` (BACH/Ocean #3752); Abgleich auf den real gemessenen Release-/Pin-Mechanismus (`D-20261107-004`, GUI-Kit `0.2.40` mit `51` HTML-Seiten).

## 0. Ausgangslage & Einordnung

- Die Pins in `system/gui/gui-consumer.v1.json` und `system/gui/kit_manifest.json` bestimmen den erwarteten GUI-Stand über Version, Quell-Commit, ZIP-Archivname und SHA-256. Die erwartete Seitenzahl steht in `kit_manifest.json` unter `expected_page_count`. Die Installation und die Bindung an den LaunchAgent werden nach der Aktivierung geprüft.
- Die operative Deploy-/Rollback-Grenze ist technisch über `system/tools/deploy_rollback_preflight.py`, `system/hub/_services/gui_contract_service.py` (`resolve_gui_distribution`, `get_pinned_kit_manifest`, `verify_installed_dist`) sowie das Live-Endpoint-Paar `GET /api/gui/kit-manifest` und `GET /api/gui/capabilities` verankert.

## 1. Mechanismus A: Regelmäßige, sichere Mac-Zwischendeploys

### 1.1 Pin-Tripel je Zwischendeploy
- Pro Release/Zwischendeploy wird ein verbindliches Pin-Tripel (**Quell-Commit + Release-ZIP + `release_archive_sha256`**) synchron in `system/gui/gui-consumer.v1.json`, `system/gui/kit_manifest.json` und `system/tests/test_gui_release_integrity.py` geführt (geprüft durch `verify_pin_parity()` in `system/tools/deploy_rollback_preflight.py`).

### 1.2 Versionsgebundene, unveränderliche Dist-Verzeichnisse
- Das entpackte Dist-Kit (`dist/` + `dist-manifest.json` nach Schema `ellmos-system-gui.dist.v1`) wird in ein **unveränderliches, versionsgebundenes Verzeichnis** ausgelegt: `shared-release-<version>-<sha12>/dist` (kein `~/services/bach-dist/`, kein Inplace-Überschreiben bestehender Stände).
- Der aktive Bestand wird ausschließlich durch Umstellen der Umgebungsvariable `ELLMOS_SYSTEM_GUI_DIST` im zuständigen LaunchAgent auf das neue unveränderliche Release-Verzeichnis aktiviert (`resolve_gui_distribution()` bevorzugt diesen expliziten Pfad vor dem Legacy-Fallback `system/gui/web/dist`).

### 1.3 LaunchAgent-Auslieferung (`com.bach.gui-server`)
- Die Auslieferung auf dem Mac Studio erfolgt ausschließlich über `~/Library/LaunchAgents/com.bach.gui-server.plist` (`ELLMOS_SYSTEM_GUI_DIST=.../shared-release-<version>-<sha12>/dist`, danach `plutil -lint` und gezieltes `launchctl kickstart`/`bootstrap` nur für `com.bach.gui-server`).
- **Harte Schutzgrenze:** `com.bach.telegram-bot`, `buddha_always_on` und `ollama` werden im GUI-Zwischendeploy **nicht** neu gestartet.

### 1.4 Rollback-Satz (ohne TaskDB-/Nutzerdaten-Berührung)
- Vor jedem Mac-Rollout wird unter `~/compute/rollback-<YYYYMMDD>/` ein vollständiger Rollback-Satz gesichert: **vorheriger `bach`-HEAD, Kopie von `com.bach.gui-server.plist`, bisheriger `ELLMOS_SYSTEM_GUI_DIST`-Pfad/Release**.
- Gemäß `RESTORABLE_PATHS_ALLOWLIST` in `system/tools/deploy_rollback_preflight.py` bleiben `~/.bach/bach.db`, `data/`, `user/`, `secrets/`, `.env` und `task_history` strikt vom Rollback ausgeschlossen. Rollback bedeutet lediglich Zurückschalten von `ELLMOS_SYSTEM_GUI_DIST` auf die vorherige unveränderliche Release-Dist und Neustart nur von `com.bach.gui-server`.

### 1.5 Periodische Gate-Prüfung vor Auslieferung
- Vor jeder Aktualisierung prüft `deploy_rollback_preflight.py` die Pin-Parität und die zur Aktivierung vorgesehene Distribution. Verwende den strengen Vorabcheck aus Abschnitt 2.1 vor der Umstellung des LaunchAgents.

## 2. Mechanismus B: Deploy-Gate (Pflicht vor jedem Deploy/Release)

### 2.1 Dist-Manifest-Check (technisch)
1. Prüfe den Archivnamen und die ZIP-Prüfsumme gegen `release_archive` und `release_archive_sha256` im BACH-Pin. Führe für das entpackte Zielverzeichnis aus dem BACH-Checkout den Vorabcheck aus. Ersetze den Platzhalter durch den absoluten Pfad zum vorgesehenen `dist`-Verzeichnis.

   ```bash
   python system/tools/deploy_rollback_preflight.py \
     --require-clean-git --require-gui-dist \
     --gui-dist "/absoluter/pfad/zur/gui-distribution/dist" --json
   ```

   Erwartet werden Exitcode 0, `preflight_ok: true` und `installed_dist.verified: true`. Der Check gleicht die vollständige Dateiliste mit der in BACH gepinnten Liste ab und prüft anschließend alle Dateihashes. `gui_dist=source_only` belegt lediglich die Quellprüfung.
2. Prüfe nach dem Start des LaunchAgents `GET /api/health`, `GET /api/gui/kit-manifest` und `GET /api/gui/capabilities`. Erwartet werden ein gesunder Dienst, `installed_dist.verified: true` im Kit-Manifest und `kit.verified: true` sowie `kit.installed_files_verified: true` in den Capabilities. `kit.revision` muss dem gepinnten Quell-Commit entsprechen. `kit.dist_page_count` muss dem `expected_page_count` in `kit_manifest.json` entsprechen.
3. Brich bei einer Abweichung im Vorabcheck vor der Aktivierung ab. Schalte bei einer Abweichung in der Live-Prüfung nach der Aktivierung auf die gesicherte Distribution zurück.

### 2.2 Unabhängige Freigabe (prozessual)
- Laut `docs/operations/RELEASE-AUDIT-2026-10-07.md` Z. 27–32 prüfen PR-Review, Integration und GitHub-Checks den **tatsächlich gepushten Commit**; **lokale Tests ersetzen die unabhängige Freigabe nicht**.
- **Kein öffentliches Release-Tag/Upload (`gh release create`) ohne bestandene Gates und explizite Nutzerfreigabe.**

### 2.3 Sicherheits-Gates
- `BACH-SEC-DEPS-01`: Dependabot-/Abhängigkeits-Checks vor öffentlicher Freigabe prüfen.
- `BACH-SEC-ROTATE-01`: Token-/Credential-Rotation und Geheimnis-Scan einhalten.

### 2.4 Gate-Checkliste (operativ)
Die Punkte 1 bis 3 und 5 bis 7 müssen vor der Aktivierung erfüllt sein. Bestätige den Zwischendeploy danach mit Punkt 4.
1. Pin-Tripel (`source_commit`, `release_archive`, `release_archive_sha256`) konsistent in `gui-consumer.v1.json` und `kit_manifest.json` fixiert (1.1).
2. Zielverzeichnis unveränderlich als `shared-release-<version>-<sha12>/dist` entpackt; kein Überschreiben alter Releases (1.2).
3. Archivprüfsumme, sauberer Checkout, gepinnte Dateiliste und alle SHA-256-Prüfungen im strengen Vorabcheck bestätigt (2.1.1).
4. Live-Prüfung bestätigt Dienst, Quell-Commit, Dateiverifikation und die im Pin erwartete Seitenzahl. Bei einer Abweichung erfolgt das Rollback (2.1.2 / 2.1.3).
5. Unabhängige Zweitreview-Freigabe des gepushten Commits + grüne GitHub-Checks vorliegend (2.2).
6. `BACH-SEC-DEPS-01` und `BACH-SEC-ROTATE-01` beachtet (2.3).
7. Rollback-Satz unter `~/compute/rollback-<YYYYMMDD>/` ohne Berührung von `bach.db`/Nutzerdaten gesichert (1.4).

## 3. Code- und Prüfbelege (Ist-Stand)

- `system/hub/_services/gui_contract_service.py`: `resolve_gui_distribution()`, `get_pinned_kit_manifest()`, `verify_installed_dist()` (Vollhash-Prüfung, Symlink-/Traversal-Verbot).
- `system/tools/deploy_rollback_preflight.py`: `verify_pin_parity()`, `validate_rollback_paths()` (schützt `bach.db`, `data/`, `user/`, `secrets/`).
- `system/tools/deploy/deploy.sh`: Code-Deploy auf dem Dienst-Host. Pro Phase entstehen Snapshot, Datenbanksicherung und `deploy_rollback.sh`, bevor sich etwas ändert. Danach folgen Fast-Forward, Bereitstellung des Quellklons für neue Task-Worktrees, Neustart der LaunchAgents und der Wiederstart genau der vorher laufenden Worker. Das Skript bricht ab, solange ein Worker an einer Aufgabe arbeitet (`workers_ctl.py busy`: `active_task_id`, aktive Modellanfrage oder gehaltene Lease, auch von einer toten Generation) oder ein Scheduler-Lauf aktiv ist. `system/tools/deploy/gui_dist_switch.sh` stellt den GUI-LaunchAgent nach 1.3 um und schreibt vorher `gui_dist_rollback.sh`. Tests: `system/tests/test_deploy_workers_ctl.py`.
- `system/tests/test_gui_release_integrity.py` und `system/tests/test_deploy_rollback_preflight_3717.py` prüfen Pin-Parität, Manifest-Abgleich und Rollback-Grenzen.
- Historischer Worker-Vorlauf (`task-3752`, `2026-11-10`): `python -m pytest -q system/tests/test_explorer_provider_wiring.py` (31 passed, `bd250b1a`-Inventarbeleg).

## 4. Geltung

Diese Datei dokumentiert den verbindlichen Mechanismus für sichere Mac-Zwischendeploys von `ellmos-system-gui` / BACH und das vorgeschaltete Deploy-Gate. Öffentliche Releases/Tags bleiben bis zum Bestehen aller öffentlichen Release-Gates (`RELEASE-AUDIT-2026-10-07.md`) separat gesperrt.
