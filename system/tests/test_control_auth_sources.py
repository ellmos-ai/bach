"""Explicit local token sources for the Control API client."""

import pytest

from hub._services.chat import control_auth


def test_token_file_is_used_only_when_explicitly_configured(tmp_path, monkeypatch):
    token_file = tmp_path / "control-token.txt"
    token_file.write_text("file-secret\n", encoding="utf-8")
    monkeypatch.delenv("BACH_CONTROL_API_TOKEN", raising=False)
    monkeypatch.setenv("BACH_CONTROL_API_TOKEN_FILE", str(token_file))

    assert control_auth.get_control_api_auth_header() == "Bearer file-secret"
    monkeypatch.setenv("BACH_CONTROL_API_TOKEN", "environment-secret")
    assert control_auth.get_control_api_auth_header() == "Bearer environment-secret"


def test_explicit_missing_token_file_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("BACH_CONTROL_API_TOKEN", raising=False)
    monkeypatch.setenv("BACH_CONTROL_API_TOKEN_FILE", str(tmp_path / "missing"))

    assert control_auth.get_control_api_token() == ""

@pytest.fixture(autouse=True)
def isolated_control_credentials(tmp_path, monkeypatch):
    """No assertion or failure log may read an operator's actual credential."""
    monkeypatch.setattr(control_auth.Path, "home", classmethod(lambda cls: tmp_path))
    from hub import secrets_handler
    monkeypatch.setattr(secrets_handler, "get_secret_value", lambda _name: "")
    from gui import device_auth
    monkeypatch.setattr(device_auth, "validate_token", lambda _token: None)


@pytest.mark.parametrize("kind", ["missing", "empty", "blank", "undecodable", "directory"])
def test_explicit_unusable_file_never_falls_back(kind, tmp_path, monkeypatch):
    configured = tmp_path / "configured"
    if kind == "directory":
        configured.mkdir()
    elif kind != "missing":
        configured.write_bytes({"empty": b"", "blank": b" \n", "undecodable": b"\xff"}[kind])
    fallback = tmp_path / ".credentials" / "bach_control_api_token"
    fallback.parent.mkdir()
    fallback.write_text("unrelated-fixture-default", encoding="utf-8")
    calls = []
    from hub import secrets_handler
    monkeypatch.setattr(secrets_handler, "get_secret_value",
                        lambda name: calls.append(name) or "unrelated-fixture-keyring")
    monkeypatch.delenv(control_auth.CONTROL_API_TOKEN_ENV, raising=False)
    monkeypatch.setenv(control_auth.CONTROL_API_TOKEN_FILE_ENV, str(configured))
    assert control_auth.get_control_api_token() == ""
    assert calls == []
    assert not control_auth.is_control_api_authorized({"Authorization": "Bearer unrelated-fixture-default"})


def test_environment_token_has_priority_over_unusable_explicit_file(tmp_path, monkeypatch):
    monkeypatch.setenv(control_auth.CONTROL_API_TOKEN_ENV, "explicit-environment-fixture")
    monkeypatch.setenv(control_auth.CONTROL_API_TOKEN_FILE_ENV, str(tmp_path / "missing"))
    assert control_auth.get_control_api_token() == "explicit-environment-fixture"


def test_default_file_remains_available_without_explicit_configuration(tmp_path, monkeypatch):
    fallback = tmp_path / ".credentials" / "bach_control_api_token"
    fallback.parent.mkdir()
    fallback.write_text("default-fixture", encoding="utf-8")
    monkeypatch.delenv(control_auth.CONTROL_API_TOKEN_ENV, raising=False)
    monkeypatch.delenv(control_auth.CONTROL_API_TOKEN_FILE_ENV, raising=False)
    assert control_auth.get_control_api_token() == "default-fixture"


def test_embedded_control_token_precedes_os_credential_sources(tmp_path, monkeypatch):
    from gui import control_runtime
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    class QuietHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            pass

    listener = HTTPServer(("127.0.0.1", 0), QuietHandler)
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    token = "process-local-control-fixture-token-not-secret"
    try:
        control_runtime.configure_required(True)
        control_runtime.start(listener, thread, token)
        from hub import secrets_handler
        monkeypatch.setattr(secrets_handler, "get_secret_value",
                            lambda _name: pytest.fail("OS credential source must not be read"))
        assert control_auth.get_control_api_token() == token
        assert control_auth.is_control_api_authorized({"Authorization": f"Bearer {token}"})
    finally:
        control_runtime.stop(listener)
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=2)
        control_runtime.configure_required(False)


def test_required_embedded_mode_does_not_fall_back_to_ambient_token(monkeypatch):
    from gui import control_runtime

    control_runtime.configure_required(True)
    monkeypatch.setenv(control_auth.CONTROL_API_TOKEN_ENV, "ambient-fixture-token")
    try:
        assert control_auth.get_control_api_token() == ""
        assert not control_auth.is_control_api_authorized({
            "Authorization": "Bearer ambient-fixture-token",
        })
    finally:
        control_runtime.configure_required(False)


def test_control_runtime_health_reports_required_listener_state(monkeypatch):
    import asyncio
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    from fastapi import HTTPException
    from gui import control_runtime, server as gui_server

    control_runtime.configure_required(True)
    try:
        with pytest.raises(HTTPException) as unavailable:
            asyncio.run(gui_server.get_api_health())
        assert unavailable.value.status_code == 503
        assert unavailable.value.detail == {"status": "unavailable", "control": "required"}

        class QuietHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        listener = HTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        control_runtime.start(listener, thread, "health-fixture-token-not-secret-000000")
        assert asyncio.run(gui_server.get_api_health()) == {"status": "ok", "control": "ready"}
        control_runtime.stop(listener)
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=2)
        with pytest.raises(HTTPException) as stopped:
            asyncio.run(gui_server.get_api_health())
        assert stopped.value.status_code == 503
    finally:
        control_runtime.configure_required(False)
