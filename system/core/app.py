# -*- coding: utf-8 -*-
"""
Copyright (c) 2026 BACH Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

"""
App Container - Lightweight DI fuer BACH
=========================================
Kein Startup noetig - sofort einsatzbereit fuer CLI und Library.
Nutzt hub/bach_paths.py fuer Pfade (Single Source of Truth).
"""

import inspect
import json
import os
import sys
from pathlib import Path
from typing import Optional

from .db import NO_AUTO_MIGRATE_ENV, Database
from .hooks import hooks
from .instance_registry import InstanceRegistry
from .instance_messaging import InstanceMessaging
from .registry import HandlerRegistry
from .aliases import COMMAND_ALIASES


class App:
    """Zentraler Container fuer BACH - CLI und Library."""

    def __init__(self, base_path: Path = None):
        """Initialisiert App mit Pfaden und Lazy-DB.

        Args:
            base_path: system/ Verzeichnis. Falls None, wird automatisch ermittelt.
        """
        if base_path is None:
            # Automatisch: Diese Datei liegt in system/core/app.py
            base_path = Path(__file__).parent.parent

        self.base_path = base_path
        self._db: Optional[Database] = None
        self._registry: Optional[HandlerRegistry] = None
        self._instance_registry: Optional[InstanceRegistry] = None
        self._messaging: Optional[InstanceMessaging] = None
        self._paths_loaded = False
        self.hooks = hooks  # Globale Hook-Registry

        # sys.path sicherstellen fuer Handler-Imports
        if str(base_path) not in sys.path:
            sys.path.insert(0, str(base_path))

    def _ensure_agent_blueprint_bootstrap(self) -> None:
        """Retry default blueprint setup when a prior startup stopped midway."""
        from hub._services.blueprint_service import seed_default_blueprints

        with self._db.connect() as conn:
            existing = conn.execute(
                "SELECT type FROM sqlite_master WHERE name = 'agent_blueprints'"
            ).fetchone()
            if existing is not None and existing[0] != "table":
                raise RuntimeError("agent_blueprints has an unknown legacy layout")
            if existing is None or conn.execute(
                "SELECT 1 FROM agent_blueprints LIMIT 1"
            ).fetchone() is None:
                # The seed owner is idempotent and only runs for a missing or
                # empty table, so existing user blueprints remain untouched.
                seed_default_blueprints(conn)

    @property
    def db(self) -> Database:
        """Lazy-Initialisierte Datenbank."""
        if self._db is None:
            from hub.bach_paths import BACH_DB
            # Kanonischer Schema-Ort ist data/schema/ (schema.sql + migrations/).
            # Der fruehere Pfad base_path/db hatte kein schema.sql mehr, wodurch
            # init_schema UND run_migrations seit Maerz nie liefen (T-20260901-620606145).
            schema_dir = self.base_path / "data" / "schema"
            self._db = Database(BACH_DB, schema_dir)
            if schema_dir.exists() and (schema_dir / "schema.sql").exists():
                # Vollschema nur fuer frische DBs — schema.sql ist nicht
                # idempotent (CREATE ohne IF NOT EXISTS) und wuerde auf
                # Bestands-DBs abbrechen. Bestands-DBs bekommen nur Migrationen.
                if self._db.is_empty():
                    # Frische DB: schema.sql ist der Endstand — historische
                    # Migrationen nur buchen ("fake initial"), nie ausfuehren.
                    self._db.init_schema()
                    self._db.baseline_migrations()
                    # Daten-Seeds (z. B. context_triggers) traegt schema.sql
                    # nicht; baseline bucht sie nur (T-20260926-244294919).
                    self._db.apply_seed_migrations()
                    # The baseline intentionally records historical Python
                    # migrations without running them. Agent-blueprint reads
                    # are read-only, so provision their canonical schema and
                    # built-in targets as part of this fresh-DB bootstrap.
                    self._ensure_agent_blueprint_bootstrap()
                else:
                    # Bestands-DB: NIE automatisch einen Alt-Rueckstand scharf
                    # schalten (Review PR #10 Befund 1; Produktiv-Vorfall
                    # 2026-09-01). Nur regulaer neue Migrationen laufen selbst.
                    backlog = self._db.migration_backlog()
                    if backlog:
                        print(
                            f"[WARNUNG] {len(backlog)} nicht gebuchte aeltere "
                            f"Migration(en) (Bestands-DB ohne Baseline) — es "
                            f"wird NICHTS automatisch migriert. Rueckstand "
                            f"pruefen und buchen: bach update migrations "
                            f"baseline [--through NNN]. Betroffen u. a.: "
                            + ", ".join(backlog[:5]),
                            file=sys.stderr,
                        )
                    elif os.environ.get(NO_AUTO_MIGRATE_ENV, "").strip() in ("1", "true", "yes", "on"):
                        pass  # read-only-Befehl: nur listen, nie migrieren
                    else:
                        applied, error = self._db.run_migrations()
                        if error:
                            print(f"[WARNUNG] Migrationslauf unvollstaendig: {error}", file=sys.stderr)
                        else:
                            # A first-install seed may have failed after the
                            # baseline already booked migration 056. Retry its
                            # canonical setup on a clean normal startup.
                            self._ensure_agent_blueprint_bootstrap()
        return self._db

    @property
    def registry(self) -> HandlerRegistry:
        """Lazy-Initialisierte Handler-Registry."""
        if self._registry is None:
            self._registry = HandlerRegistry()
            hub_dir = self.base_path / "hub"
            self._registry.discover(hub_dir, aliases=COMMAND_ALIASES)
        return self._registry

    @property
    def paths(self):
        """Zugriff auf bach_paths Modul."""
        if not self._paths_loaded:
            self._paths_loaded = True

        import hub.bach_paths as bp
        return bp

    @property
    def data_dir(self) -> Path:
        """Pfad zum data/ Verzeichnis."""
        return self.base_path / "data"

    @property
    def instance_registry(self) -> InstanceRegistry:
        """Lazy-Initialisierte Instance-Registry."""
        if self._instance_registry is None:
            self._instance_registry = InstanceRegistry(self.data_dir)
        return self._instance_registry

    @property
    def messaging(self) -> InstanceMessaging:
        """Lazy-Initialisiertes Inter-Instanz-Messaging."""
        if self._messaging is None:
            self._messaging = InstanceMessaging(
                self.data_dir, self.instance_registry.instance_id
            )
        return self._messaging

    def enable_messaging(self, source: str = "cli") -> str:
        """Aktiviert Inter-Instanz-Messaging komplett.

        Registriert diese Instanz, verbindet Messaging mit Hooks.
        Altteil (BACH #4147): kein Aufrufer, nicht neu verdrahten (DEPRICATED.md).

        Args:
            source: Quelle dieser Instanz ("cli", "telegram", "claude", "gui")

        Returns:
            Instance-ID dieser Instanz
        """
        # Registry konfigurieren
        self.instance_registry.source = source
        self.instance_registry.register()

        # Stale Instanzen aufraumen
        self.instance_registry.cleanup_stale()

        # Messaging mit Hooks verbinden
        self.hooks.connect_messaging(self.messaging, self.instance_registry)

        return self.instance_registry.instance_id

    def disable_messaging(self):
        """Deaktiviert Inter-Instanz-Messaging.

        Deregistriert diese Instanz und trennt Messaging von Hooks.
        Sollte beim Shutdown aufgerufen werden.
        """
        self.hooks.disconnect_messaging()

        if self._instance_registry is not None:
            self._instance_registry.deregister()

    def reload_registry(self) -> int:
        """Hot-Reload der Handler-Registry.

        Cleared alle Handler und entdeckt neu.
        Ermoeglicht das Hinzufuegen neuer Handler ohne Neustart.

        Returns:
            Anzahl gefundener Handler
        """
        hub_dir = self.base_path / "hub"
        if self._registry is None:
            self._registry = HandlerRegistry()
        return self._registry.reload(hub_dir, aliases=COMMAND_ALIASES)

    def get_handler(self, name: str):
        """Holt Handler-Instanz (Legacy oder New-Style).

        Args:
            name: Handler-Name (z.B. "task", "memory", "mem")

        Returns:
            Handler-Instanz oder None
        """
        return self.registry.get(name, base_path=self.base_path, app=self)

    def execute(self, command: str, operation: str = "", args: list = None) -> tuple:
        """Fuehrt Handler-Befehl aus.

        Args:
            command: Handler-Name (z.B. "task")
            operation: Operation (z.B. "list")
            args: Zusaetzliche Argumente

        Returns:
            (success, message) Tuple
        """
        handler = self.get_handler(command)
        if not handler:
            return (False, f"Unbekannter Befehl: {command}")

        # Hook: before_command
        self.hooks.emit('before_command', {
            'handler': command, 'operation': operation, 'args': args or []
        })

        try:
            arg_list = args or []
            dry_run = "--dry-run" in arg_list or "-n" in arg_list
            handle = handler.handle
            try:
                accepts_dry_run = "dry_run" in inspect.signature(handle).parameters
            except (TypeError, ValueError):
                accepts_dry_run = False

            if accepts_dry_run:
                success, message = handle(operation, arg_list, dry_run=dry_run)
            else:
                success, message = handle(operation, arg_list)
        except Exception as e:
            success, message = False, f"Fehler in {command} {operation}: {e}"

        # Hook: after_command
        self.hooks.emit('after_command', {
            'handler': command, 'operation': operation,
            'success': success, 'args': args or []
        })

        # Preserve machine-readable handler payloads. Hook diagnostics stay
        # visible on stderr; ordinary text responses keep their existing suffix.
        hook_results = getattr(self.hooks, 'last_interceptor_results', None) or []
        if hook_results:
            try:
                json.loads(message)
            except (TypeError, ValueError):
                for hr in hook_results:
                    message = f"{message}\n{hr}"
            else:
                for hr in hook_results:
                    print(hr, file=sys.stderr)

        return (success, message)
