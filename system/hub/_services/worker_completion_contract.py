"""Predeclared criteria and a separately labelled simple-task self-check."""
from __future__ import annotations

import hashlib
import json
import re

SCHEMA = "bach.worker-task-contract.v1"
SELF_CHECK_SCHEMA = "bach.worker-self-check.v1"
_SELF_CHECK_EXAMPLES = {"konkrete erledigte arbeit", "konkrete prüfung"}
_SELF_CHECK_REQUIRED_KEYS = frozenset({
    "schema", "complete", "completed_work", "checks", "remaining_required_work",
})
_SELF_CHECK_OPTIONAL_KEYS = frozenset({"pr_url", "commit", "source_pin"})
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_GIT_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_PR_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*\Z")
_PATH = re.compile(r"(?!/)(?!.*(?:^|/)\.\.(?:/|$))[A-Za-z0-9_./-]{1,240}\Z")


def _valid_optional_finish_fields(value: dict) -> bool:
    if "pr_url" in value:
        if not isinstance(value["pr_url"], str) or not _PR_URL.fullmatch(value["pr_url"]):
            return False
    if "commit" in value:
        if not isinstance(value["commit"], str) or not _GIT_OID.fullmatch(value["commit"]):
            return False
    if "source_pin" in value:
        pin = value["source_pin"]
        if (not isinstance(pin, dict)
                or set(pin) != {"schema", "source_ref", "source_sha", "verified_at"}
                or any(not isinstance(pin[k], str) or not pin[k].strip() for k in pin)
                or not _GIT_OID.fullmatch(pin["source_sha"])):
            return False
    return True


def evaluate_worker_self_check(result):
    """Read an explicit completion assertion, not a machine-verified contract."""
    missing = {"availability": "unavailable", "reason": "worker_self_check_missing", "met": False}
    if not isinstance(result, str) or len(result) > 3000:
        return missing
    try:
        value = json.loads(result)
    except (TypeError, ValueError):
        return missing
    if (not isinstance(value, dict)
            or not _SELF_CHECK_REQUIRED_KEYS <= set(value)
            or not set(value) <= (_SELF_CHECK_REQUIRED_KEYS | _SELF_CHECK_OPTIONAL_KEYS)
            or not _valid_optional_finish_fields(value)
            or value.get("schema") != SELF_CHECK_SCHEMA
            or value.get("complete") is not True
            or not isinstance(value.get("completed_work"), str)
            or not 12 <= len(value["completed_work"].strip()) <= 1500
            or value["completed_work"].strip().casefold() in _SELF_CHECK_EXAMPLES
            or not isinstance(value.get("checks"), list)
            or not 1 <= len(value["checks"]) <= 8
            or any(not isinstance(check, str) or not 8 <= len(check.strip()) <= 300
                   or check.strip().casefold() in _SELF_CHECK_EXAMPLES
                   for check in value["checks"])
            or value.get("remaining_required_work") != []):
        return missing
    return {"availability": "available", "reason": "worker_self_check_asserted", "met": True}


def evaluate_worker_completion_assertion(result):
    """Classify ordinary result prose as an assertion, never as verified work."""
    unavailable = {"availability": "unavailable", "reason": "worker_completion_assertion_missing",
                   "met": False}
    if not isinstance(result, str) or not result.strip() or len(result) > 3000:
        return unavailable
    text = result.strip()
    # An attempted structured self-check must satisfy its own complete/remaining
    # fields. Invalid or negative JSON must not become a prose success.
    if (SELF_CHECK_SCHEMA in text or text.startswith("{")
            or text.casefold().startswith(("```json", "``` json"))):
        return unavailable
    try:
        json.loads(text)
    except (TypeError, ValueError):
        pass
    else:
        return unavailable
    return {"availability": "available", "reason": "worker_completion_asserted", "met": True}


