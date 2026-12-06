import asyncio
import hashlib
import json
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from gui.api import worker_status_adapter as adapter
from hub._services.chat.chat_runtime import ChatRuntime


def decomposition_receipt(state="pending"):
    return {"kind": "worker-decompose", "worker_id": "worker-1", "generation": "a" * 32,
            "request_id": "b" * 32, "task_id": 42, "task_version": "c" * 64,
            "state": state, "requested_at": "now", "confirmed_at": "later" if state == "confirmed" else None,
            "created_ids": [43], "parent_closed": True, "backend": "isolated", "model": "test-model"}


@pytest.mark.parametrize("base_url", [
    "http://localhost:8000/v1",
    "http://127.0.0.1:8000/v1",
    "http://127.0.0.2:8000/v1",
    "http://[::1]:8000/v1",
])
def test_resolved_execution_classifies_openai_compatible_loopback_as_local(monkeypatch, base_url):
    import hub._services.chat.chat_runtime as runtime_module

    monkeypatch.setattr(runtime_module.platform, "node", lambda: "mac-studio")
    session = SimpleNamespace()
    backend = SimpleNamespace(backend_id="openai", base_url=base_url)

    ChatRuntime._record_resolved_execution(session, backend, "qwen3.5:27b", "chat-123")

    assert session.resolved_execution_target == "openai:qwen3.5:27b"
    assert session.resolved_execution_host == "mac-studio"
    assert session.resolved_execution_locality == "local"
    assert session.resolved_execution_session_hash == hashlib.sha256(b"chat-123").hexdigest()
    datetime.fromisoformat(session.resolved_execution_observed_at.replace("Z", "+00:00"))


def test_resolved_execution_keeps_cloud_model_external_even_on_loopback():
    session = SimpleNamespace()
    backend = SimpleNamespace(backend_id="openai", base_url="http://localhost:8000/v1")

    ChatRuntime._record_resolved_execution(session, backend, "qwen3.5:27b:cloud", "chat-123")

    assert session.resolved_execution_locality == "external"
    assert session.resolved_execution_host == "openai-cloud"


def test_resolved_execution_projection_requires_exact_live_task_correlation():
    raw = {
        "runtime_verified": True,
        "running": True,
        "resolved_execution_target": "openai:qwen3.5:27b",
        "resolved_execution_host": "mac-studio",
        "resolved_execution_locality": "local",
        "resolved_execution_evidence": {
            "schema": "bach.resolved-execution.v1",
            "state": "active",
            "session_hash": "a" * 64,
            "observed_at": "2026-10-19T05:00:00+00:00",
            "generation": "b" * 32,
            "task_id": 42,
        },
    }
    active = {"state": "running", "generation": "b" * 32, "active_task_id": 42}

    projected = adapter._project_resolved_execution(raw, active, require_active_execution=True)

    assert projected["resolved_execution_target"] == "openai:qwen3.5:27b"
    assert projected["resolved_execution_evidence"]["generation"] == "b" * 32
    assert projected["resolved_execution_evidence"]["task_id"] == 42
    datetime.fromisoformat(projected["resolved_execution_evidence"]["observed_at"].replace("Z", "+00:00"))
    assert adapter._project_resolved_execution(raw, None, require_active_execution=True) == {}
    assert adapter._project_resolved_execution(raw, active | {"generation": "c" * 32}) == {}
    assert adapter._project_resolved_execution(raw, active | {"active_task_id": 43}) == {}


def test_decomposition_status_projects_binding_and_ack_without_secrets():
    receipt = decomposition_receipt("confirmed") | {"lease_id": "PRIVATE", "api_key": "SECRET"}
    worker = adapter._project_worker({"id": "worker-1", "generation": "a" * 32,
                                      "task_action_binding": {"task_id": 42, "task_version": "c" * 64,
                                                              "lease_id": "PRIVATE"},
                                      "task_action_receipt": receipt})
    assert worker["task_action_binding"] == {"task_id": 42, "task_version": "c" * 64}
    assert worker["task_action_receipt"]["created_ids"] == [43]
    assert "PRIVATE" not in json.dumps(worker)
    assert "SECRET" not in json.dumps(worker)


