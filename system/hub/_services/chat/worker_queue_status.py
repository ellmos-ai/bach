"""Bounded observations of the real selector; never authority to acquire a task."""
from __future__ import annotations

import copy
import logging
import re
from datetime import datetime, timezone

SCHEMA = "bach.worker-queue.v1"
REJECTIONS = frozenset({
    "slot_binding", "model_binding", "explicit_slot_required", "selection_policy_unavailable", "pickup_filter",
    "pickup_category", "pickup_priority", "pickup_tags", "excluded_tag",
    "repository_capability_missing", "repository_unverified", "repository_not_allowed",
    "repository_changed",
    "ownership", "needs_split", "deferred_version", "changed_selection", "held", "not_claimable",
    "dependencies_unfinished", "dependencies_missing", "dependencies_invalid", "status_not_claimable",
    "creator_priority", "stale_task_version", "already_held_by_caller",
    "completion_guard", "conflict", "unresolved_tool_trace",
})
# unresolved_tool_trace: a prior holder's tool effect is unknown; only that task waits for settlement.
ACQUIRE_DENIALS = frozenset({"held", "not_claimable", "creator_priority",
                           "dependencies_unfinished", "dependencies_missing", "dependencies_invalid", "status_not_claimable",
                           "stale_task_version", "already_held_by_caller",
                           "completion_guard", "conflict", "unresolved_tool_trace"})
REASONS = frozenset({
    "task_acquired", "empty_queue", "selection_excluded", "acquire_denied",
    "selection_error",
})
_STATE_REASONS = {"acquired": {"task_acquired"},
                  "waiting": {"empty_queue", "selection_excluded", "acquire_denied"},
                  "error": {"selection_error"}}
_COUNTERS = ("candidate_count", "matched_count", "attempted_count", "scanned_pages")
log = logging.getLogger(__name__)
_MAX_REJECTION_EXAMPLES = 5


def acquire_rejection_reason(reason, payload):
    """Explain a native denial without changing its authority or echoing details."""
    if reason != "not_claimable" or not isinstance(payload, dict):
        return reason
    blocks = payload.get("dependency_blocks")
    if isinstance(blocks, dict):
        for field in ("invalid", "missing", "unfinished"):
            if blocks.get(field) is True:
                return f"dependencies_{field}"
    dependencies = payload.get("blocked_by")
    if isinstance(dependencies, dict):
        for field in ("invalid", "missing", "unfinished"):
            values = dependencies.get(field)
            if isinstance(values, list) and values:
                return f"dependencies_{field}"
    if payload.get("status") in ("done", "blocked", "review", "cancelled", "canceled", "closed", "failed"):
        return "status_not_claimable"
    return reason


def project_selection_policy(raw):
    """Bounded read-only configuration, separate from editable fields and grants."""
    if (not isinstance(raw, dict) or raw.get("schema") != "bach.worker-selection.v1"
            or type(raw.get("require_assigned_slot")) is not bool):
        return None
    enforce_model_binding = raw.get("enforce_model_binding", False)
    if type(enforce_model_binding) is not bool:
        return None
    pickup = raw.get("pickup_filter")
    if not isinstance(pickup, dict) or type(pickup.get("enabled")) is not bool:
        return None
    repositories = raw.get("allowed_repositories", [])
    if (not isinstance(repositories, list) or len(repositories) > 32
            or any(type(value) is not str for value in repositories)
            or len(set(repositories)) != len(repositories)):
        return None
    try:
        from .worker_repo_registry import canonical_repository_id
        if any(canonical_repository_id(repository) != repository for repository in repositories):
            return None
    except (ImportError, ValueError, RuntimeError):
        return None
    projected = {"enabled": pickup["enabled"]}
    for key in ("categories", "priorities", "tags", "exclude_tags"):
        values = pickup.get(key)
        if (not isinstance(values, list) or len(values) > 64 or any(
                not isinstance(value, str) or len(value) > 100 or "\x00" in value for value in values)):
            return None
        projected[key] = list(values)
    return {"schema": raw["schema"], "require_assigned_slot": raw["require_assigned_slot"],
            "enforce_model_binding": enforce_model_binding, "pickup_filter": projected, "allowed_repositories": list(repositories),
            "unrouted_ownership": "preference_only"}


