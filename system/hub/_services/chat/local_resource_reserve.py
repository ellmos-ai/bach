# SPDX-License-Identifier: MIT
"""Optional host reserve barrier at the existing model-call boundary.

No model load/unload, task claims, replay, filesystem cleanup or scheduler lives
here. The policy is a capacity constraint, not another model router. Missing
policy preserves legacy operation; an existing invalid policy fails closed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psutil

SCHEMA = "bach.local-resource-reserve.v1"
GIB = 1024**3
_MAX_POLICY = 32_768
_MAX_RESPONSE = 262_144
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,191}\Z")


# The one definition of a probe receipt that reached the capacity arithmetic (#2648).
# Consumers check exactly this field set; host_resources must pass its own validator.
CAPACITY_RECEIPT_FIELDS = frozenset({
    "schema", "state", "admitted", "enforced", "retryable", "checked_at",
    "policy_version", "model", "wait_seconds", "poll_seconds",
    "memory_total_bytes", "memory_available_bytes", "memory_required_bytes",
    "disk_free_bytes", "disk_reserve_bytes", "weight_request_bytes",
    "resident_weight_credit", "capacity_basis", "host_resources",
})


def valid_capacity_receipt_shape(receipt, *, extra=frozenset()):
    """Exact fields (plus named caller additions) and a validated host observation."""
    from hub._services.chat.host_resource_observation import valid_host_resources

    return (isinstance(receipt, dict) and set(receipt) == CAPACITY_RECEIPT_FIELDS | set(extra)
            and valid_host_resources(receipt["host_resources"]))


class LocalReserveError(RuntimeError):
    """Public enum only: no URL, provider body, path or prompt escapes."""


def runtime_root() -> Path:
    return Path(os.environ.get("BACH_RUNTIME_DIR") or Path.home() / ".bach/runtime").expanduser().resolve()


def check_private_path(path: Path) -> None:
    """Reject synced locations and filesystem aliases before resolving them."""
    if path.drive.startswith("\\\\"):
        raise ValueError("network runtime")
    for candidate in (path, *path.parents):
        if candidate.name.lower().startswith("onedrive"):
            raise ValueError("cloud-synced runtime")
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or candidate == path and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
            raise ValueError("non-private policy path")


def policy_path() -> Path:
    configured = Path(os.environ.get("BACH_RUNTIME_DIR") or Path.home() / ".bach/runtime")
    path = Path(os.path.abspath(configured.expanduser())) / "local-inference/resource-reserve.json"
    check_private_path(path)
    return path


def _integer(raw, low, high):
    if type(raw) is not int or not low <= raw <= high:
        raise ValueError("invalid capacity integer")
    return raw


def _validate_cold_start(raw, memory_reserve):
    """Opt-in monitored load for Buddha and workers marked cold_start_opt_in; the
    static budget stays the default."""
    fields = {"enabled", "min_available_bytes", "max_load_seconds",
              "max_swap_growth_bytes", "max_pressure_level"}
    if not isinstance(raw, dict) or set(raw) != fields or type(raw["enabled"]) is not bool:
        raise ValueError("invalid cold start policy")
    # The floor never drops below the system reserve that is never granted away.
    _integer(raw["min_available_bytes"], memory_reserve, 64 * GIB)
    _integer(raw["max_load_seconds"], 5, 600)
    _integer(raw["max_swap_growth_bytes"], 0, 64 * GIB)
    if type(raw["max_pressure_level"]) is not int or raw["max_pressure_level"] not in {1, 2}:
        raise ValueError("invalid cold start pressure limit")


def _cold_start_gate(policy, requested, resident, host_resources, available, digest):
    """Limits and baseline for a monitored load, or None to keep waiting.

    Compression, swap and file cache never count as capacity; observations only
    bound the load. Unverified pressure or swap refuses the cold start.
    """
    config = policy.get("cold_start")
    from hub._services.chat.buddha_cold_start import cooldown_active

    if (cooldown_active() or requested is not True or resident or not config or config["enabled"] is not True
            or available < config["min_available_bytes"]):
        return None
    pressure, swap_used = host_resources.get("pressure_level"), host_resources.get("swap_used_bytes")
    if (type(pressure) is not int or pressure > config["max_pressure_level"]
            or type(swap_used) is not int):
        return None
    return {**config, "digest": digest, "hard_floor_bytes": policy["memory_reserve_bytes"],
            "baseline": {key: host_resources.get(key) for key in (
                "checked_at", "memory_available_bytes", "pressure_level", "swap_used_bytes",
                "compressor_physical_bytes", "compressor_logical_bytes")}}


def _load_optional_consumers_module():
    import importlib.util
    import sys
    name = "ocean_resources_optional_consumers"
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    mod_path = Path(__file__).resolve().parents[4] / ".MODULES/.CONTROL/ocean-resources/optional_consumers.py"
    spec = importlib.util.spec_from_file_location(name, mod_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("optional_consumers module unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def validate_optional_consumers(raw):
    return _load_optional_consumers_module().validate_optional_consumers(raw)


def evaluate_optional_consumers(consumers, *, detector=None):
    return _load_optional_consumers_module().evaluate_optional_consumers(consumers, detector=detector)


def validate_policy(raw):
    fields = {"schema", "enabled", "memory_reserve_bytes", "disk_reserve_bytes",
              "wait_seconds", "poll_seconds", "models"}
    if (not isinstance(raw, dict) or not fields <= set(raw) <= fields | {"cold_start", "optional_consumers"}
            or raw["schema"] != SCHEMA
            or type(raw["enabled"]) is not bool):
        raise ValueError("invalid reserve policy")
    _integer(raw["memory_reserve_bytes"], 512 * 1024**2, 64 * GIB)
    _integer(raw["disk_reserve_bytes"], 128 * 1024**2, 256 * GIB)
    _integer(raw["wait_seconds"], 1, 3600)
    _integer(raw["poll_seconds"], 1, 60)
    if "cold_start" in raw:
        _validate_cold_start(raw["cold_start"], raw["memory_reserve_bytes"])
    if "optional_consumers" in raw:
        validate_optional_consumers(raw["optional_consumers"])
    models = raw["models"]
    if not isinstance(models, dict) or len(models) > 32:
        raise ValueError("invalid model budgets")
    for name, budget in models.items():
        if (not isinstance(name, str) or not _MODEL.fullmatch(name)
                or name.lower().endswith(":cloud") or not isinstance(budget, dict)
                or set(budget) != {"digest", "weight_budget_bytes", "kv_headroom_bytes",
                                   "overhead_bytes", "num_ctx"}
                or not isinstance(budget["digest"], str) or not _DIGEST.fullmatch(budget["digest"])):
            raise ValueError("invalid model budget")
        _integer(budget["weight_budget_bytes"], 1, 1024 * GIB)
        _integer(budget["kv_headroom_bytes"], 128 * 1024**2, 256 * GIB)
        _integer(budget["overhead_bytes"], 128 * 1024**2, 64 * GIB)
        _integer(budget["num_ctx"], 512, 262_144)
    return raw


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate policy field")
        result[key] = value
    return result


def read_policy_document(path: Path):
    """Return the validated policy and its exact bytes when it exists."""
    check_private_path(path)
    try:
        with path.open("rb") as handle:
            data = handle.read(_MAX_POLICY + 1)
    except FileNotFoundError:
        return None, None
    if len(data) > _MAX_POLICY:
        raise ValueError("oversized reserve policy")
    return validate_policy(json.loads(data, object_pairs_hook=_unique_object)), data


def read_policy():
    policy, data = read_policy_document(policy_path())
    return policy, hashlib.sha256(data).hexdigest() if data is not None else None


def encode_policy(raw):
    """Validate writes against the same schema and size limit as admission."""
    payload = (json.dumps(validate_policy(raw), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(payload) > _MAX_POLICY:
        raise ValueError("oversized reserve policy")
    return payload


@contextmanager
def reserve_settings_lock(path: Path):
    """Serialize all cooperating tuning and policy writers across processes."""
    from filelock import FileLock

    check_private_path(path)
    marker = path.with_name(path.name + ".write.lock")
    check_private_path(marker)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(marker, timeout=2):
        check_private_path(path)
        yield


def write_atomic(path: Path, payload: bytes) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _data_roots():
    # Path resolution does not open or migrate the canonical task database.
    from hub._services.chat.slots_config import DEFAULT_SLOTS_FILE
    from hub.bach_paths import BACH_DB

    roots = {"taskdb": Path(BACH_DB).expanduser().parent, "runtime": runtime_root(),
             "slots": Path(DEFAULT_SLOTS_FILE).expanduser().parent}
    result = {}
    for label, root in roots.items():
        while not root.exists() and root != root.parent:
            root = root.parent
        result[label] = root
    return result


async def _native_json(client, method, url, *, payload=None):
    async with client.stream(method, url, json=payload) as response:
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=8192):
            if len(data) + len(chunk) > _MAX_RESPONSE:
                raise ValueError("oversized model observation")
            data.extend(chunk)
    result = json.loads(data)
    if not isinstance(result, dict):
        raise TypeError("invalid model observation")
    return result


def _models(payload):
    items = payload.get("models")
    if (not isinstance(items, list) or len(items) > 256
            or any(not isinstance(item, dict) for item in items)):
        raise ValueError("invalid model collection")
    return items


def _remote_evidence(record):
    fields = [record.get("remote_host"), record.get("remote_model")]
    if any(value is not None and not isinstance(value, str) for value in fields):
        raise TypeError("invalid remote evidence")
    if any(isinstance(value, str) and len(value) > 2048 for value in fields):
        raise ValueError("oversized remote evidence")
    return any(isinstance(value, str) and value.strip() for value in fields)


def _catalog_identity(record):
    fields = [record[key] for key in ("name", "model") if key in record]
    if not fields or any(not isinstance(value, str) or not _MODEL.fullmatch(value) for value in fields):
        raise ValueError("invalid catalog identity")
    names = {value if ":" in value.rsplit("/", 1)[-1] else value + ":latest" for value in fields}
    if len(names) != 1:
        raise ValueError("conflicting catalog identity")
    return names.pop()


async def observe_ollama(backend, name):
    """Read-only native metadata; exact tags/digests, no prefix equivalence."""
    base = str(getattr(backend, "base_url", ""))
    parsed = urlsplit(base)
    if (parsed.scheme not in {"http", "https"}
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("unverified local endpoint")
    async with httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False) as client:
        async with asyncio.timeout(4):
            shown = await _native_json(client, "POST", base.rstrip("/") + "/api/show", payload={"model": name})
            if _remote_evidence(shown):
                return {"external": True}
            # Native cloud /show may omit remote fields and its local format.
            # Only the exact, unique catalog identity can supply that evidence.
            tags = _models(await _native_json(client, "GET", base.rstrip("/") + "/api/tags"))
            names = {name} if ":" in name.rsplit("/", 1)[-1] else {name, name + ":latest"}
            matches = [item for item in tags if _catalog_identity(item) in names]
            if len(matches) != 1:
                raise ValueError("ambiguous catalog identity")
            item = matches[0]
            if _remote_evidence(item):
                return {"external": True}
            details, info = shown.get("details"), shown.get("model_info")
            if (not isinstance(details, dict) or details.get("format") not in {"gguf", "safetensors", "mlx"}
                    or not isinstance(info, dict)
                    or type(info.get("general.parameter_count")) is not int
                    or info["general.parameter_count"] <= 0):
                raise ValueError("unverified local metadata")
            loaded = _models(await _native_json(client, "GET", base.rstrip("/") + "/api/ps"))
    digest, weight_floor = item.get("digest"), item.get("size")
    if (not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
            or type(weight_floor) is not int or weight_floor <= 0):
        raise ValueError("invalid catalog identity")
    resident = [item for item in loaded if item.get("digest") == digest
                and (item.get("name") in names or item.get("model") in names)]
    if len(resident) > 1:
        raise ValueError("ambiguous residency")
    context = resident[0].get("context_length") if resident else None
    return {"external": False, "digest": digest, "weight_floor_bytes": weight_floor, "format": details["format"],
            "resident_context": context if type(context) is int and context > 0 else None,
            "other_models_loaded": len(loaded) - len(resident), "server_responded": True}


EXTERNAL_CONTEXT_FACTOR = 0.8


def _decision(state, *, admitted=False, enforced=True, retryable=False, **fields):
    return {"schema": SCHEMA, "state": state, "admitted": admitted, "enforced": enforced,
            "retryable": retryable, "checked_at": datetime.now(timezone.utc).isoformat(), **fields}


async def probe(backend, model, *, reuse_running_server=False, cold_start=False,
                exclusive_cold_start=False):
    """A budget/observation receipt, never a model capacity certification.

    exclusive_cold_start (opted-in task workers, T-20261205-942166132): the
    monitored cold start is only offered while no other Ollama model is loaded;
    a missing observation counts as loaded.
    """
    try:
        policy, version = read_policy()
    except (OSError, ValueError, TypeError, UnicodeError):
        return _decision("invalid_policy")
    if policy is None:
        return _decision("not_configured", admitted=True, enforced=False)
    if not policy["enabled"]:
        return _decision("disabled", admitted=True, enforced=False, policy_version=version)
    if not isinstance(model, str) or not _MODEL.fullmatch(model):
        return _decision("unknown_model")
    from hub._services.llm.model_backend import backend_identifier
    if backend_identifier(backend) != "ollama":
        return _decision("unsupported_provider")
    common = {"policy_version": version, "model": model,
              "wait_seconds": policy["wait_seconds"], "poll_seconds": policy["poll_seconds"]}
    try:
        observed = await observe_ollama(backend, model)
    except (OSError, ValueError, TypeError, httpx.HTTPError, TimeoutError):
        return _decision("unknown_model_observation", retryable=True, **common)
    if observed["external"]:
        backend_num_ctx = getattr(backend, "num_ctx", None)
        threshold = (int(backend_num_ctx * EXTERNAL_CONTEXT_FACTOR)
                     if type(backend_num_ctx) is int and backend_num_ctx > 0 else None)
        return _decision("external_target", admitted=True, enforced=False,
                         handoff_context_threshold=threshold, **common)
    budget = policy["models"].get(model)
    if budget is None:
        return _decision("missing_model_budget", **common)
    if (budget["digest"] != observed["digest"]
            or budget["weight_budget_bytes"] < observed["weight_floor_bytes"]
            or budget["num_ctx"] != getattr(backend, "num_ctx", None)):
        return _decision("model_budget_conflict", **common)
    resident = (observed["resident_context"] is not None
                and observed["resident_context"] >= budget["num_ctx"])
    # A responding server is not evidence that this model is already loaded.
    # Only exact model/context residency credits weights; KV headroom, process
    # overhead, system reserve and persistence filesystems are checked for
    # every call, including reuse by Buddha after a previous runtime error.
    capacity_basis = "resident_model" if resident else "host_budget"
    try:
        memory = psutil.virtual_memory()
        total = _integer(memory.total, 1, 4096 * GIB)
        available = _integer(memory.available, 0, total)
        free = {label: _integer(shutil.disk_usage(path).free, 0, 1024 * 1024 * GIB)
                for label, path in _data_roots().items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return _decision("unknown_resources", retryable=True, **common)
    from hub._services.chat.host_resource_observation import observe_host_resources

    try:
        host_resources = await asyncio.to_thread(observe_host_resources, memory)
    except Exception:  # an observation failure must never fail the call itself
        host_resources = {"schema": "bach.host-resource-observation.v1",
                          "errors": ["host_observation_failed"]}
    weight_request = 0 if resident else budget["weight_budget_bytes"]
    required = (policy["memory_reserve_bytes"] + weight_request
                + budget["kv_headroom_bytes"] + budget["overhead_bytes"])
    common.update({"host_resources": host_resources,
                   "capacity_basis": capacity_basis,
                   "memory_total_bytes": total, "memory_available_bytes": available,
                   "memory_required_bytes": required, "disk_free_bytes": free,
                   "disk_reserve_bytes": policy["disk_reserve_bytes"],
                   "weight_request_bytes": weight_request, "resident_weight_credit": resident})
    if required > total:
        return _decision("budget_exceeds_host", **common)
    if any(value < policy["disk_reserve_bytes"] for value in free.values()):
        return _decision("waiting_disk_reserve", retryable=True, **common)
    if available < required:
        if exclusive_cold_start and observed.get("other_models_loaded") != 0:
            cold_start = False
        gate = _cold_start_gate(policy, cold_start, resident, host_resources, available,
                                observed["digest"])
        if gate is None:
            return _decision("waiting_memory_reserve", retryable=True, **common)
        common.update(capacity_basis="cold_start_monitored", cold_start=gate)
    return _decision("ready", admitted=True, **common)


def require_retryable(receipt):
    if not receipt["admitted"] and not receipt["retryable"]:
        raise LocalReserveError("Lokale Ressourcenfreigabe: " + receipt["state"])
