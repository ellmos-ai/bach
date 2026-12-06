"""Authenticated adapter for BACH Control API worker profiles and actions.

The browser authenticates with a registered device token at the GUI. This
adapter forwards that verified, device-scoped token only to the local Control
API loopback hop and returns a small, secret-free worker projection.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import httpx


class WorkerStatusUnavailable(RuntimeError):
    """The local Control API did not return a valid live worker snapshot."""


class WorkerActionRejected(RuntimeError):
    """A Control API worker action was not accepted or acknowledged."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_RUN_ID = re.compile(r"^[0-9a-f]{32}$")
_TOOL_ROUND_ACTIVITY = re.compile(r"^Tool \[(\d+)\]:")
_MAX_RESPONSE_BYTES = 2_000_000
_RESOURCE_START_BLOCKS = {
    "local_reserve_waiting_memory_reserve": "Für den Worker ist derzeit zu wenig Arbeitsspeicher frei.",
    "local_reserve_waiting_disk_reserve": "Für den Worker ist derzeit zu wenig Speicherplatz frei.",
    "local_reserve_unknown_model_observation": "Der Modellstatus des Workers ist derzeit nicht prüfbar.",
    "local_reserve_unknown_resources": "Die verfügbaren Ressourcen des Workers sind derzeit nicht prüfbar.",
    "local_reserve_budget_exceeds_host": "Das Modellbudget des Workers überschreitet den Arbeitsspeicher des Hosts.",
    "local_reserve_model_budget_conflict": "Modell und Ressourcenbudget des Workers stimmen nicht überein.",
    "local_reserve_missing_model_budget": "Für das Modell des Workers fehlt ein bestätigtes Ressourcenbudget.",
    "local_reserve_invalid_policy": "Die Einstellungen für die Ressourcenreserve des Workers sind ungültig.",
    "local_reserve_unknown_model": "Das Modell des Workers ist nicht bestätigt.",
    "local_reserve_unsupported_provider": "Für den Modellanbieter des Workers fehlt eine lokale Ressourcenprüfung.",
}
_SAFE_TEXT_FIELDS = (
    "name", "backend", "model", "resolved_model", "mode", "sub_mode", "role_id", "status", "pause_basis",
    "current_activity", "created_at", "expires_at",
)
_NUMERIC_FIELDS = ("max_tool_rounds", "max_model_requests", "pause_after", "pause_minutes", "max_experts")
_BOOL_FIELDS = ("auto_paused", "system", "deletable", "runtime_verified",
                "worker_active", "running", "has_task_prompt")
_ALLOWED_CONTROL = {
    ("GET", "marblerun/catalog"), ("GET", "marblerun/run"), ("POST", "marblerun/action"),
    ("GET", "status"), ("GET", "auth/check"), ("GET", "workers"), ("GET", "system-slots"), ("GET", "activity"),
    ("GET", "models"), ("GET", "readiness"),
    ("POST", "workers"), ("POST", "workers/run"),
    ("POST", "workers/toggle"), ("POST", "workers/stop"),
    ("POST", "workers/delete"),
    ("POST", "workers/handoff"),
    ("POST", "workers/decompose"),
    ("GET", "workers/configuration"), ("POST", "workers/configuration"),
    ("GET", "workers/selection-preview"),
    ("GET", "workers/execution"),
}
_ACTIONS = {
    "create": ("POST", "workers"),
    "start": ("POST", "workers/run"),
    "pause": ("POST", "workers/toggle"),
    "stop": ("POST", "workers/stop"),
    "delete": ("POST", "workers/delete"),
}

_WORKER_SUB_MODES = (
    {"id": "hintergrund_worker", "label": "Hintergrundworker"},
    {"id": "task_worker", "label": "Taskworker"},
    {"id": "boss_routing", "label": "Bossrouting"},
    {"id": "expert_role", "label": "Expertenrolle"},
)
_BASE_ROLE_IDS = {"hintergrund_worker", "task_worker", "boss_routing"}
_EXPERT_ROLE_LABELS = {
    "task-divider": "Task-Divider · Aufgabenzerlegung",
    "ticket-master": "Ticket-Master · Triage",
    "entwickler": "Entwickler",
    "bueroassistent": "Büroassistent",
    "gesundheitsassistent": "Gesundheitsassistent",
    "steuer": "Steuer-Agent",
    "foerderplaner": "Förderplaner",
    "recherche": "Recherche-Experte",
    "psycho-berater": "Psycho-Berater",
    "haushaltsmanagement": "Haushaltsmanagement",
    "aboservice": "Vertrags- & Abo-Service",
    "data-analysis": "Datenanalyse & Reporting",
    "decision-briefing": "Entscheidungs-Briefing",
}


