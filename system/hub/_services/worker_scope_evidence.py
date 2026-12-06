# SPDX-License-Identifier: MIT
"""Private, result-bound Git scope observation; no completion authority.

The SQLite reader verifies only the recorded history. A caller must invoke
project_scope_evidence after closing its SQLite read snapshot to check the
current worktree. Neither observation grants review, User approval or Done.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3

from . import repo_names
from .chat.worker_write_guard import snapshot_task_scope
from .task_lease import _fmt, _history, _local_naive, parse_ts
from .worker_execution_evidence import _submitted, read_execution_evidence

_ACTOR = "native-scope-controller"
_RECEIPT_SCHEMA = "bach.worker-scope-receipt.v1"
_READ_SCHEMA = "bach.worker-scope-evidence.v1"
_REVISION_SCHEMA = "bach.worker-result-revision.v1"
_EVENT_ACTION = "worker_result_scope_capture"
_RESULT_ONLY_PREFLIGHT_ACTION = "worker_result_only_scope_preflight"
_RESULT_ONLY_CAPTURE_ACTION = "worker_result_only_scope_capture"
_RESULT_ONLY_ACTOR = "native-result-only-scope-controller"
_RESULT_ONLY_SCHEMA = "bach.worker-result-only-scope.v1"
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_SUBMISSION_REVISION = re.compile(r"sha256:[0-9a-f]{64}\Z")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SNAPSHOT_KEYS = frozenset({
    "schema", "availability", "task_id", "repository", "origin", "branch",
    "head_oid", "tree_oid", "repo_path_sha256", "worktree_path_sha256",
    "common_dir_sha256", "source_pin", "clean_scope", "status_sha256",
    "index_sha256", "project_state_ref", "workspace_fingerprint",
})


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _row(cursor):
    row = cursor.fetchone()
    return dict(zip((column[0] for column in cursor.description), row)) if row is not None else None


def _unavailable(reason):
    return {"schema": _READ_SCHEMA, "availability": "unavailable",
            "reason": reason, "result_revision": None}


def _ensure_schema(conn):
    """Create the additive ledger only inside the explicit capture write path."""
    conn.execute("""CREATE TABLE IF NOT EXISTS worker_scope_evidence (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL, result_id INTEGER NOT NULL UNIQUE,
        fence INTEGER NOT NULL, generation TEXT NOT NULL,
        task_version TEXT NOT NULL, submission_revision TEXT NOT NULL,
        receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
        event_id INTEGER NOT NULL, captured_at TEXT NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_worker_scope_evidence_task "
                 "ON worker_scope_evidence(task_id,result_id)")


def _snapshot_valid(snapshot, task_id):
    repository = snapshot.get("repository") if isinstance(snapshot, dict) else None
    try:
        from .chat.worker_repo_registry import canonical_repository_id
        repository = canonical_repository_id(repository)
        expected_origin = f"https://github.com/{repository}"
    except Exception:
        return False
    if (not isinstance(snapshot, dict) or set(snapshot) != _SNAPSHOT_KEYS
            or snapshot.get("schema") != "bach.task-scope-snapshot.v1"
            or snapshot.get("availability") != "available"
            or type(snapshot.get("task_id")) is not int or snapshot["task_id"] != task_id
            or snapshot.get("repository") != repository
            or snapshot.get("origin") != expected_origin
            or snapshot.get("branch") != f"refs/heads/bach-task/{task_id}"
            or snapshot.get("clean_scope") != "porcelain-v1-z-all-untracked-no-ignored"
            or not _OID.fullmatch(snapshot.get("head_oid", ""))
            or not _OID.fullmatch(snapshot.get("tree_oid", ""))
            or len(snapshot["head_oid"]) != len(snapshot["tree_oid"])):
        return False
    for key in ("repo_path_sha256", "worktree_path_sha256", "common_dir_sha256",
                "status_sha256", "index_sha256", "project_state_ref", "workspace_fingerprint"):
        if not isinstance(snapshot.get(key), str) or not _HEX.fullmatch(snapshot[key]):
            return False
    if snapshot["status_sha256"] != hashlib.sha256(b"").hexdigest():
        return False
    pin = snapshot["source_pin"]
    if pin is not None and (not isinstance(pin, dict)
            or set(pin) != {"schema", "source_ref", "source_sha", "verified_at"}
            or pin["schema"] not in {"bach.task-public-source.v1", "bach.task-public-source.v2"}
            or (pin["schema"] == "bach.task-public-source.v1"
                and repository not in repo_names.names("ellmos-ai/bach"))
            or not isinstance(pin["source_ref"], str)
            or not pin["source_ref"].startswith("refs/heads/")
            or len(pin["source_ref"]) > 120
            or not isinstance(pin["source_sha"], str)
            or not re.fullmatch(r"[0-9a-f]{40}", pin["source_sha"])
            or not isinstance(pin["verified_at"], str) or not pin["verified_at"]):
        return False
    project = _digest({"repository": snapshot["repository"], "origin": snapshot["origin"],
                       "source_pin": pin, "head_oid": snapshot["head_oid"]})
    workspace = _digest({
        "worktree_path_sha256": snapshot["worktree_path_sha256"],
        "common_dir_sha256": snapshot["common_dir_sha256"],
        "branch": snapshot["branch"], "tree_oid": snapshot["tree_oid"],
        "clean_scope": snapshot["clean_scope"],
        "status_sha256": snapshot["status_sha256"],
        "index_sha256": snapshot["index_sha256"]})
    return (snapshot["project_state_ref"] == project
            and snapshot["workspace_fingerprint"] == workspace)


