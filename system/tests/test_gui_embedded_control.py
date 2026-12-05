"""Bounded tests for the GUI-owned native Control listener."""
from __future__ import annotations

import pytest
import httpx


def test_managed_control_start_skips_reconcile_and_monitor_and_guards_all_gets(monkeypatch):
    monkeypatch.setenv("BACH_CONTROL_ONLY", "1")
    from hub._services.chat import slots_config, telegram_chat

    calls = []
    monkeypatch.setattr(slots_config, "initialize_system_slots", lambda: calls.append("slots"))
    monkeypatch.setattr(telegram_chat, "reconcile_workers", lambda **_kwargs: calls.append("reconcile"))
    monkeypatch.setattr(
        telegram_chat, "_start_always_on_startup_monitor",
        lambda _server: pytest.fail("managed Control must not start worker monitor"),
    )
    monkeypatch.setattr(telegram_chat, "is_control_api_authorized", lambda _headers: False)

    server = telegram_chat.start_control_api(
        bind_host="127.0.0.1",
        port=0,
        reconcile_startup=False,
        start_startup_monitor=False,
        require_auth_all=True,
        strict_startup=True,
    )
    assert server is not None
    thread = server.control_thread
    try:
        assert calls == ["slots"]
        assert server.server_address[0] == "127.0.0.1"
        assert server.server_port > 0
        for route in ("/api/activity", "/api/workers", "/api/status"):
            response = httpx.get(
                f"http://127.0.0.1:{server.server_port}{route}", timeout=2, trust_env=False,
            )
            assert response.status_code == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert not thread.is_alive()


def test_required_control_never_falls_back_to_discovery_or_ambient_token(monkeypatch):
    import asyncio
    from fastapi import HTTPException

    from gui import control_runtime, server as gui_server
    from hub._services.chat import control_auth

    monkeypatch.setenv("BACH_CONTROL_API_TOKEN", "ambient-fixture-token")
    control_runtime.configure_required(True)
    try:
        assert control_auth.get_control_api_token() == ""
        assert gui_server._chat_control_base_url() is None
        with pytest.raises(HTTPException) as unavailable:
            asyncio.run(gui_server.get_api_health())
        assert unavailable.value.status_code == 503
    finally:
        control_runtime.configure_required(False)


def test_gui_only_health_shape_remains_compatible():
    import asyncio

    from gui import control_runtime, server as gui_server

    control_runtime.configure_required(False)
    assert asyncio.run(gui_server.get_api_health()) == {"status": "ok"}


def test_gui_lifespan_owns_control_listener_until_shutdown(monkeypatch):
    from fastapi.testclient import TestClient

    from gui import control_runtime, server as gui_server
    from hub._services.chat import slots_config, telegram_chat
    from hub._services.chat.control_auth import get_control_api_auth_header

    monkeypatch.setenv("BACH_CONTROL_ONLY", "1")
    monkeypatch.setattr(gui_server, "init_financial_tables", lambda: None)
    monkeypatch.setattr(slots_config, "initialize_system_slots", lambda: None)
    monkeypatch.setattr(telegram_chat, "reconcile_workers",
                        lambda **_kwargs: pytest.fail("managed GUI must not reconcile workers"))
    monkeypatch.setattr(telegram_chat, "_start_always_on_startup_monitor",
                        lambda _server: pytest.fail("managed GUI must not start worker monitor"))
    from gui import file_watcher
    monkeypatch.setattr(file_watcher, "WATCHDOG_AVAILABLE", False)

    control_runtime.configure_required(True)
    monkeypatch.setenv("BACH_CONTROL_PORT", "8081")  # stale fixed-port fallback must lose
    try:
        with TestClient(gui_server.app) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok", "control": "ready"}
            base_url = control_runtime.base_url()
            assert base_url and base_url.startswith("http://127.0.0.1:")
            assert gui_server._chat_control_base_url() == base_url
            header = get_control_api_auth_header()
            assert header.startswith("Bearer ") and len(header) > 40
            api_root = base_url.removesuffix("/api")
            response = httpx.get(
                f"{api_root}/api/auth/check", headers={"Authorization": header},
                timeout=2, trust_env=False,
            )
            assert response.status_code == 200
            anonymous = httpx.get(f"{api_root}/api/activity", timeout=2, trust_env=False)
            assert anonymous.status_code == 401
        assert not control_runtime.is_ready()
        assert control_runtime.base_url() is None
        assert control_runtime.internal_token() is None
    finally:
        control_runtime.configure_required(False)


def test_control_profile_imports_without_optional_telegram_package(monkeypatch):
    import importlib
    import sys
    from hub._services.chat import telegram_chat

    monkeypatch.setenv("BACH_CONTROL_ONLY", "1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "synthetic-token-must-be-ignored")
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "synthetic-owner-must-be-ignored")
    monkeypatch.setitem(sys.modules, "telegram", None)
    monkeypatch.setitem(sys.modules, "telegram.ext", None)
    importlib.reload(telegram_chat)
    assert telegram_chat.CONFIG["bot_token"] == ""
    assert telegram_chat.CONFIG["owner_id"] == ""
    monkeypatch.delenv("BACH_CONTROL_ONLY")
    with pytest.raises(ImportError, match="python-telegram-bot nicht installiert"):
        telegram_chat.main()