def worker_selection_policy(worker):
    pickup = worker.get("pickup_filter")
    if not isinstance(pickup, dict):
        pickup = {}
    raw = {"schema": "bach.worker-selection.v1",
           "require_assigned_slot": worker.get("require_assigned_slot", False),
           "enforce_model_binding": worker.get("enforce_model_binding", False),
           "allowed_repositories": worker.get("allowed_repositories", []),
           "pickup_filter": {"enabled": pickup.get("enabled", False),
                            **{key: pickup.get(key) or [] for key in
                               ("categories", "priorities", "tags", "exclude_tags")}}}
    result = project_selection_policy(raw)
    if result is None:
        raise ValueError("Worker-Auswahlfilter ist ungültig")
    return result


def queue_waiting_activity(raw):
    """Readable fallback for existing clients that display current_activity."""
    report = project_queue_status(raw)
    if report is None or report["state"] != "waiting":
        return "Warte auf eine passende übernehmbare Aufgabe"
    labels = {
        "pickup_category": "Kategorie", "pickup_priority": "Priorität",
        "pickup_tags": "erforderliche Tags", "excluded_tag": "ausgeschlossene Tags",
        "pickup_filter": "Auswahlfilter", "slot_binding": "Slot", "model_binding": "Modell", "needs_split": "Zerlegung erforderlich",
        "explicit_slot_required": "Slotzuweisung fehlt", "selection_policy_unavailable": "Auswahlpolicy ungeprüft", "ownership": "Zuständigkeit",
        "deferred_version": "unveränderte Rückgabe", "changed_selection": "Task geändert",
        "held": "fremde Lease", "not_claimable": "Status/Abhängigkeiten",
        "dependencies_unfinished": "Abhängigkeiten offen",
        "dependencies_missing": "Abhängigkeiten fehlen",
        "dependencies_invalid": "Abhängigkeiten ungültig",
        "status_not_claimable": "Status nicht übernehmbar",
        "creator_priority": "Creator-Schonfrist", "stale_task_version": "Taskversion",
        "already_held_by_caller": "bereits gehalten", "completion_guard": "Abschlussprüfung",
        "conflict": "Übernahmekonflikt",
        "repository_capability_missing": "keine Repo-Freigabe",
        "repository_unverified": "Repo-Bindung ungeprüft",
        "repository_not_allowed": "Repo nicht freigegeben",
        "repository_changed": "Repo änderte sich vor Claim",
        "unresolved_tool_trace": "offene Werkzeugspur",
    }
    reasons = []
    for key, count in report["rejected_counts"].items():
        examples = report.get("rejection_examples", {}).get(key, [])
        suffix = " (" + ", ".join(f"#{task_id}" for task_id in examples[:3]) + ")" if examples else ""
        reasons.append(f"{labels[key]}: {count}{suffix}")
    reasons = ", ".join(reasons)
    prefix = "Keine offenen Kandidaten" if report["reason"] == "empty_queue" else "Keine übernehmbare Aufgabe"
    counts = f'{report["candidate_count"]} Kandidaten, {report["matched_count"]} Auswahlmatches'
    stamp = datetime.fromisoformat(report["observed_at"].replace("Z", "+00:00"))
    checked = stamp.astimezone(timezone.utc).strftime("%H:%M:%S UTC")
    return f"{prefix}: {counts}" + (f"; {reasons}" if reasons else "") + f" · Task-API · {checked}"