def _receipt(record, snapshot, captured_at):
    return {"schema": _RECEIPT_SCHEMA, "task_id": record["task_id"],
            "result_id": record["result_id"], "fence": record["fence"],
            "generation": record["generation"],
            "task_scope_version": record["task_version"],
            "result_sha256": record["result_sha256"],
            "submission_revision": record["submission_revision"],
            "submission_event_id": record["submission_event_id"],
            "submitted_status_event_id": record["submitted_status_event_id"],
            "snapshot": snapshot, "captured_at": captured_at}


def _event_detail(receipt, receipt_sha256):
    return {"task_id": receipt["task_id"], "result_id": receipt["result_id"],
            "fence": receipt["fence"], "generation": receipt["generation"],
            "submission_revision": receipt["submission_revision"],
            "task_scope_version": receipt["task_scope_version"],
            "scope_receipt_sha256": receipt_sha256,
            "captured_at": receipt["captured_at"]}


def _result_only_preflight_detail(binding, slot, allowed_repositories, *,
                                  lease_event, registry_sha256):
    ack = binding._ack
    profile = binding._selection_profile
    task = binding.task_snapshot()
    return {
        "schema": _RESULT_ONLY_SCHEMA,
        "task_id": binding.task_id,
        "task_version": task.get("task_version"),
        "assigned_slot": task.get("assigned_slot"),
        "slot_id": slot.get("id"),
        "allowed_tools": list(slot.get("allowed_tools", [])),
        "allowed_repositories": list(allowed_repositories),
        "selection_profile_sha256": _digest(profile),
        "worker_id": ack.worker_id,
        "host": ack.host,
        "lease_id_sha256": hashlib.sha256(str(ack.lease_id).encode("utf-8")).hexdigest(),
        "fence": ack.fence,
        "generation": binding.generation,
        "lease_acquire_event_id": lease_event["event_id"],
        "lease_acquire_sha256": lease_event["sha256"],
        "registry_sha256": registry_sha256,
    }


def _lease_acquire_witness(conn, binding):
    ack = binding._ack
    rows = conn.execute("SELECT id,field_changed,old_value,new_value,changed_by FROM task_history "
                        "WHERE task_id=? AND action='lease_acquire' ORDER BY id",
                        (binding.task_id,)).fetchall()
    matches = []
    for event_id, field_changed, old_value, raw, changed_by in rows:
        detail = json.loads(raw)
        if (isinstance(detail, dict) and detail.get("fence") == ack.fence
                and detail.get("host") == ack.host and changed_by == ack.worker_id):
            matches.append((event_id, field_changed, old_value, detail))
    if len(matches) != 1:
        return None
    event_id, field_changed, old_value, detail = matches[0]
    if (type(event_id) is not int or event_id <= 0 or field_changed != "lease"
            or type(detail.get("fence")) is not int or detail["fence"] != ack.fence
            or detail.get("host") != ack.host or detail.get("took_over") not in {
                "none", "legacy", "lease"}):
        return None
    return {"event_id": event_id, "sha256": _digest(detail), "detail": detail}


