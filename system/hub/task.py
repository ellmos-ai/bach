#!/usr/bin/env python3
# coding: utf-8
# SPDX-License-Identifier: MIT
"""
TaskHandler - Task-Verwaltung fuer BACH

Operationen:
  add <titel>           Task hinzufügen [--due YYYY-MM-DD]
  list [filter]         Tasks auflisten
  done <id> [id2...]    Task(s) als erledigt markieren
  block <id> [id2...]   Task(s) blockieren
  unblock <id> [id2...] Task(s) entblocken
  show <id>             Task-Details anzeigen
  delete <id> [id2...]  Task(s) loeschen
  priority <id> <prio>  Prioritaet aendern

Multi-ID Support:
  bach task done 319 320 321
  bach task block 100 101 --reason "Wartet auf API"

Autor: Claude
Stand: 2026-01-23
"""

import json
import os
import socket
import sqlite3
from pathlib import Path
from datetime import datetime
from typing import List, Tuple, Optional
from .base import BaseHandler
from .lang import t
from ._services.task_schema import (
    ensure_task_creation_origin,
    ensure_task_result_contract_columns,
    ensure_task_due_date,
    task_has_due_date,
    ensure_task_claim_columns,
    task_has_claim_columns,
    ensure_task_slot_columns,
    inspect_task_dependencies,
    parse_task_dependency_ids,
)
from .task_audit import (
    reap_stale_in_progress_tasks,
    apply_task_field_changes,
    claim_task_atomic,
    release_claim,
    GateReopenBlocked,
)

from .rheingold import (
    is_rheingold_lead,
    get_rheingold_url,
    get_lead_config,
    set_lead_url,
    clear_lead_config,
    post_task_to_rheingold,
    generate_draft_hash,
    sync_drafts_to_rheingold,
    pull_tasks_from_rheingold,
    assert_local_task_id_available,
    RheingoldTaskCollision,
    LEAD_CONFIG_FILE,
    mutate_task_on_rheingold,
    readback_task_from_rheingold,
    task_row_is_remote_managed,
)


def _valid_result_service_id(service_id):
    return (
        isinstance(service_id, str)
        and bool(service_id.strip())
        and service_id == service_id.strip()
        and len(service_id) <= 128
        and "\x00" not in service_id
    )