@pytest.mark.parametrize("mutation", [{"created_ids": []}, {"created_ids": [True]},
                                       {"created_ids": [43, 43]}, {"confirmed_at": None},
                                       {"task_version": "bad"}, {"parent_closed": "true"}])
def test_decomposition_projection_requires_actual_complete_ack(mutation):
    worker = adapter._project_worker({"id": "worker-1", "task_action_receipt":
                                      decomposition_receipt("confirmed") | mutation})
    assert "task_action_receipt" not in worker


def test_decomposition_request_checks_current_binding_and_exact_ack_readback(monkeypatch):
    receipt = decomposition_receipt()
    current = {"workers": [{"id": "worker-1", "status": "running", "generation": "a" * 32,
                            "task_action_binding": {"task_id": 42, "task_version": "c" * 64},
                            "task_action_receipt": receipt}]}
    monkeypatch.setattr(adapter, "read_worker_status", lambda **kw: current)
    calls = []
    monkeypatch.setattr(adapter, "_request_control_api",
                        lambda *args, **kw: calls.append((args, kw)) or {"ok": True, "receipt": receipt})
    result = adapter.request_worker_decomposition("worker-1", "a" * 32, 42, "c" * 64,
                                                   device_token="device-token")
    assert result["receipt"]["state"] == "pending"
    assert result["runtime_readback"] == "available"
    assert calls[0][0] == ("POST", "workers/decompose")
    assert calls[0][1]["body"] == {"id": "worker-1", "generation": "a" * 32,
                                     "task_id": 42, "task_version": "c" * 64}
    with pytest.raises(adapter.WorkerActionRejected):
        adapter.request_worker_decomposition("worker-1", "a" * 32, 42, "d" * 64, device_token="token")
    assert len(calls) == 1
    receipt["task_id"] = 99
    with pytest.raises(adapter.WorkerActionRejected):
        adapter.request_worker_decomposition("worker-1", "a" * 32, 42, "c" * 64, device_token="token")


@pytest.mark.parametrize("authenticated", [True, False])
def test_gui_decomposition_route_requires_device_and_bound_request(monkeypatch, authenticated):
    from fastapi import HTTPException
    from gui.api import unified_api
    def authorize(request):
        if not authenticated: raise HTTPException(401, "Geräteanmeldung erforderlich")
        return "device-token"
    monkeypatch.setattr(unified_api, "_require_memory_device_token", authorize)
    calls = []
    monkeypatch.setattr(adapter, "request_worker_decomposition",
                        lambda *args, **kw: calls.append((args, kw)) or {"ok": True})
    class Request:
        async def json(self): return {"generation": "a" * 32, "task_id": 42, "task_version": "c" * 64}
    if authenticated:
        assert asyncio.run(unified_api.decompose_system_worker("worker-1", Request()))["ok"]
        assert calls == [(("worker-1", "a" * 32, 42, "c" * 64), {"device_token": "device-token"})]
    else:
        with pytest.raises(HTTPException) as error:
            asyncio.run(unified_api.decompose_system_worker("worker-1", Request()))
        assert error.value.status_code == 401
        assert not calls


def test_handoff_projection_discards_secrets_and_keeps_receipt():
    receipt = {"kind": "worker-handoff", "worker_id": "worker-1", "generation": "a" * 32,
               "request_id": "b" * 32, "state": "pending", "requested_at": "now",
               "confirmed_at": None, "api_key": "secret"}
    worker = adapter._project_worker({"id": "worker-1", "generation": "a" * 32,
                                      "handoff_receipt": receipt})
    assert worker["generation"] == "a" * 32
    assert worker["handoff_receipt"]["state"] == "pending"
    assert "api_key" not in worker["handoff_receipt"]


@pytest.mark.parametrize("generation,state", [("old", "running"), ("a" * 32, "idle")])
def test_handoff_rejects_stale_or_inactive_worker(monkeypatch, generation, state):
    monkeypatch.setattr(adapter, "read_worker_status", lambda **kw: {"workers": [
        {"id": "worker-1", "status": state, "generation": "a" * 32}]} )
    with pytest.raises(adapter.WorkerActionRejected):
        adapter.request_worker_handoff("worker-1", generation, device_token="token")


