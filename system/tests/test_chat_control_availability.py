# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Control-API contract for fail-closed chat backend availability."""

import asyncio
import importlib
import json
import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

SYSTEM_ROOT = Path(__file__).parent.parent
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from hub._services.llm.model_backend import CLIBackend, OllamaBackend  # noqa: E402


@pytest.fixture
def control_module(monkeypatch, tmp_path):
    class _Injector:
        def set_mode(self, _mode):
            pass

    fake_bach_api = types.ModuleType("bach_api")
    fake_bach_api.memory = None
    fake_bach_api.injector = _Injector()
    fake_bach_api.get_app = lambda: None

    fake_telegram = types.ModuleType("telegram")
    fake_telegram.Update = type("Update", (), {})
    fake_telegram_ext = types.ModuleType("telegram.ext")
    fake_telegram_ext.Application = type("Application", (), {})
    fake_telegram_ext.CommandHandler = type("CommandHandler", (), {})
    fake_telegram_ext.MessageHandler = type("MessageHandler", (), {})
    fake_telegram_ext.filters = types.SimpleNamespace()
    fake_telegram_ext.ContextTypes = types.SimpleNamespace(DEFAULT_TYPE=object)

    module_name = "hub._services.chat.telegram_chat"
    previous_module = sys.modules.pop(module_name, None)
    monkeypatch.setitem(sys.modules, "bach_api", fake_bach_api)
    monkeypatch.setitem(sys.modules, "telegram", fake_telegram)
    monkeypatch.setitem(sys.modules, "telegram.ext", fake_telegram_ext)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_OWNER_ID", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    token = "test-control-token"
    monkeypatch.setenv("BACH_CONTROL_API_TOKEN", token)
    original_post = httpx.post

    def _authorized_post(*args, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        if "Authorization" not in headers:
            headers["Authorization"] = f"Bearer {token}"
        return original_post(*args, headers=headers, **kwargs)

    monkeypatch.setattr(httpx, "post", _authorized_post)

    module = importlib.import_module(module_name)
    try:
        yield module
    finally:
        sys.modules.pop(module_name, None)
        if previous_module is not None:
            sys.modules[module_name] = previous_module


def test_clear_api_returns_error_status_when_durable_clear_fails(control_module, monkeypatch):
    def fail_clear(*_args, **_kwargs):
        raise RuntimeError("Chat-Persistenz konnte nicht gelöscht werden")

    monkeypatch.setattr(control_module.runtime, "clear_session", fail_clear)
    handler = control_module.ControlHandler.__new__(control_module.ControlHandler)
    handler.path = "/api/clear"
    monkeypatch.setattr(handler, "_allow_json_post", lambda: True)
    monkeypatch.setattr(handler, "_read_body", lambda: {"chat_id": "gui-web"})
    replies = []
    monkeypatch.setattr(handler, "_json", lambda body, code=200: replies.append((body, code)))

    handler.do_POST()

    assert replies == [({"ok": False, "chat_id": "gui-web",
                        "error": "Chat-Persistenz konnte nicht gelöscht werden"}, 503)]


def test_telegram_clear_reports_failure_without_success_claim(control_module, monkeypatch):
    def fail_clear(*_args, **_kwargs):
        raise RuntimeError("Chat-Persistenz konnte nicht gelöscht werden")

    monkeypatch.setattr(control_module.runtime, "clear_session", fail_clear)
    reply = AsyncMock()
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=123),
        message=SimpleNamespace(reply_text=reply),
    )

    asyncio.run(control_module.cmd_clear(update, None))

    reply.assert_awaited_once()
    assert "bleibt erhalten" in reply.await_args.args[0]
    assert "archiviert" not in reply.await_args.args[0]


def test_backend_inventory_marks_selected_unreachable_backend(control_module, monkeypatch):
    backend = OllamaBackend(default_model="qwen3:4b")
    monkeypatch.setattr(
        backend,
        "availability",
        lambda **_kwargs: (False, "nicht erreichbar"),
    )
    control_module.runtime.backend = backend
    control_module.runtime.sessions.clear()

    inventory = control_module._backend_inventory()

    assert inventory["ollama"]["selected"] is True
    assert inventory["ollama"]["available"] is False
    assert inventory["ollama"]["status"] == "nicht erreichbar"