def _registry_attestation():
    from .chat.worker_repo_registry import load_registry, registry_path, _read_registry_bytes
    path = registry_path()
    before = _read_registry_bytes(path)
    registry = load_registry(path)
    after = _read_registry_bytes(path)
    if before != after:
        return None
    return hashlib.sha256(before).hexdigest(), registry


def _trace_result_only_safe(conn, task_id, *, require_complete):
    from .chat.worker_tool_trace import task_trace_recovery_state
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                         ("worker_tool_trace_events",)).fetchone()
    if table is None:
        return not require_complete
    if task_trace_recovery_state(conn, task_id) != "clear":
        return False
    names = {row[0] for row in conn.execute(
        "SELECT DISTINCT tool_name FROM worker_tool_trace_events WHERE task_id=?",
        (task_id,)).fetchall()}
    return not (names - {"task_manage"})


def record_result_only_preflight(conn, binding, slot, allowed_repositories) -> bool:
    """Record the controller's exact successful no-repository admission branch."""
    if conn.in_transaction or not isinstance(slot, dict) or not isinstance(allowed_repositories, list):
        return False
    try:
        from .worker_execution_evidence import _holder
        from .chat.worker_repo_registry import is_verified_result_only_task
        from .chat.worker_queue_status import worker_selection_policy
        snapshot = binding.task_snapshot()
        policy = worker_selection_policy(slot)
        if (policy.get("allowed_repositories") != allowed_repositories
                or not is_verified_result_only_task(snapshot, slot, allowed_repositories)
                or slot.get("allowed_tools") != ["task_manage"]
                or allowed_repositories or not _holder(conn, binding, binding._clock())):
            return False
        conn.execute("BEGIN")
        if not _trace_result_only_safe(conn, binding.task_id, require_complete=False):
            conn.rollback()
            return False
        conn.rollback()
        lease_event = _lease_acquire_witness(conn, binding)
        registry_attestation = _registry_attestation()
        if lease_event is None or registry_attestation is None:
            return False
        registry_sha256, registry = registry_attestation
        if str(binding.task_id) in registry["tasks"]:
            return False
        detail = _result_only_preflight_detail(binding, slot, allowed_repositories,
                                               lease_event=lease_event,
                                               registry_sha256=registry_sha256)
        conn.execute("BEGIN IMMEDIATE")
        if not _holder(conn, binding, binding._clock()):
            conn.rollback()
            return False
        if (not is_verified_result_only_task(binding.task_snapshot(), slot, allowed_repositories)
                or not _trace_result_only_safe(conn, binding.task_id, require_complete=False)
                or _lease_acquire_witness(conn, binding) != lease_event
                or _registry_attestation() != registry_attestation):
            conn.rollback()
            return False
        # Recheck idempotence under the same writer lock as insertion.
        rows = conn.execute("SELECT id,new_value FROM task_history WHERE task_id=? AND action=? AND changed_by=? ORDER BY id",
                            (binding.task_id, _RESULT_ONLY_PREFLIGHT_ACTION, _RESULT_ONLY_ACTOR)).fetchall()
        matching = [json.loads(row[1]) for row in rows
                    if _matches_preflight_identity(json.loads(row[1]), detail)]
        if matching:
            conn.rollback()
            if len(matching) != 1:
                return False
            prior = matching[0]
            prior_without_registry = {key: value for key, value in prior.items()
                                      if key != "registry_sha256"}
            current_without_registry = {key: value for key, value in detail.items()
                                        if key != "registry_sha256"}
            return (prior_without_registry == current_without_registry
                    and str(binding.task_id) not in registry["tasks"])
        event_id = _history(conn, binding.task_id, _RESULT_ONLY_PREFLIGHT_ACTION,
                            _RESULT_ONLY_ACTOR, binding._clock(), detail)
        if type(event_id) is not int or event_id <= 0:
            conn.rollback()
            return False
        conn.commit()
        return True
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        return False


