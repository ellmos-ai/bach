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
BACH Library API - Programmatischer Zugriff ohne CLI
=====================================================

Drei Zugriffsmodi:
  1. Bibliothek-Modus:  from bach_api import task; task.list()
  2. Gemischter Modus:  session.startup() + API + session.shutdown()
  3. Session-Modus:     python bach.py --startup (klassische CLI)

Nutzung:
    from bach_api import session, task, memory, agent, prompt, partner, tools, tool_registry, injector

    # Session-Lifecycle (optional -- Modus 2)
    session.startup(partner="claude", mode="silent")
    # ... arbeiten ...
    session.shutdown("Zusammenfassung")

    # Kern-Handler
    task.add("Aufgabe", "--priority", "P3")
    task.list()
    task.done(42)
    memory.write("Notiz")
    memory.status()

    # Domain-Handler
    steuer.status()
    agent.list()
    prompt.list()
    partner.list()
    partner.delegate("Recherche", "--to=gemini")
    tools.list()
    tools.search("ocr")
    tool_registry.list()

    # Kognitive Injektoren
    injector.process("ich bin blockiert")
    injector.check_between("task done 42")
    injector.set_mode("api")                 # CLI-Hinweise filtern

    # Raw-Zugriff (beliebiger der 109+ Handler)
    app().execute("gesundheit", "termine", ["--upcoming"])

Verfuegbare Module:
    session, task, memory, backup, steuer, lesson, status,
    agent, agents, prompt, partner, logs, msg, tools, help, update, theme,
    injector, db, app
"""

import re
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, List

# system/ Verzeichnis ermitteln
_SYSTEM_DIR = Path(__file__).parent

# sys.path sicherstellen
if str(_SYSTEM_DIR) not in sys.path:
    sys.path.insert(0, str(_SYSTEM_DIR))

# Lazy App-Singleton
_app = None
_IN_FACADE_GET_APP = False


def get_app():
    """Gibt die App-Singleton-Instanz zurueck."""
    global _app, _IN_FACADE_GET_APP
    facade = sys.modules.get("bach_api")
    if (
        not _IN_FACADE_GET_APP
        and facade is not None
        and facade is not sys.modules.get(__name__)
    ):
        facade_get_app = getattr(facade, "get_app", None)
        if callable(facade_get_app) and facade_get_app is not get_app:
            _IN_FACADE_GET_APP = True
            try:
                return facade_get_app()
            finally:
                _IN_FACADE_GET_APP = False
    if _app is None:
        from core.app import App
        _app = App(_SYSTEM_DIR)
    return _app


class _HandlerProxy:
    """Proxy fuer bequemen Zugriff auf Handler-Operationen.

    Ermoeglicht: task.add("...") statt app.execute("task", "add", ["..."])
    """

    def __init__(self, handler_name: str):
        self._name = handler_name

    def _execute(self, operation: str, *args) -> tuple[bool, Any]:
        app = get_app()
        str_args = [str(a) for a in args]
        return app.execute(self._name, operation, str_args)

    def raw(self, operation: str = "", *args) -> tuple[bool, Any]:
        """Fuehrt einen Handler-Aufruf im Legacy-Format aus."""
        return self._execute(operation, *args)

    def available_operations(self) -> list[str]:
        """Listet discoverbare Operationen fuer IDEs und Agenten auf."""
        handler = get_app().get_handler(self._name)
        if not handler or not hasattr(handler, "get_operations"):
            return []

        operations = []
        for operation in handler.get_operations().keys():
            if isinstance(operation, str) and operation and operation.isidentifier():
                operations.append(operation)
        return sorted(set(operations))

    def __dir__(self) -> list[str]:
        names = set(super().__dir__())
        names.update(self.available_operations())
        names.update({"available_operations", "raw"})
        return sorted(names)

    def __getattr__(self, operation: str):
        """Jeder Attributzugriff wird zu einem Handler-Aufruf."""
        def caller(*args):
            success, message = self._execute(operation, *args)
            if not success:
                print(f"[FEHLER] {message}")
            return message
        return caller

    def __call__(self, operation: str = "", *args):
        """Direkter Aufruf: task("list")"""
        return self.raw(operation, *args)


class BachAPIError(RuntimeError):
    """Fehler fuer die strukturierte bach_api."""


def _resolve_db_path() -> Path:
    """Fragt den DB-Pfad bei der zentralen Registry ab.

    Der Notfall-Fallback zeigt bewusst auf die kanonische lokale DB und NICHT
    mehr auf ``_SYSTEM_DIR/data/bach.db``: Letzteres ist die veraltete Kopie im
    OneDrive-Ordner. Wer sie oeffnet, arbeitet still auf altem Datenstand.
    """
    try:
        from hub.bach_paths import BACH_DB
        return BACH_DB
    except ImportError:
        return Path.home() / ".bach" / "bach.db"


class _DBBackedProxy(_HandlerProxy):
    """Hilfsbasis fuer strukturierte Wrapper mit direktem DB-Lesezugriff."""

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(_resolve_db_path()))
        conn.row_factory = sqlite3.Row
        return conn


class _ToolRegistryProxy:
    """Read-only structured access to BACH's canonical ``tool_registry`` table.

    This is intentionally separate from ``tools``: the latter is the legacy
    user-facing tool catalog, while ``tool_registry`` is the scanner-backed
    inventory used by the resource axis.  The connection uses SQLite's
    ``mode=ro`` URI so this API cannot create or mutate the database, including
    when the table is consumed by an external resolver adapter.
    """

    _COLUMNS = (
        "id",
        "name",
        "path",
        "status",
        "has_aufgaben",
        "has_test",
        "has_feedback",
        "task_count",
        "last_scan",
        "created_at",
        "updated_at",
    )
    _STATUSES = frozenset({"aktiv", "inaktiv", "archiviert"})

    @staticmethod
    def _read_only_uri(db_path: Path) -> str:
        return f"{db_path.resolve().as_uri()}?mode=ro"

    def list(
        self,
        *,
        status: str | None = "aktiv",
        query: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return registered tools without exposing a write-capable handle.

        ``status`` defaults to active entries.  ``query`` searches the stable
        name and path fields.  All SQL structure is fixed; caller input is
        passed only as bound values.
        """
        if status is not None and status not in self._STATUSES:
            raise ValueError(f"Ungültiger tool_registry-Status: {status!r}")
        if query is not None and not isinstance(query, str):
            raise TypeError("tool_registry query muss ein String oder None sein")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
            raise ValueError("tool_registry limit muss eine positive Ganzzahl oder None sein")

        db_path = _resolve_db_path()
        if not db_path.is_file():
            raise BachAPIError(f"BACH-Datenbank nicht gefunden: {db_path}")

        conditions: list[str] = []
        params: list[Any] = []
        if status is not None:
            conditions.append("status = ?")
            params.append(status)
        if query:
            conditions.append("(name LIKE ? OR path LIKE ?)")
            needle = f"%{query}%"
            params.extend([needle, needle])

        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        columns = ", ".join(f"[{column}]" for column in self._COLUMNS)
        sql = f"SELECT {columns} FROM [tool_registry]{where} ORDER BY [name] COLLATE NOCASE, [id]"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)

        try:
            conn = sqlite3.connect(self._read_only_uri(db_path), uri=True)
        except sqlite3.Error as error:
            raise BachAPIError(f"BACH-Datenbank read-only nicht öffnbar: {error}") from error
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error as error:
            raise BachAPIError(f"tool_registry read-only Abfrage fehlgeschlagen: {error}") from error
        finally:
            conn.close()