def test_control_api_rejects_chat_before_runtime_when_backend_is_unavailable(
    control_module,
    monkeypatch,
):
    backend = OllamaBackend(default_model="qwen3:4b")
    monkeypatch.setattr(
        backend,
        "availability",
        lambda **_kwargs: (False, "nicht erreichbar"),
    )
    control_module.runtime.backend = backend
    control_module.runtime.sessions.clear()
    control_module.runtime.process = MagicMock()

    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/chat",
            json={"prompt": "Nicht ausführen", "chat_id": "test"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 503
    assert response.json() == {
        "ok": False,
        "error": "Backend nicht verfügbar: nicht erreichbar",
    }
    control_module.runtime.process.assert_not_called()
    assert not thread.is_alive()


def test_control_api_rejects_unavailable_backend_switch_without_state_change(
    control_module,
    monkeypatch,
):
    old_backend = OllamaBackend(default_model="old:latest")
    candidate = OllamaBackend(default_model="new:latest")
    monkeypatch.setattr(
        candidate,
        "availability",
        lambda **_kwargs: (False, "candidate offline"),
    )
    monkeypatch.setattr(control_module, "create_backend", lambda _config: candidate)
    control_module.runtime.backend = old_backend
    control_module.runtime.sessions.clear()
    control_module.runtime.get_session("existing").model = "old:latest"

    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/backend",
            json={"name": "ollama", "model": "new:latest"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert control_module.runtime.backend is old_backend
    assert control_module.runtime.sessions["existing"].model == "old:latest"


def test_telegram_backend_switch_rejects_unavailable_candidate(
    control_module,
    monkeypatch,
):
    old_backend = OllamaBackend(default_model="old:latest")
    candidate = OllamaBackend(default_model="new:latest")
    monkeypatch.setattr(
        candidate,
        "availability",
        lambda **_kwargs: (False, "candidate offline"),
    )
    monkeypatch.setattr(control_module, "create_backend", lambda _config: candidate)
    control_module.runtime.backend = old_backend
    reply_text = AsyncMock()
    update = SimpleNamespace(
        message=SimpleNamespace(reply_text=reply_text),
        effective_chat=SimpleNamespace(id=42),
    )
    context = SimpleNamespace(args=["ollama", "new:latest"])

    asyncio.run(control_module.cmd_backend(update, context))

    assert control_module.runtime.backend is old_backend
    reply_text.assert_awaited_once_with(
        "Backend nicht verfügbar: candidate offline"
    )


def test_control_chat_executes_exact_backend_that_passed_readiness(
    control_module,
    monkeypatch,
):
    checked_backend = OllamaBackend(default_model="checked:latest")
    replacement_backend = OllamaBackend(default_model="replacement:latest")

    def availability(**_kwargs):
        control_module.runtime.backend = replacement_backend
        return True, "bereit"

    monkeypatch.setattr(checked_backend, "availability", availability)
    control_module.runtime.backend = checked_backend
    control_module.runtime.sessions.clear()
    observed = {}

    async def process(prompt, chat_id, *, backend=None, model=""):
        observed.update(
            prompt=prompt,
            chat_id=chat_id,
            backend=backend,
            model=model,
        )
        return "OK"

    control_module.runtime.process = process
    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/chat",
            json={"prompt": "Snapshot nutzen", "chat_id": "race"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 200
    assert response.json() == {"ok": True, "answer": "OK"}
    assert observed["backend"] is checked_backend
    assert observed["model"] == "checked:latest"


def test_control_api_checks_model_for_requested_chat(control_module, monkeypatch):
    backend = OllamaBackend(default_model="standard:latest")
    availability = MagicMock(
        side_effect=lambda *, model, **_kwargs: (
            (False, f"Modell fehlt: {model}")
            if model == "ziel:latest"
            else (True, "bereit")
        )
    )
    monkeypatch.setattr(backend, "availability", availability)
    control_module.runtime.backend = backend
    control_module.runtime.sessions.clear()
    control_module.runtime.get_session("anderer-chat").model = "vorhanden:latest"
    control_module.runtime.get_session("ziel-chat").model = "ziel:latest"
    control_module.runtime.process = MagicMock()

    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/chat",
            json={"prompt": "Zielmodell prüfen", "chat_id": "ziel-chat"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 503
    assert response.json() == {
        "ok": False,
        "error": "Backend nicht verfügbar: Modell fehlt: ziel:latest",
    }
    availability.assert_called_once_with(model="ziel:latest", timeout=1.5)
    control_module.runtime.process.assert_not_called()
    assert not thread.is_alive()


def test_api_key_status_requires_nonempty_readable_configuration(
    control_module,
    monkeypatch,
    tmp_path,
):
    credentials = tmp_path / ".credentials"
    credentials.mkdir()
    key_file = credentials / "openai_api_key"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    key_file.write_text("  \n", encoding="utf-8")
    assert control_module._check_api_key("openai") == "Key fehlt"

    key_file.write_text("konfiguriert\n", encoding="utf-8")
    assert control_module._check_api_key("openai") == "Key vorhanden"

    original_read_text = Path.read_text

    def unreadable(path, *args, **kwargs):
        if path == key_file:
            raise OSError("nicht lesbar")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)
    assert control_module._check_api_key("openai") == "Key fehlt"


def test_backend_inventory_does_not_treat_configuration_as_readiness(
    control_module,
    monkeypatch,
    tmp_path,
):
    selected = OllamaBackend(default_model="qwen3:4b")
    monkeypatch.setattr(
        selected,
        "availability",
        lambda **_kwargs: (True, "bereit"),
    )
    control_module.runtime.backend = selected
    control_module.runtime.sessions.clear()

    fake_cli = tmp_path / "cli.exe"
    fake_cli.write_text("test executable placeholder", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda _name: str(fake_cli))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1),
    )
    monkeypatch.setenv("OPENAI_API_KEY", "configured-openai-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "configured-anthropic-key")
    request = httpx.Request("GET", "https://provider.invalid/v1/models")
    monkeypatch.setattr(
        httpx,
        "get",
        MagicMock(side_effect=httpx.ConnectError("offline", request=request)),
    )

    inventory = control_module._backend_inventory()

    assert inventory["ollama"]["available"] is True
    for name in ("claude", "codex", "claude-api", "openai"):
        assert inventory[name]["available"] is False
        assert "configured" not in inventory[name]["status"].lower()


def test_cli_readiness_gets_enough_time_for_local_auth_startup(
    control_module,
    monkeypatch,
    tmp_path,
):
    cli_path = tmp_path / "claude.exe"
    cli_path.write_text("test executable placeholder", encoding="utf-8")
    backend = CLIBackend(cli_name="claude", cli_path=str(cli_path))
    observed = {}

    def availability(*, model, timeout):
        observed.update(model=model, timeout=timeout)
        return True, "bereit"

    monkeypatch.setattr(backend, "availability", availability)

    assert control_module._checked_backend_availability(backend, "sonnet") == (
        True,
        "bereit",
    )
    assert observed["model"] == "sonnet"
    assert observed["timeout"] >= 4.0


def test_backend_inventory_reuses_recent_probe_result(control_module, monkeypatch):
    selected = OllamaBackend(default_model="qwen3:4b")
    calls = 0

    def availability(**_kwargs):
        nonlocal calls
        calls += 1
        return True, "bereit"

    monkeypatch.setattr(selected, "availability", availability)
    monkeypatch.setattr(
        control_module,
        "BACKEND_PRESETS",
        {
            "ollama": {
                "type": "ollama",
                "base_url": "http://localhost:11434",
                "default_model": "qwen3:4b",
                "method": "api",
                "description": "Lokales Ollama",
            }
        },
    )
    control_module.runtime.backend = selected
    control_module.runtime.sessions.clear()
    control_module._invalidate_backend_inventory_cache()

    first = control_module._backend_inventory()
    second = control_module._backend_inventory()

    assert first == second
    assert calls == 1


@pytest.mark.parametrize(
    "answer",
    [
        "Fehler: CLI exit 1",
        "  Fehler: Anmeldung erforderlich  ",
        " \tBackend-Fehler: ReadTimeout\n",
    ],
)
def test_control_chat_response_treats_cli_error_text_as_http_error(
    control_module,
    answer,
):
    payload, status = control_module._control_chat_response(answer)

    assert status == 502
    assert payload == {"ok": False, "answer": answer.strip(), "error": answer.strip()}


@pytest.mark.parametrize(
    "answer",
    [
        "Normale CLI-Ausgabe",
        "  Normale CLI-Ausgabe  ",
        pytest.param(
            "Backend-Fehler: legitime CLI-Ausgabe",
            id="plain-historical-prefix-remains-error",
        ),
    ],
)
def test_control_chat_response_preserves_plain_text_contract(control_module, answer):
    payload, status = control_module._control_chat_response(answer)

    if answer.strip().startswith("Backend-Fehler:"):
        assert status == 502
        assert payload == {"ok": False, "answer": answer.strip(), "error": answer.strip()}
    else:
        assert status == 200
        assert payload == {"ok": True, "answer": answer.strip()}


def test_control_chat_response_honours_explicit_successful_answer_status(control_module):
    answer = control_module.SuccessfulAnswer("Backend-Fehler: legitime CLI-Ausgabe")

    payload, status = control_module._control_chat_response(answer)

    assert status == 200
    assert payload == {"ok": True, "answer": str(answer)}


def test_control_http_successful_answer_with_historical_backend_prefix_is_200(
    control_module,
    monkeypatch,
):
    backend = OllamaBackend(default_model="test")
    monkeypatch.setattr(backend, "availability", lambda **kwargs: (True, "bereit"))
    control_module.runtime.backend = backend
    control_module.runtime.sessions.clear()
    process = AsyncMock(
        return_value=control_module.SuccessfulAnswer(
            "Backend-Fehler: legitime CLI-Ausgabe"
        )
    )
    monkeypatch.setattr(control_module.runtime, "process", process)
    server = control_module.QuietHTTPServer(("127.0.0.1", 0), control_module.ControlHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/chat",
            json={"prompt": "Aufgabe", "chat_id": "successful-prefix"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "answer": "Backend-Fehler: legitime CLI-Ausgabe",
    }
    assert process.call_args.kwargs["backend"] is backend


def test_control_model_list_maps_ollama_transport_failure_to_safe_503(control_module, monkeypatch):
    def offline(*_args, **_kwargs):
        raise httpx.ConnectError("private endpoint and credential detail")

    monkeypatch.setattr(httpx, "get", offline)
    server = control_module.QuietHTTPServer(("127.0.0.1", 0), control_module.ControlHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(timeout=3) as client:
            response = client.get(f"http://127.0.0.1:{server.server_port}/api/models?provider=ollama")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 503
    assert response.json() == {
        "error_code": "provider_unavailable",
        "error": "Ollama ist derzeit nicht erreichbar.",
    }
    assert "private" not in response.text.lower()


def test_control_model_list_keeps_empty_success_and_hides_internal_failure(control_module, monkeypatch):
    class Backend:
        def __init__(self, models=None, error=None):
            self.models = models
            self.error = error

        def list_models(self):
            if self.error:
                raise self.error
            return self.models

    current = Backend(models=[])
    monkeypatch.setattr(control_module, "create_backend", lambda _config: current)
    server = control_module.QuietHTTPServer(("127.0.0.1", 0), control_module.ControlHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(timeout=3) as client:
            success = client.get(f"http://127.0.0.1:{server.server_port}/api/models?provider=ollama")
            current.error = RuntimeError("PRIVATE internal exception")
            failure = client.get(f"http://127.0.0.1:{server.server_port}/api/models?provider=ollama")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert success.status_code == 200
    assert success.json()["models"] == []
    assert failure.status_code == 500
    assert failure.json() == {
        "error_code": "internal_error",
        "error": "Modellliste konnte nicht geladen werden",
    }
    assert "PRIVATE" not in failure.text


@pytest.mark.parametrize("outcome", ["failure", "locked"])
def test_control_http_preserves_failure_and_compute_lock_contract(control_module, monkeypatch, outcome):
    backend = OllamaBackend(default_model="test")
    monkeypatch.setattr(backend, "availability", lambda **kwargs: (True, "bereit"))
    control_module.runtime.backend = backend
    control_module.runtime.sessions.clear()
    if outcome == "locked":
        process = AsyncMock(side_effect=control_module.ComputeLocked("Compute-Lock aktiv"))
    else:
        process = AsyncMock(return_value=control_module.FailedAnswer("Backend-Fehler: ReadTimeout"))
    monkeypatch.setattr(control_module.runtime, "process", process)
    server = control_module.QuietHTTPServer(("127.0.0.1", 0), control_module.ControlHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.post(f"http://127.0.0.1:{server.server_port}/api/chat",
                              json={"prompt": "Aufgabe", "chat_id": "test"}, timeout=3)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    payload = response.json()
    assert payload["ok"] is False
    assert payload["answer"]
    assert response.status_code == (200 if outcome == "locked" else 502)
    assert payload.get("compute_locked", False) is (outcome == "locked")
    assert process.call_args.kwargs["backend"] is backend


def test_compute_lock_uses_selected_ollama_after_default_switch(control_module, monkeypatch):
    selected = OllamaBackend(default_model="selected")
    control_module.runtime.backend = SimpleNamespace()
    monkeypatch.setattr(control_module, "HAS_COMPUTE_LOCK", True)
    monkeypatch.setattr(control_module, "CONFIG", {"compute_lock": {"enabled": True}})
    check = MagicMock(return_value=(True, {}))
    monkeypatch.setattr(control_module, "check_compute_active", check)
    assert control_module._compute_lock_blocks(selected) is True
    check.assert_called_once()


def test_control_status_exposes_stable_backend_id(control_module, monkeypatch):
    backend = OllamaBackend(default_model="qwen3:4b")
    monkeypatch.setattr(
        backend,
        "availability",
        lambda **_kwargs: (True, "bereit"),
    )
    control_module.runtime.backend = backend
    control_module.runtime.sessions.clear()

    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status_response = httpx.get(
            f"http://127.0.0.1:{server.server_port}/api/status",
            timeout=3,
        )
        inventory_response = httpx.get(
            f"http://127.0.0.1:{server.server_port}/api/backends",
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert status_response.status_code == 200
    assert status_response.json()["backend_id"] == "ollama"
    assert inventory_response.status_code == 200
    inventory = json.loads(inventory_response.content)
    assert inventory["ollama"]["available"] is True
    assert inventory["ollama"]["selected"] is True
    assert not thread.is_alive()


def test_control_api_defaults_to_loopback(control_module, monkeypatch):
    monkeypatch.delenv("BACH_CONTROL_HOST", raising=False)
    monkeypatch.setattr(control_module, "CONTROL_PORT", 0)

    server = control_module.start_control_api()
    assert server is not None
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.shutdown()
        server.server_close()


def test_control_api_rejects_unauthenticated_non_loopback_bind(
    control_module,
    monkeypatch,
):
    monkeypatch.setenv("BACH_CONTROL_HOST", "0.0.0.0")
    monkeypatch.setattr(control_module, "CONTROL_PORT", 0)

    server = control_module.start_control_api()
    try:
        assert server is None
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


def test_control_api_does_not_grant_cors_to_public_origin(control_module):
    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.get(
            f"http://127.0.0.1:{server.server_port}/api/status",
            headers={"Origin": "https://example.invalid"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    assert not thread.is_alive()


def test_control_api_rejects_cross_site_post_before_state_change(control_module):
    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    control_module._global_defaults["mode"] = "safe"
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/mode",
            headers={"Origin": "https://example.invalid"},
            json={"mode": "full"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 403
    assert control_module._global_defaults["mode"] == "safe"
    assert "access-control-allow-origin" not in response.headers
    assert not thread.is_alive()


def test_control_api_rejects_non_json_post(control_module):
    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    control_module._global_defaults["mode"] = "safe"
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/mode",
            headers={"Content-Type": "text/plain"},
            content='{"mode":"full"}',
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 415
    assert response.headers["Content-Length"] == str(len(response.content))
    assert control_module._global_defaults["mode"] == "safe"
    assert not thread.is_alive()


def test_control_api_rejects_json_that_is_not_an_object(control_module):
    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/mode",
            json=[],
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 400
    assert response.json() == {"error": "JSON-Objekt erforderlich"}
    assert not thread.is_alive()


def test_control_api_allows_loopback_json_post(control_module):
    server = control_module.QuietHTTPServer(
        ("127.0.0.1", 0),
        control_module.ControlHandler,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://localhost:{server.server_port}"
    try:
        response = httpx.post(
            f"http://127.0.0.1:{server.server_port}/api/mode",
            headers={"Origin": origin},
            json={"mode": "safe"},
            timeout=3,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status_code == 200
    assert response.json() == {"ok": True, "mode": "safe"}
    assert response.headers["access-control-allow-origin"] == origin
    assert not thread.is_alive()



@pytest.mark.parametrize("method", ["GET", "POST"])
def test_chat_capacity_wait_is_visible_before_any_turn(control_module, monkeypatch, method):
    from hub._services.chat import local_resource_reserve as reserve

    backend = OllamaBackend(default_model="example:large")
    monkeypatch.setattr(control_module, "_snapshot_chat_backend",
                        lambda *_args, **_kwargs: (backend, "example:large"))
    monkeypatch.setattr(control_module, "_checked_backend_availability",
                        lambda *_args: (True, "bereit"))
    monkeypatch.setattr(control_module, "_profile_request", lambda *_args: None)
    process = AsyncMock(return_value="must not run")
    monkeypatch.setattr(control_module.runtime, "process", process)
    probe = AsyncMock(return_value={
        "state": "waiting_memory_reserve", "admitted": False, "retryable": True,
        "memory_available_bytes": 18_342_100_992, "memory_required_bytes": 21_932_818_231,
        "capacity_basis": "host_budget", "wait_seconds": 600,
    })
    monkeypatch.setattr(reserve, "probe", probe)
    handler = control_module.ControlHandler.__new__(control_module.ControlHandler)
    handler.path = "/api/readiness?chat_id=gui-web" if method == "GET" else "/api/chat"
    handler.headers = {}
    monkeypatch.setattr(handler, "_allow_json_post", lambda: True)
    monkeypatch.setattr(handler, "_read_body", lambda: {"prompt": "synthetic", "chat_id": "gui-web"})
    replies = []
    monkeypatch.setattr(handler, "_json", lambda body, code=200: replies.append((body, code)))

    getattr(handler, "do_" + method)()

    body, status = replies[0]
    assert status == (200 if method == "GET" else 503)
    assert body.get("available", body.get("ok")) is False
    assert body["reserve_state"] == "waiting_memory_reserve"
    assert body["retryable"] is True
    assert "Speicher" in body.get("status", body.get("error", ""))
    assert "memory_available_bytes" not in body
    process.assert_not_called()
    probe.assert_awaited_once_with(backend, "example:large")


@pytest.mark.parametrize("state", ["ready", "external_target", "not_configured", "disabled"])
def test_chat_capacity_preflight_preserves_admitted_targets(control_module, monkeypatch, state):
    from hub._services.chat import local_resource_reserve as reserve

    backend = OllamaBackend(default_model="example:large")
    probe = AsyncMock(return_value={"state": state, "admitted": True, "retryable": False})
    monkeypatch.setattr(reserve, "probe", probe)

    assert control_module._chat_resource_readiness(backend, "example:large") is None
    probe.assert_awaited_once_with(backend, "example:large")


def test_chat_capacity_preflight_does_not_probe_cloud_or_remote(control_module, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve

    probe = AsyncMock(side_effect=AssertionError("external inference must not use host reserve"))
    monkeypatch.setattr(reserve, "probe", probe)
    assert control_module._chat_resource_readiness(
        OllamaBackend(default_model="example:cloud"), "example:cloud") is None
    backend = OllamaBackend(base_url="http://remote.invalid:11434", default_model="example:large")
    assert control_module._chat_resource_readiness(backend, "example:large") is None
    probe.assert_not_called()


def test_chat_capacity_probe_errors_are_retryable_and_sanitized(control_module, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve

    monkeypatch.setattr(reserve, "probe", AsyncMock(side_effect=RuntimeError("private provider body")))
    result = control_module._chat_resource_readiness(OllamaBackend(), "example:large")
    assert result["reserve_state"] == "unknown_resources"
    assert result["retryable"] is True
    assert "private" not in str(result)



def test_readiness_reports_startable_without_warming_or_creating_session(control_module, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve
    backend = OllamaBackend(default_model="example:large")
    monkeypatch.setattr(control_module, "_snapshot_chat_backend", lambda *_a, **_kw: (backend, "example:large"))
    monkeypatch.setattr(control_module, "_checked_backend_availability", lambda *_a: (True, "bereit"))
    monkeypatch.setattr(control_module, "_profile_request", lambda *_a: None)
    monkeypatch.setattr(reserve, "probe", AsyncMock(return_value={
        "state": "waiting_memory_reserve", "admitted": False, "retryable": True}))
    eligibility = AsyncMock(return_value={"state": "ready", "admitted": True,
        "capacity_basis": "cold_start_monitored", "cold_start": {"enabled": True}})
    monkeypatch.setattr(control_module.runtime, "probe_chat_cold_start", eligibility, raising=False)
    warmup = AsyncMock(side_effect=AssertionError("GET must never load"))
    monkeypatch.setattr(control_module.runtime, "warm_chat_ollama_model", warmup, raising=False)
    control_module.runtime.sessions.clear()
    handler = control_module.ControlHandler.__new__(control_module.ControlHandler)
    handler.path = "/api/readiness?chat_id=gui-web"
    replies = []
    monkeypatch.setattr(handler, "_json", lambda body, code=200: replies.append((body, code)))
    handler.do_GET()
    body, code = replies[0]
    assert code == 200 and body["available"] is True and body["load_required"] is True
    assert body["reserve_state"] == "cold_start_ready"
    assert "Senden" in body["status"]
    assert control_module.runtime.sessions == {}
    warmup.assert_not_called()
    eligibility.assert_awaited_once()


@pytest.mark.parametrize("outcome", ["loaded", "cold_start_aborted", "revalidation"])
def test_post_warmup_precedes_normal_admission_and_prompt(control_module, monkeypatch, outcome):
    backend = OllamaBackend(default_model="example:large")
    monkeypatch.setattr(control_module, "_snapshot_chat_backend", lambda *_a, **_kw: (backend, "example:large"))
    monkeypatch.setattr(control_module, "_checked_backend_availability", lambda *_a: (True, "bereit"))
    monkeypatch.setattr(control_module, "_profile_request", lambda *_a: None)
    blocked = {"reserve_state": "waiting_memory_reserve", "reason_code": "local_reserve_waiting_memory_reserve",
               "status": "memory wait", "retryable": True}
    startable = {**blocked, "load_required": True, "reserve_state": "cold_start_ready"}
    preflight = MagicMock(side_effect=[startable, blocked if outcome == "revalidation" else None])
    monkeypatch.setattr(control_module, "_chat_resource_readiness", preflight)
    events = []
    async def warm(*_a, **_kw):
        events.append("warm")
        return {"state": "cold_start_aborted" if outcome == "cold_start_aborted" else "loaded"}
    async def process(*_a, **_kw):
        assert preflight.call_count == 2
        events.append("process")
        return "synthetic answer"
    monkeypatch.setattr(control_module.runtime, "warm_chat_ollama_model", warm, raising=False)
    monkeypatch.setattr(control_module.runtime, "process", process)
    handler = control_module.ControlHandler.__new__(control_module.ControlHandler)
    handler.path = "/api/chat"
    handler.headers = {}
    monkeypatch.setattr(handler, "_allow_json_post", lambda: True)
    monkeypatch.setattr(handler, "_read_body", lambda: {"prompt": "synthetic", "chat_id": "gui-web"})
    replies = []
    monkeypatch.setattr(handler, "_json", lambda body, code=200: replies.append((body, code)))
    handler.do_POST()
    body, code = replies[0]
    if outcome == "loaded":
        assert code == 200 and events == ["warm", "process"]
    else:
        assert code == 503 and events == ["warm"] and body["ok"] is False
    if outcome == "cold_start_aborted":
        assert body["phase"] == "warmup" and body["warmup_state"] == "cold_start_aborted"



def test_expired_warmup_never_accepts_prompt_after_loading(control_module, monkeypatch):
    backend = OllamaBackend(default_model="example:large")
    monkeypatch.setattr(control_module, "_snapshot_chat_backend", lambda *_a, **_kw: (backend, "example:large"))
    monkeypatch.setattr(control_module, "_checked_backend_availability", lambda *_a: (True, "bereit"))
    monkeypatch.setattr(control_module, "_profile_request", lambda *_a: None)
    monkeypatch.setattr(control_module, "_chat_resource_readiness", lambda *_a, **_kw: {
        "load_required": True, "status": "startable"})
    clock = {"now": 0.0}
    monkeypatch.setattr(control_module, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    async def warm(*_a, **kwargs):
        assert kwargs["deadline"] == 300.0
        clock["now"] = 301.0
        return {"state": "loaded"}
    monkeypatch.setattr(control_module.runtime, "warm_chat_ollama_model", warm)
    process = AsyncMock(return_value="must never be accepted")
    monkeypatch.setattr(control_module.runtime, "process", process)
    handler = control_module.ControlHandler.__new__(control_module.ControlHandler)
    handler.path = "/api/chat"
    handler.headers = {}
    monkeypatch.setattr(handler, "_allow_json_post", lambda: True)
    monkeypatch.setattr(handler, "_read_body", lambda: {"prompt": "synthetic", "chat_id": "gui-web"})
    replies = []
    monkeypatch.setattr(handler, "_json", lambda body, code=200: replies.append((body, code)))
    handler.do_POST()
    body, code = replies[0]
    assert code == 503 and body["warmup_state"] == "warmup_timeout"
    assert body["phase"] == "warmup"
    process.assert_not_called()


def test_api_status_prefers_buddha_or_connector_session_over_reanimated_workers(control_module):
    control_module.runtime.sessions.clear()
    control_module.runtime.sessions["worker-78ec4715"] = SimpleNamespace(
        model="glm-5.3-flash:cloud",
        mode="full",
        think=True,
        current_tool="",
        tool_round=0,
        last_tools=[],
        last_active=0.0,
        worker_slot_reader=lambda: {"id": "worker-78ec4715"},
    )
    control_module.runtime.sessions["595767047"] = SimpleNamespace(
        model="gemma4:26b-mlx",
        mode="safe",
        think=False,
        system_slot_id="buddha_connector",
        current_tool="",
        tool_round=0,
        last_tools=[],
        last_active=0.0,
    )

    handler = control_module.ControlHandler.__new__(control_module.ControlHandler)
    handler.path = "/api/status"
    replies = []
    handler._json = lambda body, code=200: replies.append((body, code))
    handler.do_GET()

    body, code = replies[0]
    assert code == 200
    assert body["model"] == "gemma4:26b-mlx"
    assert body["mode"] == "safe"
    assert body["think"] is False

    # Adding a primary buddha_chat session ranks ahead of connector too
    control_module.runtime.sessions["gui-web"] = SimpleNamespace(
        model="qwen3.8:27b-mlx",
        mode="safe",
        think=True,
        system_slot_id="buddha_chat",
        current_tool="",
        tool_round=0,
        last_tools=[],
        last_active=0.0,
    )
    assert control_module._get_active_session_state() == ("qwen3.8:27b-mlx", "safe", True)


def test_api_status_never_reports_worker_model_when_only_workers_are_in_sessions(
        control_module, monkeypatch, tmp_path):
    from hub._services.chat import slots_config as slots

    slots_file = tmp_path / "slots_config.json"
    cfg = slots.initialize_slots_config(str(slots_file))
    cfg["slots"]["buddha_chat"]["model"] = "gemma4:26b-mlx"
    cfg["slots"]["buddha_chat"]["think"] = False
    cfg["slots"]["buddha_chat"]["mode"] = "safe"
    slots.save_slots_config(cfg, str(slots_file))
    monkeypatch.setattr(slots, "DEFAULT_SLOTS_FILE", str(slots_file))
    monkeypatch.setattr(control_module, "_global_defaults", {"mode": "safe", "think": True, "model": ""})

    control_module.runtime.sessions.clear()
    control_module.runtime.sessions["worker-78ec4715"] = SimpleNamespace(
        model="glm-5.3-flash:cloud",
        mode="full",
        think=True,
        current_tool="",
        tool_round=0,
        last_tools=[],
        last_active=0.0,
        worker_slot_reader=lambda: {"id": "worker-78ec4715"},
    )
    control_module.runtime.sessions["worker-df73650b"] = SimpleNamespace(
        model="glm-5.3-flash:cloud",
        mode="full",
        think=True,
        current_tool="",
        tool_round=0,
        last_tools=[],
        last_active=0.0,
        worker_task_binding=object(),
    )

    handler = control_module.ControlHandler.__new__(control_module.ControlHandler)
    handler.path = "/api/status"
    replies = []
    handler._json = lambda body, code=200: replies.append((body, code))
    handler.do_GET()

    body, code = replies[0]
    assert code == 200
    assert body["model"] == "gemma4:26b-mlx"
    assert body["think"] is False
    assert body["sessions"] == 2