def _text(value: Any, *, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    clean = "".join(ch for ch in value if ch >= " " or ch in "\t\n").strip()
    return clean[:limit] if clean else None


def _project_active_execution(raw: Any, worker_id: str) -> dict[str, Any] | None:
    """Keep only controller facts needed to compare a native task lease."""
    if not isinstance(raw, dict):
        return None
    generation = raw.get("generation")
    task_id = raw.get("active_task_id")
    holder = raw.get("lease_worker_id")
    heartbeat = raw.get("heartbeat_at")
    if (raw.get("schema") != "bach.worker-execution.v1"
            or raw.get("worker_id") != worker_id or raw.get("state") != "running"
            or raw.get("terminal") is not False
            or not isinstance(generation, str) or not _RUN_ID.fullmatch(generation)
            or type(task_id) is not int or task_id <= 0
            or not isinstance(holder, str)
            or not re.fullmatch(r"worker-[0-9a-f]{32}@[A-Za-z0-9][A-Za-z0-9._-]{0,63}", holder)
            or not isinstance(heartbeat, str) or len(heartbeat) > 40):
        return None
    try:
        datetime.fromisoformat(heartbeat.replace("Z", "+00:00"))
    except ValueError:
        return None
    return {"schema": raw["schema"], "worker_id": worker_id, "state": "running",
            "terminal": False, "generation": generation, "active_task_id": task_id,
            "lease_worker_id": holder, "heartbeat_at": heartbeat}


def _project_resolved_execution(raw: Any, active_execution: dict[str, Any] | None = None,
                               *, require_active_execution: bool = False) -> dict[str, Any]:
    """Expose a target only when a live turn and its correlation evidence agree."""
    if (not isinstance(raw, dict) or raw.get("runtime_verified") is not True
            or raw.get("running") is not True):
        return {}
    if require_active_execution and active_execution is None:
        return {}
    target = _text(raw.get("resolved_execution_target"), limit=320)
    host = _text(raw.get("resolved_execution_host"), limit=160) or "unknown"
    locality = raw.get("resolved_execution_locality")
    evidence = raw.get("resolved_execution_evidence")
    if (target is None or locality not in {"local", "external", "unknown"}
            or not isinstance(evidence, dict)
            or evidence.get("schema") != "bach.resolved-execution.v1"
            or evidence.get("state") != "active"
            or not isinstance(evidence.get("session_hash"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence["session_hash"])
            or not isinstance(evidence.get("observed_at"), str)):
        return {}
    try:
        datetime.fromisoformat(evidence["observed_at"].replace("Z", "+00:00"))
    except ValueError:
        return {}
    if active_execution is not None:
        generation = evidence.get("generation")
        task_id = evidence.get("task_id")
        if (active_execution.get("state") != "running"
                or generation != active_execution.get("generation")
                or task_id != active_execution.get("active_task_id")):
            return {}
    return {"resolved_execution_target": target,
            "resolved_execution_host": host,
            "resolved_execution_locality": locality,
            "resolved_execution_evidence": {
                "schema": evidence["schema"], "state": evidence["state"],
                "session_hash": evidence["session_hash"], "observed_at": evidence["observed_at"],
                **({"generation": evidence["generation"]} if active_execution is not None else {}),
                **({"task_id": evidence["task_id"]} if active_execution is not None else {}),
            }}


def _project_worker(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise WorkerStatusUnavailable("Workerantwort enthält einen ungültigen Eintrag")
    worker_id = raw.get("id")
    if not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id):
        raise WorkerStatusUnavailable("Workerantwort enthält eine ungültige ID")

    item: dict[str, Any] = {"id": worker_id}
    from hub._services.llm.backend_errors import (
        normalize_backend_error,
        project_provider_failure,
    )
    error = normalize_backend_error(raw.get("backend_error"))
    if error is not None:
        item["backend_error"] = error
    provider_failure = project_provider_failure(raw.get("provider_failure"))
    if provider_failure is not None:
        item["provider_failure"] = provider_failure
    from hub._services.chat.worker_queue_status import project_queue_status
    queue_status = project_queue_status(raw.get("queue_status"))
    if queue_status is not None:
        item["queue_status"] = queue_status
    from hub._services.chat.worker_queue_status import project_precondition_wait
    precondition_wait = project_precondition_wait(raw.get("precondition_wait"))
    if precondition_wait is not None:
        item["precondition_wait"] = precondition_wait
    from hub._services.chat.slots_config import validate_agent_avatar
    from hub._services.display_assets import validate_symbol
    for field, validator in (("avatar", validate_agent_avatar), ("symbol", validate_symbol)):
        if field in raw:
            try:
                item[field] = validator(raw[field])
            except ValueError:
                item[field] = ""
    for field in _SAFE_TEXT_FIELDS:
        value = _text(raw.get(field), limit=240 if field == "current_activity" else 160)
        if value is not None:
            item[field] = value

    for field in _NUMERIC_FIELDS:
        value = raw.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            item[field] = value
    budget = raw.get("model_requests")
    if (type(budget) is dict and set(budget) == {"run_id", "used", "limit", "remaining", "phase"}
            and type(budget["run_id"]) is str and _RUN_ID.fullmatch(budget["run_id"])
            and all(type(budget[key]) is int for key in ("used", "limit", "remaining"))
            and 0 <= budget["used"] <= budget["limit"] <= 256
            and budget["remaining"] == budget["limit"] - budget["used"]
            and type(budget["phase"]) is str
            and budget["phase"] in {"admitted", "active", "unknown", "terminal"}):
        item["model_requests"] = dict(budget)

    for field in _BOOL_FIELDS:
        value = raw.get(field)
        if isinstance(value, bool):
            item[field] = value

    # ChatRuntime writes this exact activity string after each real tool round.
    # Project only the number; never infer progress from a configured limit or
    # from an old activity string on an idle/paused profile.
    activity = item.get("current_activity", "")
    round_match = _TOOL_ROUND_ACTIVITY.match(activity)
    if raw.get("status") == "running" and round_match:
        item["tool_round"] = int(round_match.group(1))

    task_id = raw.get("task_id")
    if isinstance(task_id, int) and not isinstance(task_id, bool):
        item["task_id"] = task_id
    active_task_id = raw.get("active_task_id")
    if type(active_task_id) is int and active_task_id > 0:
        item["active_task_id"] = active_task_id
    generation = raw.get("generation")
    if isinstance(generation, str) and _RUN_ID.fullmatch(generation):
        item["generation"] = generation
    execution = _project_active_execution(raw.get("execution"), worker_id)
    if execution is not None:
        item["execution"] = execution
    resolved = _project_resolved_execution(raw, execution, require_active_execution=True)
    if resolved:
        item.update(resolved)
    capabilities = raw.get("action_capabilities")
    if isinstance(capabilities, dict):
        item["action_capabilities"] = {
            name: capabilities.get(name) is True for name in ("handoff", "decompose")
        }
    receipt = _project_handoff_receipt(raw.get("handoff_receipt"), worker_id)
    if receipt is not None:
        item["handoff_receipt"] = receipt
    binding = _project_task_action_binding(raw.get("task_action_binding"))
    if binding is not None:
        item["task_action_binding"] = binding
    receipt = _project_task_action_receipt(raw.get("task_action_receipt"), worker_id)
    if receipt is not None:
        item["task_action_receipt"] = receipt
    return item


def _project_handoff_receipt(raw: Any, worker_id: str) -> dict[str, Any] | None:
    if (not isinstance(raw, dict) or raw.get("kind") != "worker-handoff"
            or raw.get("worker_id") != worker_id
            or raw.get("state") not in {"pending", "running", "confirmed", "error", "cancelled"}):
        return None
    for field in ("generation", "request_id"):
        if not isinstance(raw.get(field), str) or not _RUN_ID.fullmatch(raw[field]):
            return None
    if raw["state"] == "confirmed" and not _text(raw.get("confirmed_at"), limit=80):
        return None
    return {key: raw[key] for key in ("kind", "worker_id", "generation", "request_id", "state")} | {
        key: _text(raw.get(key), limit=80) for key in ("requested_at", "confirmed_at")
    }


def _project_task_action_binding(raw):
    if (not isinstance(raw, dict) or type(raw.get("task_id")) is not int or raw["task_id"] <= 0
            or not isinstance(raw.get("task_version"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", raw["task_version"])):
        return None
    return {key: raw[key] for key in ("task_id", "task_version")}


def _project_task_action_receipt(raw, worker_id):
    if (not isinstance(raw, dict) or raw.get("kind") != "worker-decompose"
            or raw.get("worker_id") != worker_id
            or raw.get("state") not in {"pending", "running", "confirmed", "error", "cancelled"}
            or _project_task_action_binding(raw) is None):
        return None
    for field in ("generation", "request_id"):
        if not isinstance(raw.get(field), str) or not _RUN_ID.fullmatch(raw[field]):
            return None
    result = {key: raw[key] for key in ("kind", "worker_id", "generation", "request_id",
                                        "task_id", "task_version", "state")}
    result.update({key: _text(raw.get(key), limit=80) for key in ("requested_at", "confirmed_at")})
    if raw["state"] == "confirmed":
        ids = raw.get("created_ids")
        if (not result["confirmed_at"] or not isinstance(ids, list) or not 1 <= len(ids) <= 100
                or any(type(value) is not int or value <= 0 for value in ids)
                or len(set(ids)) != len(ids) or type(raw.get("parent_closed")) is not bool
                or not _text(raw.get("backend"), limit=80) or not _text(raw.get("model"), limit=160)):
            return None
        result.update(created_ids=list(ids), parent_closed=raw["parent_closed"])
    for key in ("backend", "model"):
        if _text(raw.get(key), limit=160):
            result[key] = _text(raw[key], limit=160)
    return result


def request_worker_decomposition(worker_id, generation, task_id, task_version, *, device_token, timeout=8.0):
    binding = _project_task_action_binding({"task_id": task_id, "task_version": task_version})
    if (not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id)
            or not isinstance(generation, str) or not _RUN_ID.fullmatch(generation) or binding is None):
        raise WorkerActionRejected("Aktueller Workerlauf und Task-Inhaltsversion erforderlich", 400)
    current = read_worker_status(device_token=device_token, timeout=timeout)
    worker = next((w for w in current["workers"] if w["id"] == worker_id), None)
    if (not worker or worker.get("status") != "running" or worker.get("generation") != generation
            or worker.get("task_action_binding") != binding):
        raise WorkerActionRejected("Workerlauf oder Auftrag ist nicht mehr aktuell", 409)
    result = _request_control_api("POST", "workers/decompose", device_token=device_token,
                                  body={"id": worker_id, "generation": generation, **binding}, timeout=timeout)
    receipt = _project_task_action_receipt(result.get("receipt"), worker_id)
    if (result.get("ok") is not True or receipt is None or receipt["generation"] != generation
            or _project_task_action_binding(receipt) != binding):
        raise WorkerActionRejected("Zerlegungsanfrage wurde nicht für diesen Auftrag bestätigt", 503)
    observed = None
    try:
        snapshot = read_worker_status(device_token=device_token, timeout=timeout)
        latest = next((w for w in snapshot["workers"] if w["id"] == worker_id), {})
        candidate = _project_task_action_receipt(latest.get("task_action_receipt"), worker_id)
        if (candidate and candidate["generation"] == generation
                and candidate["request_id"] == receipt["request_id"]
                and _project_task_action_binding(candidate) == binding):
            observed = candidate
    except WorkerStatusUnavailable:
        pass
    return {"ok": True, "action": "decompose", "receipt": observed or receipt,
            "runtime_readback": "available" if observed else "unavailable"}


def request_worker_handoff(worker_id: str, generation: str, *, device_token: str,
                           timeout: float = 8.0) -> dict[str, Any]:
    if (not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id)
            or not isinstance(generation, str) or not _RUN_ID.fullmatch(generation)):
        raise WorkerActionRejected("Worker-ID oder Laufgeneration ist ungültig", 400)
    current = read_worker_status(device_token=device_token, timeout=timeout)
    worker = next((w for w in current["workers"] if w["id"] == worker_id), None)
    if not worker or worker.get("status") != "running" or worker.get("generation") != generation:
        raise WorkerActionRejected("Workerlauf ist nicht mehr aktuell", 409)
    result = _request_control_api("POST", "workers/handoff", device_token=device_token,
                                  body={"id": worker_id, "generation": generation}, timeout=timeout)
    receipt = _project_handoff_receipt(result.get("receipt"), worker_id)
    if result.get("ok") is not True or receipt is None or receipt["generation"] != generation:
        raise WorkerActionRejected("Kontextübergabe wurde nicht für diesen Lauf bestätigt", 503)
    observed = None
    try:
        snapshot = read_worker_status(device_token=device_token, timeout=timeout)
        latest = next((w for w in snapshot["workers"] if w["id"] == worker_id), {})
        candidate = _project_handoff_receipt(latest.get("handoff_receipt"), worker_id)
        if (candidate and candidate["generation"] == generation
                and candidate["request_id"] == receipt["request_id"]):
            observed = candidate
    except WorkerStatusUnavailable:
        pass
    return {"ok": True, "action": "handoff", "receipt": observed or receipt,
            "runtime_readback": "available" if observed else "unavailable"}


def _project_configuration(result: dict[str, Any], worker_id: str) -> dict[str, Any]:
    from hub._services.chat.slots_config import (
        DEFAULT_ROLE_PROMPTS,
        WORKER_EDITABLE_FIELDS,
        _validated_core_edits,
        _validated_model_fallbacks,
    )
    version = result.get("configuration_version")
    configuration = result.get("configuration")
    if (result.get("ok") is not True or result.get("id") != worker_id
            or not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{64}", version)
            or not isinstance(configuration, dict)):
        raise WorkerStatusUnavailable("Worker-Konfigurationsbeleg ist ungültig")
    projected = {}
    for key, value in configuration.items():
        if key not in WORKER_EDITABLE_FIELDS:
            continue
        if key == "memory_hook_opt_in":
            if type(value) is not bool:
                raise WorkerStatusUnavailable("Worker-Konfiguration enthält ein ungültiges memory_hook_opt_in")
            projected[key] = value
            continue
        if value is None:
            if key == "task_id":
                projected[key] = None
            continue
        if key == "skill_refs":
            from hub._services.skill_source_service import validate_skill_refs
            try:
                projected[key] = validate_skill_refs(value)
            except ValueError as exc:
                raise WorkerStatusUnavailable("Gespeicherte Skill-Bindung ist ungültig") from exc
        elif key == "model_fallbacks":
            try:
                projected[key] = _validated_model_fallbacks(value)
            except ValueError as exc:
                raise WorkerStatusUnavailable("Worker-Modellfallbacks sind ungültig") from exc
        elif key == "allowed_repositories":
            try:
                from hub._services.chat.slots_config import _validated_worker_repository_allowlist
                projected[key] = _validated_worker_repository_allowlist(value)
            except (ImportError, ValueError) as exc:
                raise WorkerStatusUnavailable("Worker-Repo-Freigaben sind ungültig") from exc
        elif key in {"avatar", "symbol", "allowed_tools"}:
            try:
                projected[key] = _validated_core_edits({key: value})[key]
            except (ValueError, RuntimeError) as exc:
                raise WorkerStatusUnavailable("Worker-Bild oder Capability-Konfiguration ist ungültig") from exc
        elif key == "expert_models":
            if (not isinstance(value, dict) or len(value) > 10 or any(
                    role not in {*DEFAULT_ROLE_PROMPTS, "default"} or not isinstance(model, str)
                    or len(model) > 180 for role, model in value.items())):
                raise WorkerStatusUnavailable("Experten-Modellzuordnung ist ungültig")
            projected[key] = dict(value)
        elif key in {"think", "allow_tools", "include_system_prompt", "multi_role"}:
            if type(value) is not bool:
                raise WorkerStatusUnavailable("Worker-Konfiguration enthält ungültige Flags")
            projected[key] = value
        elif key in {"task_id", "max_tool_rounds", "max_model_requests", "max_experts", "pause_after", "pause_minutes"}:
            if type(value) is not int:
                raise WorkerStatusUnavailable("Worker-Konfiguration enthält ungültige Zahlen")
            if key == "max_model_requests" and not 3 <= value <= 256:
                raise WorkerStatusUnavailable("Modellanfragenbudget ist ungültig")
            projected[key] = value
        else:
            if not isinstance(value, str) or len(value) > (20000 if key == "task_prompt" else 180) or "\x00" in value:
                raise WorkerStatusUnavailable("Worker-Konfiguration enthält ungültigen Text")
            projected[key] = value
    from hub._services.skill_source_service import skill_binding_status
    projected.setdefault("memory_hook_opt_in", False)
    result_projection = {"ok": True, "id": worker_id, "configuration_version": version, "configuration": projected,
                         "skill_bindings": skill_binding_status(projected.get("skill_refs", []))}
    persistent_opt_in = result.get("persistent_opt_in")
    if isinstance(persistent_opt_in, bool):
        result_projection["persistent_opt_in"] = persistent_opt_in
    elif "persistent_opt_in" in result:
        raise WorkerStatusUnavailable("Worker-Freigabezustand ist ungültig")
    if "selection_policy" in result:
        from hub._services.chat.worker_queue_status import project_selection_policy
        policy = project_selection_policy(result["selection_policy"])
        if policy is None:
            raise WorkerStatusUnavailable("Worker-Auswahlfilter ist ungültig")
        result_projection["selection_policy"] = policy
    return result_projection


def read_worker_configuration(worker_id: str, *, device_token: str, timeout: float = 8.0):
    if not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id):
        raise WorkerActionRejected("Worker-ID ist ungültig", 400)
    result = _request_control_api("GET", "workers/configuration", device_token=device_token,
                                  params={"id": worker_id}, timeout=timeout)
    return _project_configuration(result, worker_id)


def read_worker_selection_preview(worker_id: str, *, device_token: str,
                                  limit: int = 50, offset: int = 0, timeout: float = 8.0):
    if (not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id)
            or type(limit) is not int or not 1 <= limit <= 100
            or type(offset) is not int or not 0 <= offset <= 100_000):
        raise WorkerActionRejected("Ungültige Vorschauanfrage", 400)
    result = _request_control_api("GET", "workers/selection-preview", device_token=device_token,
        params={"id": worker_id, "limit": limit, "offset": offset}, timeout=timeout)
    from hub._services.chat.worker_selection_preview import project_selection_preview
    projected = project_selection_preview(result, worker_id)
    if result.get("ok") is not True or projected is None:
        raise WorkerStatusUnavailable("Auswahlvorschau nicht bestätigt")
    return projected


def _configuration_value_for_change(snapshot: dict[str, Any], key: str):
    if key == "pickup_filter":
        selection_policy = snapshot.get("selection_policy")
        return selection_policy.get("pickup_filter") if isinstance(selection_policy, dict) else None
    return snapshot["configuration"].get(key)


def update_worker_configuration(worker_id: str, version: str, changes: dict[str, Any], *,
                                 device_token: str, timeout: float = 8.0):
    from hub._services.chat.slots_config import WORKER_EDITABLE_FIELDS
    if (not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id)
            or not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{64}", version)
            or not isinstance(changes, dict) or not changes or set(changes) - WORKER_EDITABLE_FIELDS):
        raise WorkerActionRejected("Worker-Konfigurationsanfrage ist ungültig", 400)
    if "memory_hook_opt_in" in changes and type(changes["memory_hook_opt_in"]) is not bool:
        raise WorkerActionRejected("memory_hook_opt_in muss wahr oder falsch sein", 400)
    current = read_worker_status(device_token=device_token, timeout=timeout)
    worker = next((w for w in current["workers"] if w["id"] == worker_id), None)
    if not worker or worker.get("status") not in {"idle", "paused", "completed", "error"}:
        raise WorkerActionRejected("Worker muss vor einer Änderung pausiert oder gestoppt sein", 409)
    accepted = _request_control_api("POST", "workers/configuration", device_token=device_token,
        body={"id": worker_id, "configuration_version": version, "changes": changes}, timeout=timeout)
    acknowledged = _project_configuration(accepted, worker_id)
    observed = read_worker_configuration(worker_id, device_token=device_token, timeout=timeout)
    if (observed != acknowledged
            or any(_configuration_value_for_change(observed, key) != value
                   for key, value in changes.items())):
        raise WorkerActionRejected("Gespeicherte Worker-Konfiguration stimmt nicht mit der Anfrage überein", 409)
    return observed