def _result_only_preflight(conn, record):
    """Validate the single immutable pre-submission admission witness."""
    task_id = record.get("task_id") if isinstance(record, dict) else None
    if type(task_id) is not int or task_id <= 0:
        return None
    try:
        rows = conn.execute("SELECT id,new_value,changed_at FROM task_history WHERE task_id=? AND action=? AND changed_by=? ORDER BY id",
                            (task_id, _RESULT_ONLY_PREFLIGHT_ACTION, _RESULT_ONLY_ACTOR)).fetchall()
        matching = []
        for event_id, raw, changed_at in rows:
            detail = json.loads(raw)
            if (isinstance(detail, dict) and detail.get("fence") == record.get("fence")
                    and detail.get("generation") == record.get("generation")
                    and detail.get("task_version") == record.get("task_version")):
                matching.append((event_id, raw, changed_at, detail))
        if len(matching) != 1:
            return None
        event_id, raw, changed_at, detail = matching[0]
        if (type(event_id) is not int or event_id <= 0 or not isinstance(detail, dict)
                or detail.get("schema") != _RESULT_ONLY_SCHEMA
                or detail.get("task_id") != task_id
                or detail.get("task_version") != record.get("task_version")
                or detail.get("slot_id") != record.get("execution", {}).get("slot_id")
                or detail.get("assigned_slot") != detail.get("slot_id")
                or detail.get("allowed_tools") != ["task_manage"]
                or detail.get("allowed_repositories") != []
                or detail.get("fence") != record.get("fence")
                or detail.get("generation") != record.get("generation")
                or not isinstance(detail.get("worker_id"), str) or not detail["worker_id"]
                or not isinstance(detail.get("host"), str) or not detail["host"]
                or not _HEX.fullmatch(detail.get("lease_id_sha256", ""))
                or not _HEX.fullmatch(detail.get("selection_profile_sha256", ""))
                or not _HEX.fullmatch(detail.get("lease_acquire_sha256", ""))
                or not _HEX.fullmatch(detail.get("registry_sha256", ""))
                or type(detail.get("lease_acquire_event_id")) is not int
                or detail["lease_acquire_event_id"] >= event_id
                or not isinstance(changed_at, str) or not changed_at):
            return None
        lease = _row(conn.execute("SELECT id,field_changed,old_value,new_value,changed_by FROM task_history WHERE id=? AND task_id=? AND action='lease_acquire'",
                                  (detail["lease_acquire_event_id"], task_id)))
        lease_detail = json.loads(lease["new_value"]) if lease is not None else None
        if (lease is None or lease["field_changed"] != "lease"
                or lease["changed_by"] != detail["worker_id"]
                or not isinstance(lease_detail, dict)
                or _digest(lease_detail) != detail["lease_acquire_sha256"]
                or lease_detail.get("fence") != detail["fence"]
                or lease_detail.get("host") != detail["host"]
                ):
            return None
        return {"event_id": event_id, "detail": detail, "sha256": _digest(detail)}
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return None