def test_handoff_requires_bound_ack_and_reads_receipt_back(monkeypatch):
    receipt = {"kind": "worker-handoff", "worker_id": "worker-1", "generation": "a" * 32,
               "request_id": "b" * 32, "state": "pending", "requested_at": "now", "confirmed_at": None}
    snapshot = {"workers": [{"id": "worker-1", "status": "running", "generation": "a" * 32,
                              "handoff_receipt": receipt}]}
    monkeypatch.setattr(adapter, "read_worker_status", lambda **kw: snapshot)
    calls = []
    def request(method, endpoint, **kwargs):
        calls.append((method, endpoint, kwargs))
        return {"ok": True, "receipt": receipt}
    monkeypatch.setattr(adapter, "_request_control_api", request)
    result = adapter.request_worker_handoff("worker-1", "a" * 32, device_token="token")
    assert result["receipt"]["state"] == "pending"
    assert result["runtime_readback"] == "available"
    assert calls[0][0:2] == ("POST", "workers/handoff")
    receipt["worker_id"] = "foreign-worker"
    with pytest.raises(adapter.WorkerActionRejected):
        adapter.request_worker_handoff("worker-1", "a" * 32, device_token="token")


@pytest.mark.parametrize("authenticated", [False, True])
def test_gui_handoff_route_requires_device_and_forwards_generation(monkeypatch, authenticated):
    from fastapi import HTTPException
    from gui.api import unified_api

    def authorize(request):
        if not authenticated:
            raise HTTPException(401, "Geräteanmeldung erforderlich")
        return "device-token"

    monkeypatch.setattr(unified_api, "_require_memory_device_token", authorize)
    calls = []
    monkeypatch.setattr(adapter, "request_worker_handoff",
                        lambda worker_id, generation, **kw: calls.append((worker_id, generation, kw)) or {"ok": True})
    class Request:
        async def json(self):
            return {"generation": "a" * 32}

    if authenticated:
        assert asyncio.run(unified_api.handoff_system_worker("worker-1", Request()))["ok"] is True
        assert calls == [("worker-1", "a" * 32, {"device_token": "device-token"})]
    else:
        with pytest.raises(HTTPException) as error:
            asyncio.run(unified_api.handoff_system_worker("worker-1", Request()))
        assert error.value.status_code == 401
        assert calls == []


def test_worker_edit_requires_ack_and_exact_configuration_readback(monkeypatch):
    snapshot = {"id": "worker-1", "configuration_version": "a" * 64,
                "configuration": {"name": "Edited", "model": "test", "max_tool_rounds": 0}}
    monkeypatch.setattr(adapter, "read_worker_status", lambda **kw: {"workers": [{"id": "worker-1", "status": "idle"}]})
    monkeypatch.setattr(adapter, "_request_control_api", lambda *args, **kw: {"ok": True, **snapshot})
    result = adapter.update_worker_configuration("worker-1", "b" * 64, {"name": "Edited", "max_tool_rounds": 0}, device_token="token")
    assert result["configuration"]["name"] == "Edited"
    snapshot["configuration"]["name"] = "Foreign update"
    with pytest.raises(adapter.WorkerActionRejected):
        adapter.update_worker_configuration("worker-1", "b" * 64, {"name": "Edited"}, device_token="token")


@pytest.mark.parametrize("model", ["openrouter/free", "unknown:free"])
def test_gui_worker_edit_validates_model_and_zero_rounds(monkeypatch, model):
    from fastapi import HTTPException
    from gui.api import unified_api
    monkeypatch.setattr(unified_api, "_require_memory_device_token", lambda request: "device-token")
    monkeypatch.setattr(adapter, "worker_model_catalog", lambda backend, **kw: {"models": ["openrouter/free"]})
    calls = []
    monkeypatch.setattr(adapter, "update_worker_configuration", lambda worker_id, version, changes, **kw:
                        calls.append(changes) or {"ok": True, "id": worker_id, "configuration": changes})
    payload = {"configuration_version": "a" * 64, "configuration": {
        "name": "Edited", "backend": "openrouter", "model": model,
        "sub_mode": "expert_role", "role_id": "entwickler", "max_tool_rounds": 0,
        "pause_basis": "tasks", "pause_after": 3,
    }}
    if model == "openrouter/free":
        result = asyncio.run(unified_api.update_system_worker_configuration("worker-1", None, payload))
        assert result["configuration"]["max_tool_rounds"] == 0
        assert result["configuration"]["role_id"] == "entwickler"
        assert "type" not in calls[0]
        assert "ttl_seconds" not in calls[0]
    else:
        with pytest.raises(HTTPException) as error:
            asyncio.run(unified_api.update_system_worker_configuration("worker-1", None, payload))
        assert error.value.status_code == 400
        assert calls == []