from hub._services.ocean_stack_bridge import deprecated_legacy_bach
@deprecated_legacy_bach("ellmos-core")
class TaskHandler(BaseHandler):
    """Handler fuer Task-Verwaltung"""
    
    def __init__(self, base_path: Path):
        super().__init__(base_path)
        self.db_path = self._canonical_db
    
    @property
    def profile_name(self) -> str:
        return "task"
    
    @property
    def target_file(self) -> Path:
        return self.db_path
    
    def get_operations(self) -> dict:
        return {
            "add": t("task_add_desc", default="Task hinzufuegen"),
            "list": t("task_list_desc", default="Tasks auflisten"),
            "edit": t("task_edit_desc", default="Task bearbeiten (Titel, Beschreibung, Kategorie)"),
            "done": t("task_done_desc", default="Task(s) erledigen (Multi-ID)"),
            "block": t("task_block_desc", default="Task(s) blockieren (Multi-ID)"),
            "unblock": t("task_unblock_desc", default="Task(s) entblocken (Multi-ID)"),
            "reopen": t("task_reopen_desc", default="Task(s) wieder oeffnen (Multi-ID)"),
            "archive": "Task(s) archivieren (Multi-ID, --reason TEXT)",
            "show": t("task_show_desc", default="Task-Details anzeigen"),
            "delete": t("task_delete_desc", default="Task(s) loeschen (Multi-ID)"),
            "purge-cancelled": "Abgebrochene Worker-Mülltasks löschen und echte Alt-Tasks archivieren (oder --all für Komplettlöschung)",
            "priority": t("task_priority_desc", default="Prioritaet aendern"),
            "assign": t("task_assign_desc", default="Task(s) zuweisen (Multi-ID)"),
            "depends": t("task_depends_desc", default="Abhaengigkeit setzen/anzeigen"),
            "next": t("task_next_desc", default="Uebernehmbare Tasks anzeigen (pending, ohne aktives Lease, ohne OLLAMA)"),
            "take": t("task_take_desc", default="Task per Lease uebernehmen (bach task take <id> --by <user> [--ttl M] [--result-generation <gen>])"),
            "renew": t("task_renew_desc", default="Eigenes Task-Lease verlaengern (bach task renew <id> --by <user> --fence <int>)"),
            "submit": t("task_submit_desc", default="Ergebnis aus Lease abgeben (bach task submit <id> --by <user> --fence <int> --result <text>)"),
            "return": t("task_return_desc", default="Task aus Lease zurueckgeben (bach task return <id> --by <user> --fence <int>)"),
            "sync": "Offene Offline-Entwürfe (Drafts) und Server-Zustand mit Rheingold synchronisieren",
            "pull": "Tasks vom Rheingold-Lead in den lokalen Bachgrund spiegeln",
            "lead": "Rheingold Lead-Konfiguration für Multi-Host-Federation verwalten (show|set|clear)",
            "claim": "Task exklusiv beanspruchen (bach task claim <id> --by <name> [--lease SECONDS])",
            "release": "Task-Claim freigeben (bach task release <id> --by <name>)",
            "lease": "Task-Lease erwerben (Vertrag §5.2 / BACH #1722). Usage: bach task lease <id> --by <worker_id> [--ttl M|L|S] [--intent <text>]",
            "lease-show": "Holder-Ansicht eines Task-Leases anzeigen (Vertrag §5.2 / BACH #1722). Usage: bach task lease-show <id> [--lease-id <uuid>]",
            "lease-renew": "Task-Lease verlängern (Vertrag §5.3 / BACH #1722). Usage: bach task lease-renew <id> --lease-id <uuid> --fence <int>",
            "lease-release": "Task-Lease freigeben oder abschließen (Vertrag §5.4 / BACH #1722). Usage: bach task lease-release <id> --lease-id <uuid> --fence <int> [--outcome done|return|blocked|review] [--ref <ref>] [--note <note>]",
            "reap": "Abgelaufene in_progress-Claims zuruecksetzen (bach task reap [--lease SECONDS])",
            "result-history": "Verifizierte Ergebnis-, Abnahme- und Korrekturhistorie anzeigen",
            "result-policy": "Aktuelle Abschlussentscheidung lesend prüfen (kein Taskabschluss)",
            "review-backfill": "Review-Aufgaben für wartende Ergebnisse in kleinen Paketen anlegen",
            "result-correct": "Aktuelles Review-Ergebnis mit dedizierter Korrekturberechtigung zurückgeben",
            "sweep": "Alias fuer reap",
            "taskplan": "TASKPLAN-Bridge status/list/import",
            "help": t("hilfe", default="Hilfe anzeigen")
        }
    
    def _get_db(self):
        """Datenbankverbindung holen"""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn
    
    def _parse_ids(self, args: List[str]) -> Tuple[List[int], List[str]]:
        """Extrahiert IDs und restliche Argumente"""
        ids = []
        rest = []
        for arg in args:
            try:
                ids.append(int(arg))
            except ValueError:
                rest.append(arg)
        return ids, rest
    
    def _get_note(self, args: List[str]) -> Optional[str]:
        """Extrahiert --note aus Argumenten"""
        for i, arg in enumerate(args):
            if arg == "--note" and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith("--note="):
                return arg[7:]
        return None
    
    def _get_reason(self, args: List[str]) -> Optional[str]:
        """Extrahiert --reason aus Argumenten"""
        for i, arg in enumerate(args):
            if arg == "--reason" and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith("--reason="):
                return arg[9:]
        return None

    def _get_db_arg(self, args: List[str]) -> tuple[Optional[str], List[str]]:
        """Extrahiert optionalen --db Pfad aus Argumenten."""
        db_path = None
        rest = []
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--db" and i + 1 < len(args):
                db_path = args[i + 1]
                i += 2
            elif arg.startswith("--db="):
                db_path = arg.split("=", 1)[1]
                i += 1
            else:
                rest.append(arg)
                i += 1
        return db_path, rest
    
    def handle(self, operation: str, args: List[str], dry_run: bool = False) -> Tuple[bool, str]:
        """Haupteinstiegspunkt"""
        if "--dry-run" in args or "-n" in args:
            dry_run = True
            args = [a for a in args if a not in ("--dry-run", "-n")]
        
        if operation == "add":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._add(args)
        elif operation == "list":
            return self._list(args)
        elif operation == "edit":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._edit(args)
        elif operation == "result-history":
            return self._result_history(args)
        elif operation == "result-policy":
            return self._result_policy(args)
        elif operation == "review-backfill":
            if dry_run:
                return True, "[DRY-RUN] Keine Review-Aufgabe angelegt"
            return self._review_backfill(args)
        elif operation == "result-correct":
            if dry_run:
                return True, "[DRY-RUN] Keine Korrekturanfrage gespeichert"
            return self._result_correct(args)
        elif operation == "result-service-history":
            return self._result_service_history(args)
        elif operation == "result-service-correct":
            if dry_run:
                return True, "[DRY-RUN] Keine Service-Korrekturanfrage gespeichert"
            return self._result_service_correct(args)
        elif operation == "result-service-accept":
            if dry_run:
                return True, "[DRY-RUN] Keine Service-Ergebnisabnahme gespeichert"
            return self._result_service_accept(args)
        elif operation == "done":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._done(args)
        elif operation == "block":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            if "--lease-id" in args:
                return self._block_lease(args)
            return self._block(args)
        elif operation == "unblock":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._unblock(args)
        elif operation == "reopen":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._reopen(args)
        elif operation == "archive":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._archive(args)
        elif operation == "show":
            return self._show(args)
        elif operation == "delete":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._delete(args)
        elif operation == "purge-cancelled":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._purge_cancelled(args)
        elif operation == "priority":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._priority(args)
        elif operation == "assign":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._assign(args)
        elif operation == "depends":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._depends(args)
        elif operation == "taskplan":
            return self._taskplan(args)
        elif operation == "sync":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._sync(args)
        elif operation == "pull":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._pull(args)
        elif operation == "lead":
            return self._lead(args)
        elif operation == "next":
            return self._next(args)
        elif operation == "take":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._take(args)
        elif operation == "renew":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._renew(args)
        elif operation == "submit":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._submit(args)
        elif operation == "return":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._return(args)
        elif operation == "claim":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._claim(args)
        elif operation == "lease":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._lease(args)
        elif operation in ("lease-show", "leaseshow"):
            return self._lease_show(args)
        elif operation in ("lease-renew", "leaserenew"):
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._lease_renew(args)
        elif operation in ("lease-release", "leaserelease"):
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._lease_release(args)
        elif operation == "release":
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._release(args)
        elif operation in ("reap", "sweep"):
            if dry_run:
                return True, "[DRY-RUN] Keine Task-Änderung"
            return self._reap(args)
        elif operation in ["", "help"]:
            return self._help()
        else:
            return False, f"Unbekannte Operation: {operation}\nNutze: bach task help"
    
    @staticmethod
    def _sanitize_title(title: str) -> str:
        """Titel bereinigen - unbalancierte Anfuehrungszeichen entfernen"""
        # Zaehle Anfuehrungszeichen
        double_quotes = title.count('"')
        single_quotes = title.count("'")
        
        # Unbalancierte entfernen
        if double_quotes % 2 != 0:
            title = title.replace('"', '')
        if single_quotes % 2 != 0:
            title = title.replace("'", '')
        
        # Whitespace normalisieren
        title = ' '.join(title.split())
        
        return title.strip()
    
    def _add(self, args: List[str], dry_run: bool = False, *, _maintenance_request=None) -> Tuple[bool, str]:
        """Task hinzufuegen; private maintenance receipts share the local INSERT."""
        if _maintenance_request is not None:
            from ._services.docs import maintenance_task_provenance as producer
            producer.check_create_request(_maintenance_request, args)
        clean_args = [a for a in args if a not in ("--local", "--offline", "--remote")]
        force_remote = "--remote" in args
        force_local = "--local" in args or "--offline" in args

        if not clean_args:
            return False, (
                "Usage: bach task add <titel> [--priority P1-P4] "
                "[--description TEXT] [--due YYYY-MM-DD] "
                "[--assigned NAME] [--required-model MODEL] [--assigned-slot SLOT] "
                "[--result-max-chars 1-3000] [--repository OWNER/REPO] [--no-repo-bind] [--local|--remote]"
            )
        
        title = self._sanitize_title(clean_args[0])
        priority = "P3"
        description = ""
        category = "general"
        due_date = None
        required_model = None
        assigned_slot = None
        result_max_chars = None
        assigned_to = None
        creation_origin = None
        repository = None
        bind_repository = True
        
        # Optionen parsen
        i = 1
        while i < len(clean_args):
            if clean_args[i] in ["--priority", "-p"] and i + 1 < len(clean_args):
                priority = clean_args[i + 1].upper()
                i += 2
            elif clean_args[i] in ["--description", "-d"] and i + 1 < len(clean_args):
                description = clean_args[i + 1]
                i += 2
            elif clean_args[i] in ["--category", "-c"] and i + 1 < len(clean_args):
                category = clean_args[i + 1]
                i += 2
            elif clean_args[i] == "--due":
                if i + 1 >= len(clean_args):
                    return False, "Fehler: --due erwartet ein Datum im Format YYYY-MM-DD"
                due_date = self._normalize_due_date(clean_args[i + 1])
                if due_date is None:
                    return False, "Ungültiges Fälligkeitsdatum. Erwartet: YYYY-MM-DD"
                i += 2
            elif clean_args[i].startswith("--due="):
                due_date = self._normalize_due_date(clean_args[i].split("=", 1)[1])
                if due_date is None:
                    return False, "Ungültiges Fälligkeitsdatum. Erwartet: YYYY-MM-DD"
                i += 1
            elif clean_args[i] in ("--assigned", "-a"):
                if i + 1 >= len(clean_args) or not clean_args[i + 1].strip() or clean_args[i + 1].strip().startswith("-"):
                    return False, "Fehler: --assigned erwartet einen Namen"
                assigned_to = clean_args[i + 1].strip().upper()
                i += 2
            elif clean_args[i].startswith("--assigned="):
                assigned_to = clean_args[i].split("=", 1)[1].strip().upper()
                if not assigned_to or assigned_to.startswith("-"):
                    return False, "Fehler: --assigned erwartet einen Namen"
                i += 1
            elif clean_args[i] == "--result-max-chars":
                if i + 1 >= len(clean_args):
                    return False, "Fehler: --result-max-chars erwartet eine Ganzzahl von 1 bis 3000"
                try:
                    result_max_chars = int(clean_args[i + 1])
                except ValueError:
                    return False, "Fehler: --result-max-chars erwartet eine Ganzzahl von 1 bis 3000"
                if not 1 <= result_max_chars <= 3000:
                    return False, "Fehler: --result-max-chars muss zwischen 1 und 3000 liegen"
                i += 2
            elif clean_args[i].startswith("--result-max-chars="):
                try:
                    result_max_chars = int(clean_args[i].split("=", 1)[1])
                except ValueError:
                    return False, "Fehler: --result-max-chars erwartet eine Ganzzahl von 1 bis 3000"
                if not 1 <= result_max_chars <= 3000:
                    return False, "Fehler: --result-max-chars muss zwischen 1 und 3000 liegen"
                i += 1
            elif clean_args[i] in ("--required-model", "--assigned-slot"):
                if i + 1 >= len(clean_args) or not clean_args[i + 1].strip():
                    return False, f"Fehler: {clean_args[i]} erwartet einen Wert"
                if clean_args[i] == "--required-model":
                    required_model = clean_args[i + 1].strip()
                else:
                    assigned_slot = clean_args[i + 1].strip()
                i += 2
            elif clean_args[i] == "--creation-origin" and i + 1 < len(clean_args):
                creation_origin = clean_args[i + 1].strip() or None
                i += 2
            elif clean_args[i].startswith("--creation-origin="):
                creation_origin = clean_args[i].split("=", 1)[1].strip() or None
                i += 1
            elif clean_args[i].startswith("--required-model="):
                required_model = clean_args[i].split("=", 1)[1].strip()
                if not required_model:
                    return False, "Fehler: --required-model erwartet einen Wert"
                i += 1
            elif clean_args[i].startswith("--assigned-slot="):
                assigned_slot = clean_args[i].split("=", 1)[1].strip()
                if not assigned_slot:
                    return False, "Fehler: --assigned-slot erwartet einen Wert"
                i += 1
            elif clean_args[i] == "--repository":
                if i + 1 >= len(clean_args) or not clean_args[i + 1].strip():
                    return False, "Fehler: --repository erwartet eine kanonische Repository-ID (z.B. ellmos-ai/bach)"
                repository = clean_args[i + 1].strip()
                i += 2
            elif clean_args[i].startswith("--repository="):
                repository = clean_args[i].split("=", 1)[1].strip()
                if not repository:
                    return False, "Fehler: --repository erwartet eine kanonische Repository-ID (z.B. ellmos-ai/bach)"
                i += 1
            elif clean_args[i] == "--no-repo-bind":
                bind_repository = False
                i += 1
            else:
                i += 1

        if repository is not None:
            from ._services.chat.worker_repo_registry import (
                RepositoryBindingError,
                validate_creatable_repository,
            )
            try:
                repository = validate_creatable_repository(repository)
            except RepositoryBindingError as exc:
                return False, f"Fehler: {exc}"

        is_isolated_test = (self.db_path != self._canonical_db) or (os.environ.get("BACH_RHEINGOLD_DISABLED") == "1")
        lead_cfg = get_lead_config()
        # Omit the column when no assignment was requested: preserve the DB default.
        assignment_column = ", assigned_to" if assigned_to is not None else ""
        assignment_value = ", ?" if assigned_to is not None else ""
        assignment_params = (assigned_to,) if assigned_to is not None else ()

        # Multi-Host Federation aktiv nur wenn als Worker mit festgelegtem Lead konfiguriert (oder --remote)
        if (_maintenance_request is None and not is_isolated_test and not force_local
                and (lead_cfg["mode"] == "worker" or force_remote)):
            try:
                if not force_local:
                    rheingold_url = get_rheingold_url(timeout=1.2)
                    if rheingold_url:
                        payload = {
                            "title": title,
                            "priority": priority,
                            "category": category,
                            "description": description,
                            "due_date": due_date,
                            "required_model": required_model,
                            "assigned_slot": assigned_slot,
                            "result_max_chars": result_max_chars,
                            "creation_origin": creation_origin,
                            "created_by": socket.gethostname().split(".")[0].lower(),
                            "bind_repository": bind_repository,
                        }
                        if repository is not None:
                            payload["repository"] = repository
                        if assigned_to is not None:
                            payload["assigned_to"] = assigned_to
                        ok, res = post_task_to_rheingold(rheingold_url, payload)
                        if ok and "id" in res:
                            task_id = res["id"]
                            with self._get_db() as conn:
                                ensure_task_due_date(conn)
                                ensure_task_slot_columns(conn)
                                ensure_task_creation_origin(conn)
                                ensure_task_result_contract_columns(conn)
                                existing = assert_local_task_id_available(
                                    conn, task_id, title
                                )
                                if existing is None:
                                    conn.execute(f"""
                                        INSERT INTO tasks
                                            (id, title, priority, category, description, status, due_date, required_model, assigned_slot, result_max_chars, created_at, source, creation_origin{assignment_column})
                                        VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, datetime('now'), ?, ?{assignment_value})
                                    """, (task_id, title, priority, category, description, due_date, required_model, assigned_slot, result_max_chars, f"rheingold:{rheingold_url}", creation_origin, *assignment_params))
                                else:
                                    # Existing mirrors are acknowledgements, never a
                                    # licence to overwrite a local or leased task.
                                    current = conn.execute(
                                        "SELECT priority, category, description, due_date, "
                                        "required_model, assigned_slot, result_max_chars, source, creation_origin, "
                                        "assigned_to FROM tasks WHERE id = ?", (task_id,)
                                    ).fetchone()
                                    expected = (priority, category, description, due_date,
                                        required_model, assigned_slot, result_max_chars,
                                        f"rheingold:{rheingold_url}", creation_origin)
                                    if tuple(current[:9]) != expected or (assigned_to is not None and current[9] != assigned_to):
                                        raise RheingoldTaskCollision("Bestehende lokale Task stimmt nicht mit dem Lead-ACK überein; unverändert erhalten")
                                conn.commit()

                            due_text = f" (fällig: {due_date})" if due_date else ""
                            return True, f"[OK] Task #{task_id} via Rheingold-Lead ({rheingold_url}) erstellt: {title}{due_text}"
                        elif force_remote:
                            return False, f"Fehler bei Rheingold-Übertragung: {res.get('error', 'Server-Fehler')}"
                    elif force_remote:
                        return False, "Rheingold-Server nicht erreichbar (--remote erfordert Verbindung)."

                # Fallback offline (oder erzwungen): Staging mit Hash, niemals Integer-ID
                draft_hash = generate_draft_hash(title, category)
                with self._get_db() as conn:
                    ensure_task_due_date(conn)
                    ensure_task_slot_columns(conn)
                    ensure_task_creation_origin(conn)
                    ensure_task_result_contract_columns(conn)
                    min_id = conn.execute("SELECT MIN(id) FROM tasks WHERE id < 0").fetchone()[0]
                    draft_id = (min_id - 1) if (min_id is not None and min_id < 0) else -1
                    conn.execute(f"""
                        INSERT INTO tasks
                            (id, title, priority, category, description, status, due_date, required_model, assigned_slot, result_max_chars, created_at, source, creation_origin{assignment_column})
                        VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, datetime('now'), ?, ?{assignment_value})
                    """, (draft_id, title, priority, category, description, due_date, required_model, assigned_slot, result_max_chars, draft_hash, creation_origin, *assignment_params))
                    conn.commit()

                due_text = f" (fällig: {due_date})" if due_date else ""
                return True, (
                    f"[OFFLINE] Task als Entwurf {draft_hash} (ID {draft_id}) im lokalen Bachgrund gespeichert:\n"
                    f"  {title}{due_text}\n"
                    f"  (Wird bei erreichbarem Rheingold-Server automatisch synchronisiert via 'bach task sync')"
                )
            except RheingoldTaskCollision as e:
                return False, f"[COLLISION] {e}"
            except Exception as e:
                if force_remote:
                    return False, f"Rheingold-Fehler: {e}"
        elif _maintenance_request is None and "--offline" in args:
            # Expliziter Offline-Entwurf auch im isolierten Modus
            draft_hash = generate_draft_hash(title, category)
            with self._get_db() as conn:
                ensure_task_due_date(conn)
                ensure_task_slot_columns(conn)
                ensure_task_creation_origin(conn)
                ensure_task_result_contract_columns(conn)
                min_id = conn.execute("SELECT MIN(id) FROM tasks WHERE id < 0").fetchone()[0]
                draft_id = (min_id - 1) if (min_id is not None and min_id < 0) else -1
                conn.execute(f"""
                    INSERT INTO tasks
                        (id, title, priority, category, description, status, due_date, required_model, assigned_slot, result_max_chars, created_at, source, creation_origin{assignment_column})
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, datetime('now'), ?, ?{assignment_value})
                """, (draft_id, title, priority, category, description, due_date, required_model, assigned_slot, result_max_chars, draft_hash, creation_origin, *assignment_params))
                conn.commit()

            due_text = f" (fällig: {due_date})" if due_date else ""
            return True, (
                f"[OFFLINE] Task als Entwurf {draft_hash} (ID {draft_id}) im lokalen Bachgrund gespeichert:\n"
                f"  {title}{due_text}\n"
                f"  (Wird bei erreichbarem Rheingold-Server automatisch synchronisiert via 'bach task sync')"
            )

        local_connection = self._get_db() if _maintenance_request is None else producer.create_connection(
            _maintenance_request, self, {
                "title": title, "priority": priority, "category": category, "description": description,
                "due_date": due_date, "required_model": required_model, "assigned_slot": assigned_slot,
                "result_max_chars": result_max_chars, "assigned_to": assigned_to,
                "creation_origin": creation_origin,
            })
        with local_connection as conn:
            ensure_task_due_date(conn)
            ensure_task_slot_columns(conn)
            ensure_task_creation_origin(conn)
            ensure_task_result_contract_columns(conn)
            if _maintenance_request is not None:
                existing_id = producer.existing_creation(conn, _maintenance_request)
                if existing_id is not None:
                    return True, f"[OK] Task {existing_id} bereits nativ angelegt: {title}"
            cursor = conn.execute(f"""
                INSERT INTO tasks
                    (title, priority, category, description, status, due_date, required_model, assigned_slot, result_max_chars, created_at, creation_origin{assignment_column})
                VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, datetime('now'), ?{assignment_value})
            """, (title, priority, category, description, due_date, required_model, assigned_slot, result_max_chars, creation_origin, *assignment_params))
            task_id = cursor.lastrowid
            db_file = next(
                (row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"),
                None,
            )
            if _maintenance_request is not None:
                producer._record_intent(conn, _maintenance_request, task_id)
            conn.commit()

        binding_text = ""
        if _maintenance_request is None and bind_repository:
            from ._services.chat.worker_repo_registry import try_auto_enroll_created_task
            binding = try_auto_enroll_created_task(
                task_id,
                db_path=db_file,
                repository=repository,
                operator="operator:bach-task-cli",
            )
            if binding.get("state") in {"enrolled", "already_bound"}:
                binding_text = f" (Repo: {binding['repository']})"

        # Hook: after_task_create
        try:
            from core.hooks import hooks
            hooks.emit('after_task_create', {
                'task_id': task_id, 'title': title,
                'priority': priority, 'category': category,
                'due_date': due_date,
                'required_model': required_model, 'assigned_slot': assigned_slot,
                'result_max_chars': result_max_chars,
                **({'assigned_to': assigned_to} if assigned_to is not None else {}),
            })
        except Exception:
            pass

        due_text = f" (fällig: {due_date})" if due_date else ""
        return True, f"[OK] Task {task_id} erstellt: {title}{due_text}{binding_text}"

    def _review_backfill(self, args: List[str]) -> Tuple[bool, str]:
        """Local controller backfill: at most --limit new review tasks per run."""
        usage = "Usage: bach task review-backfill [--limit 1..100] [--first <id,id,...>]"
        limit, first, index = 10, (), 0
        try:
            while index < len(args):
                if args[index] == "--limit" and index + 1 < len(args):
                    limit = int(args[index + 1])
                elif args[index] == "--first" and index + 1 < len(args):
                    first = tuple(int(value) for value in args[index + 1].split(",") if value)
                else:
                    return False, usage
                index += 2
        except ValueError:
            return False, usage
        from ._services.worker_result_review import prepare_pending_review_tasks
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        try:
            conn.row_factory = sqlite3.Row
            prepared = prepare_pending_review_tasks(conn, limit=limit, first=first)
        except ValueError:
            return False, usage
        finally:
            conn.close()
        if not prepared:
            return True, "Keine neue Review-Aufgabe angelegt"
        return True, "\n".join(f"Task #{item['target_task_id']}: Review-Aufgabe #{item['review_task_id']} angelegt"
                               for item in prepared)

    def _result_policy(self, args: List[str]) -> Tuple[bool, str]:
        """Read the canonical completion decision without creating or changing a DB."""
        usage = "Usage: bach task result-policy <id> [--json]"
        if len(args) not in (1, 2) or (len(args) == 2 and args[1] != "--json"):
            return False, usage
        try:
            task_id = int(args[0])
            if task_id <= 0:
                return False, usage
        except ValueError:
            return False, usage
        json_output = "--json" in args
        try:
            from ._services.worker_completion_policy import evaluate_current_result
            # URI mode=ro also prevents sqlite from creating an absent database.
            uri = Path(self.db_path).resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=1")
                result = evaluate_current_result(conn, task_id)
            finally:
                conn.close()
        except (ImportError, sqlite3.Error, ValueError, RuntimeError) as exc:
            reason = ("completion_service_unavailable" if isinstance(exc, ImportError)
                      else "completion_read_unavailable")
            if json_output:
                return False, json.dumps({
                    "schema": "bach.worker-completion-evaluation.v1",
                    "availability": "unavailable", "task_id": task_id,
                    "decision": None, "reason": reason,
                }, ensure_ascii=False, indent=2)
            return False, "Abschlussprüfung nicht verfügbar; kein Task wurde geändert."
        if json_output:
            # Successful observation is not permission to finish the task.
            return True, json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        decision = result.get("decision") or {}
        state = decision.get("state") or result.get("availability", "unavailable")
        reason = decision.get("reason") or result.get("reason", "unavailable")
        return True, (f"Task #{task_id} · Abschlussprüfung: {state}\n"
                      f"Grund: {reason}\n"
                      "Nur gelesen; kein Taskabschluss oder sonstiger Schreibvorgang.")

    def _result_history(self, args: List[str]) -> Tuple[bool, str]:
        if not args:
            return False, "Usage: bach task result-history <id> [--limit 1-50] [--before EVENT-ID]"
        try:
            task_id = int(args[0]); limit = 20; before = None; i = 1
            while i < len(args):
                if args[i] in ("--limit", "--before") and i + 1 < len(args):
                    value = int(args[i + 1])
                    if args[i] == "--limit": limit = value
                    else: before = value
                    i += 2
                else:
                    return False, f"Unbekannte Option: {args[i]}"
        except ValueError:
            return False, "Task-ID und Historiencursor müssen Ganzzahlen sein"
        try:
            from ._services.task_lease_client import TaskLeaseClient
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                page = client.task_result_history(task_id, before_event_id=before, limit=limit)
            return True, json.dumps(page, ensure_ascii=False, indent=2)
        except Exception as exc:
            return False, f"Result-Historie nicht verfügbar: {exc}"

    def _result_correct(self, args: List[str]) -> Tuple[bool, str]:
        if not args:
            return False, "Usage: bach task result-correct <id> [--note TEXT]"
        try:
            task_id = int(args[0])
        except ValueError:
            return False, "Ungültige Task-ID"
        note = None; i = 1
        while i < len(args):
            if args[i] == "--note" and i + 1 < len(args):
                note = args[i + 1]; i += 2
            elif args[i].startswith("--note="):
                note = args[i].split("=", 1)[1]; i += 1
            else:
                return False, f"Unbekannte Option: {args[i]}"
        if note is None:
            note = input("Korrekturhinweis (1–1200 Zeichen): ")
        if not note.strip() or len(note) > 1200 or "\x00" in note:
            return False, "Korrekturhinweis muss 1 bis 1200 Zeichen enthalten"
        try:
            from getpass import getpass
            from ._services.task_lease_client import TaskLeaseClient
            operator_token = getpass("Result-Operator-Token: ")
            if not operator_token:
                return False, "Korrekturanfrage nicht autorisiert"
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                snapshot = client.task_result_snapshot(task_id, operator_token=operator_token)
                if snapshot.get("operator_capabilities", {}).get("request_correction") is not True:
                    return False, "Dieses Operatorprofil darf Ergebnisse nur annehmen, nicht korrigieren"
                record = snapshot.get("result")
                if not isinstance(record, dict) or record.get("reason") != "awaiting_review":
                    return False, "Nur das aktuelle, noch nicht angenommene Review-Ergebnis kann korrigiert werden"
                print(f"Task #{task_id}; Ergebnis {record['result_id']} · SHA-256 {record['result_sha256']}")
                if input("Korrekturanfrage für genau dieses Ergebnis speichern? [ja/nein] ").strip().casefold() not in {"ja", "j"}:
                    return False, "Korrekturanfrage abgebrochen"
                import uuid
                request = {
                    "result_id": record["result_id"], "result_sha256": record["result_sha256"],
                    "generation": record["generation"], "fence": record["fence"],
                    "task_version": snapshot["task_version"], "status_revision": snapshot["status_revision"],
                    "request_id": str(uuid.uuid4()), "correction_note": note,
                }
                ack = client.request_result_correction(task_id, request, operator_token=operator_token)
            return True, json.dumps(ack, ensure_ascii=False)
        except Exception as exc:
            return False, f"Korrekturanfrage nicht bestätigt: {exc}"

    def _result_service_history(self, args: list[str]) -> tuple[bool, str]:
        if not args:
            return False, "Usage: bach task result-service-history <ID> --service-id SERVICE-ID [--limit 1-50] [--before EVENT-ID]"
        try:
            task_id = int(args[0])
            limit = 20
            before = None
            service_id = None
            i = 1
            while i < len(args):
                if args[i] in ("--limit", "--before", "--service-id") and i + 1 < len(args):
                    option, value = args[i], args[i + 1]
                    if option == "--limit":
                        limit = int(value)
                    elif option == "--before":
                        before = int(value)
                    else:
                        if service_id is not None:
                            return False, "Service-ID darf nur einmal angegeben werden"
                        service_id = value
                    i += 2
                elif args[i].startswith("--service-id="):
                    if service_id is not None:
                        return False, "Service-ID darf nur einmal angegeben werden"
                    service_id = args[i].split("=", 1)[1]
                    i += 1
                else:
                    return False, f"Unbekannte Option: {args[i]}"
            if not service_id:
                return False, "Service-ID ist erforderlich"
            if not _valid_result_service_id(service_id):
                return False, "Service-ID ist ung\u00fcltig"
        except ValueError:
            return False, "Task-ID, Historiencursor und Limit müssen Ganzzahlen sein"
        try:
            from getpass import getpass

            from ._services.task_lease_client import TaskResultServiceClient
            token = getpass("Ergebnis-Service-Credential: ")
            if not token:
                return False, "Service-Historie nicht autorisiert"
            with TaskResultServiceClient.for_task_db(
                    self._get_db, service_id=service_id, service_token=token) as client:
                page = client.task_result_history(task_id, before_event_id=before, limit=limit)
            return True, json.dumps(page, ensure_ascii=False, indent=2)
        except Exception:  # noqa: BLE001 - hide service credentials and provider details at the CLI boundary
            return False, "Service-Historie nicht bestätigt; Anmeldung und Scope prüfen"

    def _result_service_correct(self, args: list[str]) -> tuple[bool, str]:
        if not args:
            return False, "Usage: bach task result-service-correct <ID> --service-id SERVICE-ID [--note TEXT]"
        try:
            task_id = int(args[0])
        except ValueError:
            return False, "Ungültige Task-ID"
        note = None
        service_id = None
        i = 1
        while i < len(args):
            if args[i] == "--service-id" and i + 1 < len(args):
                if service_id is not None:
                    return False, "Service-ID darf nur einmal angegeben werden"
                service_id = args[i + 1]
                i += 2
            elif args[i].startswith("--service-id="):
                if service_id is not None:
                    return False, "Service-ID darf nur einmal angegeben werden"
                service_id = args[i].split("=", 1)[1]
                i += 1
            elif args[i] == "--note" and i + 1 < len(args):
                note = args[i + 1]
                i += 2
            elif args[i].startswith("--note="):
                note = args[i].split("=", 1)[1]
                i += 1
            else:
                return False, f"Unbekannte Option: {args[i]}"
        if not service_id:
            return False, "Service-ID ist erforderlich"
        if not _valid_result_service_id(service_id):
            return False, "Service-ID ist ung\u00fcltig"
        if note is None:
            note = input("Korrekturhinweis (1–1200 Zeichen): ")
        if not note.strip() or len(note) > 1200 or "\x00" in note:
            return False, "Korrekturhinweis muss 1 bis 1200 Zeichen enthalten"
        try:
            from getpass import getpass

            from ._services.task_lease_client import TaskResultServiceClient
            token = getpass("Ergebnis-Service-Credential: ")
            if not token:
                return False, "Service-Korrektur nicht autorisiert"
            with TaskResultServiceClient.for_task_db(
                    self._get_db, service_id=service_id, service_token=token) as client:
                snapshot = client.task_result_snapshot(task_id)
                capabilities = snapshot["service_capabilities"]
                if capabilities["actions"].get("correction") is not True:
                    return False, "Dieses Serviceprofil darf Ergebnisse nicht korrigieren"
                record = snapshot.get("result")
                if (snapshot.get("status") != "review" or not isinstance(record, dict)
                        or record.get("reason") != "awaiting_review"):
                    return False, "Nur das aktuelle, noch nicht angenommene Review-Ergebnis kann korrigiert werden"
                print(f"Task #{task_id}; Ergebnis {record['result_id']} · SHA-256 {record['result_sha256']}")
                if input("Korrekturanfrage für genau dieses Ergebnis speichern? [ja/nein] ").strip().casefold() not in {"ja", "j"}:
                    return False, "Korrekturanfrage abgebrochen"
                import uuid
                request = {
                    "result_id": record["result_id"], "result_sha256": record["result_sha256"],
                    "generation": record["generation"], "fence": record["fence"],
                    "task_version": snapshot["task_version"], "status_revision": snapshot["status_revision"],
                    "request_id": str(uuid.uuid4()), "correction_note": note,
                }
                ack = client.request_result_correction(
                    task_id, request, service_revision=capabilities["revision"])
            return True, json.dumps(ack, ensure_ascii=False)
        except Exception:  # noqa: BLE001 - hide service credentials and provider details at the CLI boundary
            return False, "Service-Korrekturanfrage nicht bestätigt; Ergebnis unverändert neu laden"

    def _result_service_accept(self, args: list[str]) -> tuple[bool, str]:
        if not args:
            return False, "Usage: bach task result-service-accept <ID> --service-id SERVICE-ID"
        try:
            task_id = int(args[0])
        except ValueError:
            return False, "Ungültige Task-ID"
        service_id = None
        i = 1
        while i < len(args):
            if args[i] == "--service-id" and i + 1 < len(args):
                if service_id is not None:
                    return False, "Service-ID darf nur einmal angegeben werden"
                service_id = args[i + 1]
                i += 2
            elif args[i].startswith("--service-id="):
                if service_id is not None:
                    return False, "Service-ID darf nur einmal angegeben werden"
                service_id = args[i].split("=", 1)[1]
                i += 1
            else:
                return False, f"Unbekannte Option: {args[i]}"
        if not service_id:
            return False, "Service-ID ist erforderlich"
        if not _valid_result_service_id(service_id):
            return False, "Service-ID ist ung\u00fcltig"
        try:
            from getpass import getpass

            from ._services.task_lease_client import TaskResultServiceClient
            token = getpass("Ergebnis-Service-Credential: ")
            if not token:
                return False, "Service-Abnahme nicht autorisiert"
            with TaskResultServiceClient.for_task_db(
                    self._get_db, service_id=service_id, service_token=token) as client:
                snapshot = client.task_result_snapshot(task_id)
                capabilities = snapshot["service_capabilities"]
                if capabilities["actions"].get("accept") is not True:
                    return False, "Dieses Serviceprofil darf Ergebnisse nicht annehmen"
                record = snapshot.get("result")
                if (snapshot.get("status") != "review" or not isinstance(record, dict)
                        or record.get("reason") != "awaiting_review"):
                    return False, "Nur ein aktuelles, noch nicht angenommenes Review-Ergebnis kann angenommen werden"
                print(f"Task #{task_id}; Ergebnis {record['result_id']} · SHA-256 {record['result_sha256']}")
                if input("Genau dieses Ergebnis annehmen? [ja/nein] ").strip().casefold() not in {"ja", "j"}:
                    return False, "Ergebnisabnahme abgebrochen"
                ack = client.accept_result(
                    task_id, result_id=record["result_id"], digest=record["result_sha256"],
                    task_version=snapshot["task_version"], status_revision=snapshot["status_revision"],
                    service_revision=capabilities["revision"],
                )
            return True, json.dumps(ack, ensure_ascii=False)
        except Exception:  # noqa: BLE001 - hide service credentials and provider details at the CLI boundary
            return False, "Service-Ergebnisabnahme nicht bestätigt; Ergebnisstatus neu laden"

    @staticmethod
    def _normalize_due_date(value: str) -> Optional[str]:
        """Validiert das Routinika-kompatible ISO-Datumsformat."""
        try:
            normalized = datetime.strptime(value, "%Y-%m-%d").date().isoformat()
            return normalized if value == normalized else None
        except (TypeError, ValueError):
            return None
    
    def _propagate_to_rheingold_lead(self, conn, task_id, existing_row, payload):
        """Lead-first-Routing für Remote-Tasks (edit/assign/claim/done).

        None = lokal weiter (kein Remote-Pfad / kein Worker-Modus).
        (True, remote_row) = Lead-Mutation per Readback bestätigt.
        (False, meldung) = Fail-Closed (Lead unerreichbar) oder Kollision.

        Jeder Ausgang des Remote-Pfads wird als ``remote_write`` in
        ``task_history`` auditiert (changed_by='rheingold-lead'). Nach
        bestätigtem Readback wird die lokale Provenienz (source/
        creation_origin) nachgezogen, damit die Zeile dauerhaft als
        remote-verwaltet gilt.
        """
        if not task_row_is_remote_managed(existing_row.get("source"), existing_row.get("creation_origin")):
            return None
        if get_lead_config()["mode"] != "worker":
            return None

        payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)

        def _short(value, limit=500):
            """Kürzt Audit-Werte auf eine speicherbare Länge."""
            text = "" if value is None else str(value)
            return text if len(text) <= limit else text[: max(limit - 3, 0)] + "..."

        def _audit_lead_route(field_changed, old_value, new_value):
            """Protokolliert einen Schritt des Lead-Routings (best effort)."""
            try:
                now = conn.execute("SELECT datetime('now')").fetchone()[0]
                conn.execute(
                    "INSERT INTO task_history "
                    "(task_id, action, field_changed, old_value, new_value, changed_by, changed_at) "
                    "VALUES (?, 'remote_write', ?, ?, ?, 'rheingold-lead', ?)",
                    (
                        task_id,
                        _short(field_changed, 120),
                        _short(old_value),
                        _short(new_value),
                        now,
                    ),
                )
                conn.commit()
            except sqlite3.Error:
                pass

        base = get_rheingold_url()
        if base is None:
            _audit_lead_route(
                "lead_route:blocked", payload_json, "Lead unerreichbar (Fail-Closed)"
            )
            return (False, f"[BLOCKED] Lead unerreichbar, Remote-Task {task_id} nicht lokal geändert (Fail-Closed)")
        ok, body = mutate_task_on_rheingold(base, task_id, payload)
        if not ok:
            detail = body.get("error", body) if isinstance(body, dict) else body
            _audit_lead_route(
                "lead_route:error",
                payload_json,
                f"Mutation fehlgeschlagen: {detail}",
            )
            return (False, f"[ERROR] Remote-Task {task_id}: Lead-Mutation fehlgeschlagen ({detail})")
        remote = readback_task_from_rheingold(base, task_id)
        if remote is None:
            _audit_lead_route(
                "lead_route:collision", payload_json, "Readback fehlgeschlagen"
            )
            return (False, f"[COLLISION] Task {task_id}: Lead-Readback fehlgeschlagen, keine lokale Änderung")
        for field, value in payload.items():
            if str(remote.get(field)) != str(value):
                _audit_lead_route(
                    f"lead_route:collision:{field}",
                    remote.get(field),
                    value,
                )
                return (False, f"[COLLISION] Task {task_id}: Lead-Readback weicht ab ({field}='{remote.get(field)}' != '{value}'), keine lokale Änderung")

        # Provenienz nachziehen: die Zeile gehört jetzt nachweislich dem Lead.
        old_source = existing_row.get("source")
        provenance_source = old_source
        if not (isinstance(provenance_source, str) and provenance_source.startswith("rheingold:")):
            provenance_source = f"rheingold:{base}"
        old_origin = existing_row.get("creation_origin")
        try:
            ensure_task_creation_origin(conn)
            conn.execute(
                "UPDATE tasks SET source = ?, creation_origin = 'remote' WHERE id = ?",
                (provenance_source, task_id),
            )
            conn.commit()
        except sqlite3.Error as exc:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            _audit_lead_route("lead_route:provenance_failed", payload_json, exc)
            return (False, f"[ERROR] Task {task_id}: Lead bestätigt, aber lokale Provenienz nicht schreibbar ({exc})")

        if provenance_source != old_source:
            _audit_lead_route("source", old_source, provenance_source)
        if old_origin != "remote":
            _audit_lead_route("creation_origin", old_origin, "remote")
        try:
            existing_row["source"] = provenance_source
            existing_row["creation_origin"] = "remote"
        except (TypeError, KeyError):
            # sqlite3.Row o. Ä. ist unveränderlich - Aufrufer liest dann neu.
            pass
        return (True, remote)

    def _edit(self, args: List[str], dry_run: bool = False) -> Tuple[bool, str]:
        """Task bearbeiten - Titel, Beschreibung, Kategorie, Zuweisung aendern"""
        if not args:
            return False, "Usage: bach task edit <id> [--title TEXT] [--description TEXT] [--category TEXT] [--assigned NAME] [--required-model MODEL] [--assigned-slot SLOT]"
        
        # ID extrahieren
        try:
            task_id = int(args[0])
        except ValueError:
            return False, f"Ungueltige Task-ID: {args[0]}"
        
        # Optionen parsen
        title = None
        description = None
        category = None
        assigned_to = None
        required_model = None
        assigned_slot = None
        result_max_chars = None
        result_max_chars_set = False
        slot_fields_set = set()
        
        i = 1
        while i < len(args):
            if args[i] in ["--title", "-t"] and i + 1 < len(args):
                title = self._sanitize_title(args[i + 1])
                i += 2
            elif args[i] in ["--description", "-d"] and i + 1 < len(args):
                description = args[i + 1]
                i += 2
            elif args[i] in ["--category", "-c"] and i + 1 < len(args):
                category = args[i + 1]
                i += 2
            elif args[i] in ["--assigned", "-a"] and i + 1 < len(args):
                assigned_to = args[i + 1].lower()
                i += 2
            elif args[i] == "--result-max-chars":
                if i + 1 >= len(args):
                    return False, "Fehler: --result-max-chars erwartet 1 bis 3000 oder 'none'"
                raw = args[i + 1].strip().lower()
                result_max_chars_set = True
                if raw == "none":
                    result_max_chars = None
                else:
                    try:
                        result_max_chars = int(raw)
                    except ValueError:
                        return False, "Fehler: --result-max-chars erwartet 1 bis 3000 oder 'none'"
                    if not 1 <= result_max_chars <= 3000:
                        return False, "Fehler: --result-max-chars muss zwischen 1 und 3000 liegen"
                i += 2
            elif args[i].startswith("--result-max-chars="):
                raw = args[i].split("=", 1)[1].strip().lower()
                result_max_chars_set = True
                if raw == "none":
                    result_max_chars = None
                else:
                    try:
                        result_max_chars = int(raw)
                    except ValueError:
                        return False, "Fehler: --result-max-chars erwartet 1 bis 3000 oder 'none'"
                    if not 1 <= result_max_chars <= 3000:
                        return False, "Fehler: --result-max-chars muss zwischen 1 und 3000 liegen"
                i += 1
            elif args[i] in ("--required-model", "--assigned-slot"):
                if i + 1 >= len(args):
                    return False, f"Fehler: {args[i]} erwartet einen Wert"
                field = args[i][2:].replace("-", "_")
                slot_fields_set.add(field)
                if field == "required_model":
                    required_model = args[i + 1].strip() or None
                else:
                    assigned_slot = args[i + 1].strip() or None
                i += 2
            elif args[i].startswith(("--required-model=", "--assigned-slot=")):
                field = args[i].split("=", 1)[0][2:].replace("-", "_")
                slot_fields_set.add(field)
                value = args[i].split("=", 1)[1].strip() or None
                if field == "required_model":
                    required_model = value
                else:
                    assigned_slot = value
                i += 1
            else:
                i += 1
        
        # Pruefen ob mindestens eine Option angegeben wurde
        if title is None and description is None and category is None and assigned_to is None and not slot_fields_set and not result_max_chars_set:
            return False, "Mindestens eine Option angeben: --title, --description, --category, --assigned, --required-model, --assigned-slot, --result-max-chars"
        
        with self._get_db() as conn:
            if slot_fields_set:
                ensure_task_slot_columns(conn)
            if result_max_chars_set:
                ensure_task_result_contract_columns(conn)
            # Pruefen ob Task existiert
            existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not existing:
                return False, f"Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}"
            existing_row = dict(existing)

            # field_values: {DB-Spalte: neuer_wert} fuer apply_task_field_changes
            # (T-20260906-833218904 -- schliesst dieselbe task_history-Luecke wie
            # server.py/headless.py; siehe hub/task_audit.py).
            field_values = {}
            changes = []

            if title is not None:
                field_values["title"] = title
                changes.append(f"Titel -> {title[:40]}...")

            if description is not None:
                field_values["description"] = description
                changes.append(f"Beschreibung aktualisiert ({len(description)} Zeichen)")

            if category is not None:
                field_values["category"] = category
                changes.append(f"Kategorie -> {category}")

            if assigned_to is not None:
                field_values["assigned_to"] = assigned_to
                changes.append(f"Zugewiesen -> {assigned_to}")

            if "required_model" in slot_fields_set:
                field_values["required_model"] = required_model
                changes.append(f"Modell -> {required_model or 'frei'}")
            if "assigned_slot" in slot_fields_set:
                field_values["assigned_slot"] = assigned_slot
                changes.append(f"Slot -> {assigned_slot or 'frei'}")
            if result_max_chars_set:
                field_values["result_max_chars"] = result_max_chars
                changes.append(f"Ergebnislimit -> {result_max_chars if result_max_chars is not None else 'keine zusätzliche Begrenzung'}")

            # now ueber SQLite (nicht Python-datetime): task.py nutzt durchgaengig
            # datetime('now') (UTC) fuer created_at/updated_at -- ein Python-seitiges
            # datetime.now().isoformat() (lokale Zeit) wuerde dieselbe Zeile inkonsistent
            # stempeln.
            now = conn.execute("SELECT datetime('now')").fetchone()[0]
            route = self._propagate_to_rheingold_lead(conn, task_id, existing_row, field_values)
            if route is not None and not route[0]:
                return False, route[1]
            apply_task_field_changes(conn, task_id, existing_row, field_values,
                                      changed_by="cli-task", now=now)
            conn.commit()

        return True, f"[OK] Task {task_id} bearbeitet: {', '.join(changes)}"
    
    def _reap(self, args: List[str]) -> Tuple[bool, str]:
        """Stale in_progress-Tasks bereinigen und auf pending zuruecksetzen."""
        lease_seconds = 1800
        for arg in args:
            if arg.startswith("--lease="):
                try:
                    lease_seconds = int(arg.split("=", 1)[1])
                except ValueError:
                    pass
        with self._get_db() as conn:
            reaped = reap_stale_in_progress_tasks(conn, lease_seconds=lease_seconds)
            if reaped:
                conn.commit()
                return True, f"[OK] {len(reaped)} abgelaufene in_progress-Tasks zurueckgesetzt: {reaped}"
            return True, "[OK] Keine abgelaufenen in_progress-Tasks gefunden"

    def _list(self, args: List[str]) -> Tuple[bool, str]:
        """Tasks auflisten"""
        status_filter = "pending"
        filter_text = None
        assigned_filter = None
        unassigned_only = False
        status_aliases = {
            "all": None,
            "done": "done",
            "pending": "pending",
            "open": "open",
            "blocked": "blocked",
            "in_progress": "in_progress",
            "in-progress": "in_progress",
            "completed": "completed",
            "cancelled": "cancelled",
            "review": "review",
            "archived": "archived",
        }
        limit = None  # None = alles; mit --limit wird die Kappung sichtbar gemeldet
        
        i = 0
        while i < len(args):
            arg = args[i]
            normalized_arg = arg.lower()
            if normalized_arg in status_aliases:
                status_filter = status_aliases[normalized_arg]
            elif arg == "--limit" or arg.startswith("--limit="):
                if "=" in arg:
                    raw = arg.split("=", 1)[1]
                else:
                    raw = args[i + 1] if i + 1 < len(args) else ""
                    i += 1
                if not raw.isdigit() or int(raw) < 1:
                    return False, "--limit muss eine positive Zahl sein"
                limit = int(raw)
            elif not arg.startswith("-"):
                return False, (
                    f"Unbekannter Status-Filter '{arg}'. Erlaubt: "
                    + ", ".join(sorted(status_aliases))
                )
            elif arg.startswith("--filter="):
                filter_text = arg[9:]
            elif arg == "--filter" and i + 1 < len(args):
                filter_text = args[i + 1]
                i += 1
            elif arg.startswith("--assigned="):
                assigned_filter = arg[11:].upper()
            elif arg == "--assigned" and i + 1 < len(args):
                assigned_filter = args[i + 1].upper()
                i += 1
            elif arg == "--unassigned":
                unassigned_only = True
            i += 1
        
        # Query aufbauen
        conditions = []
        params = []
        
        if status_filter == "open":
            conditions.append("status IN ('pending', 'open', 'in_progress')")
        elif status_filter == "pending":
            conditions.append("status IN ('pending', 'open')")
        elif status_filter == "completed":
            conditions.append("status IN ('done', 'completed')")
        elif status_filter:
            conditions.append("status = ?")
            params.append(status_filter)
        
        if filter_text:
            conditions.append("title LIKE ?")
            params.append(f"%{filter_text}%")
        
        if assigned_filter:
            conditions.append("(UPPER(assigned_to) = ? OR UPPER(delegated_to) = ?)")
            params.extend([assigned_filter, assigned_filter])
        
        if unassigned_only:
            conditions.append("(assigned_to IS NULL OR assigned_to = '') AND (delegated_to IS NULL OR delegated_to = '')")
        
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        
        with self._get_db() as conn:
            due_select = ", due_date" if task_has_due_date(conn) else ", NULL AS due_date"
            rows = conn.execute(f"""
                SELECT id, priority, title, status, category, assigned_to,
                       delegated_to, depends_on {due_select}
                FROM tasks 
                WHERE {where_clause}
                ORDER BY priority, id
            """, params).fetchall()
            
            # Tasks in Liste umwandeln und Abhängigkeiten prüfen
            task_list = []
            for r in rows:
                item = dict(r)
                dependency_state = inspect_task_dependencies(conn, item['depends_on'])
                item['is_blocked_by_dep'] = dependency_state['blocked']
                item['invalid_dependencies'] = dependency_state['invalid']
                task_list.append(item)
        
        if not task_list:
            filter_desc = []
            if status_filter:
                filter_desc.append(f"Status: {status_filter}")
            if assigned_filter:
                filter_desc.append(f"Assigned: {assigned_filter}")
            if unassigned_only:
                filter_desc.append("Unassigned")
            return True, f"Keine Tasks gefunden ({', '.join(filter_desc) or 'alle'})"
        
        # Header
        header_parts = [status_filter or 'alle']
        if assigned_filter:
            header_parts.append(f"→{assigned_filter}")
        if unassigned_only:
            header_parts.append("unassigned")
        
        lines = [f"\n[TASKS] Tasks ({', '.join(header_parts)}):\n"]
        total = len(task_list)
        if limit is not None:
            task_list = task_list[:limit]
        for t in task_list:
            # Partner-Anzeige
            partner = t['assigned_to'] or t['delegated_to'] or ""
            partner_suffix = f" →{partner}" if partner else ""
            blocked_mark = " (BLOCKED)" if t['is_blocked_by_dep'] else ""
            invalid_mark = ""
            if t['invalid_dependencies']:
                invalid_mark = (
                    " (INVALID depends_on: "
                    + ", ".join(t['invalid_dependencies'])
                    + ")"
                )
            due_suffix = f" (bis {t['due_date']})" if t['due_date'] else ""
            if t['id'] < 0:
                lines.append(
                    f"  [DRAFT {t['id']}] {t['priority']} {t['title'][:50]} (lokaler Entwurf)"
                    f"{partner_suffix}{due_suffix}{blocked_mark}{invalid_mark}"
                )
            else:
                lines.append(
                    f"  [{t['id']}] {t['priority']} {t['title'][:50]}"
                    f"{partner_suffix}{due_suffix}{blocked_mark}{invalid_mark}"
                )
        
        if total > len(task_list):
            lines.append(f"\n  ... {total - len(task_list)} weitere (gesamt {total}; --limit erhöhen)")
        return True, "\n".join(lines)

    def _sync(self, args: List[str]) -> Tuple[bool, str]:
        """Offene lokale Entwürfe an Rheingold übertragen und Server-Zustand spiegeln."""
        lead_cfg = get_lead_config()
        if lead_cfg["mode"] == "isolated":
            return False, "BACH läuft im isolierten Modus (kein Lead konfiguriert). Nutze 'bach task lead set <url>' zur Anbindung."
        if lead_cfg["mode"] == "lead":
            return True, "[INFO] Dieser Host ist selbst der Rheingold-Lead. Kein Upstream-Sync erforderlich."

        url = get_rheingold_url(timeout=2.0)
        if not url:
            return False, f"Rheingold-Lead ({lead_cfg.get('lead_url', 'unbekannt')}) ist offline oder nicht erreichbar."

        with self._get_db() as conn:
            promoted = sync_drafts_to_rheingold(conn, url)
            inserted, updated = pull_tasks_from_rheingold(conn, url)

        lines = [f"[OK] Synchronisation mit Rheingold ({url}) abgeschlossen:"]
        if promoted:
            lines.append(f"  • {len(promoted)} Entwürfe befördert:")
            for p in promoted:
                lines.append(f"    - {p['draft_hash']} -> Task #{p['new_id']}: {p['title']}")
        else:
            lines.append("  • 0 offene lokale Entwürfe.")

        lines.append(f"  • Server-Bachgrund gespiegelt: {inserted} neu importiert, {updated} aktualisiert.")
        return True, "\n".join(lines)

    def _pull(self, args: List[str]) -> Tuple[bool, str]:
        """Tasks vom Rheingold-Lead in den lokalen Bachgrund spiegeln."""
        lead_cfg = get_lead_config()
        if lead_cfg["mode"] == "isolated":
            return False, "BACH läuft im isolierten Modus (kein Lead konfiguriert). Nutze 'bach task lead set <url>'."
        if lead_cfg["mode"] == "lead":
            return True, "[INFO] Dieser Host ist selbst der Rheingold-Lead."

        url = get_rheingold_url(timeout=2.0)
        if not url:
            return False, f"Rheingold-Lead ({lead_cfg.get('lead_url', 'unbekannt')}) ist nicht erreichbar."

        with self._get_db() as conn:
            inserted, updated = pull_tasks_from_rheingold(conn, url)

        return True, f"[OK] Lokaler Bachgrund gespiegelt von Rheingold ({url}): {inserted} neu importiert, {updated} aktualisiert."

    def _lead(self, args: List[str]) -> Tuple[bool, str]:
        """Rheingold Lead-Konfiguration anzeigen oder festlegen (show|set|clear)."""
        if not args or args[0] in ("show", "status"):
            cfg = get_lead_config()
            mode = cfg["mode"]
            url = cfg.get("lead_url")
            reachability = ""
            if mode == "worker" and url:
                active = get_rheingold_url(timeout=1.0)
                reachability = f" [Online: {active}]" if active else " [Offline / Nicht erreichbar]"
            return True, (
                f"Rheingold Federation Status:\n"
                f"  Modus:       {mode.upper()}\n"
                f"  Lead-URL:    {url or 'keine (isoliert)'}{reachability}\n"
                f"  Config-Pfad: {LEAD_CONFIG_FILE}"
            )

        sub = args[0].lower()
        if sub == "set" and len(args) > 1:
            url = args[1]
            p = set_lead_url(url)
            return True, f"[OK] Rheingold-Lead auf {url} gesetzt.\nGespeichert in: {p}"
        elif sub in ("clear", "unset", "isolated"):
            clear_lead_config()
            return True, "[OK] Lead-Konfiguration gelöscht. BACH operiert nun im isolierten Standalone-Modus."
        else:
            return False, "Usage: bach task lead [show | set <url> | clear]"
    
    def _done(self, args: List[str], dry_run: bool = False) -> Tuple[bool, str]:
        """Task(s) als erledigt markieren - Multi-ID Support"""
        ids, rest = self._parse_ids(args)
        
        if not ids:
            return False, "Usage: bach task done <id> [id2 id3...] [--note TEXT]"
        
        note = self._get_note(rest)
        results = []
        
        with self._get_db() as conn:
            for task_id in ids:
                # Pruefen ob Task existiert
                existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if not existing:
                    results.append(f"[WARN] Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}")
                    continue
                existing_row = dict(existing)

                route = self._propagate_to_rheingold_lead(conn, task_id, existing_row, {"status": "done"})
                if route is not None and not route[0]:
                    results.append(route[1])
                    continue

                # Task als done markieren -- apply_task_field_changes setzt completed_at
                # automatisch (T-20260906-833218904: 'done' ist Teil von
                now = conn.execute("SELECT datetime('now')").fetchone()[0]
                try:
                    apply_task_field_changes(conn, task_id, existing_row, {"status": "done"},
                                              changed_by="cli-task", now=now)
                except ValueError as exc:
                    results.append(f"[BLOCKED] {exc}")
                    continue

                # Note speichern falls vorhanden
                if note:
                    conn.execute("""
                        UPDATE tasks SET description =
                            CASE WHEN description IS NULL OR description = ''
                            THEN ? ELSE description || char(10) || char(10) || ? END
                        WHERE id = ?
                    """, (f"[DONE] {note}", f"[DONE] {note}", task_id))

                results.append(f"[OK] Task {task_id} erledigt!")

                # Hook: after_task_done
                try:
                    from core.hooks import hooks
                    hooks.emit('after_task_done', {
                        'task_id': task_id, 'title': existing_row['title']
                    })
                    # Interceptor-Meldungen sichtbar machen (Stufe 6)
                    for hr in (getattr(hooks, 'last_interceptor_results', None) or []):
                        results.append(str(hr))
                except Exception:
                    pass

                # T-20261108-1360 (#1360): Auto-Unblock -- Tasks, deren saemtliche
                # depends_on-Vorgaenger jetzt erledigt sind, automatisch entblocken.
                # Kriterium identisch zur dynamischen Blockierungs-Logik
                # (server.py/bach_api.py): alle deps haben status='done'.
                # allow_reopen=True zwingend: Terminal-Park-Guard in
                # task_audit wuerde Reopen aus 'blocked' sonst ablehnen
                # (Explizit-Unblock-Semantik wie _unblock, auditiert via
                # changed_by='cli-task').
                blocked_cands = conn.execute(
                    "SELECT id, depends_on FROM tasks "
                    "WHERE status = 'blocked' AND depends_on IS NOT NULL"
                ).fetchall()
                for bc in blocked_cands:
                    dep = inspect_task_dependencies(conn, bc['depends_on'])
                    if task_id in dep['ids'] and not dep['blocked']:
                        blocked_row = dict(conn.execute(
                            "SELECT * FROM tasks WHERE id = ?", (bc['id'],)).fetchone())
                        now_unblock = conn.execute("SELECT datetime('now')").fetchone()[0]
                        apply_task_field_changes(conn, bc['id'], blocked_row,
                                                 {"status": "pending"},
                                                 changed_by="cli-task", now=now_unblock,
                                                 allow_reopen=True)
                        results.append(
                            f"[OK] Task {bc['id']} entblockt (Abhaengigkeit {task_id} erledigt)")

            conn.commit()

        return True, "\n".join(results)

    def _claim(self, args: List[str]) -> Tuple[bool, str]:
        """Task exklusiv beanspruchen"""
        ids, rest = self._parse_ids(args)
        if not ids:
            return False, "Usage: bach task claim <id> --by <name> [--lease SECONDS]"

        task_id = ids[0]
        by = None
        lease_seconds = 1800
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg == "--by" and i + 1 < len(rest):
                by = rest[i + 1]
                i += 2
            elif arg.startswith("--by="):
                by = arg.split("=", 1)[1]
                i += 1
            elif arg in ("--lease", "--lease-seconds") and i + 1 < len(rest):
                try:
                    lease_seconds = int(rest[i + 1])
                except ValueError:
                    pass
                i += 2
            elif arg.startswith("--lease="):
                try:
                    lease_seconds = int(arg.split("=", 1)[1])
                except ValueError:
                    pass
                i += 1
            else:
                i += 1

        if not by or not by.strip():
            return False, "Usage-Fehler: --by <name> ist erforderlich. Nutze: bach task claim <id> --by <name> [--lease SECONDS]"

        by = by.strip()
        with self._get_db() as conn:
            existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not existing:
                return False, f"Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}"
            existing_row = dict(existing)
            route = self._propagate_to_rheingold_lead(conn, task_id, existing_row, {"claimed_by": by})
            if route is not None and not route[0]:
                return False, route[1]
            ok = claim_task_atomic(conn, task_id, by, lease_seconds=lease_seconds)
            if ok:
                conn.commit()
                return True, f"[OK] Task {task_id} beansprucht von {by}"
            else:
                return False, f"[CONFLICT] Task {task_id} bereits beansprucht oder nicht mehr offen"

    def _release(self, args: List[str]) -> Tuple[bool, str]:
        """Task-Claim freigeben"""
        ids, rest = self._parse_ids(args)
        if not ids:
            return False, "Usage: bach task release <id> --by <name>"

        task_id = ids[0]
        by = None
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg == "--by" and i + 1 < len(rest):
                by = rest[i + 1]
                i += 2
            elif arg.startswith("--by="):
                by = arg.split("=", 1)[1]
                i += 1
            else:
                i += 1

        if not by or not by.strip():
            return False, "Usage-Fehler: --by <name> ist erforderlich. Nutze: bach task release <id> --by <name>"

        by = by.strip()
        with self._get_db() as conn:
            ok = release_claim(conn, task_id, by)
            if ok:
                conn.commit()
                return True, f"[OK] Task {task_id} Claim von {by} freigegeben"
            else:
                return False, f"[WARN] Task {task_id} nicht in_progress, nicht von {by} beansprucht oder nicht gefunden"

    @staticmethod
    def _parse_single_task_args(args: List[str]) -> Tuple[Optional[int], List[str]]:
        task_id = None
        rest = []
        for arg in args:
            if task_id is None:
                try:
                    task_id = int(arg)
                    continue
                except ValueError:
                    pass
            rest.append(arg)
        return task_id, rest

    @staticmethod
    def _lease_task_version(args):
        for index, arg in enumerate(args):
            if arg.startswith("--task-version="):
                return arg.split("=", 1)[1]
            if arg == "--task-version":
                return args[index + 1] if index + 1 < len(args) else ""
        return None

    def _lease(self, args: List[str]) -> Tuple[bool, str]:
        """Task per Salt-Lease beanspruchen (Vertrag §5.1 / BACH #1722).
        Usage: bach task lease <id> --by <worker_id> [--host <host>] [--ttl <S|M|L|XL>] [--intent <text>]
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task lease <id> --by <worker_id> [--host <host>] [--ttl <S|M|L|XL>] [--intent <text>]"

        by = None
        host = None
        ttl = "M"
        intent = ""
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg == "--by" and i + 1 < len(rest):
                by = rest[i + 1]
                i += 2
            elif arg.startswith("--by="):
                by = arg.split("=", 1)[1]
                i += 1
            elif arg == "--host" and i + 1 < len(rest):
                host = rest[i + 1]
                i += 2
            elif arg.startswith("--host="):
                host = arg.split("=", 1)[1]
                i += 1
            elif arg in ("--ttl", "--profile") and i + 1 < len(rest):
                ttl = rest[i + 1].upper()
                i += 2
            elif arg.startswith("--ttl="):
                ttl = arg.split("=", 1)[1].upper()
                i += 1
            elif arg == "--intent" and i + 1 < len(rest):
                intent = rest[i + 1]
                i += 2
            elif arg.startswith("--intent="):
                intent = arg.split("=", 1)[1]
                i += 1
            else:
                i += 1

        if not by or not by.strip():
            return False, "Usage-Fehler: --by <worker_id> ist erforderlich. Format: <agent>@<host>"

        by = by.strip()
        if not host:
            if "@" in by:
                host = by.rsplit("@", 1)[1]
            else:
                import socket
                host = socket.gethostname()
                by = f"{by}@{host}"

        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                ack = client.acquire(
                    task_id,
                    worker_id=by,
                    host=host,
                    ttl_profile=ttl,
                    intent=intent,
                    task_version=self._lease_task_version(rest),
                )
                return True, (
                    f"[OK] Task {task_id} geleast an {ack.worker_id} (Fence {ack.fence}, "
                    f"Profil {ack.ttl_profile}, Frist bis {ack.expires_at})\n"
                    f"Auftragsversion: {ack.task_version}\n"
                    f"Lease-Capability: {ack.lease_id}"
                )
        except LeaseDeniedError as e:
            return False, f"[CONFLICT] Task {task_id} nicht geclaimt: {e.reason}"
        except LeaseError as e:
            return False, f"[ERROR] Lease-Fehler bei Task {task_id}: {e}"

    def _lease_show(self, args: List[str]) -> Tuple[bool, str]:
        """Holder-Ansicht eines Task-Leases anzeigen (Vertrag §5.2 / BACH #1722).
        Usage: bach task lease-show <id> [--lease-id <uuid>]
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task lease-show <id> [--lease-id <uuid>]"

        lease_id = None
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg == "--lease-id" and i + 1 < len(rest):
                lease_id = rest[i + 1]
                i += 2
            elif arg.startswith("--lease-id="):
                lease_id = arg.split("=", 1)[1]
                i += 1
            else:
                i += 1

        from hub._services.task_lease_client import TaskLeaseClient, LeaseError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                view = client.read(task_id, lease_id=lease_id)
                lines = [
                    f"Task {task_id}: Status={view.status}, Leased={view.leased}, Fence={view.fence}, Legacy={view.legacy}"
                ]
                if view.holder:
                    lines.append(f"Halter: {view.holder.get('worker_id')} auf {view.holder.get('host')}")
                    if view.holder.get("intent"):
                        lines.append(f"Intent: {view.holder.get('intent')}")
                    if view.expires_at:
                        lines.append(f"Ablaufzeit: {view.expires_at}")
                if view.own:
                    lines.append("[EIGENER LEASE BESTÄTIGT]")
                return True, "\n".join(lines)
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _lease_renew(self, args: List[str]) -> Tuple[bool, str]:
        """Task-Lease verlängern (Vertrag §5.3 / BACH #1722).
        Usage: bach task lease-renew <id> --lease-id <uuid> --fence <int>
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task lease-renew <id> --lease-id <uuid> --fence <int>"

        lease_id = None
        fence = None
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg == "--lease-id" and i + 1 < len(rest):
                lease_id = rest[i + 1]
                i += 2
            elif arg.startswith("--lease-id="):
                lease_id = arg.split("=", 1)[1]
                i += 1
            elif arg == "--fence" and i + 1 < len(rest):
                try:
                    fence = int(rest[i + 1])
                except ValueError:
                    pass
                i += 2
            elif arg.startswith("--fence="):
                try:
                    fence = int(arg.split("=", 1)[1])
                except ValueError:
                    pass
                i += 1
            else:
                i += 1

        if not lease_id or fence is None:
            return False, "Usage-Fehler: --lease-id und --fence sind erforderlich"

        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                ack = client.renew(task_id, lease_id=lease_id, fence=fence,
                                   task_version=self._lease_task_version(rest))
                return True, f"[OK] Task {task_id} Lease verlängert bis {ack.expires_at} (Fence {ack.fence})"
        except LeaseDeniedError as e:
            return False, f"[CONFLICT] Verlängerung abgelehnt: {e.reason}"
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _lease_release(self, args: List[str]) -> Tuple[bool, str]:
        """Task-Lease freigeben oder abschließen (Vertrag §5.4 / BACH #1722).
        Usage: bach task lease-release <id> --lease-id <uuid> --fence <int> [--outcome done|return|blocked|review] [--ref <ref>] [--note <note>]
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task lease-release <id> --lease-id <uuid> --fence <int> [--outcome done|return|blocked|review]"

        lease_id = None
        fence = None
        outcome = "done"
        result_ref = ""
        note = ""
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg == "--lease-id" and i + 1 < len(rest):
                lease_id = rest[i + 1]
                i += 2
            elif arg.startswith("--lease-id="):
                lease_id = arg.split("=", 1)[1]
                i += 1
            elif arg == "--fence" and i + 1 < len(rest):
                try:
                    fence = int(rest[i + 1])
                except ValueError:
                    pass
                i += 2
            elif arg.startswith("--fence="):
                try:
                    fence = int(arg.split("=", 1)[1])
                except ValueError:
                    pass
                i += 1
            elif arg == "--outcome" and i + 1 < len(rest):
                outcome = rest[i + 1].lower()
                i += 2
            elif arg.startswith("--outcome="):
                outcome = arg.split("=", 1)[1].lower()
                i += 1
            elif arg in ("--ref", "--result-ref") and i + 1 < len(rest):
                result_ref = rest[i + 1]
                i += 2
            elif arg.startswith(("--ref=", "--result-ref=")):
                result_ref = arg.split("=", 1)[1]
                i += 1
            elif arg == "--note" and i + 1 < len(rest):
                note = rest[i + 1]
                i += 2
            elif arg.startswith("--note="):
                note = arg.split("=", 1)[1]
                i += 1
            else:
                i += 1

        if not lease_id or fence is None:
            return False, "Usage-Fehler: --lease-id und --fence sind erforderlich"

        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                ack = client.release(
                    task_id,
                    lease_id=lease_id,
                    fence=fence,
                    task_version=self._lease_task_version(rest),
                    outcome=outcome,
                    result_ref=result_ref,
                    note=note,
                )
                return True, f"[OK] Task {task_id} Lease freigegeben (Outcome={ack.outcome}, Status={ack.status}, Fence={ack.fence})"
        except LeaseDeniedError as e:
            return False, f"[CONFLICT] Freigabe abgelehnt: {e.reason}"
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _next(self, args: List[str]) -> Tuple[bool, str]:
        """Uebernehmbare Tasks anzeigen (pending, ohne aktives Lease, ohne OLLAMA-Delegation)."""
        now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")
        from ._services.task_lease import ensure_task_lease_schema
        db = self._get_db()
        try:
            ensure_task_lease_schema(db)
            rows = db.execute(
                "SELECT id, priority, title FROM tasks WHERE status='pending' "
                "AND (claim_id IS NULL OR claim_expires_at IS NULL OR claim_expires_at<=?) "
                "AND (claimed_by IS NULL OR (claim_expires_at IS NOT NULL AND claim_expires_at<=?)) "
                "AND COALESCE(UPPER(assigned_to),'')<>'OLLAMA' "
                "AND COALESCE(UPPER(delegated_to),'')<>'OLLAMA' "
                "ORDER BY CASE priority WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 WHEN 'P3' THEN 3 "
                "WHEN 'P4' THEN 4 ELSE 5 END, id LIMIT 10",
                (now, now),
            ).fetchall()
        finally:
            db.close()
        if not rows:
            return True, "[OK] Keine uebernehmbaren Tasks (pending, ohne aktives Lease, ohne OLLAMA-Delegation)"
        lines = ["[OK] Uebernehmbare Tasks:"]
        for i, row in enumerate(rows, 1):
            lines.append(f"{i}. #{row['id']} [{row['priority']}] {row['title']}")
        lines.append("Uebernahme: bach task take <id> --by <user>")
        return True, "\n".join(lines)

    def _take(self, args: List[str]) -> Tuple[bool, str]:
        """Task per Lease uebernehmen (Vertrag §5.2 / BACH #1722).
        Usage: bach task take <id> --by <user> [--ttl M] [--result-generation <gen>]
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task take <id> --by <user> [--ttl M] [--result-generation <gen>]"
        by = None
        host = None
        ttl = "M"
        intent = ""
        result_generation = None
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg in ("--by", "--worker") and i + 1 < len(rest):
                by = rest[i + 1]
                i += 2
            elif arg.startswith("--by=") or arg.startswith("--worker="):
                by = arg.split("=", 1)[1]
                i += 1
            elif arg == "--host" and i + 1 < len(rest):
                host = rest[i + 1]
                i += 2
            elif arg.startswith("--host="):
                host = arg.split("=", 1)[1]
                i += 1
            elif arg in ("--ttl", "--profile") and i + 1 < len(rest):
                ttl = rest[i + 1].upper()
                i += 2
            elif arg.startswith("--ttl=") or arg.startswith("--profile="):
                ttl = arg.split("=", 1)[1].upper()
                i += 1
            elif arg == "--intent" and i + 1 < len(rest):
                intent = rest[i + 1]
                i += 2
            elif arg.startswith("--intent="):
                intent = arg.split("=", 1)[1]
                i += 1
            elif arg == "--result-generation" and i + 1 < len(rest):
                result_generation = rest[i + 1]
                i += 2
            elif arg.startswith("--result-generation="):
                result_generation = arg.split("=", 1)[1]
                i += 1
            else:
                i += 1
        if not by or not by.strip():
            return False, "Usage-Fehler: --by <user> ist erforderlich (Format: <user> oder <user>@<host>)"
        by, host = self._normalize_worker(by, host)
        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                ack = client.acquire(
                    task_id, worker_id=by, host=host, ttl_profile=ttl, intent=intent,
                    task_version=self._lease_task_version(rest), result_generation=result_generation,
                )
                return True, (
                    f"[OK] Task {task_id} uebernommen von {ack.worker_id} (Fence {ack.fence}, "
                    f"Profil {ack.ttl_profile}, Frist bis {ack.expires_at})\n"
                    f"Auftragsversion: {ack.task_version}"
                )
        except LeaseDeniedError as e:
            return False, f"[CONFLICT] Task {task_id}: {e.reason}"
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _parse_by_fence(self, rest: List[str]) -> Tuple[Optional[str], Optional[int]]:
        """--by <user> und --fence <int> aus Rest-Argumenten lesen."""
        by = None
        fence = None
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg in ("--by", "--worker") and i + 1 < len(rest):
                by = rest[i + 1]
                i += 2
            elif arg.startswith("--by=") or arg.startswith("--worker="):
                by = arg.split("=", 1)[1]
                i += 1
            elif arg == "--fence" and i + 1 < len(rest):
                try:
                    fence = int(rest[i + 1])
                except ValueError:
                    pass
                i += 2
            elif arg.startswith("--fence="):
                try:
                    fence = int(arg.split("=", 1)[1])
                except ValueError:
                    pass
                i += 1
            else:
                i += 1
        return by, fence

    def _normalize_worker(self, by: str, host: str = None) -> Tuple[str, str]:
        """Worker-ID normalisieren: <user> -> <user>@<hostname>."""
        by = by.strip()
        if not host:
            if "@" in by:
                host = by.rsplit("@", 1)[1]
            else:
                host = socket.gethostname()
                by = f"{by}@{host}"
        return by, host

    def _claim_row(self, task_id: int) -> Optional[sqlite3.Row]:
        """Aktuelle Lease-Spalten eines Tasks lesen."""
        from ._services.task_lease import ensure_task_lease_schema
        db = self._get_db()
        try:
            ensure_task_lease_schema(db)
            return db.execute(
                "SELECT claim_id, claimed_by, claim_task_version, claim_result_generation FROM tasks WHERE id=?",
                (task_id,),
            ).fetchone()
        finally:
            db.close()

    def _renew(self, args: List[str]) -> Tuple[bool, str]:
        """Eigenes Task-Lease verlaengern.
        Usage: bach task renew <id> --by <user> --fence <int>
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task renew <id> --by <user> --fence <int>"
        by, fence = self._parse_by_fence(rest)
        if not by or not by.strip() or fence is None:
            return False, "Usage-Fehler: --by <user> und --fence <int> sind erforderlich"
        worker_id, _ = self._normalize_worker(by)
        row = self._claim_row(task_id)
        if row is None or not row["claim_id"]:
            return False, f"[ERROR] Task {task_id}: kein aktives Lease"
        if row["claimed_by"] and row["claimed_by"] != worker_id:
            return False, f"[CONFLICT] Task {task_id}: Lease gehoert {row['claimed_by']}"
        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                ack = client.renew(
                    task_id, lease_id=row["claim_id"], fence=fence,
                    task_version=self._lease_task_version(rest) or row["claim_task_version"],
                )
                return True, f"[OK] Task {task_id} Lease verlaengert bis {ack.expires_at} (Fence {ack.fence})"
        except LeaseDeniedError as e:
            return False, f"[CONFLICT] Task {task_id}: {e.reason}"
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _submit(self, args: List[str]) -> Tuple[bool, str]:
        """Ergebnis aus Lease abgeben.
        Usage: bach task submit <id> --by <user> --fence <int> --result <text>
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task submit <id> --by <user> --fence <int> --result <text>"
        result_text = None
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg == "--result" and i + 1 < len(rest):
                result_text = rest[i + 1]
                i += 2
            elif arg.startswith("--result="):
                result_text = arg.split("=", 1)[1]
                i += 1
            else:
                i += 1
        if result_text is None or not result_text.strip():
            return False, "Usage-Fehler: --result <text> ist erforderlich"
        by, fence = self._parse_by_fence(rest)
        if not by or not by.strip() or fence is None:
            return False, "Usage-Fehler: --by <user> und --fence <int> sind erforderlich"
        worker_id, _ = self._normalize_worker(by)
        row = self._claim_row(task_id)
        if row is None or not row["claim_id"]:
            return False, f"[ERROR] Task {task_id}: kein aktives Lease"
        if row["claimed_by"] and row["claimed_by"] != worker_id:
            return False, f"[CONFLICT] Task {task_id}: Lease gehoert {row['claimed_by']}"
        task_version = self._lease_task_version(rest) or row["claim_task_version"]
        generation = row["claim_result_generation"]
        if not generation:
            return False, f"[ERROR] Task {task_id}: keine result_generation im Lease — bitte beim take --result-generation angeben"
        from hub._services.task_lease import cooldown_scope_for_lease
        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        db = self._get_db()
        try:
            # Nach einer 429-Rueckgabe bindet der Server die Abgabe an den Scope der eigenen Lease.
            scope = cooldown_scope_for_lease(db, task_id, row["claim_id"], fence)
        finally:
            db.close()
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                client.submit_result(
                    task_id, lease_id=row["claim_id"], fence=fence, task_version=task_version,
                    generation=generation, result=result_text, cooldown_scope_id=scope,
                )
            return True, f"[OK] Task {task_id} Ergebnis zur Abnahme eingereicht (Status review, Fence {fence})"
        except LeaseDeniedError as e:
            hint = ""
            if scope is not None and e.reason == "completion_guard":
                hint = " (nach einer 429-Rueckgabe muss sich das Ergebnis gegenueber der letzten Abgabe aendern)"
            return False, f"[CONFLICT] Task {task_id}: {e.reason}{hint}"
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _return(self, args: List[str]) -> Tuple[bool, str]:
        """Task aus Lease zurueckgeben.
        Usage: bach task return <id> --by <user> --fence <int>
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task return <id> --by <user> --fence <int>"
        by, fence = self._parse_by_fence(rest)
        if not by or not by.strip() or fence is None:
            return False, "Usage-Fehler: --by <user> und --fence <int> sind erforderlich"
        worker_id, _ = self._normalize_worker(by)
        row = self._claim_row(task_id)
        if row is None or not row["claim_id"]:
            return False, f"[ERROR] Task {task_id}: kein aktives Lease"
        if row["claimed_by"] and row["claimed_by"] != worker_id:
            return False, f"[CONFLICT] Task {task_id}: Lease gehoert {row['claimed_by']}"
        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                ack = client.release(
                    task_id, lease_id=row["claim_id"], fence=fence,
                    task_version=self._lease_task_version(rest) or row["claim_task_version"],
                    outcome="return",
                )
                return True, f"[OK] Task {task_id} zurueckgegeben (Status {ack.status}, Fence {ack.fence})"
        except LeaseDeniedError as e:
            return False, f"[CONFLICT] Task {task_id}: {e.reason}"
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _block_lease(self, args: List[str]) -> Tuple[bool, str]:
        """Task aus Lease blockieren (release outcome=blocked).
        Usage: bach task block <id> --lease-id --by <user> --fence <int> [--note <text>|--reason <text>]
        """
        task_id, rest = self._parse_single_task_args(args)
        if task_id is None:
            return False, "Usage: bach task block <id> --lease-id --by <user> --fence <int> [--note <text>|--reason <text>]"
        by, fence = self._parse_by_fence(rest)
        if not by or not by.strip() or fence is None:
            return False, "Usage-Fehler: --by <user> und --fence <int> sind erforderlich"
        worker_id, _ = self._normalize_worker(by)
        row = self._claim_row(task_id)
        if row is None or not row["claim_id"]:
            return False, f"[ERROR] Task {task_id}: kein aktives Lease"
        if row["claimed_by"] and row["claimed_by"] != worker_id:
            return False, f"[CONFLICT] Task {task_id}: Lease gehoert {row['claimed_by']}"
        note = self._get_note(rest) or self._get_reason(rest) or ""
        from hub._services.task_lease_client import TaskLeaseClient, LeaseError, LeaseDeniedError
        try:
            with TaskLeaseClient.for_task_db(self._get_db) as client:
                ack = client.release(
                    task_id, lease_id=row["claim_id"], fence=fence,
                    task_version=self._lease_task_version(rest) or row["claim_task_version"],
                    outcome="blocked", note=note,
                )
                return True, f"[OK] Task {task_id} blockiert (Status {ack.status}, Fence {ack.fence})"
        except LeaseDeniedError as e:
            return False, f"[CONFLICT] Freigabe abgelehnt: {e.reason}"
        except LeaseError as e:
            return False, f"[ERROR] {e}"

    def _block(self, args: List[str]) -> Tuple[bool, str]:
        """Task(s) blockieren - Multi-ID Support"""
        ids, rest = self._parse_ids(args)
        
        if not ids:
            return False, "Usage: bach task block <id> [id2 id3...] [--reason TEXT]"
        
        reason = self._get_reason(rest)
        results = []
        
        with self._get_db() as conn:
            for task_id in ids:
                existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if not existing:
                    results.append(f"[WARN] Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}")
                    continue
                existing_row = dict(existing)

                now = conn.execute("SELECT datetime('now')").fetchone()[0]
                apply_task_field_changes(conn, task_id, existing_row, {"status": "blocked"},
                                          changed_by="cli-task", now=now,
                                          block_reason=f"bach task block: {reason or 'ohne Grund'}")

                if reason:
                    conn.execute("""
                        UPDATE tasks SET description =
                            CASE WHEN description IS NULL OR description = ''
                            THEN ? ELSE description || char(10) || char(10) || ? END
                        WHERE id = ?
                    """, (f"[BLOCKED] {reason}", f"[BLOCKED] {reason}", task_id))

                results.append(f"[OK] Task {task_id} blockiert" + (f" ({reason})" if reason else ""))
            
            conn.commit()
        
        return True, "\n".join(results)
    
    def _unblock(self, args: List[str]) -> Tuple[bool, str]:
        """Task(s) entblocken - Multi-ID Support"""
        ids, rest = self._parse_ids(args)
        
        if not ids:
            return False, "Usage: bach task unblock <id> [id2 id3...]"
        
        results = []
        
        with self._get_db() as conn:
            for task_id in ids:
                existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if not existing:
                    results.append(f"[WARN] Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}")
                    continue
                existing_row = dict(existing)

                if existing_row['status'] != 'blocked':
                    results.append(f"[INFO] Task {task_id} war nicht blockiert")
                    continue

                # T-20260906-382894453 (Folge von T-20260906-833218904): auch hier
                # jetzt ueber die geteilte Funktion, statt roher SQL ohne task_history.
                # T-20260916-1330 (TRANSFER-09 / #1235 Resurrektion-Bypass): _unblock
                # ist die explizite Operator-Reopen-Aktion (auditiert per
                # changed_by='cli-task') -- deshalb allow_reopen=True, damit der
                # Terminal-Park-Guard hier nicht den legitimen Unblock-Intent blockiert.
                # Die eigentliche Bypass-Flaeche (externer API-Aufruf ohne allow_reopen)
                # bleibt per Default Fail-Closed.
                now = conn.execute("SELECT datetime('now')").fetchone()[0]
                apply_task_field_changes(conn, task_id, existing_row, {"status": "pending"},
                                          changed_by="cli-task", now=now,
                                          allow_reopen=True)

                results.append(f"[OK] Task {task_id} entblockt")

            conn.commit()

        return True, "\n".join(results)

    def _reopen(self, args: List[str]) -> Tuple[bool, str]:
        """Task(s) wieder oeffnen (done -> pending) - Multi-ID Support"""
        ids, rest = self._parse_ids(args)

        if not ids:
            return False, "Usage: bach task reopen <id> [id2 id3...] [--note <text>]"

        note = self._get_note(rest) or self._get_reason(rest)
        results = []

        with self._get_db() as conn:
            for task_id in ids:
                existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if not existing:
                    results.append(f"[WARN] Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}")
                    continue
                existing_row = dict(existing)

                # T-20260906-382894453: completed_at soll beim Wiederoeffnen
                # verschwinden -- clear_fields deckt genau das ab (Erweiterung von
                # apply_task_field_changes fuer diesen Fall).
                now = conn.execute("SELECT datetime('now')").fetchone()[0]
                fields = {"status": "pending"}
                if note:
                    old_desc = (existing_row.get("description") or "").strip()
                    stamp = f"[REOPEN] {note}"
                    fields["description"] = f"{old_desc}\n\n{stamp}" if old_desc else stamp
                # T-20260916-1330: _reopen ist wie _unblock die explizite Operator-
                # Aktion (auditiert) -> allow_reopen=True, damit der Terminal-Park-
                # Guard den bewussten Reopen nicht falsch blockiert.
                apply_task_field_changes(conn, task_id, existing_row, fields,
                                          clear_fields=("completed_at",),
                                          changed_by="cli-task", now=now,
                                          allow_reopen=True)

                results.append(f"[OK] Task {task_id} wieder geoeffnet" + (f" ({note})" if note else ""))

            conn.commit()

        return True, "\n".join(results)

    def _archive(self, args: List[str]) -> Tuple[bool, str]:
        """Task(s) kontrolliert archivieren (Multi-ID, Pflicht --reason/--note)."""
        ids, rest = self._parse_ids(args)
        reason = self._get_reason(rest) or self._get_note(rest)
        if not ids or not reason:
            return False, "Usage: bach task archive <id> [id2 id3...] --reason <grund>"

        results = []
        with self._get_db() as conn:
            for task_id in ids:
                existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if not existing:
                    results.append(f"[WARN] Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}")
                    continue
                existing_row = dict(existing)
                now = conn.execute("SELECT datetime('now')").fetchone()[0]
                old_desc = (existing_row.get("description") or "").strip()
                stamp = f"[ARCHIVED] {reason}"
                new_desc = f"{old_desc}\n\n{stamp}" if old_desc else stamp
                apply_task_field_changes(
                    conn,
                    task_id,
                    existing_row,
                    {"status": "archived", "description": new_desc},
                    clear_fields=("claimed_by", "claimed_at"),
                    changed_by="cli-task",
                    now=now,
                )
                results.append(f"[OK] Task {task_id} archiviert ({reason})")
            conn.commit()
        return True, "\n".join(results)
    
    def _delete(self, args: List[str]) -> Tuple[bool, str]:
        """Task(s) loeschen - Multi-ID Support"""
        ids, rest = self._parse_ids(args)
        
        if not ids:
            return False, "Usage: bach task delete <id> [id2 id3...]"
        
        results = []
        
        with self._get_db() as conn:
            for task_id in ids:
                row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if not row:
                    results.append(f"[WARN] Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}")
                    continue
                conn.execute("DELETE FROM task_history WHERE task_id = ?", (task_id,))
                try:
                    conn.execute("DELETE FROM worker_task_results WHERE task_id = ?", (task_id,))
                except Exception:
                    pass
                conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                results.append(f"[OK] Task {task_id} geloescht: {row['title'][:40]}")
            
            conn.commit()
        
        return True, "\n".join(results)

    def _purge_cancelled(self, args: List[str]) -> Tuple[bool, str]:
        """Bereinigt abgebrochene (cancelled) Tasks: Worker-Duplikate hart loeschen, Historie archivieren."""
        delete_all = "--all" in args
        now = datetime.now().isoformat()
        with self._get_db() as conn:
            if delete_all:
                rows = conn.execute("SELECT id FROM tasks WHERE status = 'cancelled'").fetchall()
                del_ids = [r["id"] for r in rows]
                arch_ids = []
            else:
                rows_del = conn.execute(
                    "SELECT id FROM tasks WHERE status = 'cancelled' AND created_by LIKE 'worker-%'"
                ).fetchall()
                del_ids = [r["id"] for r in rows_del]
                rows_arch = conn.execute(
                    "SELECT id FROM tasks WHERE status = 'cancelled' AND (created_by IS NULL OR created_by NOT LIKE 'worker-%')"
                ).fetchall()
                arch_ids = [r["id"] for r in rows_arch]

            if del_ids:
                placeholders = ",".join(["?"] * len(del_ids))
                conn.execute(f"DELETE FROM task_history WHERE task_id IN ({placeholders})", del_ids)
                try:
                    conn.execute(f"DELETE FROM worker_task_results WHERE task_id IN ({placeholders})", del_ids)
                except Exception:
                    pass
                conn.execute(f"DELETE FROM tasks WHERE id IN ({placeholders})", del_ids)

            for tid in arch_ids:
                conn.execute("UPDATE tasks SET status = 'archived', updated_at = ? WHERE id = ?", (now, tid))
                # _log_task_history existed nowhere: every default run with a non-worker cancelled
                # task raised AttributeError before commit. Write the history row directly.
                conn.execute(
                    "INSERT INTO task_history(task_id, action, field_changed, old_value, new_value, "
                    "changed_by, changed_at) VALUES(?,?,?,?,?,?,?)",
                    (tid, "archive", "status", "cancelled", "archived", "system", now),
                )

            conn.commit()
        return True, f"[OK] purge-cancelled: {len(del_ids)} geloescht, {len(arch_ids)} archiviert." 
    
    def _show(self, args: List[str]) -> Tuple[bool, str]:
        """Task-Details anzeigen"""
        if not args:
            return False, "Usage: bach task show <id>"
        
        try:
            task_id = int(args[0])
        except ValueError:
            return False, "Ungueltige Task-ID"
        
        with self._get_db() as conn:
            row = conn.execute("""
                SELECT * FROM tasks WHERE id = ?
            """, (task_id,)).fetchone()
        
        if not row:
            return False, f"Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}"
        
        lines = [
            f"\n=== TASK {task_id} ===",
            f"Titel:       {row['title']}",
            f"Status:      {row['status']}",
            f"Prioritaet:  {row['priority']}",
            f"Kategorie:   {row['category'] or '-'}",
            f"Erstellt:    {row['created_at']}",
        ]

        if "due_date" in row.keys() and row["due_date"]:
            lines.append(f"Fällig:      {row['due_date']}")
        
        if row['completed_at']:
            lines.append(f"Erledigt:    {row['completed_at']}")
        
        if row['description']:
            lines.append(f"\nBeschreibung:\n{row['description']}")
        
        return True, "\n".join(lines)
    
    def _priority(self, args: List[str]) -> Tuple[bool, str]:
        """Prioritaet aendern"""
        if len(args) < 2:
            return False, "Usage: bach task priority <id> <P1-P4>"
        
        try:
            task_id = int(args[0])
        except ValueError:
            return False, "Ungueltige Task-ID"
        
        priority = args[1].upper()
        if priority not in ["P1", "P2", "P3", "P4"]:
            return False, "Prioritaet muss P1, P2, P3 oder P4 sein"
        
        with self._get_db() as conn:
            row = conn.execute("SELECT title FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return False, f"Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}"
            
            conn.execute("UPDATE tasks SET priority = ? WHERE id = ?", (priority, task_id))
            conn.commit()
        
        return True, f"[OK] Task {task_id} Prioritaet: {priority}"
    
    def _assign(self, args: List[str]) -> Tuple[bool, str]:
        """Task(s) einem Partner zuweisen - Multi-ID Support"""
        ids, rest = self._parse_ids(args)
        
        if not ids:
            return False, "Usage: bach task assign <id> [id2...] --to PARTNER"
        
        # Partner extrahieren
        partner = None
        for i, arg in enumerate(rest):
            if arg == "--to" and i + 1 < len(rest):
                partner = rest[i + 1].upper()
            elif arg.startswith("--to="):
                partner = arg[5:].upper()
        
        if not partner:
            return False, "Fehler: --to PARTNER erforderlich\nBeispiel: bach task assign 100 --to GEMINI"
        
        # Bekannte Partner validieren (optional, aber hilfreich)
        known_partners = ["CLAUDE", "GEMINI", "COPILOT", "OLLAMA", "CHATGPT", "PERPLEXITY", "HUMAN"]
        if partner not in known_partners:
            warning = f"[INFO] Partner '{partner}' nicht in bekannter Liste ({', '.join(known_partners[:3])}...)"
        else:
            warning = ""
        
        results = []
        
        with self._get_db() as conn:
            for task_id in ids:
                row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if not row:
                    results.append(f"[WARN] Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}")
                    continue
                existing_row = dict(row)
                
                # assigned_to/delegated_to werden über apply_task_field_changes
                # bzw. den expliziten delegated_to-Update gesetzt (Lead-first Routing).
                route = self._propagate_to_rheingold_lead(conn, task_id, existing_row, {"assigned_to": partner})
                if route is not None and not route[0]:
                    results.append(f"[BLOCKED] Task {task_id}: {route[1]}")
                    continue
                now = conn.execute("SELECT datetime('now')").fetchone()[0]
                apply_task_field_changes(conn, task_id, existing_row, {"assigned_to": partner},
                                          changed_by="cli-task", now=now)
                conn.execute("UPDATE tasks SET delegated_to = ? WHERE id = ?", (partner, task_id))
                conn.execute(
                    "INSERT INTO task_history (task_id, action, field_changed, old_value, new_value, changed_by, changed_at) "
                    "VALUES (?, 'field_change', 'delegated_to', ?, ?, 'cli-task', ?)",
                    (task_id, existing_row.get("delegated_to"), partner, now),
                )
                
                results.append(f"[OK] Task {task_id} -> {partner}")
            
            conn.commit()
        
        if warning:
            results.insert(0, warning)
        
        return True, "\n".join(results)
    
    def _depends(self, args: List[str]) -> Tuple[bool, str]:
        """Task-Abhaengigkeit setzen/anzeigen
        
        Usage:
          bach task depends <id>              Abhaengigkeiten anzeigen
          bach task depends <id> --on <id2>   Abhaengigkeit hinzufuegen
          bach task depends <id> --remove <id2>  Abhaengigkeit entfernen
          bach task depends <id> --clear      Alle Abhaengigkeiten loeschen
        """
        if not args:
            return False, "Usage: bach task depends <id> [--on <id2>] [--remove <id2>] [--clear]"
        
        try:
            task_id = int(args[0])
        except ValueError:
            return False, "Ungueltige Task-ID"
        
        # Optionen extrahieren
        on_id = None
        remove_id = None
        clear_all = False
        
        i = 1
        while i < len(args):
            if args[i] == "--on" and i + 1 < len(args):
                try:
                    on_id = int(args[i + 1])
                except ValueError:
                    return False, f"Ungueltige Abhaengigkeits-ID: {args[i + 1]}"
                i += 2
            elif args[i].startswith("--on="):
                try:
                    on_id = int(args[i][5:])
                except ValueError:
                    return False, f"Ungueltige Abhaengigkeits-ID: {args[i][5:]}"
                i += 1
            elif args[i] == "--remove" and i + 1 < len(args):
                try:
                    remove_id = int(args[i + 1])
                except ValueError:
                    return False, f"Ungueltige Abhaengigkeits-ID: {args[i + 1]}"
                i += 2
            elif args[i].startswith("--remove="):
                try:
                    remove_id = int(args[i][9:])
                except ValueError:
                    return False, f"Ungueltige Abhaengigkeits-ID: {args[i][9:]}"
                i += 1
            elif args[i] == "--clear":
                clear_all = True
                i += 1
            else:
                i += 1
        
        with self._get_db() as conn:
            # Pruefen ob Task existiert
            row = conn.execute("SELECT title, depends_on FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return False, f"Task {task_id} {t('nicht_gefunden', default='nicht gefunden')}"
            
            # Clear all
            if clear_all:
                conn.execute("UPDATE tasks SET depends_on = NULL, updated_at = datetime('now') WHERE id = ?", (task_id,))
                conn.commit()
                return True, f"[OK] Task {task_id}: Alle Abhaengigkeiten entfernt"

            parsed_deps, invalid_deps = parse_task_dependency_ids(row['depends_on'])
            if invalid_deps:
                return False, (
                    f"Task {task_id} hat ungueltige depends_on-Werte: "
                    f"{', '.join(invalid_deps)}. Zuerst mit --clear reparieren."
                )
            current_deps = set(parsed_deps)
            
            # Add dependency
            if on_id:
                # Pruefen ob Ziel-Task existiert
                target = conn.execute("SELECT title FROM tasks WHERE id = ?", (on_id,)).fetchone()
                if not target:
                    return False, f"Ziel-Task {on_id} {t('nicht_gefunden', default='nicht gefunden')}"
                
                # Zirkulaere Abhaengigkeit pruefen
                if on_id == task_id:
                    return False, "Zirkulaere Abhaengigkeit: Task kann nicht von sich selbst abhaengen"
                
                # Bereits vorhanden?
                if on_id in current_deps:
                    return True, f"[INFO] Task {task_id} haengt bereits von Task {on_id} ab"
                
                current_deps.add(on_id)
                new_deps = ','.join(str(x) for x in sorted(current_deps))
                conn.execute("UPDATE tasks SET depends_on = ?, updated_at = datetime('now') WHERE id = ?", (new_deps, task_id))
                conn.commit()
                return True, f"[OK] Task {task_id} haengt jetzt von Task {on_id} ab ({target['title'][:30]})"
            
            # Remove dependency
            if remove_id:
                if remove_id not in current_deps:
                    return True, f"[INFO] Task {task_id} hatte keine Abhaengigkeit zu Task {remove_id}"
                
                current_deps.discard(remove_id)
                new_deps = ','.join(str(x) for x in sorted(current_deps)) if current_deps else None
                conn.execute("UPDATE tasks SET depends_on = ?, updated_at = datetime('now') WHERE id = ?", (new_deps, task_id))
                conn.commit()
                return True, f"[OK] Abhaengigkeit von Task {task_id} zu Task {remove_id} entfernt"
            
            # Show dependencies (default)
            if not current_deps:
                return True, f"\n=== TASK {task_id} ABHAENGIGKEITEN ===\n{row['title']}\n\nKeine Abhaengigkeiten definiert."
            
            lines = [f"\n=== TASK {task_id} ABHAENGIGKEITEN ===", f"{row['title']}", "", "Haengt ab von:"]
            for dep_id in sorted(current_deps):
                dep_row = conn.execute("SELECT title, status FROM tasks WHERE id = ?", (dep_id,)).fetchone()
                if dep_row:
                    status_icon = "✓" if dep_row['status'] == 'done' else "○" if dep_row['status'] == 'pending' else "⊘"
                    lines.append(f"  [{dep_id}] {status_icon} {dep_row['title'][:50]}")
                else:
                    lines.append(f"  [{dep_id}] [GELOESCHT]")
            
            # Blockierungsstatus
            pending_deps = []
            for dep_id in current_deps:
                dep_row = conn.execute("SELECT status FROM tasks WHERE id = ?", (dep_id,)).fetchone()
                if dep_row and dep_row['status'] != 'done':
                    pending_deps.append(dep_id)
            
            if pending_deps:
                lines.append(f"\n[BLOCKIERT] {len(pending_deps)} offene Abhaengigkeit(en)")
            else:
                lines.append("\n[BEREIT] Alle Abhaengigkeiten erfuellt")
            
            return True, "\n".join(lines)

    def _taskplan(self, args: List[str]) -> Tuple[bool, str]:
        """TASKPLAN-Bridge: Status anzeigen und BACH-Tasks spiegeln."""
        json_output = "--json" in args
        args = [arg for arg in args if arg != "--json"]
        db_path, clean_args = self._get_db_arg(args)
        subcommand = clean_args[0].lower() if clean_args else "status"
        rest = clean_args[1:] if clean_args else []

        try:
            from hub._services.taskplan_bridge import (
                get_taskplan_client,
                mirror_bach_tasks,
                taskplan_status,
            )
        except Exception as exc:
            return False, f"[TASKPLAN] Bridge nicht verfuegbar: {exc}"

        if subcommand == "status":
            status = taskplan_status(db_path)
            if json_output:
                return True, json.dumps(status, indent=2, ensure_ascii=False)

            count = status["task_count"]
            count_text = "unbekannt" if count is None else str(count)
            policy = status.get("write_policy", {})
            lines = [
                "[TASKPLAN] Bridge-Status",
                "=" * 50,
                f"  Engine: {status['engine']}",
                f"  Externes Modul: {'ja' if status['external_available'] else 'nein, bundled fallback'}",
                f"  DB: {status['db_path']}",
                f"  Tasks: {count_text}",
            ]
            if status.get("module_file"):
                lines.append(f"  Modul: {status['module_file']}")
            if policy:
                mirror_text = "ja" if policy.get("automatic_write_mirror") else "nein"
                lines.extend(
                    [
                        f"  Schreibmodus: {policy.get('effective_mode', '-')}",
                        f"  Auto-Spiegelung: {mirror_text}",
                        f"  TASKPLAN-Rolle: {policy.get('taskplan_role', '-')}",
                        f"  Cutover-Gate: {policy.get('decision_required', '-')}",
                    ]
                )
            return True, "\n".join(lines)

        if subcommand == "list":
            limit = 10
            for i, arg in enumerate(rest):
                if arg == "--limit" and i + 1 < len(rest):
                    try:
                        limit = int(rest[i + 1])
                    except ValueError:
                        return False, "--limit muss eine Zahl sein"
                elif arg.startswith("--limit="):
                    try:
                        limit = int(arg.split("=", 1)[1])
                    except ValueError:
                        return False, "--limit muss eine Zahl sein"
            client = get_taskplan_client(db_path=db_path)
            tasks = client.list(include_done=True, limit=limit)
            if json_output:
                payload = {"limit": limit, "count": len(tasks), "tasks": tasks}
                return True, json.dumps(payload, indent=2, ensure_ascii=False)
            if not tasks:
                return True, "[TASKPLAN] Keine Tasks gefunden"
            lines = [f"[TASKPLAN] Tasks (limit {limit})"]
            for task in tasks:
                lines.append(
                    f"  [{task['id']}] {task['priority']} {task['status']} {task['title'][:60]}"
                )
            return True, "\n".join(lines)

        if subcommand in ("import", "mirror"):
            ids, _ = self._parse_ids(rest)
            if not ids:
                return False, "Usage: bach task taskplan import <id> [id2...] [--db PATH]"

            placeholders = ",".join("?" for _ in ids)
            with self._get_db() as conn:
                rows = conn.execute(
                    f"SELECT * FROM tasks WHERE id IN ({placeholders}) ORDER BY id",
                    ids,
                ).fetchall()

            found_ids = {int(row["id"]) for row in rows}
            missing_ids = [task_id for task_id in ids if task_id not in found_ids]
            results = mirror_bach_tasks(
                rows,
                db_path=db_path,
                project_path=self.base_path,
            )
            if json_output:
                payload = {
                    "results": results,
                    "missing_ids": missing_ids,
                }
                return True, json.dumps(payload, indent=2, ensure_ascii=False)

            lines = ["[TASKPLAN] Import BACH -> taskplan"]
            for item in results:
                task = item["task"]
                if item["action"] == "created":
                    marker, action = "[OK]", "erstellt"
                elif item["action"] == "updated":
                    marker, action = "[OK]", "aktualisiert"
                else:
                    marker, action = "[INFO]", "bereits vorhanden"
                lines.append(
                    f"  {marker} BACH {item['bach_task_id']} -> TASKPLAN {task['id']} ({action})"
                )
            for task_id in missing_ids:
                lines.append(f"  [WARN] BACH Task {task_id} nicht gefunden")
            return True, "\n".join(lines)

        return False, (
            "Unbekannte taskplan-Operation. "
            "Nutze: bach task taskplan status|list|import"
        )
    
    def _help(self) -> Tuple[bool, str]:
        """Hilfe anzeigen"""
        return True, """
TASK-VERWALTUNG
===============

Befehle:
  bach task add <titel>              Task hinzufügen [--due YYYY-MM-DD] [--assigned NAME]
  bach task list [status]            Tasks auflisten (pending/open/in_progress/done/blocked/all)
  bach task list --filter TERM       Tasks nach Begriff filtern
  bach task list --assigned PARTNER  Tasks nach Partner filtern
  bach task list --unassigned        Nur unzugewiesene Tasks
  bach task done <id> [id2...]       Task(s) erledigen
  bach task block <id> [id2...]      Task(s) blockieren
  bach task unblock <id> [id2...]    Task(s) entblocken
  bach task reopen <id> [id2...]     Task(s) wieder oeffnen
  bach task assign <id> --to PARTNER Task(s) zuweisen (GEMINI, COPILOT, etc.)
  bach task depends <id>             Abhaengigkeiten anzeigen
  bach task depends <id> --on <id2>  Abhaengigkeit hinzufuegen
  bach task depends <id> --remove <id2>  Abhaengigkeit entfernen
  bach task depends <id> --clear     Alle Abhaengigkeiten loeschen
  bach task taskplan status          TASKPLAN-Bridge und DB anzeigen
  bach task taskplan list            TASKPLAN-Tasks anzeigen
  bach task taskplan import <id...>   BACH-Tasks idempotent spiegeln
  bach task show <id>                Task-Details
  bach task result-policy <id>       Abschlussentscheidung nur lesen [--json]
  bach task review-backfill          Review-Aufgaben für wartende Ergebnisse [--limit N] [--first ID,ID]
  bach task delete <id> [id2...]     Task(s) loeschen
  bach task priority <id> <P1-P4>    Prioritaet aendern
  bach task claim <id> --by <name>   Task exklusiv beanspruchen [--lease SECONDS]
  bach task lease <id> --by <worker> Task per Salt-Lease beanspruchen [--ttl S|M|L|XL] [--intent TEXT]
  bach task lease-show <id>          Holder-Ansicht eines Task-Leases anzeigen
  bach task lease-renew <id>         Task-Lease verlängern (--lease-id UUID --fence INT)
  bach task lease-release <id>       Task-Lease freigeben oder abschließen (--lease-id UUID --fence INT)
  bach task release <id> --by <name> Task-Claim vorzeitig freigeben
  bach task sync                     Drafts übertragen und Server-Zustand spiegeln
  bach task pull                     Tasks vom Rheingold-Lead lokal spiegeln
  bach task lead [show|set <u|clear] Rheingold Lead-Federation verwalten

Filter-Optionen (kombinierbar):
  --filter TERM           Nach Begriff im Titel
  --assigned PARTNER      Nach zugewiesenem Partner
  --unassigned            Nur Tasks ohne Zuweisung

Weitere Optionen:
  --priority, -p P1-P4    Prioritaet beim Erstellen
  --description, -d TEXT  Beschreibung beim Erstellen
  --due YYYY-MM-DD        Fälligkeitsdatum beim Erstellen (ISO-Datum)
  --note TEXT             Notiz beim Erledigen
  --reason TEXT           Grund beim Blockieren
  --to PARTNER            Partner beim Zuweisen

Beispiele:
  bach task add "Bericht senden" --due 2026-09-15
  bach task done 319 320 321 --note "Alle Help-Dateien erstellt"
  bach task assign 100 101 --to GEMINI
  bach task depends 306 --on 305   # Task 306 wartet auf 305
  bach task list in_progress       # Aktuell in Bearbeitung
  bach task list pending --assigned COPILOT
  bach task list all --unassigned
"""


# Alias for backwards/test compatibility (#1694/#2879)
TaskManager = TaskHandler