def result_only_witness_history_exists(conn, task_id) -> bool | None:
    """Fail closed if this task has ever entered the typed result-only lane."""
    if type(task_id) is not int or task_id <= 0:
        return None
    try:
        row = conn.execute(
            "SELECT 1 FROM task_history WHERE task_id=? AND action IN (?,?) LIMIT 1",
            (task_id, _RESULT_ONLY_PREFLIGHT_ACTION, _RESULT_ONLY_CAPTURE_ACTION),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return None


def _matches_preflight_identity(left, right):
    return (isinstance(left, dict) and isinstance(right, dict)
            and all(left.get(key) == right.get(key) for key in (
                "task_id", "task_version", "fence", "generation")))


def capture_result_only_scope(conn, binding) -> bool:
    """Link an admitted no-repository execution to one immutable submission."""
    if conn.in_transaction:
        return False
    try:
        current = _submitted(conn, binding)
        if current is None:
            return False
        preflight = _result_only_preflight(conn, current)
        if preflight is None:
            return False
        execution = read_execution_evidence(conn, current)
        if (execution.get("availability") != "available"
                or execution.get("fence") != current["fence"]
                or execution.get("generation") != current["generation"]
                or execution.get("submission_task_version") != current["task_version"]
                or execution.get("slot_id") != preflight["detail"]["slot_id"]):
            return False
        registry_attestation = _registry_attestation()
        if (registry_attestation is None or str(current["task_id"]) in registry_attestation[1]["tasks"]):
            return False
        conn.execute("BEGIN")
        if not _trace_result_only_safe(conn, binding.task_id, require_complete=True):
            conn.rollback()
            return False
        conn.rollback()
        detail = {"schema": _RESULT_ONLY_SCHEMA, "task_id": current["task_id"],
                  "result_id": current["result_id"], "result_sha256": current["result_sha256"],
                  "submission_revision": current["submission_revision"],
                  "task_version": current["task_version"], "fence": current["fence"],
                  "generation": current["generation"],
                  "worker_id": preflight["detail"]["worker_id"],
                  "host": preflight["detail"]["host"],
                  "slot_id": preflight["detail"]["slot_id"],
                  "execution_id": execution["execution_id"],
                  "execution_revision": execution["execution_revision"],
                  "preflight_event_id": preflight["event_id"],
                  "preflight_sha256": preflight["sha256"]}
        conn.execute("BEGIN IMMEDIATE")
        latest = _submitted(conn, binding)
        current_preflight = _result_only_preflight(conn, current)
        # A registry rebind, malformed trace, or new out-of-lane tool after
        # submission invalidates this evidence before the immutable link lands.
        registry_attestation = _registry_attestation()
        if (registry_attestation is None
                or str(current["task_id"]) in registry_attestation[1]["tasks"]
                or not _trace_result_only_safe(conn, binding.task_id, require_complete=True)):
            conn.rollback()
            return False
        if (latest is None or latest.get("result_id") != current["result_id"]
                or current_preflight != preflight):
            conn.rollback()
            return False
        rows = conn.execute("SELECT new_value FROM task_history WHERE task_id=? AND action=? AND changed_by=? ORDER BY id",
                            (binding.task_id, _RESULT_ONLY_CAPTURE_ACTION, _RESULT_ONLY_ACTOR)).fetchall()
        matching = [json.loads(row[0]) for row in rows
                    if json.loads(row[0]).get("result_id") == current["result_id"]
                    and json.loads(row[0]).get("submission_revision") == current["submission_revision"]]
        if matching:
            conn.rollback()
            return len(matching) == 1 and matching[0] == detail
        event_id = _history(conn, binding.task_id, _RESULT_ONLY_CAPTURE_ACTION,
                            _RESULT_ONLY_ACTOR, binding._clock(), detail)
        if type(event_id) is not int or event_id <= preflight["event_id"]:
            conn.rollback()
            return False
        conn.commit()
        return True
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        return False


def read_result_only_scope(conn, record):
    """Return a typed no-repository witness only for one linked native result."""
    if (not isinstance(record, dict)
            or record.get("reason") not in {"awaiting_review", "accepted"}
            or record.get("submission", {}).get("availability") != "available"
            or record.get("execution", {}).get("availability") != "available"):
        return None
    try:
        preflight = _result_only_preflight(conn, record)
        if preflight is None:
            return None
        task = _row(conn.execute("SELECT * FROM tasks WHERE id=?",
                                 (record["task_id"],)))
        if (task is None or task.get("assigned_slot") != preflight["detail"]["slot_id"]
                or task.get("claim_id") or task.get("status") not in {"review", "completed", "done"}):
            return None
        from .task_lease import task_content_version
        if task_content_version(task) != record.get("task_version"):
            return None
        from .chat.worker_tool_trace import task_trace_recovery_state
        trace_started = not conn.in_transaction
        if trace_started:
            conn.execute("BEGIN")
        try:
            if (task_trace_recovery_state(conn, record["task_id"]) != "clear"
                    or conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                    ("worker_tool_trace_events",)).fetchone() is None):
                return None
            names = {row[0] for row in conn.execute(
                "SELECT DISTINCT tool_name FROM worker_tool_trace_events WHERE task_id=?",
                (record["task_id"],)).fetchall()}
            if names - {"task_manage"}:
                return None
        finally:
            if trace_started and conn.in_transaction:
                conn.rollback()
        from .chat.worker_repo_registry import load_registry, registry_path
        if (not registry_path().exists()
                or str(record["task_id"]) in load_registry()["tasks"]):
            return None
        rows = conn.execute("SELECT id,new_value,changed_at FROM task_history WHERE task_id=? AND action=? AND changed_by=? ORDER BY id",
                            (record["task_id"], _RESULT_ONLY_CAPTURE_ACTION, _RESULT_ONLY_ACTOR)).fetchall()
        matching = []
        for event_id, raw, changed_at in rows:
            candidate = json.loads(raw)
            if (isinstance(candidate, dict)
                    and candidate.get("result_id") == record.get("result_id")
                    and candidate.get("submission_revision") == record.get("submission_revision")):
                matching.append((event_id, raw, changed_at, candidate))
        if len(matching) != 1:
            return None
        event_id, raw, changed_at, detail = matching[0]
        execution = record["execution"]
        expected = {"schema": _RESULT_ONLY_SCHEMA, "task_id": record["task_id"],
                    "result_id": record["result_id"], "result_sha256": record["result_sha256"],
                    "submission_revision": record["submission_revision"],
                    "task_version": record["task_version"], "fence": record["fence"],
                    "generation": record["generation"],
                    "worker_id": preflight["detail"]["worker_id"],
                    "host": preflight["detail"]["host"],
                    "slot_id": preflight["detail"]["slot_id"],
                    "execution_id": execution["execution_id"],
                    "execution_revision": execution["execution_revision"],
                    "preflight_event_id": preflight["event_id"],
                    "preflight_sha256": preflight["sha256"]}
        if (type(event_id) is not int or event_id <= preflight["event_id"]
                or detail != expected or not isinstance(changed_at, str) or not changed_at
                or type(record.get("submission_event_id")) is not int
                or type(record.get("submitted_status_event_id")) is not int
                or not preflight["detail"]["lease_acquire_event_id"]
                    < preflight["event_id"] < record["submitted_status_event_id"]
                    < record["submission_event_id"] < event_id
                or execution.get("fence") != record.get("fence")
                or execution.get("generation") != record.get("generation")
                or execution.get("submission_task_version") != record.get("task_version")
                or execution.get("slot_id") != preflight["detail"]["slot_id"]):
            return None
        return {"availability": "result_only", "preflight_event_id": preflight["event_id"],
                "preflight_sha256": preflight["sha256"]}
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        return None


