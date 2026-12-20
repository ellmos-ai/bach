# SPDX-License-Identifier: MIT
"""Lead-seitiger Task-Lease-Dienst der BACH-TaskDB (BACH #1721, T793 LEASE 2/4).

Setzt den Vertrag ``docs/architecture/TASKDB-SALT-LEASE-VERTRAG-v1.md`` um:
acquire, read (who-has), renew und release/return für Tasks der Lead-TaskDB.

Grundsätze (Vertrag §3-§11):

* **Eine Authority.** Lease-Daten liegen als additive Spalten in ``tasks``;
  es gibt keine zweite Claim-Datenbank. Ressource ist ausschließlich die
  stabile ``tasks.id``.
* **Serverzeit.** Der Lead bestimmt alle Zeitpunkte (UTC) und das TTL-Profil.
  Jede Antwort trägt ``server_now``.
* **Atomar.** Jede Mutation läuft in einer eigenen ``BEGIN IMMEDIATE``-
  Transaktion. Prüfung und Schreiben erfolgen unter derselben Schreibsperre;
  der abschließende UPDATE prüft Fence bzw. Vorzustand zusätzlich im WHERE.
* **Fencing.** ``claim_fence`` steigt bei jedem erfolgreichen Acquire um 1
  und sinkt nie. Renew/Release verlangen passende ``lease_id`` *und*
  ``fence`` bei lebendem Lease.
* **Capability.** ``lease_id`` geht nur an den Halter (ACK, idempotente
  Wiederholung, eigener Read mit ``X-Lease-Id``) und wird nie in
  Holder-Ansichten oder ``task_history`` geschrieben.
* **Ablehnung ist ein Ergebnis**, kein Fehler (``granted: false`` + ``reason``).

Nicht Teil dieses Moduls (Folgearbeit #1722): Umstellung der Clients
(``bach task``, ``bach_api``, Headless-API, Trithon-Dispatch) auf Leases.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from hub._services.task_schema import (
        ensure_task_claim_columns,
        ensure_task_creation_origin,
        ensure_task_result_contract_columns,
        ensure_task_slot_columns,
        inspect_task_dependencies,
    )
except ImportError:  # pragma: no cover - Paketimport aus system/hub
    from .task_schema import (
        ensure_task_claim_columns,
        ensure_task_creation_origin,
        ensure_task_result_contract_columns,
        ensure_task_slot_columns,
        inspect_task_dependencies,
    )


# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------

#: Startwerte aus Vertrag §6: Profil -> (TTL je Acquire/Renew, Höchstlaufzeit ab issued_at), Sekunden.
DEFAULT_PROFILES: dict[str, tuple[int, int]] = {
    "S": (15 * 60, 2 * 3600),
    "M": (30 * 60, 8 * 3600),
    "L": (60 * 60, 24 * 3600),
    "XL": (120 * 60, 72 * 3600),
}
DEFAULT_PROFILE = "M"
#: Vertrag §8.6: Ersteller-Vorrang ab created_at. Seit BACH #2231 gilt dieses
#: Fenster nur noch für native Sequenzschritte (mit Delegationszeile); sonst
#: entscheidet die Systemeinstellung (task_lease_settings, Standard aus).
DEFAULT_CREATOR_WINDOW_SECONDS = 10 * 60
#: Vertrag §11.2: Lebensdauer eines Alt-Claims ohne claim_id (wie claim_task_atomic).
LEGACY_CLAIM_SECONDS = 1800
#: Vertrag §6: XL nur bei estimated_minutes > 480 (sonst Herabstufung auf L).
XL_MIN_ESTIMATED_MINUTES = 480

CLAIMABLE_STATUSES = frozenset({"pending", "open"})
TERMINAL_STATUSES = frozenset({"done", "completed", "cancelled", "blocked"})
# Subtask idempotency (#2660): only open siblings are reused; done or cancelled ones never count.
_CLOSED_CHILD_STATUSES = frozenset({"done", "completed", "cancelled"})
_DECOMPOSE_NOTE = re.compile(
    r"\[(?:In \d+ Teilaufgaben zerlegt|Teilaufgabe bereits offen, nicht erneut angelegt): \[([0-9, ]*)\]\]")


def _normalized_title(title: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", title).casefold().split())


def _open_children_by_title(conn: sqlite3.Connection, parent: Mapping[str, Any]) -> dict[str, int]:
    """Open subtasks named in the parent's decomposition notes, keyed by normalized title."""
    ids = sorted({int(value) for match in _DECOMPOSE_NOTE.finditer(parent.get("description") or "")
                  for value in match.group(1).replace(" ", "").split(",") if value})
    if not ids:
        return {}
    rows = conn.execute(
        f"SELECT id, title, status FROM tasks WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids,
    ).fetchall()
    children = {}
    for row in rows:
        if row[2] not in _CLOSED_CHILD_STATUSES and isinstance(row[1], str):
            children.setdefault(_normalized_title(row[1]), row[0])
    return children
RELEASE_OUTCOMES = {"return": "pending", "done": "done", "blocked": "blocked", "review": "review"}

#: Additive Lease-Spalten (Vertrag §4 + §11.1). Keine Daten werden umgeschrieben.
LEASE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("claim_id", "TEXT"),
    ("claim_host", "TEXT"),
    ("claim_issued_at", "TEXT"),
    ("claim_expires_at", "TEXT"),
    ("claim_heartbeat_at", "TEXT"),
    ("claim_fence", "INTEGER NOT NULL DEFAULT 0"),
    ("claim_ttl_profile", "TEXT"),
    ("claim_salt_ref", "TEXT"),
    ("claim_intent", "TEXT"),
    ("claim_request_id", "TEXT"),
    ("claim_task_version", "TEXT"),
    ("claim_result_generation", "TEXT"),
    ("needs_split", "INTEGER NOT NULL DEFAULT 0"),
)
# History projection is optional for existing leases and their read-only observers.
_LEASE_HISTORY_COLUMN = ("claim_history_incarnation", "TEXT")
#: Spalten, die Release/Invalidierung leert; claim_fence bleibt als Hochwassermarke.
_CLEARED_ON_RELEASE = (
    "claim_id", "claim_host", "claim_issued_at", "claim_expires_at", "claim_heartbeat_at",
    "claim_ttl_profile", "claim_salt_ref", "claim_intent", "claim_request_id",
    "claimed_by", "claimed_at", "claim_task_version", "claim_result_generation",
)

_WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,63}@[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{16,128}$")
_TICKET_RE = re.compile(r"ticket:(T-\d{8}-[A-Za-z0-9-]+)")


@dataclass(frozen=True)
class _NativeCreatorBinding:
    """Private local authority; never accepted by the public lease endpoint."""
    run_id: str
    cursor: int
    task_id: int
    task_version: str
    slot_id: str
    start_request_id: str
    service_instance: str
    generation: str
    worker_id: str
    host: str
    acquire_request_id: str


@dataclass(frozen=True)
class LeaseConfig:
    """Serverseitig konfigurierbare Lease-Parameter (Vertrag §6, §8.6)."""

    profiles: Mapping[str, tuple[int, int]] = field(default_factory=lambda: dict(DEFAULT_PROFILES))
    default_profile: str = DEFAULT_PROFILE
    #: None: Systemeinstellung bzw. Sequenzschutz; eine Zahl übersteuert beides.
    creator_window_seconds: int | None = None
    legacy_claim_seconds: int = LEGACY_CLAIM_SECONDS

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> LeaseConfig:
        """Liest ``BACH_TASK_LEASE_PROFILES`` (JSON ``{"M": [1800, 28800], …}``)
        und ``BACH_TASK_LEASE_CREATOR_WINDOW`` (Sekunden). Ungültige Werte werden
        verworfen; es gelten dann die Startwerte (fail-safe, kein Teilzustand)."""
        env = os.environ if environ is None else environ
        profiles = dict(DEFAULT_PROFILES)
        raw = env.get("BACH_TASK_LEASE_PROFILES")
        if raw:
            try:
                parsed = json.loads(raw)
                candidate = {}
                for name, pair in parsed.items():
                    ttl, max_total = int(pair[0]), int(pair[1])
                    if name not in DEFAULT_PROFILES or not 0 < ttl <= max_total:
                        raise ValueError(name)
                    candidate[name] = (ttl, max_total)
                profiles.update(candidate)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                profiles = dict(DEFAULT_PROFILES)
        # Only an explicit operator value overrides the stored setting (BACH #2231).
        window = None
        raw_window = env.get("BACH_TASK_LEASE_CREATOR_WINDOW")
        if raw_window:
            try:
                window = max(0, int(raw_window))
            except ValueError:
                window = None
        return cls(profiles=profiles, creator_window_seconds=window)


def _sequence_step(conn, task_id) -> bool:
    """Sequence steps keep the previous creator gate unchanged (BACH #2231)."""
    try:
        return conn.execute(
            "SELECT 1 FROM native_sequence_creator_delegations WHERE task_id=?",
            (task_id,)).fetchone() is not None
    except sqlite3.Error:  # no sequence schema: no sequence step
        return False


def _creator_window_seconds(conn, task_id, cfg) -> int:
    if cfg.creator_window_seconds is not None:
        return cfg.creator_window_seconds
    if _sequence_step(conn, task_id):
        return DEFAULT_CREATOR_WINDOW_SECONDS
    from hub._services.task_lease_settings import stored_window
    return stored_window(conn)


class LeaseValidationError(ValueError):
    """Ungültige Eingabe (HTTP 422)."""


class LeaseSelfCheckRequired(LeaseValidationError):
    """Confirmed validation denial; the current lease remains usable."""


class TaskNotFound(LookupError):
    """Task-ID existiert nicht (HTTP 404)."""


@dataclass
class LeaseResult:
    """Ergebnisobjekt aller Lease-Operationen. ``http_status`` 200 oder 409."""

    payload: dict[str, Any]
    http_status: int = 200

    @property
    def granted(self) -> bool:
        return bool(self.payload.get("granted"))


# ---------------------------------------------------------------------------
# Zeit
# ---------------------------------------------------------------------------

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fmt(dt: datetime) -> str:
    """UTC, feste Länge, lexikografisch vergleichbar: 2026-10-05T00:10:00.000000Z."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _local_naive(dt: datetime) -> str:
    """Format von ``task_audit._iso_now`` (servereigene Ortszeit, naiv, mit µs)
    für die Kompatibilitätsspalte ``claimed_at``."""
    return dt.astimezone().replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S.%f")


def parse_ts(value: Any) -> datetime | None:
    """Parst gespeicherte Zeitstempel deterministisch nach Schreibweg:

    * mit ``Z``/Offset: wie angegeben;
    * naiv mit ``T`` (``datetime.now().isoformat()``, ``_iso_now``): Ortszeit des Leads;
    * naiv mit Leerzeichen (SQLite ``datetime('now')``, Lease-Adapter): UTC.
    """
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    space_form = " " in raw and "T" not in raw
    iso = raw.replace(" ", "T", 1) if space_form else raw
    if iso.endswith(("Z", "z")):
        iso = iso[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc)
    if space_form:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)  # naiv -> lokale Zeit des Leads


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def _columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}


def ensure_task_lease_schema(conn: sqlite3.Connection) -> None:
    """Legt die additiven Lease-Spalten an (idempotent, eigene Transaktion)."""
    if conn.in_transaction:
        raise RuntimeError("Lease-Schema braucht eine Verbindung ohne offene Transaktion")
    conn.execute("BEGIN IMMEDIATE")
    try:
        ensure_task_claim_columns(conn)
        ensure_task_slot_columns(conn)
        ensure_task_result_contract_columns(conn)
        ensure_task_creation_origin(conn)
        existing = _columns(conn)
        if not {"id", "status"} <= existing:
            raise RuntimeError("tasks-Tabelle mit id/status fehlt")
        for name, decl in (*LEASE_COLUMNS, _LEASE_HISTORY_COLUMN):
            if name not in existing:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {decl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_claim_expires_at ON tasks(claim_expires_at)")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------

def _row(conn: sqlite3.Connection, task_id: int) -> dict[str, Any] | None:
    cur = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
    row = cur.fetchone()
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return dict(row)
    return dict(zip([d[0] for d in cur.description], row))


def _validate_task_id(task_id: Any) -> int:
    if type(task_id) is not int or task_id <= 0:
        raise LeaseValidationError("task_id muss eine positive Ganzzahl sein")
    return task_id


def _validate_worker(worker_id: Any, host: Any) -> tuple[str, str]:
    if not isinstance(worker_id, str) or not _WORKER_RE.fullmatch(worker_id):
        raise LeaseValidationError("worker_id muss das Format <agent>@<host> haben")
    if not isinstance(host, str) or not _HOST_RE.fullmatch(host):
        raise LeaseValidationError("host ist ungültig")
    if worker_id.rsplit("@", 1)[1].lower() != host.lower():
        raise LeaseValidationError("host muss dem Hostteil von worker_id entsprechen")
    return worker_id, host


def _validate_lease_ref(lease_id: Any, fence: Any) -> tuple[str, int]:
    try:
        parsed = uuid.UUID(str(lease_id))
    except (ValueError, AttributeError, TypeError):
        raise LeaseValidationError("lease_id muss eine UUID sein") from None
    if parsed.version != 4 or str(parsed) != lease_id:
        raise LeaseValidationError("lease_id muss eine kanonische UUIDv4 sein")
    if type(fence) is not int or fence <= 0:
        raise LeaseValidationError("fence muss eine positive Ganzzahl sein")
    return lease_id, fence


def _salt_ref(source: Any) -> str | None:
    """Vertrag §7: Claim-Salt nur bei Ticket-Provenienz; reine Dedup-Referenz."""
    match = _TICKET_RE.search(str(source or ""))
    if not match:
        return None
    return hashlib.sha256(("claim-salt:v1:" + match.group(1)).encode("utf-8")).hexdigest()


def _is_creator(worker_id: str, created_by: Any) -> bool:
    creator = str(created_by or "").strip().lower()
    if not creator:
        return False
    return worker_id.lower() == creator or worker_id.rsplit("@", 1)[0].lower() == creator


def _lease_state(row: Mapping[str, Any], now: datetime, cfg: LeaseConfig) -> dict[str, Any]:
    """Klassifiziert den aktuellen Halter: none | lease | legacy, jeweils live/abgelaufen."""
    status = row.get("status")
    if row.get("claim_id"):
        expires = parse_ts(row.get("claim_expires_at"))
        live = status == "in_progress" and expires is not None and now < expires
        return {"kind": "lease", "live": live, "expires_at": expires}
    if status == "in_progress" and row.get("claimed_by"):
        claimed = parse_ts(row.get("claimed_at"))
        expires = claimed + timedelta(seconds=cfg.legacy_claim_seconds) if claimed else None
        # Unbekannter Zeitstempel darf nie Ablauf bedeuten (wie Reaper): fail-closed.
        live = expires is None or now < expires
        return {"kind": "legacy", "live": live, "expires_at": expires}
    return {"kind": "none", "live": False, "expires_at": None}


def _holder_view(row: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "worker_id": row.get("claimed_by"),
        "host": row.get("claim_host"),
        "intent": row.get("claim_intent"),
        "expires_at": _fmt(state["expires_at"]) if state.get("expires_at") else None,
    }


def task_content_version(row: Mapping[str, Any]) -> str:
    """Fingerprint des Auftrags; Status/Heartbeat ändern dessen Inhalt nicht."""
    volatile = {"claimed_by", "claimed_at", "status", "updated_at", "started_at", "completed_at", "task_version"}
    content = {
        key: {"__bytes_sha256__": hashlib.sha256(value).hexdigest()} if isinstance(value, bytes) else value
        for key, value in row.items()
        if not key.startswith("claim_") and key not in volatile and value is not None and not (key == "needs_split" and value == 0)
    }
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _validate_task_version(value: Any, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise LeaseValidationError("task_version muss ein SHA-256-Fingerprint sein")
    return value


def resume_after_429(conn, task_id, fence):
    """An ordinary return does not consume a cooldown before result submission."""
    if fence <= 1:
        return False
    from .worker_rate_limit_cooldown import OPENROUTER_429_RETURN_REASON

    row = conn.execute(
        """SELECT json_extract(new_value, '$.outcome') FROM task_history
           WHERE task_id=? AND action='lease_release'
             AND CASE WHEN json_valid(new_value) THEN
                 json_type(new_value, '$.fence')='integer'
                 AND json_extract(new_value, '$.fence') BETWEEN 1 AND ?
                 AND (json_extract(new_value, '$.outcome') IN ('review', 'done')
                      OR (json_extract(new_value, '$.outcome')='return'
                          AND json_extract(new_value, '$.note')=?))
             END
           ORDER BY id DESC LIMIT 1""",
        (task_id, fence - 1, OPENROUTER_429_RETURN_REASON),
    ).fetchone()
    return row is not None and row[0] == "return"


def _cooldown_scope_id(lease_id):
    return hashlib.sha256(f"bach:cooldown-chat:{lease_id}".encode()).hexdigest()


def cooldown_scope_for_lease(conn, task_id, lease_id, fence):
    """Scope a result submission by this lease holder must carry, or None.

    Same derivation as the grant ack; release still verifies it under the fence.
    Lets the holder-run CLI (no ack at hand) satisfy the post-429 binding.
    """
    return _cooldown_scope_id(lease_id) if resume_after_429(conn, task_id, fence) else None


def _ack(conn, row: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    resumed = resume_after_429(conn, row["id"], int(row["claim_fence"]))
    return {
        "granted": True,
        "task_id": row["id"],
        "lease_id": row["claim_id"],
        "fence": int(row["claim_fence"]),
        "worker_id": row["claimed_by"],
        "host": row["claim_host"],
        "issued_at": row["claim_issued_at"],
        "expires_at": row["claim_expires_at"],
        "ttl_profile": row["claim_ttl_profile"],
        "server_now": _fmt(now),
        "task_version": row.get("claim_task_version"),
        "result_generation": row.get("claim_result_generation"),
        "resume_after_429": resumed,
        **({"cooldown_scope_id": _cooldown_scope_id(row["claim_id"])} if resumed else {}),
    }


def _deny(task_id: int, reason: str, now: datetime, **extra: Any) -> LeaseResult:
    payload = {"granted": False, "task_id": task_id, "reason": reason, **extra, "server_now": _fmt(now)}
    return LeaseResult(payload, http_status=409)


def _history(conn: sqlite3.Connection, task_id: int, action: str, changed_by: str,
             now: datetime, detail: Mapping[str, Any], old_value: Any = None) -> int:
    """Audit-Zeile ohne lease_id (Capability gehört nicht ins Protokoll)."""
    cursor = conn.execute(
        """INSERT INTO task_history
           (task_id, action, field_changed, old_value, new_value, changed_by, changed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (task_id, action, "lease", old_value, json.dumps(dict(detail), ensure_ascii=False, sort_keys=True),
         changed_by, _local_naive(now)),
    )
    return cursor.lastrowid


def _begin(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        raise RuntimeError("Lease-Operation braucht eine Verbindung ohne offene Transaktion")
    conn.execute("BEGIN IMMEDIATE")


def _choose_profile(requested: str | None, row: Mapping[str, Any], cfg: LeaseConfig) -> str:
    name = (requested or cfg.default_profile).upper()
    if name not in cfg.profiles:
        raise LeaseValidationError(f"ttl_profile muss einer von {sorted(cfg.profiles)} sein")
    if name == "XL":
        try:
            estimated = int(row.get("estimated_minutes") or 0)
        except (TypeError, ValueError):
            estimated = 0
        if estimated <= XL_MIN_ESTIMATED_MINUTES:
            name = "L"  # Vertrag §6: Lead stuft herab, ACK nennt das vergebene Profil
    return name


# ---------------------------------------------------------------------------
# Operationen
# ---------------------------------------------------------------------------

def acquire_lease(conn: sqlite3.Connection, task_id: int, *, worker_id: str, host: str,
                  request_id: str, ttl_profile: str | None = None, intent: str = "",
                  task_version: str | None = None, result_generation: str | None = None,
                  device: str | None = None, config: LeaseConfig | None = None,
                  now: datetime | None = None, _review_grant: object | None = None) -> LeaseResult:
    """Vertrag §5.1. Gewährt höchstens einen lebenden Lease pro Task."""
    return _acquire_lease(conn, task_id, worker_id=worker_id, host=host,
        request_id=request_id, ttl_profile=ttl_profile, intent=intent,
        task_version=task_version, result_generation=result_generation, device=device, config=config, now=now,
        _review_grant=_review_grant)


def _native_creator_grant(conn, binding, row, version):
    """Inspect the exact one-shot grant under the acquire write lock."""
    if not isinstance(binding, _NativeCreatorBinding):
        return None, "creator_delegation_invalid"
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_sequence_creator_delegations'").fetchone() is None:
        return None, "creator_delegation_invalid"
    cur = conn.execute("""SELECT * FROM native_sequence_creator_delegations
        WHERE run_id=? AND cursor=? AND task_id=?""", (binding.run_id, binding.cursor, row["id"]))
    saved = cur.fetchone()
    if saved is None:
        return None, "creator_delegation_invalid"
    grant = dict(saved) if isinstance(saved, sqlite3.Row) else dict(zip((c[0] for c in cur.description), saved))
    keys = ("run_id", "cursor", "task_id", "task_version", "slot_id", "start_request_id",
            "service_instance", "generation", "worker_id", "host", "acquire_request_id")
    if (any(grant[key] != getattr(binding, key) for key in keys)
            or version != binding.task_version or row.get("assigned_slot") != binding.slot_id
            or row.get("source") != f"marblerun:{binding.run_id}:{binding.cursor}"):
        return None, "creator_delegation_invalid"
    run = conn.execute("""SELECT owner_service,stop_requested,phase,state_json
        FROM native_sequence_runs WHERE run_id=?""", (binding.run_id,)).fetchone()
    step = conn.execute("""SELECT worker_id,request_id,generation,authority_id
        FROM native_sequence_steps WHERE run_id=? AND cursor=? AND task_id=?""",
        (binding.run_id, binding.cursor, binding.task_id)).fetchone()
    if (run is None or step is None or run[0] != binding.service_instance
            or tuple(step[:2]) != (binding.slot_id, binding.start_request_id)
            or step[2] not in (None, binding.generation)
            or step[3] not in (None, binding.service_instance)):
        return None, "creator_delegation_invalid"
    if grant["revoked_at"] is not None or run[1] or run[2] in {"complete", "failed", "stopped"}:
        return None, "creator_delegation_revoked"
    state = json.loads(run[3]) if run[3] else {}
    if state.get("cursor", 0) != binding.cursor:
        return None, "creator_delegation_invalid"
    return grant, None


def _acquire_native_creator_lease(conn, task_id, *, delegation, worker_id, host,
                                 task_version, ttl_profile=None, config=None, now=None):
    """Internal local entry; a persisted grant is required even outside the creator window."""
    if (not isinstance(delegation, _NativeCreatorBinding)
            or (task_id, worker_id, host, task_version) !=
               (delegation.task_id, delegation.worker_id, delegation.host, delegation.task_version)
            or type(delegation.cursor) is not int or delegation.cursor < 0
            or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value)
                   for value in (delegation.run_id, delegation.start_request_id,
                                 delegation.service_instance, delegation.generation))):
        raise LeaseValidationError("Private Creator-Delegation stimmt nicht mit dem Workerlauf überein")
    return _acquire_lease(conn, task_id, worker_id=worker_id, host=host,
        request_id=delegation.acquire_request_id, task_version=task_version,
        ttl_profile=ttl_profile, config=config, now=now,
        creator_delegation=delegation, result_generation=delegation.generation)