def test_worker_edit_without_device_never_reaches_controller(monkeypatch):
    from fastapi import HTTPException
    from gui.api import unified_api
    def deny(request):
        raise HTTPException(401, "Geräteanmeldung erforderlich")
    monkeypatch.setattr(unified_api, "_require_memory_device_token", deny)
    monkeypatch.setattr(adapter, "update_worker_configuration", lambda *args, **kw: pytest.fail("No write"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(unified_api.update_system_worker_configuration("worker-1", None, {}))
    assert error.value.status_code == 401


def test_configuration_projection_rejects_nested_secrets():
    with pytest.raises(adapter.WorkerStatusUnavailable):
        adapter._project_configuration({"ok": True, "id": "worker-1", "configuration_version": "a" * 64,
                                        "configuration": {"model": {"api_key": "secret"}}}, "worker-1")


def test_configuration_projection_exposes_only_confirmed_persistent_opt_in_boolean():
    base = {"ok": True, "id": "worker-1", "configuration_version": "a" * 64,
            "configuration": {"model": "synthetic-local"}}
    assert adapter._project_configuration(base | {"persistent_opt_in": True}, "worker-1")["persistent_opt_in"] is True
    assert adapter._project_configuration(base | {"persistent_opt_in": False}, "worker-1")["persistent_opt_in"] is False
    assert "persistent_opt_in" not in adapter._project_configuration(base, "worker-1")
    with pytest.raises(adapter.WorkerStatusUnavailable):
        adapter._project_configuration(base | {"persistent_opt_in": "false"}, "worker-1")


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.content = json.dumps(payload).encode("utf-8")

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self, calls, responses):
        self.calls = calls
        self.responses = responses

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get(self, url, *, headers=None, **kwargs):
        endpoint = urlsplit(url).path.rsplit("/api/", 1)[-1]
        self.calls.append(("GET", endpoint, headers, kwargs))
        queue = self.responses.get(("GET", endpoint), [])
        if isinstance(queue, list):
            result = queue.pop(0)
        else:
            result = queue
        return result

    def request(self, method, url, *, params=None, json=None, headers=None, **kwargs):
        endpoint = urlsplit(url).path.rsplit("/api/", 1)[-1]
        self.calls.append((method, endpoint, headers, {"params": params, "json": json, **kwargs}))
        queue = self.responses.get((method, endpoint), [])
        if isinstance(queue, list):
            result = queue.pop(0)
        else:
            result = queue
        return result


def _install_fake_control(monkeypatch, responses):
    calls = []
    monkeypatch.setattr(
        adapter,
        "_control_context",
        lambda device_token: (
            "http://127.0.0.1:18081/api",
            {"Authorization": f"Bearer {device_token}", "Accept": "application/json"},
            lambda payload: isinstance(payload, dict)
            and payload.get("service") == "bach-chat-control"
            and isinstance(payload.get("telegram_verified"), bool),
        ),
    )
    monkeypatch.setattr(
        adapter.httpx,
        "Client",
        lambda **_kwargs: FakeClient(calls, responses),
    )
    responses.setdefault(("GET", "status"), FakeResponse({
        "service": "bach-chat-control", "telegram_verified": False,
    }))
    return calls


def test_control_context_forwards_device_token_only_to_loopback(monkeypatch):
    from gui import server as gui_server

    monkeypatch.setattr(
        gui_server, "_chat_control_base_url", lambda: "http://127.0.0.1:18081/api",
    )
    monkeypatch.setattr(
        gui_server,
        "_chat_control_payload_ready",
        lambda payload: isinstance(payload, dict),
    )

    base, headers, _ready_check = adapter._control_context("device-token-test")

    assert base == "http://127.0.0.1:18081/api"
    assert headers == {
        "Authorization": "Bearer device-token-test",
        "Accept": "application/json",
    }


def test_control_context_rejects_non_loopback_target(monkeypatch):
    from gui import server as gui_server

    monkeypatch.setattr(
        gui_server, "_chat_control_base_url", lambda: "http://192.0.2.1:18081/api",
    )
    monkeypatch.setattr(
        gui_server, "_chat_control_payload_ready", lambda _payload: True,
    )

    with pytest.raises(adapter.WorkerStatusUnavailable, match="Loopback"):
        adapter._control_context("device-token-test")


def test_reads_live_worker_api_with_device_auth_and_projects_safe_fields(monkeypatch):
    calls = _install_fake_control(monkeypatch, {
        ("GET", "workers"): [FakeResponse({
            "ok": True,
            "workers": [{
                "id": "worker-abc123",
                "name": "Buddha Hintergrundworker",
                "backend": "ollama-cloud",
                "model": "kimi-k2.7-code:cloud",
                "status": "running",
                "auto_paused": True,
                "sub_mode": "hintergrund_worker",
                "task_id": 1697,
                "max_tool_rounds": 25,
                "current_activity": "Task läuft",
                "system_prompt": "DON'T EXPOSE",
                "task_prompt": "DON'T EXPOSE",
                "history": [{"content": "DON'T EXPOSE"}],
                "api_key": "DON'T EXPOSE",
            }],
        })],
    })

    result = adapter.read_worker_status(device_token="device-token-test", timeout=2.5)

    assert result["schema"] == "bach.workers.status.v1"
    assert result["source"] == "authenticated_local_control_api"
    assert result["count"] == 1
    assert result["workers"] == [{
        "id": "worker-abc123",
        "name": "Buddha Hintergrundworker",
        "backend": "ollama-cloud",
        "model": "kimi-k2.7-code:cloud",
        "status": "running",
        "auto_paused": True,
        "sub_mode": "hintergrund_worker",
        "current_activity": "Task läuft",
        "max_tool_rounds": 25,
        "task_id": 1697,
    }]
    assert [(method, endpoint) for method, endpoint, *_ in calls] == [
        ("GET", "status"), ("GET", "workers"),
    ]
    assert all(call[2]["Authorization"] == "Bearer device-token-test" for call in calls)
    assert "DON'T EXPOSE" not in json.dumps(result)


def test_missing_internal_control_authorization_fails_closed(monkeypatch):
    def no_control_auth(_device_token):
        raise adapter.WorkerStatusUnavailable("missing")

    monkeypatch.setattr(adapter, "_control_context", no_control_auth)
    with pytest.raises(adapter.WorkerStatusUnavailable):
        adapter.read_worker_status(device_token="device-token-test")


def test_worker_create_returns_idle_profile_without_prompt_or_secret(monkeypatch):
    calls = _install_fake_control(monkeypatch, {
        ("GET", "auth/check"): FakeResponse({"authenticated": True}),
        ("POST", "workers"): FakeResponse({
            "ok": True,
            "worker": {
                "id": "worker-created1", "name": "Cloud Worker", "status": "idle",
                "backend": "ollama-cloud", "model": "kimi-k3:cloud",
                "system_prompt": "PRIVATE PROMPT", "api_key": "PRIVATE KEY",
            },
        }),
    })

    result = adapter.worker_action("create", {
        "name": "Cloud Worker", "backend": "ollama-cloud", "model": "kimi-k3:cloud",
    }, device_token="device-token-test")

    assert result["ok"] is True
    assert result["worker"]["status"] == "idle"
    assert "PRIVATE" not in json.dumps(result)
    assert [(method, endpoint) for method, endpoint, *_ in calls] == [
        ("GET", "status"), ("GET", "auth/check"), ("POST", "workers"),
    ]


def test_cloud_worker_start_requires_readiness_and_explicit_authenticated_post(monkeypatch):
    idle = {"ok": True, "workers": [{"id": "worker-cloud1", "status": "idle"}]}
    running = {"ok": True, "workers": [{"id": "worker-cloud1", "status": "running"}]}
    calls = _install_fake_control(monkeypatch, {
        ("GET", "workers"): [FakeResponse(idle), FakeResponse(running)],
        ("GET", "readiness"): FakeResponse({"available": True, "model": "kimi-k3:cloud"}),
        ("GET", "auth/check"): FakeResponse({"authenticated": True}),
        ("POST", "workers/run"): FakeResponse({"ok": True, "message": "started"}),
    })

    result = adapter.start_worker("worker-cloud1", device_token="device-token-test")

    assert result["start_acknowledged"] is True
    assert result["runtime_state"] == "running"
    run_index = next(i for i, item in enumerate(calls) if item[:2] == ("POST", "workers/run"))
    readiness_index = next(i for i, item in enumerate(calls) if item[:2] == ("GET", "readiness"))
    assert readiness_index < run_index
    assert calls[run_index][3]["json"] == {"id": "worker-cloud1"}


def test_worker_start_passes_saved_task_prompt_only_to_control_api(monkeypatch):
    monkeypatch.setattr(
        adapter,
        "_configured_task_prompt",
        lambda _worker_id: "Bearbeite den gespeicherten Auftrag vollständig.",
    )
    calls = _install_fake_control(monkeypatch, {
        ("GET", "workers"): [
            FakeResponse({"ok": True, "workers": [{"id": "worker-cloud1", "status": "idle"}]}),
            FakeResponse({"ok": True, "workers": [{"id": "worker-cloud1", "status": "running"}]}),
        ],
        ("GET", "readiness"): FakeResponse({"available": True, "model": "kimi-k3:cloud"}),
        ("GET", "auth/check"): FakeResponse({"authenticated": True}),
        ("POST", "workers/run"): FakeResponse({"ok": True, "message": "started"}),
    })

    result = adapter.start_worker("worker-cloud1", device_token="device-token-test")

    run_call = next(item for item in calls if item[:2] == ("POST", "workers/run"))
    assert run_call[3]["json"] == {
        "id": "worker-cloud1",
        "prompt": "Bearbeite den gespeicherten Auftrag vollständig.",
    }
    assert "Bearbeite den gespeicherten Auftrag" not in json.dumps(result)


@pytest.mark.parametrize(("reason_code", "message"), [
    (None, "Gewähltes Modell ist derzeit nicht bereit"),
    ("private-provider-reason", "Gewähltes Modell ist derzeit nicht bereit"),
    ({"malformed": True}, "Gewähltes Modell ist derzeit nicht bereit"),
    ("local_reserve_waiting_memory_reserve", "Für den Worker ist derzeit zu wenig Arbeitsspeicher frei."),
    ("local_reserve_missing_model_budget", "Für das Modell des Workers fehlt ein bestätigtes Ressourcenbudget."),
])
def test_worker_is_not_started_when_model_is_not_ready(monkeypatch, reason_code, message):
    calls = _install_fake_control(monkeypatch, {
        ("GET", "workers"): [FakeResponse({
            "ok": True, "workers": [{"id": "worker-cloud1", "status": "idle"}],
        })],
        ("GET", "readiness"): FakeResponse({
            "available": False, "reason_code": reason_code, "status": "Private provider response",
        }),
    })

    with pytest.raises(adapter.WorkerActionRejected) as exc:
        adapter.start_worker("worker-cloud1", device_token="device-token-test")
    assert str(exc.value) == message
    assert exc.value.status_code == 503
    assert all(endpoint != "workers/run" for _method, endpoint, *_ in calls)


def test_invalid_worker_snapshot_is_not_reported_as_empty(monkeypatch):
    _install_fake_control(monkeypatch, {
        ("GET", "workers"): [FakeResponse({"ok": True, "workers": [{}]})],
    })
    with pytest.raises(adapter.WorkerStatusUnavailable):
        adapter.read_worker_status(device_token="device-token-test")


def test_projects_observed_tool_round_from_live_running_activity():
    worker = adapter._project_worker({
        "id": "worker-rounds",
        "status": "running",
        "current_activity": "Tool [7]: task_manage",
        "max_tool_rounds": 9,
    })

    assert worker["tool_round"] == 7
    assert worker["max_tool_rounds"] == 9


@pytest.mark.parametrize("status", ["idle", "paused", "completed"])
def test_does_not_report_stale_or_non_running_tool_round(status):
    worker = adapter._project_worker({
        "id": "worker-rounds",
        "status": status,
        "current_activity": "Tool [7]: task_manage",
        "max_tool_rounds": 9,
    })

    assert "tool_round" not in worker


def test_does_not_infer_tool_round_from_unstructured_activity():
    worker = adapter._project_worker({
        "id": "worker-rounds",
        "status": "running",
        "current_activity": "Warte auf Ergebnis aus Tool [7]: task_manage",
        "max_tool_rounds": 9,
    })

    assert "tool_round" not in worker


def test_worker_catalog_is_provider_scoped_and_does_not_forward_secrets(monkeypatch):
    calls = _install_fake_control(monkeypatch, {
        ("GET", "models"): [FakeResponse({
            "provider": "ollama-cloud",
            "models": ["kimi-k3:cloud", "glm-5.3:cloud"],
            "credential_configured": True,
        })],
    })

    result = adapter.worker_model_catalog("ollama-cloud", device_token="device-token-test")

    assert result["models"] == ["kimi-k3:cloud", "glm-5.3:cloud"]
    model_call = next(item for item in calls if item[:2] == ("GET", "models"))
    assert model_call[3]["params"] == {"provider": "ollama-cloud"}
    assert "server-only-control-token" not in json.dumps(result)


def test_invalid_control_provider_is_rejected():
    with pytest.raises(adapter.WorkerActionRejected, match="Provider"):
        adapter.worker_model_catalog("arbitrary-provider")


@pytest.mark.parametrize(("provider", "error_code", "expected"), [
    ("ollama", "provider_unavailable", "Ollama ist derzeit nicht erreichbar."),
    ("ollama-cloud", "provider_unavailable", "Ollama ist derzeit nicht erreichbar."),
    ("ollama", "invalid_provider_response", "Ollama hat keine gültige Modellliste geliefert."),
    ("ollama", ["unexpected"], "Control-API hat die Workeraktion nicht bestätigt"),
])
def test_ollama_catalog_error_projects_only_allowlisted_detail(monkeypatch, provider, error_code, expected):
    _install_fake_control(monkeypatch, {
        ("GET", "models"): FakeResponse({
            "error_code": error_code,
            "error": "PRIVATE upstream URL and credential detail",
        }, status_code=503),
    })

    with pytest.raises(adapter.WorkerActionRejected) as error:
        adapter.worker_model_catalog(provider, device_token="device-token-test")

    assert error.value.status_code == 503
    assert str(error.value) == expected
    assert "PRIVATE" not in str(error.value)


def test_gui_worker_model_route_preserves_safe_ollama_503_detail(monkeypatch):
    from fastapi import HTTPException
    from gui.api import unified_api

    monkeypatch.setattr(unified_api, "_require_memory_device_token", lambda _request: "device-token-test")

    def offline(*_args, **_kwargs):
        raise adapter.WorkerActionRejected("Ollama ist derzeit nicht erreichbar.", 503)

    monkeypatch.setattr(adapter, "worker_model_catalog", offline)

    with pytest.raises(HTTPException) as error:
        asyncio.run(unified_api.get_worker_models(None, backend="ollama"))

    assert error.value.status_code == 503
    assert error.value.detail == "Ollama ist derzeit nicht erreichbar."


def test_worker_creation_options_reflect_registered_bach_modes_and_roles():
    options = adapter.worker_creation_options()

    assert {item["id"] for item in options["sub_modes"]} == {
        "hintergrund_worker", "task_worker", "boss_routing", "expert_role",
    }
    roles = {item["id"]: item["label"] for item in options["expert_roles"]}
    assert roles["task-divider"] == "Task-Divider · Aufgabenzerlegung"
    assert roles["ticket-master"] == "Ticket-Master · Triage"
    assert "hintergrund_worker" not in roles
    assert all(set(item) == {"id", "label"} for item in options["expert_roles"])


def test_background_worker_blueprint_defaults_to_continuous_explicit_start(monkeypatch):
    from hub._services.chat import slots_config

    monkeypatch.setattr(slots_config, "core_system_agents_snapshot", lambda: {
        "agents": [{
            "id": "buddha_always_on", "max_tool_rounds": 25, "mode": "full",
            "think": True, "pause_after": 5, "pause_minutes": 1, "pause_basis": "tasks",
        }],
    })

    blueprint = adapter.background_worker_blueprint()

    assert blueprint["defaults"]["type"] == "continuous"
    assert blueprint["defaults"]["ttl_minutes"] == 0
    assert blueprint["creation_state"] == "idle"
    assert blueprint["requires_explicit_start"] is True
    assert blueprint["defaults"]["pause_basis"] == "tasks"


def test_system_worker_creation_persists_selected_mode_and_task(monkeypatch):
    from gui.api import unified_api

    captured = {}
    monkeypatch.setattr(unified_api, "_require_memory_device_token", lambda _request: "device-token-test")
    monkeypatch.setattr(adapter, "worker_model_catalog", lambda _backend, **_kwargs: {
        "models": ["kimi-k3:cloud"],
    })

    def create_worker(action, config, *, device_token):
        captured.update(action=action, config=config)
        captured["device_token"] = device_token
        return {
            "ok": True,
            "worker": {
                "id": "worker-created1",
                "name": config["name"],
                "status": "idle",
                "sub_mode": config["sub_mode"],
                "role_id": config["role_id"],
                "task_id": config["task_id"],
            },
        }

    monkeypatch.setattr(adapter, "worker_action", create_worker)
    result = asyncio.run(unified_api.create_system_worker(None, {
        "name": "Aufgabenzerleger",
        "backend": "ollama-cloud",
        "model": "kimi-k3:cloud",
        "sub_mode": "expert_role",
        "role_id": "task-divider",
        "task_id": 42,
        "max_tool_rounds": 12,
        "mode": "full",
        "think": True,
        "pause_after": 5,
        "pause_minutes": 1,
        "pause_basis": "tasks",
        "type": "once",
        "ttl_minutes": 0,
        "task_prompt": "",
        "include_system_prompt": True,
        "allow_tools": True,
    }))

    assert captured["action"] == "create"
    assert captured["device_token"] == "device-token-test"
    assert captured["config"]["sub_mode"] == "expert_role"
    assert captured["config"]["role_id"] == "task-divider"
    assert captured["config"]["task_id"] == 42
    assert captured["config"]["max_tool_rounds"] == 12
    assert captured["config"]["pause_basis"] == "tasks"
    assert result["worker"]["status"] == "idle"


def test_system_worker_creation_rejects_unregistered_expert_before_catalog(monkeypatch):
    from fastapi import HTTPException
    from gui.api import unified_api

    monkeypatch.setattr(
        unified_api,
        "_require_memory_device_token",
        lambda _request: "device-token-test",
    )
    monkeypatch.setattr(adapter, "worker_model_catalog", lambda _backend: pytest.fail("catalog must not load"))

    with pytest.raises(HTTPException) as error:
        asyncio.run(unified_api.create_system_worker(None, {
            "name": "Unknown expert",
            "backend": "ollama-cloud",
            "model": "kimi-k3:cloud",
            "sub_mode": "expert_role",
            "role_id": "arbitrary-prompt",
        }))
    assert error.value.status_code == 400


def test_continuous_worker_can_run_without_a_time_limit(monkeypatch):
    from gui.api import unified_api

    captured = {}
    monkeypatch.setattr(unified_api, "_require_memory_device_token", lambda _request: "device-token-test")
    monkeypatch.setattr(adapter, "worker_model_catalog", lambda _backend, **_kwargs: {
        "models": ["kimi-k3:cloud"],
    })

    def create_worker(action, config, *, device_token):
        captured.update(action=action, config=config, device_token=device_token)
        return {"ok": True, "worker": {"id": "worker-always1", "name": config["name"], "status": "idle"}}

    monkeypatch.setattr(adapter, "worker_action", create_worker)
    result = asyncio.run(unified_api.create_system_worker(None, {
        "name": "Always-On Hintergrundworker",
        "backend": "ollama-cloud",
        "model": "kimi-k3:cloud",
        "sub_mode": "hintergrund_worker",
        "type": "continuous",
        "ttl_minutes": 0,
        "pause_after": 5,
        "pause_minutes": 1,
    }))

    assert captured["config"]["type"] == "continuous"
    assert "ttl_seconds" not in captured["config"]
    assert captured["config"]["pause_after"] == 5
    assert captured["config"]["pause_basis"] == "runs"
    assert result["worker"]["status"] == "idle"