def _control_context(device_token: str):
    """Resolve the local controller and forward the already-verified device token."""
    try:
        from gui import server as gui_server

        base = gui_server._chat_control_base_url()
        ready_check = gui_server._chat_control_payload_ready
    except (ImportError, AttributeError, OSError, ValueError) as exc:
        raise WorkerStatusUnavailable("Control-API-Verbindung nicht verfügbar") from exc

    effective_token = (device_token or "").strip()
    if not effective_token:
        try:
            from hub._services.chat.control_auth import get_control_api_token

            effective_token = get_control_api_token()
        except (ImportError, OSError, ValueError, RuntimeError, AttributeError):
            effective_token = ""

    if not isinstance(base, str) or not effective_token:
        raise WorkerStatusUnavailable("Control-API-Verbindung oder Geräteautorisierung fehlt")
    parsed = urlsplit(base)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path.rstrip("/") != "/api"):
        raise WorkerStatusUnavailable("Control-API-Ziel ist nicht der erwartete Loopback-Dienst")
    headers = {"Authorization": f"Bearer {effective_token}", "Accept": "application/json"}
    return base.rstrip("/"), headers, ready_check


def _request_control_api(
    method: str,
    endpoint: str,
    *,
    device_token: str,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    method = method.upper()
    if (method, endpoint) not in _ALLOWED_CONTROL:
        raise WorkerStatusUnavailable("Control-API-Endpunkt ist nicht freigegeben")
    base, headers, ready_check = _control_context(device_token)

    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            identity_response = client.get(base + "/status", headers=headers)
            identity = identity_response.json() if identity_response.status_code == 200 else None
            if identity_response.status_code != 200 or not ready_check(identity):
                raise WorkerStatusUnavailable("Control-API-Identität nicht bestätigt")

            if method != "GET":
                auth_response = client.get(base + "/auth/check", headers=headers)
                auth_payload = auth_response.json() if auth_response.status_code == 200 else None
                if (auth_response.status_code != 200 or not isinstance(auth_payload, dict)
                        or auth_payload.get("authenticated") is not True):
                    raise WorkerActionRejected("Control-API-Autorisierung fehlgeschlagen", 503)

            response = client.request(
                method, f"{base}/{endpoint}", params=params, json=body, headers=headers,
            )
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        if isinstance(exc, (WorkerStatusUnavailable, WorkerActionRejected)):
            raise
        raise WorkerStatusUnavailable("Lokale Control-API nicht erreichbar") from exc

    if len(response.content) > _MAX_RESPONSE_BYTES:
        raise WorkerStatusUnavailable("Control-API-Antwort überschreitet das Größenlimit")
    if response.status_code in (401, 403):
        raise WorkerActionRejected("Control-API hat die Anfrage abgelehnt", response.status_code)
    if not 200 <= response.status_code < 300:
        if (response.status_code == 503 and method == "GET" and endpoint == "models"
                and (params or {}).get("provider") in {"ollama", "ollama-cloud"}):
            try:
                error_code = response.json().get("error_code")
            except (TypeError, ValueError, AttributeError):
                error_code = None
            safe_details = {
                "provider_unavailable": "Ollama ist derzeit nicht erreichbar.",
                "invalid_provider_response": "Ollama hat keine gültige Modellliste geliefert.",
            }
            if isinstance(error_code, str) and error_code in safe_details:
                raise WorkerActionRejected(safe_details[error_code], 503)
        raise WorkerActionRejected("Control-API hat die Workeraktion nicht bestätigt", response.status_code)
    try:
        payload = response.json()
    except ValueError as exc:
        raise WorkerStatusUnavailable("Control-API lieferte kein gültiges JSON") from exc
    if not isinstance(payload, dict):
        raise WorkerStatusUnavailable("Control-API lieferte kein Objekt")
    return payload


def read_worker_status(*, device_token: str, timeout: float = 5.0) -> dict[str, Any]:
    """Read one authenticated live worker snapshot from the local Control API."""
    try:
        payload = _request_control_api("GET", "workers", device_token=device_token, timeout=timeout)
    except WorkerActionRejected as exc:
        # The GUI caller is separately enrolled. A rejected internal read
        # means status is unavailable; it is not an unhandled action error.
        raise WorkerStatusUnavailable("Lokale Control-API hat keinen Workerstatus bestätigt") from exc
    if payload.get("ok") is not True or not isinstance(payload.get("workers"), list):
        raise WorkerStatusUnavailable("Lokale Control-API lieferte keinen Workerstatus")
    workers = [_project_worker(entry) for entry in payload["workers"]]
    from hub._services.worker_policy_settings import attach_active_task_leases
    workers = attach_active_task_leases(workers)
    from datetime import datetime, timezone

    return {
        "schema": "bach.workers.status.v1",
        "availability": "available",
        "source": "authenticated_local_control_api",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "count": len(workers),
        "workers": workers,
    }


def worker_model_catalog(
    backend: str,
    *,
    device_token: str | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Return only models from the selected provider's current catalog."""
    if backend not in {"ollama", "ollama-cloud", "openrouter"}:
        raise WorkerActionRejected("Dieses Blueprint unterstützt den Provider nicht", 400)
    if backend == "openrouter":
        from hub._services.llm.openrouter_catalog import (
            get_openrouter_catalog,
            openrouter_credential_status,
        )

        catalog = get_openrouter_catalog()
        models = [item["id"] for item in catalog.get("models", []) if item.get("free") is True]
        return {
            "provider": backend,
            "models": models,
            "credential_configured": openrouter_credential_status()["configured"],
            "source": catalog.get("source"),
            "stale": catalog.get("stale", False),
        }

    payload = _request_control_api(
        "GET", "models", device_token=device_token or "", params={"provider": backend}, timeout=timeout,
    )
    models = payload.get("models")
    if payload.get("provider") != backend or not isinstance(models, list):
        raise WorkerStatusUnavailable("Control-API-Modellkatalog ist ungültig")
    clean_models = [model for model in models if isinstance(model, str) and model.strip()]
    return {
        "provider": backend,
        "models": clean_models,
        "credential_configured": payload.get("credential_configured"),
        "source": "control_api",
        "stale": False,
    }


def worker_creation_options() -> dict[str, list[dict[str, str]]]:
    """Expose only worker modes and expert roles implemented by BACH."""
    try:
        from hub._services.chat.slots_config import DEFAULT_ROLE_PROMPTS
    except ImportError as exc:
        raise WorkerStatusUnavailable("BACH-Rollenliste nicht verfügbar") from exc

    expert_roles = [
        {
            "id": role_id,
            "label": _EXPERT_ROLE_LABELS.get(role_id, role_id.replace("-", " ").replace("_", " ").title()),
        }
        for role_id in DEFAULT_ROLE_PROMPTS
        if role_id not in _BASE_ROLE_IDS
    ]
    if not expert_roles:
        raise WorkerStatusUnavailable("BACH-Rollenliste enthält keine Expertenrollen")
    return {"sub_modes": list(_WORKER_SUB_MODES), "expert_roles": expert_roles}


def background_worker_blueprint() -> dict[str, Any]:
    """Describe the built-in worker recipe using the current Always-On defaults."""
    try:
        from hub._services.chat.slots_config import core_system_agents_snapshot

        snapshot = core_system_agents_snapshot()
        always_on = next(
            (item for item in snapshot.get("agents", []) if item.get("id") == "buddha_always_on"),
            None,
        )
        if not isinstance(always_on, dict):
            raise ValueError("always_on_missing")
    except (ImportError, OSError, ValueError, TypeError) as exc:
        raise WorkerStatusUnavailable("Hintergrundworker-Vorlage nicht verfügbar") from exc

    def configured_int(field: str, fallback: int) -> int:
        value = always_on.get(field)
        return value if type(value) is int else fallback

    creation_options = worker_creation_options()
    pause_basis = always_on.get("pause_basis")
    if not isinstance(pause_basis, str) or pause_basis not in {"runs", "tasks"}:
        pause_basis = "runs"
    return {
        "schema": "bach.worker-blueprint.v1",
        "blueprint_id": "system:hintergrundworker",
        "name": "BACH Hintergrundworker",
        "description": "Bearbeitet nach ausdrücklichem Start offene BACH-Aufgaben mit dem gewählten Modell.",
        "sub_mode": "hintergrund_worker",
        "source": "BACH-Control-Rollenvertrag",
        "defaults_source": "buddha_always_on_system_agent",
        "defaults": {
            "backend": "ollama-cloud",
            "max_tool_rounds": configured_int("max_tool_rounds", 25),
            "mode": always_on.get("mode") or "full",
            "think": bool(always_on.get("think", True)),
            "pause_after": configured_int("pause_after", 5),
            "pause_minutes": configured_int("pause_minutes", 1),
            "pause_basis": pause_basis,
            "include_system_prompt": True,
            "allow_tools": True,
            "type": "continuous",
            "ttl_minutes": 0,
        },
        "backend_options": ["ollama-cloud", "openrouter", "ollama"],
        **creation_options,
        "creation_state": "idle",
        "requires_explicit_start": True,
    }


def worker_action(
    action: str,
    payload: dict[str, Any],
    *,
    device_token: str,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Invoke one explicit worker action through the authenticated controller."""
    route = _ACTIONS.get(action)
    if route is None:
        raise WorkerActionRejected("Workeraktion ist nicht freigegeben", 400)
    method, endpoint = route
    if action in {"start", "pause", "stop", "delete"}:
        worker_id = payload.get("id")
        if not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id):
            raise WorkerActionRejected("Worker-ID ist ungültig", 400)

        if action == "delete":
            snapshot = read_worker_status(device_token=device_token, timeout=timeout)
            existing = next((item for item in snapshot["workers"] if item["id"] == worker_id), None)
            if existing is None:
                raise WorkerActionRejected("Workerprofil nicht gefunden", 404)
            if existing.get("status") in {"running", "stopping"}:
                raise WorkerActionRejected("Laufende Worker müssen zuerst gestoppt werden", 409)

    result = _request_control_api(
        method, endpoint, device_token=device_token, body=payload, timeout=timeout,
    )
    if result.get("ok") is not True:
        error_message = result.get("error")
        if not isinstance(error_message, str) or not error_message.strip():
            error_message = "Control-API hat die Workeraktion nicht bestätigt"
        error_code = result.get("error_code")
        if not isinstance(error_code, int):
            error_code = 409
        raise WorkerActionRejected(error_message, error_code)

    response: dict[str, Any] = {"ok": True, "action": action}
    if isinstance(result.get("worker"), dict):
        worker = _project_worker(result["worker"])
        if action == "create" and worker.get("status") != "idle":
            raise WorkerActionRejected("Neues Profil wurde nicht als Living/idle bestätigt", 503)
        response["worker"] = worker
    if isinstance(result.get("id"), str) and _SAFE_ID.fullmatch(result["id"]):
        response["id"] = result["id"]
    receipt = result.get("receipt")
    if isinstance(receipt, dict):
        response["receipt"] = {
            key: _text(receipt.get(key), limit=120)
            for key in ("outcome", "status", "worker_id", "requested_status", "confirmed_at")
            if _text(receipt.get(key), limit=120) is not None
        }
    return response


def _configured_task_prompt(worker_id: str) -> str | None:
    """Read a worker's saved task prompt for the explicit start request.

    The Control API accepts an optional per-run prompt. Passing the saved
    prompt here prevents the generic background-worker instruction from
    silently replacing the user's configured task when the profile starts.
    The prompt stays on the server-to-server loopback request and is never
    included in the browser-facing worker projection.
    """
    try:
        from hub._services.chat.slots_config import get_worker_slot

        profile = get_worker_slot(worker_id)
    except Exception as exc:
        raise WorkerStatusUnavailable("Gespeicherter Workerauftrag nicht lesbar") from exc
    if not profile:
        return None
    prompt = profile.get("task_prompt")
    if prompt in (None, ""):
        return None
    if not isinstance(prompt, str) or len(prompt) > 20000 or "\x00" in prompt:
        raise WorkerActionRejected("Gespeicherter Workerauftrag ist ungültig", 409)
    return prompt.strip() or None


def _require_worker_readiness(worker_id: str, *, device_token: str, timeout: float = 5.0) -> None:
    readiness = _request_control_api(
        "GET", "readiness", device_token=device_token,
        params={"chat_id": worker_id}, timeout=timeout,
    )
    if readiness.get("available") is not True:
        reason_code = readiness.get("reason_code")
        reason = _RESOURCE_START_BLOCKS.get(reason_code) if isinstance(reason_code, str) else None
        raise WorkerActionRejected(reason or "Gewähltes Modell ist derzeit nicht bereit", 503)


def start_worker(worker_id: str, *, device_token: str, timeout: float = 8.0,
                 expected_worker_configuration_version: str | None = None,
                 run_prompt: str | None = None) -> dict[str, Any]:
    """Preflight one existing worker, explicitly start it, then read back state."""
    if not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id):
        raise WorkerActionRejected("Worker-ID ist ungültig", 400)
    if run_prompt is not None and (expected_worker_configuration_version is None
            or not isinstance(run_prompt, str) or not run_prompt.strip()
            or len(run_prompt) > 20000 or "\x00" in run_prompt):
        raise WorkerActionRejected("Laufauftrag braucht eine bestätigte Konfigurationsversion und gültigen Text", 400)
    bound_source = None
    bound_prompt = None
    if expected_worker_configuration_version is not None:
        if (not isinstance(expected_worker_configuration_version, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_worker_configuration_version)):
            raise WorkerActionRejected("Bestätigte Worker-Konfigurationsversion erforderlich", 400)
        # Read the complete admission revision before rechecking the acknowledged
        # worker profile. A later write is rejected by the controller's atomic CAS.
        bound_source = _request_control_api("GET", "system-slots", device_token=device_token,
                                            timeout=timeout)
        instance, version = bound_source.get("service_instance"), bound_source.get("configuration_version")
        if (not isinstance(instance, str) or not _RUN_ID.fullmatch(instance)
                or not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{64}", version)):
            raise WorkerStatusUnavailable("Control-Instanz oder Konfiguration nicht verifizierbar")
        acknowledged = read_worker_configuration(worker_id, device_token=device_token, timeout=timeout)
        if acknowledged["configuration_version"] != expected_worker_configuration_version:
            raise WorkerActionRejected("Worker-Konfiguration hat sich seit der Bestätigung geändert", 409)
        bound_prompt = acknowledged["configuration"].get("task_prompt")
    current = read_worker_status(device_token=device_token, timeout=timeout)
    worker = next((item for item in current["workers"] if item["id"] == worker_id), None)
    if worker is None:
        raise WorkerActionRejected("Workerprofil nicht gefunden", 404)
    if worker.get("status") in {"running", "stopping"}:
        raise WorkerActionRejected("Worker läuft bereits oder wird beendet", 409)
    if worker.get("status") in {"expired", "deleted"}:
        raise WorkerActionRejected("Worker-Lease ist abgelaufen", 409)

    _require_worker_readiness(worker_id, device_token=device_token, timeout=timeout)

    task_prompt = run_prompt
    if task_prompt is None:
        task_prompt = bound_prompt if bound_source is not None else _configured_task_prompt(worker_id)

    if worker.get("max_model_requests") is not None:
        if (type(worker["max_model_requests"]) is not int
                or not 3 <= worker["max_model_requests"] <= 256
                or type(worker.get("task_id")) is not int or worker["task_id"] <= 0):
            raise WorkerActionRejected("Budgetierter Taskworker ist nicht verifizierbar", 409)
        source = (bound_source if bound_source is not None else
                  _request_control_api("GET", "system-slots", device_token=device_token, timeout=timeout))
        instance, version = source.get("service_instance"), source.get("configuration_version")
        if (type(instance) is not str or not _RUN_ID.fullmatch(instance)
                or type(version) is not str or re.fullmatch(r"[0-9a-f]{64}", version) is None):
            raise WorkerStatusUnavailable("Control-Instanz oder Konfiguration nicht verifizierbar")
        request_id = uuid.uuid4().hex
        body = {"id": worker_id, "start_request_id": request_id,
                "expected_service_instance": instance, "configuration_version": version}
        if task_prompt:
            body["prompt"] = task_prompt
        accepted = _request_control_api("POST", "workers/run", device_token=device_token,
                                        body=body, timeout=timeout)
        if accepted.get("ok") is not True:
            raise WorkerActionRejected("Budgetierter Start nicht bestätigt", 503)
        observed = _request_control_api("GET", "workers/execution", device_token=device_token,
                                        params={"id": worker_id, "start_request_id": request_id},
                                        timeout=timeout)
        execution = observed.get("execution")
        if (observed.get("ok") is not True or type(execution) is not dict
                or execution.get("service_instance") != instance
                or execution.get("start_request_id") != request_id
                or execution.get("worker_id") != worker_id
                or execution.get("state") not in {"starting", "running", "stopping", "terminal"}
                or type(execution.get("generation")) is not str
                or not _RUN_ID.fullmatch(execution["generation"])):
            raise WorkerStatusUnavailable("Budgetierter Start-Readback ist nicht korreliert")
        latest = read_worker_status(device_token=device_token, timeout=timeout)
        projected = next((item for item in latest["workers"] if item["id"] == worker_id), None)
        if projected is None:
            raise WorkerStatusUnavailable("Worker-Readback nach Start fehlt")
        return {"ok": True, "action": "start", "start_acknowledged": True,
                "start_request_id": request_id, "generation": execution["generation"],
                "runtime_state": projected.get("status", "unknown"),
                "runtime_readback": "available", "worker": projected}

    start_payload: dict[str, Any] = {"id": worker_id}
    if bound_source is not None:
        start_payload.update({"configuration_version": bound_source["configuration_version"],
                              "expected_service_instance": bound_source["service_instance"],
                              "start_request_id": uuid.uuid4().hex})
    if task_prompt:
        start_payload["prompt"] = task_prompt
    accepted = worker_action("start", start_payload, device_token=device_token, timeout=timeout)
    try:
        snapshot = read_worker_status(device_token=device_token, timeout=timeout)
        observed = next((item for item in snapshot["workers"] if item["id"] == worker_id), None)
    except WorkerStatusUnavailable:
        observed = None
    return {
        **accepted,
        "start_acknowledged": True,
        "runtime_state": observed.get("status") if observed else "unknown",
        "runtime_readback": "available" if observed else "unavailable",
        "worker": observed or worker,
    }


def dispatch_blueprint_worker(worker_id: str, configuration_version: str, *,
                              device_token: str, start_request_id: str) -> dict[str, Any]:
    """An explicit, versioned start followed by the same controller receipt."""
    if (not isinstance(worker_id, str) or not _SAFE_ID.fullmatch(worker_id)
            or not isinstance(start_request_id, str) or not _RUN_ID.fullmatch(start_request_id)
            or not isinstance(configuration_version, str)
            or not re.fullmatch(r"[0-9a-f]{64}", configuration_version)):
        raise WorkerActionRejected("Steckplatzversion und Start-Request-ID erforderlich", 400)
    snapshot = _request_control_api("GET", "system-slots", device_token=device_token)
    instance = snapshot.get("service_instance")
    if (snapshot.get("configuration_version") != configuration_version
            or not isinstance(instance, str) or not _RUN_ID.fullmatch(instance)):
        raise WorkerActionRejected("Steckplatz oder Control-Instanz inzwischen geändert", 409)
    agent = next((item for item in snapshot.get("agents", []) if item.get("id") == worker_id), {})
    if not agent or agent.get("enabled") is not True or agent.get("execution_kind") != "worker":
        raise WorkerActionRejected("Worker-Steckplatz fehlt oder ist ausgeschaltet", 409)
    _require_worker_readiness(worker_id, device_token=device_token)
    admitted = _request_control_api("POST", "workers/run", device_token=device_token,
        body={"id": worker_id, "start_request_id": start_request_id,
              "expected_service_instance": instance, "configuration_version": configuration_version})
    if admitted.get("ok") is not True:
        raise WorkerActionRejected("Start nicht bestätigt", 503)
    observed = _request_control_api("GET", "workers/execution", device_token=device_token,
                                    params={"id": worker_id, "start_request_id": start_request_id})
    execution = observed.get("execution")
    if (observed.get("ok") is not True or not isinstance(execution, dict)
            or execution.get("schema") != "bach.worker-execution.v1"
            or execution.get("worker_id") != worker_id
            or execution.get("service_instance") != instance
            or execution.get("start_request_id") != start_request_id
            or not isinstance(execution.get("generation"), str)
            or not _RUN_ID.fullmatch(execution["generation"])
            or execution.get("state") not in {"starting", "running", "stopping", "terminal"}
            or type(execution.get("terminal")) is not bool
            or type(execution.get("worker_thread_started")) is not bool):
        raise WorkerStatusUnavailable("Korrelierter Ausführungsbeleg nicht verfügbar")
    return {key: execution[key] for key in ("schema", "worker_id", "service_instance",
            "start_request_id", "generation", "state", "terminal", "worker_thread_started",
            "worker_status", "error_code", "completed_task_ids", "reviewed_task_ids",
            "governance_binding", "model_binding") if key in execution}