def project_queue_status(raw):
    """Allow only counters and native task IDs, never task text or lease material."""
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return None
    if (not isinstance(raw.get("reason"), str) or raw["reason"] not in REASONS
            or not isinstance(raw.get("state"), str) or raw["state"] not in {"acquired", "waiting", "error"}):
        return None
    if raw["reason"] not in _STATE_REASONS[raw["state"]]:
        return None
    if (raw.get("source") != "canonical_task_api" or not isinstance(raw.get("authority_mode"), str)
            or raw["authority_mode"] not in {"local", "remote"}):
        return None
    if type(raw.get("scan_complete")) is not bool:
        return None
    for key in _COUNTERS:
        if type(raw.get(key)) is not int or not 0 <= raw[key] <= 1_000_000:
            return None
    if not raw["attempted_count"] <= raw["matched_count"] <= raw["candidate_count"]:
        return None
    observed = raw.get("observed_at")
    if not isinstance(observed, str) or len(observed) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(observed.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
    except ValueError:
        return None
    rejected = raw.get("rejected_counts")
    if not isinstance(rejected, dict) or set(rejected) - REJECTIONS:
        return None
    if any(type(value) is not int or not 0 <= value <= 1_000_000 for value in rejected.values()):
        return None
    if sum(rejected.values()) > raw["candidate_count"]:
        return None
    result = {key: raw[key] for key in (
        "schema", "state", "reason", "source", "authority_mode", "observed_at",
        "scan_complete", *_COUNTERS,
    )}
    result["rejected_counts"] = dict(rejected)
    examples = raw.get("rejection_examples")
    if examples is not None:
        if not isinstance(examples, dict) or set(examples) - set(rejected):
            return None
        for key, values in examples.items():
            if (not isinstance(values, list)
                    or len(values) > min(_MAX_REJECTION_EXAMPLES, rejected[key])
                    or any(type(value) is not int or value <= 0 for value in values)
                    or len(set(values)) != len(values)):
                return None
        result["rejection_examples"] = {key: list(values) for key, values in examples.items()}
    for key in ("last_candidate_task_id", "selected_task_id"):
        value = raw.get(key)
        if value is not None:
            if type(value) is not int or value <= 0:
                return None
            result[key] = value
    if result["state"] == "acquired" and "selected_task_id" not in result:
        return None
    if result["state"] != "acquired" and "selected_task_id" in result:
        return None
    if result["reason"] == "empty_queue" and (
            result["candidate_count"] or not result["scan_complete"] or result["scanned_pages"] != 1):
        return None
    if result["reason"] == "selection_excluded" and (
            not result["candidate_count"] or result["matched_count"] or not result["scan_complete"]):
        return None
    if result["reason"] in {"task_acquired", "acquire_denied"} and not result["attempted_count"]:
        return None
    if result["state"] in {"acquired", "error"} and result["scan_complete"]:
        return None
    if result["state"] in {"waiting", "acquired"}:
        acquired = int(result["state"] == "acquired")
        attempted_rejections = sum(rejected.get(key, 0) for key in ACQUIRE_DENIALS |
                                   {"changed_selection", "repository_changed"})
        if (sum(rejected.values()) + acquired != result["candidate_count"]
                or attempted_rejections + acquired != result["attempted_count"]
                or result["attempted_count"] != result["matched_count"]):
            return None
    return result


class QueueObservation:
    def __init__(self, client, callback=None, clock=None):
        self.callback = callback
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.record = {
            "schema": SCHEMA, "source": "canonical_task_api",
            "authority_mode": client.mode, "state": "error", "reason": "selection_error",
            "scan_complete": False, "candidate_count": 0, "matched_count": 0,
            "attempted_count": 0, "scanned_pages": 0, "rejected_counts": {}, "rejection_examples": {},
        }

    def candidate(self, task_id):
        self.record["candidate_count"] += 1
        self.record["last_candidate_task_id"] = task_id

    def reject(self, reason, *, payload=None):
        reason = acquire_rejection_reason(reason, payload)
        assert reason in REJECTIONS
        counts = self.record["rejected_counts"]
        counts[reason] = counts.get(reason, 0) + 1
        task_id = self.record.get("last_candidate_task_id")
        if type(task_id) is int and task_id > 0:
            examples = self.record["rejection_examples"].setdefault(reason, [])
            if len(examples) < _MAX_REJECTION_EXAMPLES and task_id not in examples:
                examples.append(task_id)

    def acquired(self, binding):
        self.record.update(state="acquired", reason="task_acquired", selected_task_id=binding.task_id)

    def waiting(self):
        reason = ("empty_queue" if not self.record["candidate_count"] else
                  "selection_excluded" if not self.record["matched_count"] else "acquire_denied")
        self.record.update(state="waiting", reason=reason, scan_complete=True)

    def denied(self, reason, *, payload=None):
        self.reject(reason, payload=payload)
        self.record.update(state="waiting", reason="acquire_denied")

    def publish(self):
        if self.callback is None:
            return
        try:
            record = {**self.record, "observed_at": self.clock().astimezone(timezone.utc).isoformat()}
            projected = project_queue_status(record)
            if projected is None:
                return
            self.callback(copy.deepcopy(projected))
        except Exception:  # noqa: BLE001 -- telemetry must not lose an acquired lease.
            # Observation failure must not lose an already acquired capability.
            log.warning("Worker queue observation could not be published")


_WAIT_CODE = re.compile(r"[a-z][a-z0-9_]{0,47}\Z")


def project_precondition_wait(raw):
    """Bounded view of "no new lease until the host precondition holds" (PB-4); None if malformed."""
    if (not isinstance(raw, dict) or set(raw) != {"state", "code", "attempt", "next_check_at"}
            or raw["state"] != "waiting_precondition" or type(raw["code"]) is not str
            or not _WAIT_CODE.fullmatch(raw["code"])
            or type(raw["attempt"]) is not int or not 1 <= raw["attempt"] <= 1_000_000
            or type(raw["next_check_at"]) is not str):
        return None
    try:
        when = datetime.fromisoformat(raw["next_check_at"])
    except ValueError:
        return None
    return dict(raw) if when.tzinfo is not None else None