def parse_contract(raw):
    if not isinstance(raw, str) or not raw or len(raw) > 8192:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "criteria"} or data["schema"] != SCHEMA:
        return None
    criteria = data["criteria"]
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 16:
        return None
    for item in criteria:
        if not isinstance(item, dict):
            return None
        kind = item.get("kind")
        if type(kind) is not str:
            return None
        if kind == "result_min_chars":
            if set(item) != {"kind", "min_chars"} or type(item["min_chars"]) is not int or not 1 <= item["min_chars"] <= 3000:
                return None
        elif kind in {"result_contains_text", "result_exact_text"}:
            if (set(item) != {"kind", "text"} or type(item["text"]) is not str
                    or not item["text"].strip() or len(item["text"]) > 3000
                    or "\x00" in item["text"]):
                return None
            try:
                item["text"].encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                return None
        elif kind == "git_blob_sha256":
            if (set(item) != {"kind", "path", "sha256"}
                    or type(item["path"]) is not str or not _PATH.fullmatch(item["path"])
                    or item["path"].startswith("./") or "//" in item["path"]
                    or type(item["sha256"]) is not str or not _HEX.fullmatch(item["sha256"])):
                return None
        else:
            return None
    return data


def canonical_contract(value):
    if not isinstance(value, dict):
        raise ValueError("Strukturierter Taskvertrag erforderlich")
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    if parse_contract(encoded) is None:
        raise ValueError("Taskvertrag hat unbekannte oder ungültige Kriterien")
    return encoded


def evaluate_contract(raw, *, result, snapshot, repo_root=None, worktrees_dir=None):
    """Check actual result and clean, registered Git tree, with no writes."""
    if raw is None:
        return {"availability": "unavailable", "reason": "contract_not_predeclared", "met": False}
    contract = parse_contract(raw)
    if contract is None:
        return {"availability": "unavailable", "reason": "contract_invalid", "met": False}
    has_git_criterion = any(item["kind"] == "git_blob_sha256" for item in contract["criteria"])
    if has_git_criterion and (not isinstance(snapshot, dict) or snapshot.get("availability") != "available"):
        return {"availability": "unavailable", "reason": "contract_scope_unavailable", "met": False}
    if not isinstance(result, str):
        return {"availability": "unavailable", "reason": "contract_scope_unavailable" if has_git_criterion else "contract_result_unavailable", "met": False}
    for index, item in enumerate(contract["criteria"]):
        if item["kind"] == "result_min_chars":
            if len(result.strip()) < item["min_chars"]:
                return {"availability": "available", "reason": "criterion_failed", "criterion_index": index, "met": False}
            continue
        if item["kind"] == "result_contains_text":
            if item["text"] not in result:
                return {"availability": "available", "reason": "criterion_failed", "criterion_index": index, "met": False}
            continue
        if item["kind"] == "result_exact_text":
            if item["text"] != result:
                return {"availability": "available", "reason": "criterion_failed", "criterion_index": index, "met": False}
            continue
        # The registered task tree, not a worker-supplied path, selects Git.
        try:
            from .chat.worker_write_guard import _paths, _registered_tree, _scope_git
            repo, root = _paths(repo_root, worktrees_dir)
            task_id = snapshot.get("task_id")
            if type(task_id) is not int or task_id <= 0:
                raise ValueError("scope task missing")
            tree = _registered_tree(repo, root, task_id)
            path = item["path"]
            code, raw = _scope_git(["show", f"HEAD:{path}"], tree, allowed=(0, 128), timeout=8)
            if code != 0 or len(raw) > 1024 * 1024:
                return {"availability": "available", "reason": "criterion_failed", "criterion_index": index, "met": False}
            if hashlib.sha256(raw).hexdigest() != item["sha256"]:
                return {"availability": "available", "reason": "criterion_failed", "criterion_index": index, "met": False}
        except Exception:
            return {"availability": "unavailable", "reason": "contract_git_unavailable", "met": False}
    return {"availability": "available", "reason": "predeclared_criteria_met", "met": True}