class _TaskProxy(_DBBackedProxy):
    """Strukturierter Zugriff auf Task-Operationen mit Raw-Fallback."""

    def add(
        self,
        title: str,
        *args,
        priority: str = "P3",
        description: str | None = None,
        category: str | None = "general",
        due_date: str | None = None,
        required_model: str | None = None,
        assigned_slot: str | None = None,
        assigned_to: str | None = None,
        creation_origin: str | None = None,
        repository: str | None = None,
        bind_repository: bool = True,
    ) -> dict[str, Any]:
        cli_priority = priority
        cli_description = description
        cli_category = category
        cli_due_date = due_date
        cli_required_model = required_model
        cli_assigned_slot = assigned_slot
        cli_assigned_to = assigned_to
        cli_creation_origin = creation_origin
        cli_repository = repository
        cli_bind_repository = bind_repository

        i = 0
        while i < len(args):
            arg = str(args[i])
            if arg in ("--priority", "-p") and i + 1 < len(args):
                cli_priority = str(args[i + 1]).upper()
                i += 2
            elif arg.startswith("--priority="):
                cli_priority = arg.split("=", 1)[1].upper()
                i += 1
            elif arg in ("--description", "-d") and i + 1 < len(args):
                cli_description = str(args[i + 1])
                i += 2
            elif arg.startswith("--description="):
                cli_description = arg.split("=", 1)[1]
                i += 1
            elif arg in ("--category", "-c") and i + 1 < len(args):
                cli_category = str(args[i + 1])
                i += 2
            elif arg.startswith("--category="):
                cli_category = arg.split("=", 1)[1]
                i += 1
            elif arg == "--due":
                cli_due_date = str(args[i + 1]) if i + 1 < len(args) else ""
                i += 2 if i + 1 < len(args) else 1
            elif arg.startswith("--due="):
                cli_due_date = arg.split("=", 1)[1]
                i += 1
            elif arg in ("--assigned", "-a"):
                cli_assigned_to = str(args[i + 1]) if i + 1 < len(args) else ""
                i += 2 if i + 1 < len(args) else 1
            elif arg.startswith("--assigned="):
                cli_assigned_to = arg.split("=", 1)[1]
                i += 1
            elif arg in ("--required-model", "--assigned-slot"):
                value = str(args[i + 1]) if i + 1 < len(args) else ""
                if arg == "--required-model":
                    cli_required_model = value
                else:
                    cli_assigned_slot = value
                i += 2 if i + 1 < len(args) else 1
            elif arg.startswith("--required-model="):
                cli_required_model = arg.split("=", 1)[1]
                i += 1
            elif arg.startswith("--assigned-slot="):
                cli_assigned_slot = arg.split("=", 1)[1]
                i += 1
            elif arg == "--creation-origin" and i + 1 < len(args):
                cli_creation_origin = str(args[i + 1])
                i += 2
            elif arg.startswith("--creation-origin="):
                cli_creation_origin = arg.split("=", 1)[1]
                i += 1
            elif arg == "--repository" and i + 1 < len(args):
                cli_repository = str(args[i + 1])
                i += 2
            elif arg.startswith("--repository="):
                cli_repository = arg.split("=", 1)[1]
                i += 1
            elif arg == "--no-repo-bind":
                cli_bind_repository = False
                i += 1
            else:
                i += 1

        raw_args = [title, "--priority", cli_priority]
        if cli_description:
            raw_args.extend(["--description", cli_description])
        if cli_category:
            raw_args.extend(["--category", cli_category])
        if cli_due_date is not None:
            raw_args.extend(["--due", cli_due_date])
        if cli_required_model is not None:
            raw_args.extend(["--required-model", cli_required_model])
        if cli_assigned_slot is not None:
            raw_args.extend(["--assigned-slot", cli_assigned_slot])
        if cli_assigned_to is not None:
            raw_args.extend(["--assigned", cli_assigned_to])
        if cli_creation_origin is not None:
            raw_args.extend(["--creation-origin", cli_creation_origin])
        if cli_repository is not None:
            raw_args.extend(["--repository", cli_repository])
        if not cli_bind_repository:
            raw_args.append("--no-repo-bind")

        success, message = self.raw("add", *raw_args)
        if not success:
            raise BachAPIError(message)

        # Lokale Handler antworten mit "Task 41 erstellt", der optionale
        # Rheingold-Lead mit "Task #1340 via <endpoint> erstellt". Beide sind
        # erfolgreiche, stabile Antworten und muessen dieselbe ID liefern.
        match = re.search(
            r"\bTask\s+#?(\d+)\b.*?\berstellt\b",
            str(message),
            flags=re.IGNORECASE,
        )
        if match:
            task_data = self.show(int(match.group(1)))
        else:
            rows = self.list(status="all", filter_text=title, limit=1)
            if not rows:
                raise BachAPIError(f"Task erstellt, aber nicht wiedergefunden: {message}")
            task_data = rows[0]

        task_data["_message"] = str(message)
        return task_data

    def edit(
        self,
        task_id: int | str,
        *,
        required_model: str | None = None,
        assigned_slot: str | None = None,
    ) -> dict[str, Any]:
        """Set or clear model and slot routing on an existing task."""
        if required_model is None and assigned_slot is None:
            raise BachAPIError("Mindestens ein Routing-Feld angeben")
        raw_args = [str(task_id)]
        if required_model is not None:
            raw_args.extend(["--required-model", required_model])
        if assigned_slot is not None:
            raw_args.extend(["--assigned-slot", assigned_slot])
        success, message = self.raw("edit", *raw_args)
        if not success:
            raise BachAPIError(message)
        result = self.show(task_id)
        result["_message"] = str(message)
        return result

    def list(
        self,
        *args,
        status: str | None = "pending",
        filter_text: str | None = None,
        assigned_to: str | None = None,
        unassigned: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        status_filter = None if status == "all" else status
        title_filter = filter_text
        assigned_filter = assigned_to.upper() if assigned_to else None
        unassigned_only = unassigned

        i = 0
        while i < len(args):
            arg = str(args[i])
            arg_lower = arg.lower()
            if arg_lower in ("all", "done", "pending", "open", "blocked", "in_progress", "in-progress", "completed", "cancelled"):
                status_filter = None if arg_lower == "all" else ("in_progress" if arg_lower == "in-progress" else arg_lower)
            elif arg.startswith("--filter="):
                title_filter = arg.split("=", 1)[1]
            elif arg == "--filter" and i + 1 < len(args):
                title_filter = str(args[i + 1])
                i += 1
            elif arg.startswith("--assigned="):
                assigned_filter = arg.split("=", 1)[1].upper()
            elif arg == "--assigned" and i + 1 < len(args):
                assigned_filter = str(args[i + 1]).upper()
                i += 1
            elif arg == "--unassigned":
                unassigned_only = True
            i += 1

        conditions = []
        params: list[Any] = []
        if status_filter == "open":
            conditions.append("status IN ('pending', 'open', 'in_progress')")
        elif status_filter == "pending":
            conditions.append("status IN ('pending', 'open')")
        elif status_filter == "completed":
            conditions.append("status IN ('done', 'completed')")
        elif status_filter:
            conditions.append("status = ?")
            params.append(status_filter)
        if title_filter:
            conditions.append("title LIKE ?")
            params.append(f"%{title_filter}%")
        if assigned_filter:
            conditions.append("(UPPER(assigned_to) = ? OR UPPER(delegated_to) = ?)")
            params.extend([assigned_filter, assigned_filter])
        if unassigned_only:
            conditions.append(
                "(assigned_to IS NULL OR assigned_to = '') "
                "AND (delegated_to IS NULL OR delegated_to = '')"
            )

        where_clause = " AND ".join(conditions) if conditions else "1=1"
        with self._connect() as conn:
            from hub._services.task_schema import task_has_due_date

            due_projection = "due_date" if task_has_due_date(conn) else "NULL AS due_date"
            task_columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            routing_projection = ", ".join(
                name if name in task_columns else f"NULL AS {name}"
                for name in ("required_model", "assigned_slot")
            )
            sql = (
                "SELECT id, priority, title, status, category, description, assigned_to, "
                "delegated_to, depends_on, created_at, completed_at, updated_at, "
                f"{due_projection}, {routing_projection} FROM tasks "
                f"WHERE {where_clause} "
                "ORDER BY priority, id"
            )
            if limit and limit > 0:
                sql += " LIMIT ?"
                params.append(limit)

            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_task(conn, row) for row in rows]

    def show(self, task_id: int | str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                raise BachAPIError(f"Task {task_id} nicht gefunden")
            return self._row_to_task(conn, row)

    def taskplan_status(self, db_path: str | Path | None = None) -> dict[str, Any]:
        from hub._services.taskplan_bridge import taskplan_status

        return taskplan_status(db_path)

    def taskplan_import(
        self,
        *task_ids: int | str,
        db_path: str | Path | None = None,
    ) -> List[dict[str, Any]]:
        if not task_ids:
            raise BachAPIError("Mindestens eine BACH Task-ID angeben")
        ids = [int(task_id) for task_id in task_ids]
        placeholders = ",".join("?" for _ in ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM tasks WHERE id IN ({placeholders}) ORDER BY id",
                ids,
            ).fetchall()
        found_ids = {int(row["id"]) for row in rows}
        missing_ids = [task_id for task_id in ids if task_id not in found_ids]
        if missing_ids:
            raise BachAPIError(
                "BACH Task(s) nicht gefunden: "
                + ", ".join(str(task_id) for task_id in missing_ids)
            )

        from hub._services.taskplan_bridge import mirror_bach_tasks

        return mirror_bach_tasks(
            rows,
            db_path=db_path,
            project_path=_SYSTEM_DIR.parent,
        )

    def reap(self, lease_seconds: int = 1800) -> List[int]:
        """Reap stale in_progress tasks whose claim lease has expired."""
        with self._connect() as conn:
            from hub.task_audit import reap_stale_in_progress_tasks
            reaped = reap_stale_in_progress_tasks(conn, lease_seconds=lease_seconds)
            conn.commit()
            return reaped

    def lease_acquire(
        self,
        task_id: int | str,
        *,
        worker_id: str,
        host: str | None = None,
        request_id: str | None = None,
        ttl_profile: str = "M",
        intent: str = "",
        task_version: str | None = None,
    ) -> dict[str, Any]:
        """Beansprucht eine Task als gefencten Salt-Lease (Vertrag §5.1 / BACH #1722)."""
        tid = int(task_id)
        if not host:
            if "@" in worker_id:
                host = worker_id.rsplit("@", 1)[1]
            else:
                import socket
                host = socket.gethostname()
                worker_id = f"{worker_id}@{host}"
        from hub._services.task_lease_client import TaskLeaseClient
        with TaskLeaseClient.for_task_db(self._connect) as client:
            ack = client.acquire(
                tid,
                worker_id=worker_id,
                host=host,
                request_id=request_id,
                ttl_profile=ttl_profile,
                intent=intent,
                task_version=task_version,
            )
            return {
                "granted": True,
                "task_id": ack.task_id,
                "lease_id": ack.lease_id,
                "fence": ack.fence,
                "worker_id": ack.worker_id,
                "host": ack.host,
                "issued_at": ack.issued_at,
                "expires_at": ack.expires_at,
                "ttl_profile": ack.ttl_profile,
                "server_now": ack.server_now,
                "local_deadline": ack.local_deadline.isoformat(),
                "task_version": ack.task_version,
            }

    def lease_read(
        self,
        task_id: int | str,
        *,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """Liest die Holder-Ansicht eines Task-Leases (Vertrag §5.2 / BACH #1722)."""
        tid = int(task_id)
        from hub._services.task_lease_client import TaskLeaseClient
        with TaskLeaseClient.for_task_db(self._connect) as client:
            view = client.read(tid, lease_id=lease_id)
            return {
                "task_id": view.task_id,
                "status": view.status,
                "leased": view.leased,
                "fence": view.fence,
                "legacy": view.legacy,
                "server_now": view.server_now,
                "holder": view.holder,
                "issued_at": view.issued_at,
                "expires_at": view.expires_at,
                "ttl_profile": view.ttl_profile,
                "own": view.own,
                "task_version": view.task_version,
            }

    def lease_renew(
        self,
        task_id: int | str,
        *,
        lease_id: str,
        fence: int,
        task_version: str | None = None,
    ) -> dict[str, Any]:
        """Verlängert einen aktiven Task-Lease (Vertrag §5.3 / BACH #1722)."""
        tid = int(task_id)
        from hub._services.task_lease_client import TaskLeaseClient
        with TaskLeaseClient.for_task_db(self._connect) as client:
            ack = client.renew(tid, lease_id=lease_id, fence=fence, task_version=task_version)
            return {
                "granted": True,
                "task_id": ack.task_id,
                "lease_id": ack.lease_id,
                "fence": ack.fence,
                "worker_id": ack.worker_id,
                "host": ack.host,
                "issued_at": ack.issued_at,
                "expires_at": ack.expires_at,
                "ttl_profile": ack.ttl_profile,
                "server_now": ack.server_now,
                "local_deadline": ack.local_deadline.isoformat(),
                "task_version": ack.task_version,
            }

    def lease_release(
        self,
        task_id: int | str,
        *,
        lease_id: str,
        fence: int,
        task_version: str | None = None,
        outcome: str = "done",
        result_ref: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """Gibt einen Task-Lease frei oder schließt die Task ab (Vertrag §5.4 / BACH #1722)."""
        tid = int(task_id)
        from hub._services.task_lease_client import TaskLeaseClient
        with TaskLeaseClient.for_task_db(self._connect) as client:
            rel = client.release(
                tid,
                lease_id=lease_id,
                fence=fence,
                task_version=task_version,
                outcome=outcome,
                result_ref=result_ref,
                note=note,
            )
            return {
                "released": rel.released,
                "task_id": rel.task_id,
                "outcome": rel.outcome,
                "status": rel.status,
                "fence": rel.fence,
                "server_now": rel.server_now,
            }

    def lease_decompose(self, task_id: int | str, *, lease_id: str, fence: int,
                        task_version: str, subtasks: "list[dict[str, Any]]",
                        close_parent: bool = True, sequential: bool = False) -> dict[str, Any]:
        """Atomare, versionierte Zerlegung über die konfigurierte Lead-Authority."""
        from hub._services.task_lease_client import TaskLeaseClient
        with TaskLeaseClient.for_task_db(self._connect) as client:
            ack = client.decompose(int(task_id), lease_id=lease_id, fence=fence,
                                   task_version=task_version, subtasks=subtasks,
                                   close_parent=close_parent, sequential=sequential)
            return dict(decomposed=True, task_id=ack.task_id, created_ids=list(ack.created_ids),
                        created_count=ack.created_count, parent_closed=ack.parent_closed,
                        fence=ack.fence, task_version=ack.task_version, server_now=ack.server_now)

    def _row_to_task(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        task_data = dict(row)
        task_data.pop("claim_history_incarnation", None)
        task_data["partner"] = task_data.get("assigned_to") or task_data.get("delegated_to") or ""
        task_data["is_blocked_by_dep"] = self._is_blocked_by_dependency(
            conn,
            task_data.get("depends_on"),
        )
        return task_data

    def _is_blocked_by_dependency(
        self,
        conn: sqlite3.Connection,
        depends_on: str | None,
    ) -> bool:
        from hub._services.task_schema import inspect_task_dependencies

        return bool(inspect_task_dependencies(conn, depends_on)["blocked"])


class _MemoryProxy(_DBBackedProxy):
    """Strukturierter Zugriff auf Working-Memory mit Raw-Fallback."""

    def session(self, summary: str, *, session_id: str | None = None,
                partner: str | None = None) -> str:
        """Save a report to the addressed open session without closing it."""
        args = []
        if session_id is not None:
            args.append(f"--session={session_id}")
        if partner is not None:
            args.append(f"--partner={partner}")
        success, message = self._execute("session", *args, "--", summary)
        if not success:
            raise BachAPIError(message)
        return message

    def write(
        self,
        text: str,
        *,
        entry_type: str = "note",
        priority: int | None = None,
        tags: str | list[str] | None = None,
        expires_at: str | None = None,
        is_active: bool = True,
    ) -> dict[str, Any]:
        now = datetime.now().isoformat()
        tag_value: str | None
        if isinstance(tags, (list, tuple, set)):
            tag_value = ",".join(str(tag) for tag in tags)
        else:
            tag_value = tags

        payload = {
            "type": entry_type,
            "content": text,
            "created_at": now,
            "updated_at": now,
            "is_active": 1 if is_active else 0,
        }
        if priority is not None:
            payload["priority"] = priority
        if tag_value:
            payload["tags"] = tag_value
        if expires_at:
            payload["expires_at"] = expires_at

        row_id = db.insert("memory_working", payload)
        return self._get_entry(row_id)

    def read(
        self,
        limit: int = 10,
        *,
        entry_type: str | None = None,
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        conditions = []
        params: list[Any] = []

        if active_only:
            conditions.append("is_active = 1")
        if entry_type:
            conditions.append("type = ?")
            params.append(entry_type)

        where_clause = " AND ".join(conditions) if conditions else "1=1"
        sql = (
            "SELECT id, type, content, priority, tags, created_at, updated_at, "
            "expires_at, is_active "
            "FROM memory_working "
            f"WHERE {where_clause} "
            "ORDER BY created_at DESC "
            "LIMIT ?"
        )
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def status(self) -> dict[str, int]:
        with self._connect() as conn:
            return {
                "working": conn.execute(
                    "SELECT COUNT(*) FROM memory_working WHERE is_active = 1"
                ).fetchone()[0],
                "facts": conn.execute(
                    "SELECT COUNT(*) FROM memory_facts"
                ).fetchone()[0],
                "lessons": conn.execute(
                    "SELECT COUNT(*) FROM memory_lessons WHERE is_active = 1"
                ).fetchone()[0],
                "sessions": conn.execute(
                    "SELECT COUNT(*) FROM memory_sessions"
                ).fetchone()[0],
                "confidence_high": conn.execute(
                    "SELECT COUNT(*) FROM memory_facts WHERE confidence >= 0.8"
                ).fetchone()[0],
                "confidence_mid": conn.execute(
                    "SELECT COUNT(*) FROM memory_facts WHERE confidence >= 0.5 "
                    "AND confidence < 0.8"
                ).fetchone()[0],
                "confidence_low": conn.execute(
                    "SELECT COUNT(*) FROM memory_facts WHERE confidence < 0.5 "
                    "AND confidence IS NOT NULL"
                ).fetchone()[0],
            }

    def _get_entry(self, entry_id: int) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, type, content, priority, tags, created_at, updated_at, "
                "expires_at, is_active FROM memory_working WHERE id = ?",
                (entry_id,),
            ).fetchone()
            if not row:
                raise BachAPIError(f"Memory-Eintrag {entry_id} nicht gefunden")
            return dict(row)


# --- Session-Management ---

class _SessionProxy:
    """Ergonomische API fuer Session-Lifecycle (Startup/Shutdown).

    Ersetzt: python bach.py --startup --partner=claude --mode=silent
    Durch:   session.startup(partner="claude", mode="silent")
    """

    def startup(self, partner: str = "claude", mode: str = "silent",
                quick: bool = False, *, structured: bool = False) -> str | dict:
        """Startet eine BACH-Session.

        Fuehrt das komplette Startprotokoll aus:
        - Partner ein-stempeln (Presence)
        - Vorherige Session des Partners auto-schliessen
        - Memory-Check, Task-Uebersicht, Nachrichten
        - Injektoren aktivieren

        Args:
            partner: Partner-ID (claude, gemini, user, ...)
            mode: Startup-Modus (silent, gui, text, dual)
            quick: True = ohne Directory-Scan (schneller)
            structured: True = exact session_id, partner_id, created and report

        Returns:
            Startup-Report als String; bei structured=True ein Dictionary mit eigener ID
        """
        a = get_app()
        operation = "quick" if quick else "run"
        args = [f"--partner={partner}", f"--mode={mode}"]
        if structured:
            args.append("--json")
        success, message = a.execute("startup", operation, args)
        if not success:
            raise BachAPIError(message)
        return json.loads(message) if structured else message

    def current(self, partner: str, *, session_id: str | None = None) -> dict | None:
        """Read one partner's open session; reject ambiguous or foreign IDs."""
        args = [f"--partner={partner}"]
        if session_id is not None:
            args.append(f"--session={session_id}")
        args.append("--json")
        success, message = get_app().execute("session", "status", args)
        if not success:
            raise BachAPIError(message)
        return json.loads(message)["session"]

    def shutdown(self, summary: str = None, partner: str = "claude",
                 mode: str = "complete", *, session_id: str | None = None) -> str:
        """Beendet eine BACH-Session.

        Fuehrt das Shutdown-Protokoll aus:
        - Directory-Scan (Aenderungen erkennen)
        - Session in DB speichern
        - Auto-Snapshot bei vielen Aenderungen
        - Bericht, Zeitfenster-Zaehler und Fortsetzung atomar speichern
        - Partner aus-stempeln (Fehler als sekundaere Warnung)
        Globale Konsolidierung und Exporte laufen getrennt von diesem Abschluss.

        Args:
            summary: Session-Zusammenfassung (optional; vorhandener Bericht bleibt)
            partner: Partner-ID
            mode: complete, quick, oder emergency
            session_id: Explizite offene Session dieses Partners

        Returns:
            Shutdown-Report als String
        """
        a = get_app()
        # Der Separator schuetzt literal im Bericht enthaltene Scope-Flags.
        args = [f"--partner={partner}"]
        if session_id is not None:
            args.append(f"--session={session_id}")
        if summary:
            args.extend(["--", summary])
        success, message = a.execute("shutdown", mode, args)
        if not success:
            raise BachAPIError(message)
        return message

    def shutdown_quick(self, summary: str = None,
                       partner: str = "claude", *, session_id: str | None = None) -> str:
        """Schneller Shutdown ohne Directory-Scan."""
        return self.shutdown(summary=summary, partner=partner, mode="quick", session_id=session_id)

    def shutdown_emergency(self, note: str = None,
                           partner: str = "claude", *, session_id: str | None = None) -> str:
        """Notfall-Shutdown - nur Working Memory sichern."""
        return self.shutdown(summary=note, partner=partner, mode="emergency", session_id=session_id)


class _ThemeProxy(_HandlerProxy):
    """Typed theme API; ``raw`` remains available for CLI-shaped calls."""

    def _handler(self):
        handler = get_app().get_handler("theme")
        if handler is None:
            raise BachAPIError("Theme-Handler ist nicht registriert")
        return handler

    def status(self) -> dict[str, Any]:
        """Return the normalized dashboard theme preference."""
        return self._handler().get_theme()

    def set(
        self,
        theme_name: str,
        custom: dict[str, str] | None = None,
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Set a theme with an optional structured custom color palette."""
        return self._handler().set_theme(theme_name, custom, dry_run=dry_run)


# --- Convenience-Module ---

# Session-Lifecycle
session = _SessionProxy()

# Handler-Proxies (haeufigste)
class _PipelineProxy(_HandlerProxy):
    """Structured read-only Ocean projections without booting a BACH session/DB."""

    def _execute(self, operation, *args):
        from hub._services.ocean_pipeline_adapter import observe
        return observe(operation, args)

    def available_operations(self):
        from hub._services.ocean_pipeline_adapter import OPERATIONS
        return sorted(OPERATIONS)

    def _observe(self, operation, *args):
        success, report = self._execute(operation, *args)
        if not success:
            raise BachAPIError(report["reason"])
        return report

    def resources(self):
        return self._observe("resources")

    def catalog(self):
        return self._observe("catalog")

    def host(self):
        return self._observe("host")

    def capacity(self, *, reserve_ram_bytes, reserve_cpu_units, reserve_disk_bytes, directory, sample_seconds=0.25):
        return self._observe("capacity", "--reserve-ram-bytes", str(reserve_ram_bytes),
                             "--reserve-cpu-units", str(reserve_cpu_units),
                             "--reserve-disk-bytes", str(reserve_disk_bytes),
                             "--capacity-directory", str(directory), "--sample-seconds", str(sample_seconds))

    def shadow(self, jobs, *, reserve_ram_bytes, reserve_disk_bytes, catalog=None):
        args = ["--jobs", str(jobs), "--reserve-ram-bytes", str(reserve_ram_bytes),
                "--reserve-disk-bytes", str(reserve_disk_bytes)]
        if catalog is not None:
            args.extend(["--catalog", str(catalog)])
        return self._observe("shadow", *args)


pipeline = _PipelineProxy("pipeline")
task = _TaskProxy("task")
memory = _MemoryProxy("memory")
backup = _HandlerProxy("backup")
steuer = _HandlerProxy("steuer")
lesson = _HandlerProxy("lesson")
status = _HandlerProxy("status")
agent = _HandlerProxy("agent")
agents = _HandlerProxy("agents")
prompt = _HandlerProxy("prompt")
learning = _HandlerProxy("learning")
partner = _HandlerProxy("partner")
logs = _HandlerProxy("logs")
msg = _HandlerProxy("msg")
tools = _HandlerProxy("tools")
tool_registry = _ToolRegistryProxy()
help = _HandlerProxy("help")
update = _HandlerProxy("update")
email = _HandlerProxy("email")
theme = _ThemeProxy("theme")
worker_policy = _HandlerProxy("worker-policy")

# App-Instanz fuer direkten Zugriff
app = get_app


# --- Safe DB Access Layer ---

class _DBProxy:
    """Validierter DB-Zugriff: fuehlt sich wie SQL an, ist aber sicher.

    Beispiel:
        from bach_api import db
        db.select("tasks", where={"status": "pending"})
        db.update("bach_experts", {"persona": "Neu"}, where={"name": "mr_tiktak"})
        db.insert("tasks", {"title": "Aufgabe", "priority": "high"})
        db.delete("tasks", where={"id": 42})
    """

    def __init__(self):
        self._safe_db = None

    def _get(self):
        if self._safe_db is None:
            from core.safe_db import SafeDB
            self._safe_db = SafeDB(_resolve_db_path(), partner="bach_api")
        return self._safe_db

    def set_partner(self, partner: str):
        """Setzt den Partner-Namen fuer Audit-Log."""
        self._get().partner = partner

    def select(self, table, columns=None, where=None, order_by=None, limit=None):
        return self._get().select(table, columns, where, order_by, limit)

    def insert(self, table, data):
        return self._get().insert(table, data)

    def update(self, table, data, where):
        return self._get().update(table, data, where)

    def delete(self, table, where):
        return self._get().delete(table, where)

    def count(self, table, where=None):
        return self._get().count(table, where)

    def exists(self, table, where):
        return self._get().exists(table, where)

    def tables(self):
        return self._get().tables()

    def schema(self, table):
        return self._get().schema(table)


db = _DBProxy()

# Hook-Framework (Lifecycle-Events)
try:
    from core.hooks import hooks
except ImportError:
    hooks = None

# Plugin-API (Dynamische Erweiterung)
try:
    from core.plugin_api import plugins
except ImportError:
    plugins = None


# --- Injector-Integration ---

# Derselbe Filter gilt vor der Auswahl im Legacy- und memoryhooker-Pfad.
from hub.context_hints import CLI_PATTERN as _CLI_PATTERN


class _InjectorProxy:
    """Proxy fuer Injector-Zugriff ueber die Library API.

    Alle 6 Injektoren verfuegbar. Optional CLI-Hinweise filterbar.

    Beispiel:
        from bach_api import injector
        hints = injector.process("ich bin blockiert bei diesem bug")
        # → ['[STRATEGIE] Fehler sind wertvolle Informationen...']
    """

    def __init__(self):
        self._system = None
        self._mode = "cli"  # "cli" = alles, "api" = CLI-Hinweise gefiltert

    def _get_system(self):
        """Lazy-Init des InjectorSystem."""
        if self._system is None:
            sys.path.insert(0, str(_SYSTEM_DIR / "tools"))
            try:
                from injectors import InjectorSystem
                self._system = InjectorSystem(_SYSTEM_DIR)
            finally:
                sys.path.pop(0)
        return self._system

    def set_mode(self, mode: str):
        """Setzt den Modus: 'cli' (alles) oder 'api' (CLI-Hinweise gefiltert).

        Im API-Modus werden bekannte manuelle Befehle vor der Auswahl als
        Dokumentationsverweise dargestellt. Verbleibende CLI-Hinweise werden
        herausgefiltert. Pfad-Hinweise und kognitive Strategien bleiben erhalten.
        """
        if mode in ("cli", "api"):
            self._mode = mode

    def _filter_cli(self, injections: list) -> list:
        """Filtert CLI-spezifische Hinweise im API-Modus."""
        if self._mode != "api":
            return injections
        result = []
        for inj in injections:
            # Strategy, Between, Time → immer behalten (kein CLI)
            if inj.startswith(("[STRATEGIE]", "[BETWEEN]", "[ZEIT]", "[AUFGABE")):
                result.append(inj)
            # Kontext-Hinweise: nur behalten wenn kein CLI-Befehl drin
            elif inj.startswith("[KONTEXT]"):
                if not _CLI_PATTERN.search(inj):
                    result.append(inj)
            # Tool-Hinweise: Pfade sind OK, CLI-Befehle rausfiltern
            elif inj.startswith("[TOOL"):
                # Tool-Reminder hat Pfade (tools/xyz.py) → behalten
                result.append(inj)
            else:
                result.append(inj)
        return result

    def process(self, text: str, context: dict = None, skip=()) -> list:
        """Verarbeitet Text durch alle aktiven Injektoren.

        Args:
            text: Zu analysierender Text (z.B. User-Input, Task-Beschreibung)
            context: Optional - Zusaetzlicher Kontext
            skip: Injektor-Namen, die ein anderer Pfad uebernimmt (z.B. "strategy")

        Returns:
            Liste von Hinweisen (kann leer sein)
        """
        system = self._get_system()
        injections = system.process(text, context, skip=skip, cli_hints=self._mode != "api")
        return self._filter_cli(injections)

    def check_between(self, last_action: str, session_ending: bool = False):
        """Prueft ob Between-Task Quality-Check faellig ist.

        Gibt Erinnerung zurueck nach Task-Abschluss:
        'Testergebnis? Doku? Commit? Naechste Aufgabe?'

        Args:
            last_action: Beschreibung der letzten Aktion (z.B. "task done 42")
            session_ending: True wenn Session endet

        Returns:
            Reminder-String oder None
        """
        system = self._get_system()
        return system.check_between(last_action, session_ending)

    def tool_reminder(self):
        """Gibt einmalige Tool-Erinnerung fuer Session-Start zurueck.

        Listet verfuegbare Tool-Kategorien (OCR, Import, Domain-Handler, etc.)
        Wird nur beim ersten Aufruf zurueckgegeben, danach None.

        Returns:
            Tool-Uebersicht String oder None
        """
        system = self._get_system()
        return system.get_tool_reminder()

    def assign_task(self, max_minutes: int = 5):
        """Weist automatisch eine passende Aufgabe zu.

        Args:
            max_minutes: Maximale geschaetzte Dauer

        Returns:
            Tuple (success: bool, message: str)
        """
        system = self._get_system()
        return system.assign_task(max_minutes)

    def decompose(self, task_id: str):
        """Zerlegt grosse Aufgabe in Teilschritte.

        Args:
            task_id: ID der Aufgabe

        Returns:
            Tuple (success: bool, message: str)
        """
        system = self._get_system()
        return system.decompose_task(task_id)

    def time_check(self):
        """Gibt aktuelle Zeit + ungelesene Nachrichten zurueck.

        Returns:
            Zeit-Info String oder None (wenn Intervall nicht erreicht)
        """
        system = self._get_system()
        if system.config.is_enabled("time_injector"):
            return system.time_injector.check()
        return None

    def status(self):
        """Zeigt Status aller Injektoren (an/aus, Cooldown-Info).

        Returns:
            Status-String
        """
        system = self._get_system()
        return system.status()

    def toggle(self, injector_name: str):
        """Schaltet einzelnen Injektor an/aus.

        Args:
            injector_name: strategy_injector, context_injector,
                          time_injector, between_injector

        Returns:
            Tuple (success: bool, message: str)
        """
        system = self._get_system()
        return system.toggle(injector_name)


injector = _InjectorProxy()

__all__ = [
    "BachAPIError",
    "get_app",
    "session",
    "task",
    "pipeline",
    "memory",
    "backup",
    "steuer",
    "lesson",
    "status",
    "agent",
    "agents",
    "prompt",
    "learning",
    "partner",
    "logs",
    "msg",
    "tools",
    "tool_registry",
    "help",
    "update",
    "email",
    "theme",
    "worker_policy",
    "app",
    "db",
    "hooks",
    "plugins",
    "injector",
]
