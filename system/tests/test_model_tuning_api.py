"""Tests for GET/PUT /api/system/models/tuning (#2972 / #4445)."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gui.api import unified_api


def _make_client(monkeypatch, tmp_path: Path):
    cfg_path = tmp_path / "ollama_config.json"
    reserve_path = tmp_path / "resource-reserve.json"
    reserve_path.write_text(
        json.dumps(
            {
                "schema": "bach.local-resource-reserve.v1",
                "enabled": True,
                "memory_reserve_bytes": 2 * 1024**3,
                "disk_reserve_bytes": 1024**3,
                "wait_seconds": 30,
                "poll_seconds": 2,
                "models": {
                    "inkling-2-mini:latest": {
                        "digest": "a" * 64,
                        "weight_budget_bytes": 22 * 1024**3,
                        "kv_headroom_bytes": 2 * 1024**3,
                        "overhead_bytes": 1 * 1024**3,
                        "num_ctx": 16384,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(unified_api, "_require_memory_device", lambda _req: {"id": "test-device"})
    monkeypatch.setattr(unified_api, "_ollama_config_path", lambda: cfg_path)
    monkeypatch.setattr(
        unified_api,
        "_installed_local_ollama_models",
        lambda timeout=1.5: {"inkling-2-mini:latest"},
    )
    monkeypatch.setattr(
        "hub._services.llm.model_tuning_resolver.detect_host_ram_gib",
        lambda: 32.0,
    )
    monkeypatch.setattr(
        "hub._services.chat.local_resource_reserve.policy_path",
        lambda: reserve_path,
    )
    monkeypatch.setattr(
        "hub._services.chat.local_resource_reserve.read_policy",
        lambda: (json.loads(reserve_path.read_text(encoding="utf-8")), "vtest"),
    )

    app = FastAPI()
    app.include_router(unified_api.router)
    return TestClient(app), cfg_path, reserve_path


@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_model_tuning_rejects_non_boolean_reset_without_writing(monkeypatch, tmp_path: Path, value):
    client, cfg_path, reserve_path = _make_client(monkeypatch, tmp_path)
    model = "inkling-2-mini:latest"
    cfg_path.write_text(json.dumps({"models": {model: {"num_ctx": 10240}}}), encoding="utf-8")
    config_before = cfg_path.read_bytes()
    reserve_before = reserve_path.read_bytes()

    response = client.put(
        "/api/system/models/tuning",
        json={"model": model, "num_ctx": 8192, "reset_to_default": value},
    )

    assert cfg_path.read_bytes() == config_before
    assert reserve_path.read_bytes() == reserve_before
    assert response.status_code == 400
    assert "reset_to_default" in response.json()["detail"]


def test_get_and_put_local_model_tuning_roundtrip_and_reset(monkeypatch, tmp_path: Path):
    client, cfg_path, reserve_path = _make_client(monkeypatch, tmp_path)

    resp = client.get("/api/system/models/tuning")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["host_ram_gib"] == 32.0
    ink = next(m for m in data["models"] if m["model"] == "inkling-2-mini:latest")
    assert ink["installed"] is True
    assert ink["num_ctx"] == 16384
    assert ink["recommended_max_tool_rounds"] == 40
    assert ink["has_manual_override"] is False

    # Reject invalid num_ctx and cloud model names
    bad_ctx = client.put("/api/system/models/tuning", json={"model": "inkling-2-mini:latest", "num_ctx": 256})
    assert bad_ctx.status_code == 400
    bad_cloud = client.put("/api/system/models/tuning", json={"model": "kimi-k3:cloud", "num_ctx": 8192})
    assert bad_cloud.status_code == 400

    existing_model_settings = {"num_ctx_recommended": 8192}
    cfg_path.write_text(
        json.dumps({"models": {"inkling-2-mini:latest": existing_model_settings}}),
        encoding="utf-8",
    )

    # Save manual override and verify both ollama_config.json & resource-reserve.json sync
    upd = client.put("/api/system/models/tuning", json={"model": "inkling-2-mini:latest", "num_ctx": 10240})
    assert upd.status_code == 200
    upd_json = upd.json()
    assert upd_json["ok"] is True
    assert upd_json["reserve_policy_synced"] is True
    assert upd_json["resolved"]["num_ctx"] == 10240
    assert upd_json["resolved"]["num_ctx_source"] == "model_config"
    assert json.loads(cfg_path.read_text(encoding="utf-8"))["models"]["inkling-2-mini:latest"]["num_ctx"] == 10240
    assert json.loads(reserve_path.read_text(encoding="utf-8"))["models"]["inkling-2-mini:latest"]["num_ctx"] == 10240

    # Reset back to hardware default (32 GiB tier: 12288 after Metal-OOM evidence)
    rst = client.put(
        "/api/system/models/tuning",
        json={"model": "inkling-2-mini:latest", "reset_to_default": True},
    )
    assert rst.status_code == 200
    rst_json = rst.json()
    assert rst_json["ok"] is True
    assert rst_json["reserve_policy_synced"] is True
    assert rst_json["resolved"]["num_ctx"] == 12288
    assert json.loads(cfg_path.read_text(encoding="utf-8"))["models"] == {
        "inkling-2-mini:latest": existing_model_settings,
    }
    assert json.loads(reserve_path.read_text(encoding="utf-8"))["models"]["inkling-2-mini:latest"]["num_ctx"] == 12288


def _reserve_client(monkeypatch, tmp_path):
    from hub._services.chat import local_resource_reserve
    from hub._services.llm import resource_reserve_settings

    runtime = tmp_path / "runtime"
    monkeypatch.setenv("BACH_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(unified_api, "_ollama_config_path", lambda: tmp_path / "ollama_config.json")
    provider = {"type": "ollama", "base_url": "http://127.0.0.1:11435", "num_ctx": 4608}
    monkeypatch.setattr(resource_reserve_settings, "local_backend_configs", lambda config: {"ollama": provider})
    observation = {"external": False, "digest": "a" * 64, "weight_floor_bytes": 100 * 1024**2}
    calls = []

    async def observe(backend, model):
        assert backend.base_url == "http://127.0.0.1:11435"
        calls.append(model)
        return observation.copy()

    monkeypatch.setattr(local_resource_reserve, "observe_ollama", observe)
    app = FastAPI()
    app.include_router(unified_api.router)
    client = TestClient(app)
    return client, runtime, observation, calls


RESERVE_ROUTE = "/api/system/models/resource-reserve"
LOCAL_MODEL = "fixture:latest"


def _reserve_payload(preview):
    return {
        "model": LOCAL_MODEL,
        "expected_revision": preview["revision"],
        "expected_num_ctx": preview["num_ctx"],
        "expected_digest": preview["digest"],
        "enabled": True,
        "memory_reserve_bytes": 512 * 1024**2,
        "disk_reserve_bytes": 512 * 1024**2,
        "kv_headroom_bytes": 256 * 1024**2,
        "overhead_bytes": 256 * 1024**2,
        "weight_budget_bytes": preview["weight_floor_bytes"],
        "wait_seconds": 30,
        "poll_seconds": 2,
    }


def test_resource_reserve_requires_a_device_before_observation(monkeypatch, tmp_path):
    client, runtime, _, observation_calls = _reserve_client(monkeypatch, tmp_path)
    assert client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).status_code == 401
    assert client.put(RESERVE_ROUTE, json={"model": LOCAL_MODEL}).status_code == 401
    assert observation_calls == []
    assert not runtime.exists()


def test_resource_reserve_create_and_tuning_invalidate_stale_preview(monkeypatch, tmp_path):
    from hub._services.chat import local_resource_reserve

    client, runtime, _, _ = _reserve_client(monkeypatch, tmp_path)
    monkeypatch.setattr(unified_api, "_require_memory_device", lambda _: 1)

    preview = client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).json()
    assert preview["revision"] is None
    assert preview["weight_budget_bytes"] is None
    assert preview["num_ctx"] == 4608
    assert preview["budget_num_ctx"] is None
    assert not runtime.exists()

    payload = _reserve_payload(preview)
    response = client.put(RESERVE_ROUTE, json=payload)
    assert response.status_code == 200
    first = response.json()
    policy, revision = local_resource_reserve.read_policy()
    assert revision == first["revision"]
    assert policy["models"][LOCAL_MODEL]["digest"] == first["digest"]
    assert policy["models"][LOCAL_MODEL]["num_ctx"] == first["num_ctx"]
    assert first["budget_num_ctx"] == first["num_ctx"]
    assert client.put(RESERVE_ROUTE, json=payload).status_code == 409

    response = client.put("/api/system/models/tuning", json={"model": LOCAL_MODEL, "num_ctx": 6144})
    assert response.status_code == 200
    assert response.json()["reserve_policy_synced"] is True
    assert client.put(RESERVE_ROUTE, json=_reserve_payload(first)).status_code == 409
    second = client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).json()
    assert second["revision"] != first["revision"]
    assert second["num_ctx"] == 4608
    assert second["budget_num_ctx"] == 6144
    assert second["overhead_bytes"] == first["overhead_bytes"]


def test_resource_reserve_rejects_replaced_or_cloud_model_and_underbudget(monkeypatch, tmp_path):
    from hub._services.chat import local_resource_reserve

    client, _, observation, _ = _reserve_client(monkeypatch, tmp_path)
    monkeypatch.setattr(unified_api, "_require_memory_device", lambda _: 1)
    preview = client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).json()
    payload = _reserve_payload(preview)

    assert client.put(RESERVE_ROUTE, json={**payload, "weight_budget_bytes": 1}).status_code == 400
    observation["digest"] = "b" * 64
    assert client.put(RESERVE_ROUTE, json=payload).status_code == 409
    observation["external"] = True
    assert client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).status_code == 400
    assert local_resource_reserve.read_policy() == (None, None)


def test_resource_reserve_only_one_concurrent_first_writer(monkeypatch, tmp_path):
    client, _, _, _ = _reserve_client(monkeypatch, tmp_path)
    monkeypatch.setattr(unified_api, "_require_memory_device", lambda _: 1)
    preview = client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).json()
    payload = _reserve_payload(preview)

    def save(wait):
        return client.put(RESERVE_ROUTE, json={**payload, "wait_seconds": wait})

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(save, (17, 29)))

    assert sorted(response.status_code for response in replies) == [200, 409]
    saved = next(response.json() for response in replies if response.status_code == 200)
    assert saved == client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).json()


def test_resource_reserve_refuses_unbound_managed_runtime(monkeypatch, tmp_path):
    client, runtime, _, _ = _reserve_client(monkeypatch, tmp_path)
    monkeypatch.setattr(unified_api, "_require_memory_device", lambda _: 1)
    preview = client.get(RESERVE_ROUTE, params={"model": LOCAL_MODEL}).json()
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(tmp_path / "unbound"))

    assert client.put(RESERVE_ROUTE, json=_reserve_payload(preview)).status_code == 503
    assert not runtime.exists()


def test_tuning_rolls_back_policy_on_config_write_failure(monkeypatch, tmp_path):
    from hub._services.chat import local_resource_reserve

    client, _, _ = _make_client(monkeypatch, tmp_path)
    original_write = local_resource_reserve.write_atomic
    original_reserve = local_resource_reserve.policy_path().read_bytes()

    def deny_config(path, payload):
        if path.name == "ollama_config.json":
            raise PermissionError("test denial")
        original_write(path, payload)

    monkeypatch.setattr(local_resource_reserve, "write_atomic", deny_config)
    response = client.put("/api/system/models/tuning", json={"model": "inkling-2-mini:latest", "num_ctx": 6144})
    assert response.status_code == 503
    assert local_resource_reserve.policy_path().read_bytes() == original_reserve


def test_tuning_leaves_ambiguous_reserve_policy_unchanged(monkeypatch, tmp_path):
    client, config, reserve_path = _make_client(monkeypatch, tmp_path)
    ambiguous = reserve_path.read_bytes().replace(b'"enabled": true', b'"enabled": true, "enabled": false')
    reserve_path.write_bytes(ambiguous)

    response = client.put("/api/system/models/tuning", json={"model": "inkling-2-mini:latest", "num_ctx": 6144})

    assert response.status_code == 503
    assert not config.exists()
    assert reserve_path.read_bytes() == ambiguous