def capture_scope_evidence(conn, binding) -> bool:
    """Capture one real current submission and Git snapshot, without a second queue.

    Git and lock reads happen before BEGIN IMMEDIATE. The native result,
    generation, fence and task content are rechecked under that transaction.
    Existing result receipts are never overwritten.
    """
    if conn.in_transaction:
        return False
    try:
        record = _submitted(conn, binding)
        if record is None:
            return False
        snapshot = snapshot_task_scope(binding.task_id)
        if not _snapshot_valid(snapshot, binding.task_id):
            return False
        # The read above has no SQLite write transaction; the following one
        # serializes the immutable link and its history row.
        conn.execute("BEGIN IMMEDIATE")
        _ensure_schema(conn)
        current = _submitted(conn, binding)
        if (current is None or any(current.get(key) != record.get(key) for key in
                ("task_id", "result_id", "fence", "generation", "task_version",
                 "result_sha256", "submission_revision", "submission_event_id",
                 "submitted_status_event_id"))):
            conn.rollback()
            return False
        existing = _row(conn.execute(
            "SELECT * FROM worker_scope_evidence WHERE result_id=?", (record["result_id"],)))
        if existing is not None:
            observed = read_scope_evidence(conn, current)
            valid = (observed["availability"] == "recorded"
                     and observed["snapshot"] == snapshot)
            conn.rollback()
            return valid
        now = binding._clock()
        receipt = _receipt(current, snapshot, _fmt(now))
        digest = _digest(receipt)
        event_id = _history(conn, current["task_id"], _EVENT_ACTION, _ACTOR,
                            now, _event_detail(receipt, digest))
        if (type(event_id) is not int or event_id <= current["submission_event_id"]):
            conn.rollback()
            return False
        conn.execute("""INSERT INTO worker_scope_evidence
            (task_id,result_id,fence,generation,task_version,submission_revision,
             receipt,receipt_sha256,event_id,captured_at)
             VALUES (?,?,?,?,?,?,?,?,?,?)""",
             (current["task_id"], current["result_id"], current["fence"],
              current["generation"], current["task_version"],
              current["submission_revision"], _json(receipt), digest,
              event_id, receipt["captured_at"]))
        if read_scope_evidence(conn, current)["availability"] != "recorded":
            conn.rollback()
            return False
        conn.commit()
        return True
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        return False
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def read_scope_evidence(conn, record) -> dict:
    """Verify one persisted scope receipt and exact history; no DDL or Git."""
    if (not isinstance(record, dict) or record.get("reason") not in {"awaiting_review", "accepted"}
            or record.get("submission", {}).get("availability") != "available"
            or not isinstance(record.get("submission_revision"), str)
            or not _SUBMISSION_REVISION.fullmatch(record["submission_revision"])):
        return _unavailable("submission_not_current")
    try:
        table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                             "AND name='worker_scope_evidence'").fetchone()
        if table is None:
            return _unavailable("scope_not_recorded")
        result_id = record.get("result_id")
        if type(result_id) is not int or result_id <= 0:
            return _unavailable("scope_evidence_invalid")
        row = _row(conn.execute("SELECT * FROM worker_scope_evidence WHERE result_id=?",
                                (result_id,)))
        if row is None:
            return _unavailable("scope_not_recorded")
        result = _row(conn.execute("SELECT * FROM worker_task_results WHERE id=?", (result_id,)))
        if result is None:
            return _unavailable("scope_evidence_invalid")
        for key, left, right in (
                ("task_id", row["task_id"], record.get("task_id")),
                ("fence", row["fence"], record.get("fence")),
                ("generation", row["generation"], record.get("generation")),
                ("task_version", row["task_version"], record.get("task_version"))):
            if (left != right or result[key] != right
                    or (key in {"task_id", "fence"} and (type(right) is not int or right <= 0))):
                return _unavailable("scope_evidence_invalid")
        if (type(row["id"]) is not int or row["id"] <= 0
                or type(row["result_id"]) is not int or row["result_id"] != result_id
                or type(row["event_id"]) is not int or row["event_id"] <= 0
                or not isinstance(row["submission_revision"], str)
                or row["submission_revision"] != record["submission_revision"]
                or result["result_sha256"] != record.get("result_sha256")):
            return _unavailable("scope_evidence_invalid")
        receipt = json.loads(row["receipt"])
        if (not isinstance(receipt, dict) or receipt.get("schema") != _RECEIPT_SCHEMA
                or _digest(receipt) != row["receipt_sha256"]
                or receipt.get("task_id") != row["task_id"]
                or receipt.get("result_id") != result_id
                or receipt.get("fence") != row["fence"]
                or receipt.get("generation") != row["generation"]
                or receipt.get("task_scope_version") != row["task_version"]
                or receipt.get("task_scope_version") != record["task_version"]
                or receipt.get("result_sha256") != record["result_sha256"]
                or receipt.get("submission_revision") != row["submission_revision"]
                or receipt.get("submission_event_id") != record["submission_event_id"]
                or receipt.get("submitted_status_event_id") != record["submitted_status_event_id"]
                or receipt.get("captured_at") != row["captured_at"]
                or not _snapshot_valid(receipt.get("snapshot"), row["task_id"])):
            return _unavailable("scope_evidence_invalid")
        if (type(receipt["task_id"]) is not int or type(receipt["result_id"]) is not int
                or type(receipt["fence"]) is not int
                or type(receipt["submission_event_id"]) is not int
                or type(receipt["submitted_status_event_id"]) is not int
                or not 0 < receipt["submitted_status_event_id"] < receipt["submission_event_id"] < row["event_id"]
                or not isinstance(receipt["task_scope_version"], str)
                or not _HEX.fullmatch(receipt["task_scope_version"])):
            return _unavailable("scope_evidence_invalid")
        event = _row(conn.execute("SELECT * FROM task_history WHERE id=?", (row["event_id"],)))
        captured = parse_ts(receipt["captured_at"])
        if (event is None or captured is None or event["task_id"] != row["task_id"]
                or event["action"] != _EVENT_ACTION or event["field_changed"] != "lease"
                or event["changed_by"] != _ACTOR or event["old_value"] is not None
                or event["changed_at"] != _local_naive(captured)
                or json.loads(event["new_value"]) != _event_detail(receipt, row["receipt_sha256"])):
            return _unavailable("scope_evidence_invalid")
        # Re-evaluate the canonical execution receipt, not caller-supplied flags.
        execution = read_execution_evidence(conn, record)
        execution_revision = (execution.get("execution_revision")
                              if execution.get("availability") == "available" else None)
        if execution_revision is not None and not _HEX.fullmatch(execution_revision):
            execution_revision = None
        return {"schema": _READ_SCHEMA, "availability": "recorded",
                "task_id": row["task_id"], "result_id": result_id,
                "submission_revision": row["submission_revision"],
                "task_scope_version": row["task_version"],
                "scope_receipt_sha256": row["receipt_sha256"],
                "scope_event_id": row["event_id"],
                "snapshot": receipt["snapshot"],
                "execution_revision": execution_revision,
                "result_revision": None}
    except sqlite3.DatabaseError:
        return _unavailable("scope_schema_unavailable")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return _unavailable("scope_evidence_invalid")


