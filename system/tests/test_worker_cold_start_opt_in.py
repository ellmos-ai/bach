# SPDX-License-Identifier: MIT
"""T-20261205-942166132: supervised cold start for an explicitly marked worker profile.

Isolated like test_chat_foreground_warmup: no real Ollama, chat data or task writes.
"""
import asyncio
import json
import time

import pytest
from hub._services.chat import buddha_cold_start as cold
from hub._services.chat import local_resource_reserve as reserve
from tests.test_chat_foreground_warmup import foreground  # noqa: F401 -- fixture
from tests.test_local_resource_reserve import (  # noqa: F401 -- fixture
    DIGEST,
    GIB,
    MODEL,
    _warmup_backend_gate,
    resources,
)

WORKER = "worker-0000a13a"


def _slot(**changes):
    return {"id": WORKER, "backend": "ollama", "model": MODEL, "type": "once",
            "status": "running", "cold_start_opt_in": True, **changes}


@pytest.fixture
def worker(foreground, monkeypatch):  # noqa: F811
    runtime, backend, _slot_unused, resident, calls, path = foreground
    others = {"value": 0}

    async def observed(*_args):
        return {"external": False, "digest": DIGEST, "weight_floor_bytes": 2 * GIB,
                "resident_context": 1024 if resident["value"] else None,
                "other_models_loaded": others["value"], "server_responded": True}

    monkeypatch.setattr(reserve, "observe_ollama", observed)
    monkeypatch.setattr(runtime, "_worker_backend_gate", _warmup_backend_gate)
    return runtime, backend, resident, calls, others, path


def _warm(runtime, backend, slot):
    return asyncio.run(runtime.warm_worker_ollama_model(
        backend, MODEL, worker_id=WORKER, slot_reader=lambda: dict(slot)))


def test_opted_in_worker_cold_starts_with_empty_memory(worker):
    runtime, backend, resident, calls, _others, _ = worker
    result = _warm(runtime, backend, _slot())
    assert result["state"] == "loaded" and resident["value"] is True
    assert len(calls) == 1 and calls[0][0] == [] and calls[0][1]["think"] is False
    # The load capability ends with the warmup; the task turn passes normal admission.
    assert runtime._model_warmup_context.get() is None
    assert runtime.history(WORKER) == []


def test_opted_in_worker_never_loads_beside_another_resident_model(worker):
    runtime, backend, resident, calls, others, _ = worker
    others["value"] = 1
    assert _warm(runtime, backend, _slot()) == {"state": "capacity_wait"}
    assert calls == [] and resident["value"] is False


@pytest.mark.parametrize("marking", [None, False, "yes", 1])
def test_unmarked_worker_is_unchanged(worker, marking):
    runtime, backend, resident, calls, _others, _ = worker
    assert _warm(runtime, backend, _slot(cold_start_opt_in=marking)) == {"state": "slot_changed"}
    assert calls == [] and resident["value"] is False
    # Buddha's own warmup entry is not a worker opt-in.
    assert asyncio.run(runtime.warm_worker_ollama_model(
        backend, MODEL, worker_id="buddha_always_on",
        slot_reader=lambda: _slot(id="buddha_always_on"))) == {"state": "not_applicable"}


def test_buddha_gate_still_ignores_other_resident_models(worker):
    """Without the exclusive flag the reviewed gate behaves as before."""
    _runtime, backend, _resident, _calls, others, _ = worker
    others["value"] = 2
    plain = asyncio.run(reserve.probe(backend, MODEL, cold_start=True))
    exclusive = asyncio.run(reserve.probe(backend, MODEL, cold_start=True, exclusive_cold_start=True))
    assert plain["admitted"] is True and plain["capacity_basis"] == "cold_start_monitored"
    assert exclusive["admitted"] is False and exclusive["state"] == "waiting_memory_reserve"


def test_missing_residency_observation_counts_as_loaded(worker, monkeypatch):
    _runtime, backend, _resident, _calls, _others, _ = worker

    async def legacy(*_args):
        return {"external": False, "digest": DIGEST, "weight_floor_bytes": 2 * GIB,
                "resident_context": None, "server_responded": True}

    monkeypatch.setattr(reserve, "observe_ollama", legacy)
    receipt = asyncio.run(reserve.probe(backend, MODEL, cold_start=True, exclusive_cold_start=True))
    assert receipt["admitted"] is False


def test_opted_in_worker_receives_the_reviewed_gate_values(worker):
    _runtime, backend, _resident, _calls, _others, _ = worker
    receipt = asyncio.run(reserve.probe(backend, MODEL, cold_start=True, exclusive_cold_start=True))
    gate = receipt["cold_start"]
    assert (gate["min_available_bytes"], gate["max_pressure_level"], gate["max_load_seconds"]) == (GIB, 2, 5)
    assert gate["hard_floor_bytes"] == GIB


@pytest.mark.parametrize("violation", ["pressure", "min_available", "cooldown", "disabled"])
def test_opted_in_worker_respects_every_gate_limit(worker, monkeypatch, violation):
    runtime, backend, resident, calls, _others, path = worker
    raw = json.loads(path.read_text())
    if violation == "pressure":
        from hub._services.chat import host_resource_observation
        monkeypatch.setattr(host_resource_observation, "observe_host_resources", lambda _memory: {
            "memory_available_bytes": 3 * GIB, "pressure_level": 3,
            "swap_used_bytes": 0, "compressor_physical_bytes": 0})
    elif violation == "min_available":
        raw["cold_start"]["min_available_bytes"] = 4 * GIB  # above the 3 GiB available
    elif violation == "cooldown":
        cold._COOLDOWN["until"] = time.monotonic() + 300
    else:
        raw["cold_start"]["enabled"] = False
    path.write_text(json.dumps(raw))
    assert _warm(runtime, backend, _slot()) == {"state": "capacity_wait"}
    assert calls == [] and resident["value"] is False
