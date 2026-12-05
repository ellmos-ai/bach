# SPDX-License-Identifier: MIT
"""A13: a report loads its local model under the supervised cold start (#878 pattern).

Lukas starts a report on purpose, like a foreground chat turn. A model that misses
the static reserve budget is loaded at pin_route under the reviewed cold-start gate,
or the run fails closed there, before any report effect. Isolated: no real Ollama,
no host sampling, no chat data.
"""
from unittest.mock import AsyncMock

import pytest
from hub._services.chat import buddha_cold_start as cold
from hub._services.chat import local_resource_reserve as reserve
from hub._services.chat.host_inference_gate import HostInferenceGate
from hub._services.document.report_provider_contract import is_neutral_reason_code
from tests.test_report_provider import _local_report_runtime

GIB = 1024 ** 3
SAMPLE = {"checked_at": "2026-12-05T00:00:00+00:00", "memory_available_bytes": 3 * GIB,
          "pressure_level": 1, "swap_used_bytes": 0, "compressor_physical_bytes": 0,
          "compressor_logical_bytes": 0}
GATE = {"enabled": True, "min_available_bytes": GIB, "max_load_seconds": 5,
        "max_pressure_level": 2, "max_swap_growth_bytes": GIB, "digest": "a" * 64,
        "hard_floor_bytes": GIB, "baseline": dict(SAMPLE)}


def _cold_report(tmp_path, monkeypatch, *, cold_admitted=True, cold_enabled=True):
    local, runtime, backend, delegated, _probes, _states = _local_report_runtime(tmp_path, monkeypatch)
    monkeypatch.delenv("BACH_RESOURCE_BROKER_CONFIG", raising=False)
    version = "c" * 64
    monkeypatch.setattr(reserve, "read_policy", lambda: (
        {"enabled": True, "cold_start": {"enabled": cold_enabled}}, version))
    resident = {"value": False}
    probes = []

    async def probe(_backend, model, *, reuse_running_server=False, cold_start=False,
                    exclusive_cold_start=False):
        probes.append(cold_start)
        base = {"schema": reserve.SCHEMA, "enforced": True, "policy_version": version,
                "model": model, "wait_seconds": 600, "poll_seconds": 1}
        if resident["value"]:
            return {**base, "state": "ready", "admitted": True, "retryable": False,
                    "capacity_basis": "resident_model"}
        if cold_start and cold_admitted:
            return {**base, "state": "ready", "admitted": True, "retryable": False,
                    "capacity_basis": "cold_start_monitored", "cold_start": dict(GATE)}
        return {**base, "state": "waiting_memory_reserve", "admitted": False, "retryable": True}

    monkeypatch.setattr(reserve, "probe", probe)
    loads = []

    async def chat(messages, **kwargs):
        if messages == []:
            loads.append(kwargs)
            resident["value"] = True
            return {"content": "", "done_reason": "load"}
        delegated.append({"messages": messages, **kwargs})
        return {"content": "synthetic local response"}

    monkeypatch.setattr(backend, "chat", chat)
    monkeypatch.setattr(cold, "_COOLDOWN", {"until": 0.0})
    monkeypatch.setattr(cold, "sample_host", AsyncMock(side_effect=lambda: dict(SAMPLE)))
    monkeypatch.setattr(cold, "unload_exact_model", AsyncMock(return_value=True))
    monkeypatch.setattr(cold, "record_observation", lambda *_a: {"synthetic": True})
    monkeypatch.setattr(cold, "resident_footprint", AsyncMock(return_value=None))
    return local, runtime, delegated, resident, probes, loads


async def _pin(local, run_id):
    return await local.pin_route(run_id, expected_mode="local", request_mode="local",
                                 allow_fallback=False, local_only=True)


def _clean(runtime):
    assert not runtime.sessions and runtime._compute_turn_context.get() is None
    assert runtime._model_warmup_context.get() is None
    assert HostInferenceGate().status()["active"] is False


@pytest.mark.asyncio
async def test_report_cold_starts_a_model_the_static_budget_refuses(tmp_path, monkeypatch):
    local, runtime, delegated, resident, probes, loads = _cold_report(tmp_path, monkeypatch)
    pin = await _pin(local, "run-cold-start")
    assert pin["verified"] is True and pin["available"] is True
    # One empty load, no prompt, under the cold-start privilege of this warmup only.
    assert resident["value"] is True and len(loads) == 1 and loads[0]["think"] is False
    assert not delegated and probes[0] is False and True in probes
    _clean(runtime)
    probes.clear()
    response = await local.generate(
        "synthetic prompt", run_id="run-cold-start", mode="local", request_mode="local",
        route_id=pin["route_id"], route_ref=pin["route_ref"], allow_fallback=False, local_only=True)
    assert response["text"] == "synthetic local response" and len(delegated) == 1
    # The report call itself passes normal admission, never with cold privilege.
    assert probes and True not in probes
    _clean(runtime)


@pytest.mark.asyncio
async def test_failed_cold_start_fails_closed_at_pin_route(tmp_path, monkeypatch):
    local, runtime, delegated, resident, _probes, loads = _cold_report(
        tmp_path, monkeypatch, cold_admitted=False)
    pin = await _pin(local, "run-cold-refused")
    assert pin == {"verified": False, "reason_code": "local_model_cold_start_failed"}
    assert is_neutral_reason_code(pin["reason_code"])
    assert not loads and not delegated and resident["value"] is False
    assert not local._pins
    _clean(runtime)


@pytest.mark.asyncio
async def test_resident_model_needs_no_warmup(tmp_path, monkeypatch):
    local, runtime, _delegated, resident, probes, loads = _cold_report(tmp_path, monkeypatch)
    resident["value"] = True
    assert (await _pin(local, "run-resident"))["verified"] is True
    assert probes == [False] and not loads
    _clean(runtime)


@pytest.mark.asyncio
async def test_without_enabled_cold_start_policy_pin_route_is_unchanged(tmp_path, monkeypatch):
    local, runtime, _delegated, resident, probes, loads = _cold_report(
        tmp_path, monkeypatch, cold_enabled=False)
    assert (await _pin(local, "run-disabled"))["verified"] is True
    assert probes == [] and not loads and resident["value"] is False
    _clean(runtime)