def _project_scope_record(data, *, repo_root=None, worktrees_dir=None) -> dict:
    if not isinstance(data, dict) or data.get("availability") != "recorded":
        if isinstance(data, dict) and data.get("schema") == _READ_SCHEMA:
            return {**data, "result_revision": None}
        return _unavailable("scope_not_recorded")
    if (type(data.get("task_id")) is not int or data["task_id"] <= 0
            or type(data.get("scope_event_id")) is not int or data["scope_event_id"] <= 0
            or not isinstance(data.get("submission_revision"), str)
            or not _SUBMISSION_REVISION.fullmatch(data["submission_revision"])
            or not isinstance(data.get("scope_receipt_sha256"), str)
            or not _HEX.fullmatch(data["scope_receipt_sha256"])
            or not _snapshot_valid(data.get("snapshot"), data["task_id"])):
        return _unavailable("scope_evidence_invalid")
    try:
        current = snapshot_task_scope(data["task_id"], repo_root=repo_root,
                                      worktrees_dir=worktrees_dir)
    except Exception:
        return _unavailable("current_git_unavailable")
    if not isinstance(current, dict):
        return _unavailable("current_git_unavailable")
    if current.get("availability") != "available":
        return _unavailable("current_git_unavailable")
    if current != data["snapshot"]:
        return _unavailable("current_git_changed")
    execution_revision = data.get("execution_revision")
    result_revision = (_digest({"schema": _REVISION_SCHEMA,
                                "submission_revision": data["submission_revision"],
                                "execution_revision": execution_revision,
                                "scope_receipt_sha256": data["scope_receipt_sha256"],
                                "scope_event_id": data["scope_event_id"]})
                       if isinstance(execution_revision, str)
                       and _HEX.fullmatch(execution_revision) else None)
    return {**data, "availability": "available", "result_revision": result_revision}