def _acquire_lease(conn: sqlite3.Connection, task_id: int, *, worker_id: str, host: str,
                   request_id: str, ttl_profile: str | None = None, intent: str = "",
                   task_version: str | None = None, device: str | None = None,
                   config: LeaseConfig | None = None, now: datetime | None = None,
                   creator_delegation: _NativeCreatorBinding | None = None,
                   result_generation: str | None = None,
                   _review_grant: object | None = None) -> LeaseResult:
    cfg = config or LeaseConfig.from_env()
    task_id = _validate_task_id(task_id)
    worker_id, host = _validate_worker(worker_id, host)
    task_version = _validate_task_version(task_version)
    if result_generation is not None and (not isinstance(result_generation, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", result_generation)):
        raise LeaseValidationError("Ungültige Ergebnisgeneration")
    if not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id):
        raise LeaseValidationError("request_id muss 16-128 Zeichen [A-Za-z0-9._:-] haben")
    intent = str(intent or "")[:500]
    ensure_task_lease_schema(conn)

    _begin(conn)
    try:
        # BEGIN IMMEDIATE may wait past expiry; sample live time only under the lock.
        now = now if now is not None else _utcnow()
        row = _row(conn, task_id)
        if row is None:
            raise TaskNotFound(task_id)
        version = task_content_version(row)
        if task_version is not None and task_version != version:
            conn.rollback()
            return _deny(task_id, "stale_task_version", now)
        # Review jobs share this tasks table, but a task marker alone never
        # grants authority. Only the private local grant can pass the review
        # validator; an ordinary task can never consume a review grant.
        try:
            from hub._services import worker_result_review
        except ImportError:  # pragma: no cover - Paketimport aus system/hub
            try:
                from . import worker_result_review
            except ImportError:
                conn.rollback()
                return _deny(task_id, "not_claimable", now)
        try:
            review_marker = worker_result_review.review_task_marker(conn, task_id)
            if review_marker:
                if (_review_grant is None or result_generation != getattr(_review_grant, "generation", None)
                        or not worker_result_review.validate_review_acquire(
                        conn, row, worker_id=worker_id, host=host, grant=_review_grant, now=now)):
                    conn.rollback()
                    return _deny(task_id, "not_claimable", now)
            elif _review_grant is not None:
                conn.rollback()
                return _deny(task_id, "not_claimable", now)
        except Exception:  # noqa: BLE001 -- Review authority fails closed.
            conn.rollback()
            return _deny(task_id, "not_claimable", now)
        review_authorized = bool(review_marker)
        state = _lease_state(row, now, cfg)
        grant = None
        if creator_delegation is not None:
            grant, reason = _native_creator_grant(conn, creator_delegation, row, version)
            if reason is not None:
                conn.rollback()
                return _deny(task_id, reason, now)
            replay = (state["live"] and state["kind"] == "lease"
                      and row.get("claimed_by") == worker_id and row.get("claim_host") == host
                      and row.get("claim_request_id") == request_id
                      and grant["consumed_fence"] == int(row.get("claim_fence") or 0))
            if grant["consumed_at"] is not None and not replay:
                conn.rollback()
                return _deny(task_id, "creator_delegation_consumed", now)

        if state["live"]:
            if (state["kind"] == "lease" and row.get("claimed_by") == worker_id
                    and row.get("claim_request_id") == request_id
                    and (grant is None or grant["consumed_at"] is not None)):
                conn.rollback()
                if row.get("claim_task_version") != version:
                    return _deny(task_id, "stale_task_version", now)
                if row.get("claim_result_generation") != result_generation:
                    return _deny(task_id, "conflict", now)
                return LeaseResult(_ack(conn, row, now) | {"replayed": True})
            conn.rollback()
            reason = "already_held_by_caller" if row.get("claimed_by") == worker_id else "held"
            return _deny(task_id, reason, now, holder=_holder_view(row, state),
                         legacy=state["kind"] == "legacy")

        status = row.get("status")
        if status in TERMINAL_STATUSES or (status not in CLAIMABLE_STATUSES and status != "in_progress"):
            conn.rollback()
            return _deny(task_id, "not_claimable", now, status=status)

        deps = inspect_task_dependencies(conn, row.get("depends_on"))
        if deps["blocked"]:
            conn.rollback()
            return _deny(task_id, "not_claimable", now, status=status,
                         blocked_by={k: deps[k] for k in ("unfinished", "missing", "invalid")})

        try:
            from hub._services.chat.worker_tool_trace import task_trace_recovery_state
            trace_state = task_trace_recovery_state(conn, task_id)
        except Exception:  # noqa: BLE001 -- Fail closed; raw trace errors stay private.
            conn.rollback()
            return _deny(task_id, "tool_trace_unavailable", now, status=status)
        if trace_state == "unresolved":
            conn.rollback()
            return _deny(task_id, "unresolved_tool_trace", now, status=status)
        if trace_state not in {"legacy", "clear"}:
            conn.rollback()
            return _deny(task_id, "tool_trace_unavailable", now, status=status)

        created = parse_ts(row.get("created_at"))
        window = _creator_window_seconds(conn, task_id, cfg) if created is not None else 0
        if created is not None and window > 0 and created <= now + timedelta(seconds=60):
            until = created + timedelta(seconds=window)
            if (now < until and not _is_creator(worker_id, row.get("created_by"))
                    and grant is None and not review_authorized):
                conn.rollback()
                return _deny(task_id, "creator_priority", now, until=_fmt(until))

        profile = _choose_profile(ttl_profile, row, cfg)
        ttl, _max_total = cfg.profiles[profile]
        lease_id = str(uuid.uuid4())
        issued = _fmt(now)
        expires = _fmt(now + timedelta(seconds=ttl))
        old_fence = int(row.get("claim_fence") or 0)
        history_incarnation = row.get("claim_history_incarnation") or uuid.uuid4().hex
        cursor = conn.execute(
            """UPDATE tasks
                  SET status = 'in_progress', claim_id = ?, claimed_by = ?, claim_host = ?,
                      claim_issued_at = ?, claim_expires_at = ?, claim_heartbeat_at = ?,
                      claim_fence = COALESCE(claim_fence, 0) + 1, claim_ttl_profile = ?,
                      claim_salt_ref = ?, claim_intent = ?, claim_request_id = ?, claim_task_version = ?,
                      claim_result_generation = ?,
                      claim_history_incarnation = ?,
                      claimed_at = ?, updated_at = ?,
                      started_at = COALESCE(started_at, ?)
                WHERE id = ? AND COALESCE(claim_fence, 0) = ? AND status = ?""",
            (lease_id, worker_id, host, issued, expires, issued, profile, _salt_ref(row.get("source")),
             intent or None, request_id, version, result_generation, history_incarnation,
             _local_naive(now), _local_naive(now), _local_naive(now),
             task_id, old_fence, status),
        )
        if cursor.rowcount != 1:  # unter BEGIN IMMEDIATE nicht erwartbar; fail-closed
            conn.rollback()
            return _deny(task_id, "conflict", now)
        delegated_detail = {}
        if grant is not None:
            consumed = conn.execute("""UPDATE native_sequence_creator_delegations
                SET consumed_at=?,consumed_fence=?
                WHERE run_id=? AND cursor=? AND task_id=? AND acquire_request_id=?
                      AND consumed_at IS NULL AND revoked_at IS NULL""",
                (issued, old_fence + 1, creator_delegation.run_id, creator_delegation.cursor,
                 task_id, request_id))
            if consumed.rowcount != 1:
                conn.rollback()
                return _deny(task_id, "creator_delegation_consumed", now)
            delegated_detail["creator_delegation"] = {key: grant[key] for key in
                ("run_id", "cursor", "slot_id", "start_request_id", "service_instance", "generation")}
        _history(conn, task_id, "lease_acquire", worker_id, now, {
            **delegated_detail,
            "fence": old_fence + 1, "host": host, "ttl_profile": profile, "expires_at": expires,
            "requested_profile": (ttl_profile or cfg.default_profile).upper(),
            "took_over": state["kind"], "device": device,
            "history_incarnation": history_incarnation, "acquired_at": issued,
        }, old_value=status)
        ack = _ack(conn, _row(conn, task_id) or {}, now)
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return LeaseResult(ack)


def _lease_read_payload(task_id, row, now, cfg, lease_id=None):
    """Serialize the same public holder view for reads and own observations."""
    state = _lease_state(row, now, cfg)
    payload: dict[str, Any] = {
        "task_id": task_id,
        "status": row.get("status"),
        "leased": bool(state["live"]),
        "fence": int(row.get("claim_fence") or 0),
        "legacy": state["kind"] == "legacy",
        "server_now": _fmt(now),
        "task_version": task_content_version(row),
    }
    if state["live"]:
        payload.update({
            "holder": _holder_view(row, state),
            "issued_at": row.get("claim_issued_at") if state["kind"] == "lease" else None,
            "expires_at": _fmt(state["expires_at"]) if state["expires_at"] else None,
            "ttl_profile": row.get("claim_ttl_profile"),
        })
        if lease_id and state["kind"] == "lease" and lease_id == row.get("claim_id"):
            payload["own"] = True
    return payload


def read_lease(conn: sqlite3.Connection, task_id: int, *, lease_id: str | None = None,
               config: LeaseConfig | None = None, now: datetime | None = None) -> LeaseResult:
    """Vertrag §5.2. Holder-Ansicht ohne lease_id; own nur bei passender lease_id."""
    cfg = config or LeaseConfig.from_env()
    task_id = _validate_task_id(task_id)
    ensure_task_lease_schema(conn)
    now = now or _utcnow()
    row = _row(conn, task_id)
    if row is None:
        raise TaskNotFound(task_id)
    return LeaseResult(_lease_read_payload(task_id, row, now, cfg, lease_id))


def _observe_owned_task(conn, task_id, *, lease_id, fence, task_version):
    """SDK-only observation of an existing authority, never a grant or migration.

    The SDK supplies its fresh mode=ro connection. A deferred read transaction
    keeps the schema check and one holder/content row in the same snapshot.
    """
    task_id = _validate_task_id(task_id)
    lease_id, fence = _validate_lease_ref(lease_id, fence)
    _validate_task_version(task_version, required=True)
    if conn.in_transaction or conn.execute("PRAGMA query_only").fetchone()[0] != 1:
        raise LeaseValidationError("Own-Beobachtung braucht eine frische Nur-Lese-Verbindung")
    cfg = LeaseConfig.from_env()
    conn.execute("BEGIN")
    try:
        table = conn.execute(
            "SELECT type FROM main.sqlite_master WHERE name = 'tasks'"
        ).fetchone()
        columns = {row[1]: row for row in conn.execute("PRAGMA main.table_info(tasks)")}
        required = {"id", "status", "claimed_by", "claimed_at"} | {
            name for name, _declaration in LEASE_COLUMNS
        }
        if (not table or table[0] != "table" or not required <= columns.keys()
                or str(columns["id"][2]).upper() != "INTEGER"
                or [name for name, col in columns.items() if col[5]] != ["id"]):
            raise LeaseValidationError("Vollständiges natives Task-Lease-Schema erforderlich")
        now = _utcnow()
        row, reason = _load_for_holder(conn, task_id, lease_id, fence, now, cfg, task_version)
        if reason:
            return None, _deny(task_id, reason, now)
        # SQLite's dynamic typing must not weaken the holder's exact fence.
        if type(row.get("claim_fence")) is not int or row["claim_fence"] != fence:
            raise LeaseValidationError("Ungültiger nativer Lease-Fence")
        payload = _lease_read_payload(task_id, row, now, cfg, lease_id)
        return row, LeaseResult(payload)
    finally:
        conn.rollback()


def read_worker_leases(conn: sqlite3.Connection, worker_id: str, *,
                       config: LeaseConfig | None = None, now: datetime | None = None) -> LeaseResult:
    """Complete holder-only view for one physical worker, across all task statuses."""
    if not isinstance(worker_id, str) or not _WORKER_RE.fullmatch(worker_id):
        raise LeaseValidationError("worker_id muss das Format <agent>@<host> haben")
    ensure_task_lease_schema(conn)
    cfg = config or LeaseConfig.from_env()
    observed = now or _utcnow()
    cursor = conn.execute("SELECT * FROM tasks WHERE claimed_by=? ORDER BY id", (worker_id,))
    names = [column[0] for column in cursor.description]
    leases = []
    for value in cursor.fetchall():
        row = dict(value) if isinstance(value, sqlite3.Row) else dict(zip(names, value))
        if (row.get("status") == "in_progress" and row.get("claim_id")
                and parse_ts(row.get("claim_expires_at")) is None):
            raise LeaseValidationError("Worker-Lease-Lebensdauer ist nicht verifizierbar")
        state = _lease_state(row, observed, cfg)
        if state["live"]:
            leases.append({"task_id": row["id"], "fence": int(row.get("claim_fence") or 0),
                           "expires_at": _fmt(state["expires_at"]) if state["expires_at"] else None,
                           "legacy": state["kind"] == "legacy"})
    return LeaseResult({"schema": "bach.worker-leases.v1", "worker_id": worker_id,
                        "server_now": _fmt(observed), "complete": True, "leases": leases})


def _load_for_holder(conn, task_id, lease_id, fence, now, cfg, task_version=None):
    """Gemeinsame Halterprüfung; mutierende Aufrufer halten die Schreibsperre."""
    row = _row(conn, task_id)
    if row is None:
        raise TaskNotFound(task_id)
    if row.get("claim_id") != lease_id or int(row.get("claim_fence") or 0) != fence:
        return row, "stale_fence"
    state = _lease_state(row, now, cfg)
    if not state["live"]:
        return row, "expired"
    version = row.get("claim_task_version")
    if not version or version != task_content_version(row) or (task_version is not None and task_version != version):
        return row, "stale_task_version"
    return row, None


def renew_lease(conn: sqlite3.Connection, task_id: int, *, lease_id: str, fence: int,
                task_version: str | None = None,
                config: LeaseConfig | None = None, now: datetime | None = None,
                _project_binding: str | None = None) -> LeaseResult:
    """Vertrag §5.3. Verlängert nie verkürzend, nur lebend, gedeckelt auf profile_max_total.

    _project_binding: optionaler Client-Passthrough; wird angenommen, aber nicht ausgewertet.
    """
    cfg = config or LeaseConfig.from_env()
    task_id = _validate_task_id(task_id)
    lease_id, fence = _validate_lease_ref(lease_id, fence)
    task_version = _validate_task_version(task_version)
    ensure_task_lease_schema(conn)
    _begin(conn)
    try:
        # BEGIN IMMEDIATE may wait past expiry; sample live time only under the lock.
        now = now if now is not None else _utcnow()
        row, problem = _load_for_holder(conn, task_id, lease_id, fence, now, cfg, task_version)
        if problem:
            conn.rollback()
            return _deny(task_id, problem, now)
        profile = row.get("claim_ttl_profile") or cfg.default_profile
        ttl, max_total = cfg.profiles.get(profile, cfg.profiles[cfg.default_profile])
        issued = parse_ts(row.get("claim_issued_at")) or now
        current = parse_ts(row.get("claim_expires_at"))
        cap = issued + timedelta(seconds=max_total)
        if current >= cap:
            conn.rollback()
            return _deny(task_id, "max_total_reached", now, expires_at=row.get("claim_expires_at"))
        new_expires = _fmt(min(max(current, now + timedelta(seconds=ttl)), cap))
        cursor = conn.execute(
            """UPDATE tasks SET claim_expires_at = ?, claim_heartbeat_at = ?, claimed_at = ?, updated_at = ?
                WHERE id = ? AND claim_id = ? AND claim_fence = ? AND status = 'in_progress'""",
            (new_expires, _fmt(now), _local_naive(now), _local_naive(now), task_id, lease_id, fence),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return _deny(task_id, "stale_fence", now)
        _history(conn, task_id, "lease_renew", row.get("claimed_by") or "unknown", now,
                 {"fence": fence, "expires_at": new_expires})
        ack = _ack(conn, _row(conn, task_id) or {}, now)
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return LeaseResult(ack)


def release_lease(conn: sqlite3.Connection, task_id: int, *, lease_id: str, fence: int,
                  task_version: str | None = None,
                  outcome: str, result_ref: str = "", note: str = "",
                  worker_result: dict | None = None,
                  config: LeaseConfig | None = None, now: datetime | None = None,
                  _review_binding=None,
                  _project_binding: str | None = None) -> LeaseResult:
    """Vertrag §5.4 + §8.4. Einziger Weg für den Abschluss einer geleasten Task.

    Bei veraltetem Fence oder abgelaufenem Lease wird nichts am Status geändert;
    ein mitgeliefertes Ergebnis wird nur als ``late_result`` protokolliert.

    _project_binding: optionaler Client-Passthrough; wird angenommen, aber nicht ausgewertet.
    """
    cfg = config or LeaseConfig.from_env()
    task_id = _validate_task_id(task_id)
    lease_id, fence = _validate_lease_ref(lease_id, fence)
    task_version = _validate_task_version(task_version)
    if outcome not in RELEASE_OUTCOMES:
        raise LeaseValidationError(f"outcome muss einer von {sorted(RELEASE_OUTCOMES)} sein")
    result_ref = str(result_ref or "")[:500]
    if worker_result is not None:
        from .task_result_service import validate_submission
        try:
            validate_submission(worker_result)
        except ValueError as exc:
            raise LeaseValidationError(str(exc)) from None
        if outcome != "review" or result_ref or note:
            raise LeaseValidationError("Worker-Ergebnisabgabe benötigt Review ohne fremden Ergebnisbezug")
    elif outcome == "review" and not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*", result_ref):
        raise LeaseValidationError("Review-Abschluss braucht eine bestätigte GitHub-PR-Referenz")
    note = str(note or "")[:4000]
    if worker_result is not None:
        # Reject a task-specific overflow before schema setup or a release transaction.
        # The current row is checked again under BEGIN IMMEDIATE before insertion.
        preflight_row = _row(conn, task_id)
        if preflight_row is not None:
            from .task_result_service import validate_submission
            try:
                validate_submission(worker_result, max_chars=preflight_row.get("result_max_chars"))
            except ValueError as exc:
                raise LeaseValidationError(str(exc)) from None
    ensure_task_lease_schema(conn)

    try:
        from hub.task_audit import GateReopenBlocked, apply_task_field_changes
    except ImportError:  # pragma: no cover
        from ..task_audit import (  # type: ignore
            GateReopenBlocked,
            apply_task_field_changes,
        )

    _begin(conn)
    try:
        # BEGIN IMMEDIATE may wait past expiry; sample live time only under the lock.
        now = now if now is not None else _utcnow()
        row, problem = _load_for_holder(conn, task_id, lease_id, fence, now, cfg, task_version)
        if problem:
            recorded = False
            if worker_result is not None:
                note = worker_result["result"]
            if result_ref or note:
                _history(conn, task_id, "late_result", "lease-holder", now,
                         {"fence": fence, "outcome": outcome, "result_ref": result_ref,
                          "note": note, "reason": problem})
                conn.commit()
                recorded = True
            else:
                conn.rollback()
            return _deny(task_id, problem, now, late_result_recorded=recorded)

        worker = row.get("claimed_by") or "lease-holder"
        submitted = None
        required_generation = row.get("claim_result_generation")
        if required_generation and (outcome == "done" or
                worker_result is not None and worker_result.get("generation") != required_generation):
            conn.rollback()
            return _deny(task_id, "completion_guard", now,
                         detail="Native Worker geben ihr generationgebundenes Ergebnis zur getrennten Review-Abnahme ab")
        if worker_result is not None:
            resume = resume_after_429(conn, task_id, fence)
            expected_scope = _cooldown_scope_id(lease_id) if resume else None
            if worker_result.get("cooldown_scope_id") != expected_scope:
                conn.rollback()
                return _deny(task_id, "completion_guard", now, detail="429-Session-Scope fehlt oder ist ungültig")
            from .worker_result_review import review_task_marker, validate_review_release
            if review_task_marker(conn, task_id) and not validate_review_release(
                    conn, row, worker_result, _review_binding):
                conn.rollback()
                return _deny(task_id, "completion_guard", now,
                             detail="Review-Abgabe hat keinen aktuellen privaten Ziel- und Ausführungsbeleg")
        if worker_result is not None:
            from .task_result_service import (CooldownResultUnchanged, WorkerSelfCheckRequired, insert_submission,
                                              result_reference)
            try:
                submitted = insert_submission(
                    conn, row, worker_result, worker=worker, now=_local_naive(now),
                    max_chars=row.get("result_max_chars"),
                )
            except CooldownResultUnchanged as exc:
                conn.rollback()
                return _deny(task_id, "completion_guard", now, detail=str(exc))
            except WorkerSelfCheckRequired:
                raise LeaseSelfCheckRequired("Vollständiger Selbstcheck erforderlich") from None
            except ValueError as exc:
                raise LeaseValidationError(str(exc)) from None
            result_ref = result_reference(submitted)
        new_status = RELEASE_OUTCOMES[outcome]
        try:
            apply_task_field_changes(conn, task_id, row, {"status": new_status},
                                     changed_by=worker, allow_reopen=True,
                                     lease_authorized=True,
                                     block_reason=f"lease_release: {note or outcome}")
        except (ValueError, GateReopenBlocked) as exc:  # z. B. Abschluss-Guard "Codeänderungen ohne PR"
            conn.rollback()
            return _deny(task_id, "completion_guard", now, detail=str(exc))
        assignments = ", ".join(f"{name} = NULL" for name in _CLEARED_ON_RELEASE)
        cursor = conn.execute(
            f"UPDATE tasks SET {assignments} WHERE id = ? AND claim_id = ? AND claim_fence = ?",
            (task_id, lease_id, fence),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return _deny(task_id, "stale_fence", now)
        release_detail = {"fence": fence, "outcome": outcome,
                          "result_ref": result_ref, "note": note}
        receipt = None
        if submitted is not None:
            from .task_result_service import prepare_submission_receipt
            if expected_scope is not None:
                submitted["cooldown_scope_id"] = expected_scope
            receipt = prepare_submission_receipt(conn, submitted)
            release_detail["submission_receipt"] = receipt
        event_id = _history(conn, task_id, "lease_release", worker, now,
                            release_detail, old_value="in_progress")
        after = _row(conn, task_id) or {}
        ack = {
            "released": True, "task_id": task_id, "outcome": outcome, "status": after.get("status"),
            "fence": int(after.get("claim_fence") or 0), "server_now": _fmt(now),
        }
        if submitted is not None:
            from .task_result_service import finish_submission
            ack["worker_result"] = finish_submission(conn, submitted, event_id, receipt)
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return LeaseResult(ack)


#: Native worker identities never act as operators for their own stuck tasks.
_NATIVE_WORKER_RE = re.compile(r"^worker-[0-9a-f]{32}@", re.IGNORECASE)


def reclaim_unresolved_lease(conn: sqlite3.Connection, task_id: int, *, operator: str, fence: int,
                             reason: str, device: str | None = None,
                             config: LeaseConfig | None = None, now: datetime | None = None) -> LeaseResult:
    """Operator reclaim of exactly one task whose expired holder left an unresolvable tool trace.

    Only an expired lease with exactly this fence and an ``unresolved`` trace qualifies.
    The task becomes ``blocked`` for human review; the append-only trace and the
    holder's possible effects stay untouched. Every other case is denied, never reaped.
    """
    cfg = config or LeaseConfig.from_env()
    task_id = _validate_task_id(task_id)
    if (not isinstance(operator, str) or not _WORKER_RE.fullmatch(operator)
            or _NATIVE_WORKER_RE.match(operator)):
        raise LeaseValidationError("operator muss <agent>@<host> sein und darf kein nativer Worker sein")
    # Review #562: the operator string is self-attested. When the caller carries an
    # authenticated device identity, the operator's host part must match it exactly
    # (case-sensitive); a device=None caller (service layer, no device context) stays allowed.
    if device:
        if not isinstance(device, str) or operator.rsplit("@", 1)[-1] != device:
            raise LeaseValidationError("operator passt nicht zur authentifizierten Geräteidentität")
    if type(fence) is not int or fence <= 0:
        raise LeaseValidationError("fence muss eine positive Ganzzahl sein")
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or len(reason) > 500 or any(ord(char) < 32 for char in reason):
        raise LeaseValidationError("reason muss 1 bis 500 Zeichen ohne Steuerzeichen haben")
    ensure_task_lease_schema(conn)
    try:
        from hub.task_audit import apply_task_field_changes
    except ImportError:  # pragma: no cover
        from ..task_audit import apply_task_field_changes  # type: ignore

    _begin(conn)
    try:
        now = now if now is not None else _utcnow()
        row = _row(conn, task_id)
        if row is None:
            raise TaskNotFound(task_id)
        if row.get("status") != "in_progress" or not row.get("claim_id"):
            conn.rollback()
            return _deny(task_id, "not_claimable", now, status=row.get("status"))
        if int(row.get("claim_fence") or 0) != fence:
            conn.rollback()
            return _deny(task_id, "stale_fence", now)
        if _lease_state(row, now, cfg)["live"]:
            conn.rollback()
            return _deny(task_id, "held", now)
        try:
            from hub._services.chat.worker_tool_trace import task_trace_recovery_state
            trace_state = task_trace_recovery_state(conn, task_id)
        except Exception:  # noqa: BLE001 -- Fail closed; raw trace errors stay private.
            conn.rollback()
            return _deny(task_id, "tool_trace_unavailable", now)
        if trace_state != "unresolved":
            conn.rollback()
            return _deny(task_id, "no_unresolved_trace", now)
        apply_task_field_changes(conn, task_id, row, {"status": "blocked"},
                                 changed_by=operator, lease_authorized=True,
                                 block_reason=f"reclaim-unresolved (unklärbarer Werkzeug-Trace): {reason}")
        assignments = ", ".join(f"{name} = NULL" for name in _CLEARED_ON_RELEASE)
        cursor = conn.execute(
            f"UPDATE tasks SET {assignments} WHERE id = ? AND claim_id = ? AND claim_fence = ?",
            (task_id, row["claim_id"], fence),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return _deny(task_id, "stale_fence", now)
        _history(conn, task_id, "lease_reclaim", operator, now,
                 {"fence": fence, "outcome": "blocked", "reason": reason,
                  "trace_state": "unresolved", "previous_holder": row.get("claimed_by"),
                  "device": device},
                 old_value="in_progress")
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return LeaseResult({"reclaimed": True, "task_id": task_id, "status": "blocked",
                        "fence": fence, "server_now": _fmt(now)})


def update_lease(conn: sqlite3.Connection, task_id: int, *, lease_id: str, fence: int,
                 task_version: str, changes: dict[str, Any],
                 config: LeaseConfig | None = None, now: datetime | None = None,
                 _project_binding: str | None = None) -> LeaseResult:
    """Update content and its holder binding in one fenced transaction.

    _project_binding: optionaler Client-Passthrough; wird angenommen, aber nicht ausgewertet.
    """
    from hub.task_audit import ALLOWED_COLUMNS, apply_task_field_changes, normalize_task_tags

    cfg = config or LeaseConfig.from_env()
    task_id = _validate_task_id(task_id)
    lease_id, fence = _validate_lease_ref(lease_id, fence)
    task_version = _validate_task_version(task_version, required=True)
    allowed = ALLOWED_COLUMNS - {"status", "created_by"}
    if not isinstance(changes, dict) or not changes or set(changes) - allowed:
        raise LeaseValidationError("Unbekannte oder fehlende Inhaltsfelder")
    if any(
        name == "result_max_chars"
        and value is not None
        and (type(value) is not int or not 1 <= value <= 3000)
        for name, value in changes.items()
    ):
        raise LeaseValidationError("result_max_chars muss null oder eine Ganzzahl von 1 bis 3000 sein")
    if "needs_split" in changes and (type(changes["needs_split"]) is not int or changes["needs_split"] < 0):
        raise LeaseValidationError("needs_split muss eine nichtnegative Ganzzahl sein")
    if "tags" in changes:
        # Task #2065: Tags dürfen Liste/Text/null sein; Form prüft der gemeinsame Normalisierer.
        try:
            normalize_task_tags(changes["tags"])
        except ValueError as exc:
            raise LeaseValidationError(str(exc)) from exc
    if any(
        not (name in {"result_max_chars", "needs_split"} and (value is None or type(value) is int))
        and name != "tags"
        and not isinstance(value, str)
        for name, value in changes.items()
    ):
        raise LeaseValidationError("Inhaltsfelder müssen Text sein")
    if "title" in changes and not changes["title"].strip():
        raise LeaseValidationError("Der Titel darf nicht leer sein")
    ensure_task_lease_schema(conn)
    _begin(conn)
    try:
        now = now if now is not None else _utcnow()
        row, problem = _load_for_holder(conn, task_id, lease_id, fence, now, cfg, task_version)
        if problem:
            conn.rollback()
            return _deny(task_id, problem, now)
        if "depends_on" in changes:
            dependencies = inspect_task_dependencies(conn, changes["depends_on"])
            if dependencies["missing"] or dependencies["invalid"]:
                raise LeaseValidationError("Ungültige oder fehlende Abhängigkeiten")
        apply_task_field_changes(conn, task_id, row, changes,
                                 changed_by=row.get("claimed_by") or "lease-holder",
                                 now=_local_naive(now), lease_authorized=True)
        version = task_content_version(_row(conn, task_id))
        cursor = conn.execute(
            "UPDATE tasks SET claim_task_version = ? "
            "WHERE id = ? AND claim_id = ? AND claim_fence = ? AND claim_task_version = ?",
            (version, task_id, lease_id, fence, task_version),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return _deny(task_id, "stale_fence", now)
        _history(conn, task_id, "lease_update", row.get("claimed_by") or "lease-holder", now,
                 {"fence": fence, "fields": sorted(changes),
                  "previous_task_version": task_version, "task_version": version})
        payload = {"updated": True, "task_id": task_id, "fence": fence,
                   "previous_task_version": task_version, "task_version": version,
                   "fields": sorted(changes), "server_now": _fmt(now)}
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return LeaseResult(payload)


def _decomposition_request_digest(subtasks, close_parent, sequential):
    """Correlate a native decomposition retry without storing request text."""
    if (not isinstance(subtasks, list) or not 1 <= len(subtasks) <= 100
            or type(close_parent) is not bool or type(sequential) is not bool
            or any(not isinstance(item, dict) or not isinstance(item.get("title"), str)
                   or not item["title"].strip() for item in subtasks)):
        return None
    normalized = [{**item, "title": item["title"].strip()} for item in subtasks]
    try:
        raw = json.dumps({"subtasks": normalized, "close_parent": close_parent,
                          "sequential": sequential}, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(raw.encode()).hexdigest()


def decompose_lease(conn: sqlite3.Connection, task_id: int, *, lease_id: str, fence: int,
                    task_version: str, subtasks: list[dict[str, Any]], close_parent: bool = True,
                    sequential: bool = False, config: LeaseConfig | None = None,
                    now: datetime | None = None,
                    _project_binding: str | None = None) -> LeaseResult:
    """Lease, Taskversion, Teilaufgaben und Elternabschluss bilden eine Transaktion.

    _project_binding: optionaler Client-Passthrough; wird angenommen, aber nicht ausgewertet.
    """
    try:
        from hub.task_audit import apply_task_field_changes
    except ImportError:  # pragma: no cover - package import from system/hub
        from ..task_audit import apply_task_field_changes

    cfg = config or LeaseConfig.from_env()
    task_id = _validate_task_id(task_id)
    lease_id, fence = _validate_lease_ref(lease_id, fence)
    task_version = _validate_task_version(task_version, required=True)
    if type(close_parent) is not bool or type(sequential) is not bool:
        raise LeaseValidationError("close_parent und sequential müssen boolesch sein")
    if not isinstance(subtasks, list) or not 1 <= len(subtasks) <= 100:
        raise LeaseValidationError("subtasks braucht 1 bis 100 Teilaufgaben")
    allowed = {"title", "description", "priority", "depends_on", "assigned_to", "category",
               "required_model", "assigned_slot", "result_max_chars"}
    normalized = []
    for item in subtasks:
        if not isinstance(item, dict) or set(item) - allowed:
            raise LeaseValidationError("Unbekannte Teilaufgabenfelder")
        if not isinstance(item.get("title"), str) or not item["title"].strip():
            raise LeaseValidationError("Jede Teilaufgabe braucht einen Titel")
        if any(
            name == "result_max_chars"
            and value is not None
            and (type(value) is not int or not 1 <= value <= 3000)
            for name, value in item.items()
        ):
            raise LeaseValidationError("result_max_chars muss null oder eine Ganzzahl von 1 bis 3000 sein")
        if any(
            not (name == "result_max_chars" and (value is None or type(value) is int))
            and not isinstance(value, str)
            for name, value in item.items()
        ):
            raise LeaseValidationError("Teilaufgabenfelder müssen Text sein")
        normalized.append({**item, "title": item["title"].strip()})

    ensure_task_lease_schema(conn)
    _begin(conn)
    try:
        # BEGIN IMMEDIATE may wait past expiry; sample live time only under the lock.
        now = now if now is not None else _utcnow()
        parent, problem = _load_for_holder(conn, task_id, lease_id, fence, now, cfg, task_version)
        if problem:
            conn.rollback()
            return _deny(task_id, problem, now)
        if close_parent and parent.get("claim_result_generation"):
            conn.rollback()
            return _deny(task_id, "completion_guard", now, detail="Native Zerlegung darf den Parent nicht als Done abschließen")
        created = []
        reused = []
        open_children = _open_children_by_title(conn, parent)
        for item in normalized:
            existing = open_children.get(_normalized_title(item["title"]))
            if existing is not None and existing not in created:
                created.append(existing)
                reused.append(existing)
                continue
            dependency = item.get("depends_on") or (str(created[-1]) if sequential and created else "")
            dependencies = inspect_task_dependencies(conn, dependency)
            if dependencies["missing"] or dependencies["invalid"]:
                raise LeaseValidationError("Teilaufgabe hat ungültige oder fehlende Abhängigkeiten")
            cursor = conn.execute(
                """INSERT INTO tasks (title, description, priority, category, assigned_to,
                                      depends_on, created_by, required_model, assigned_slot,
                                      result_max_chars, creation_origin, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'worker', 'pending', ?, ?)""",
                (item["title"], item.get("description", ""), item.get("priority") or parent.get("priority") or "P3",
                 item.get("category") or parent.get("category") or "",
                 item.get("assigned_to") or parent.get("assigned_to") or "bach", dependency,
                 parent.get("claimed_by") or "lease-holder",
                 item.get("required_model", parent.get("required_model")),
                 item.get("assigned_slot", parent.get("assigned_slot")),
                 item.get("result_max_chars", parent.get("result_max_chars")),
                 _local_naive(now), _local_naive(now)),
            )
            created.append(cursor.lastrowid)
        new_ids = [value for value in created if value not in reused]
        notes = f"\n[In {len(new_ids)} Teilaufgaben zerlegt: {new_ids}]" if new_ids else ""
        if reused:
            notes += f"\n[Teilaufgabe bereits offen, nicht erneut angelegt: {reused}]"
        changes = {"description": (parent.get("description") or "") + notes}
        if parent.get("needs_split") and new_ids:
            changes["needs_split"] = 0
        if close_parent:
            changes["status"] = "done"
        try:
            apply_task_field_changes(conn, task_id, parent, changes,
                                     changed_by=parent.get("claimed_by") or "lease-holder",
                                     now=_local_naive(now), lease_authorized=True)
        except ValueError as exc:
            conn.rollback()
            return _deny(task_id, "completion_guard", now, detail=str(exc))
        after = _row(conn, task_id)
        version = task_content_version(after)
        if close_parent:
            assignments = ", ".join(f"{name} = NULL" for name in _CLEARED_ON_RELEASE)
            cursor = conn.execute(
                f"UPDATE tasks SET {assignments} WHERE id = ? AND claim_id = ? AND claim_fence = ? AND claim_task_version = ?",
                (task_id, lease_id, fence, task_version),
            )
        else:
            cursor = conn.execute(
                "UPDATE tasks SET claim_task_version = ? WHERE id = ? AND claim_id = ? AND claim_fence = ? AND claim_task_version = ?",
                (version, task_id, lease_id, fence, task_version),
            )
        if cursor.rowcount != 1:
            conn.rollback()
            return _deny(task_id, "stale_fence", now)
        _history(conn, task_id, "lease_decompose", parent.get("claimed_by") or "lease-holder", now,
                 {"fence": fence, "created_ids": created, "reused_ids": reused, "parent_closed": close_parent,
                  "previous_task_version": task_version, "task_version": version,
                  "request_sha256": _decomposition_request_digest(normalized, close_parent, sequential),
                  "child_task_versions": {str(child_id): task_content_version(_row(conn, child_id))
                                          for child_id in created}})
        payload = {"decomposed": True, "task_id": task_id, "created_ids": created, "reused_ids": reused,
                   "created_count": len(created), "parent_closed": close_parent,
                   "fence": fence, "task_version": version, "server_now": _fmt(now)}
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return LeaseResult(payload)


# ---------------------------------------------------------------------------
# Schutz der Altpfade (Vertrag §5.4 letzter Absatz, §11.3)
# ---------------------------------------------------------------------------
# Liegt zentral in hub.task_audit, damit GUI-PUT, Headless-API, CLI und Chat
# denselben Choke-Point nutzen:
#   * apply_task_field_changes -> LeaseRequired bei Statuswechsel auf lebendem Lease
#   * claim_task_atomic / release_claim -> übernehmen/geben keinen lebenden Lease frei
#     und entwerten verwaiste Lease-Spalten
#   * reap_stale_in_progress_tasks -> entscheidet bei geleasten Tasks nach claim_expires_at