def project_scope_evidence(data, *, repo_root=None, worktrees_dir=None) -> dict:
    """Project a full read_result DTO after its SQLite read transaction ends.

    A direct scope-record call is accepted for local, read-only consumers, but
    SDK and API callers pass the complete readback and receive its copied shape.
    """
    if not isinstance(data, dict):
        return data
    if data.get("schema") == _READ_SCHEMA:
        try:
            return _project_scope_record(data, repo_root=repo_root,
                                         worktrees_dir=worktrees_dir)
        except (KeyError, TypeError, ValueError, AttributeError):
            return _unavailable("scope_evidence_invalid")
    if data.get("schema") != "bach.task-result-readback.v1":
        return data.copy()
    result = data.get("result")
    if not isinstance(result, dict):
        return data.copy()
    from .worker_result_provenance import source_kind, external_scope
    if source_kind(result) == "external_attested":
        from .worker_external_attestation import project_external_attestation
        provenance = project_external_attestation(result.get("external_provenance"),
            repo_root=repo_root, worktrees_dir=worktrees_dir)
        scope = external_scope(provenance)
        projected_result = {**result, "external_provenance": provenance}
    else:
        try:
            scope = _project_scope_record(result.get("scope"), repo_root=repo_root,
                                          worktrees_dir=worktrees_dir)
        except (KeyError, TypeError, ValueError, AttributeError):
            scope = _unavailable("scope_evidence_invalid")
        projected_result = result
    projected_result = {**projected_result, "scope": scope,
                        "result_revision": scope.get("result_revision")}
    review = result.get("model_review")
    if isinstance(review, dict) and review.get("availability") == "recorded":
        # A submission-bound review has no captured scope; the DB reader bound
        # it to this submission, and the task tree must still equal its package.
        submission_bound = (source_kind(result) != "external_attested"
                            and scope.get("reason") == "scope_not_recorded"
                            and review.get("target_kind") == "submission"
                            and isinstance(result.get("submission_revision"), str)
                            and review.get("target_submission_revision") == result["submission_revision"])
        if submission_bound:
            from .worker_result_review import _tree_unchanged
            submission_bound = _tree_unchanged(result.get("task_id"), review.get("target_tree"),
                                               repo_root=repo_root, worktrees_dir=worktrees_dir)
        matches = ((scope.get("availability") == "available"
                    and isinstance(scope.get("result_revision"), str)
                    and review.get("result_revision") == scope["result_revision"])
                   or submission_bound)
        projected_result["model_review"] = {
            **review, "availability": "available" if matches else "unavailable",
            **({} if matches else {"reason": "review_scope_not_current"}),
        }
    return {**data, "result": projected_result}
