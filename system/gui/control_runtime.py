"""Process-local ownership state for an embedded BACH Control listener.

This module is intentionally independent from ``gui.server`` so it is shared
when the GUI is launched as ``python -m gui.server`` and adapters later import
``gui.server`` by its canonical package name.
"""
from __future__ import annotations

import threading
from typing import Any

_lock = threading.RLock()
_required = False
_server: Any = None
_thread: threading.Thread | None = None
_token: str | None = None
_base_url: str | None = None


def configure_required(required: bool) -> None:
    if type(required) is not bool:
        raise TypeError("required must be bool")
    global _required
    with _lock:
        _required = required


def is_required() -> bool:
    with _lock:
        return _required


def start(server: Any, thread: threading.Thread, token: str) -> str:
    """Publish a bound loopback listener only after its serve thread is live."""
    global _server, _thread, _token, _base_url
    host = str(getattr(server, "server_address", (None,))[0] or "")
    port = getattr(server, "server_port", None)
    if host != "127.0.0.1" or type(port) is not int or not (1 <= port <= 65535):
        raise RuntimeError("embedded Control listener must be bound to loopback with an assigned port")
    if not thread.is_alive():
        raise RuntimeError("embedded Control listener did not become ready")
    if not isinstance(token, str) or len(token) < 32:
        raise RuntimeError("embedded Control credential is invalid")
    with _lock:
        if _server is not None:
            raise RuntimeError("an embedded Control listener is already owned by this process")
        _server, _thread, _token = server, thread, token
        _base_url = f"http://127.0.0.1:{port}/api"
        return _base_url


def stop(server: Any) -> None:
    """Withdraw trusted state before the owning listener is closed."""
    global _server, _thread, _token, _base_url
    with _lock:
        if _server is not server:
            return
        _server = _thread = _token = _base_url = None


def is_ready() -> bool:
    with _lock:
        return bool(
            _required and _server is not None and _thread is not None
            and _thread.is_alive() and _base_url is not None
            and getattr(_server, "fileno", lambda: -1)() >= 0
        )


def base_url() -> str | None:
    with _lock:
        if (_server is not None and _thread is not None and _thread.is_alive()
                and getattr(_server, "fileno", lambda: -1)() >= 0):
            return _base_url
        return None


def internal_token() -> str | None:
    with _lock:
        if (_server is not None and _thread is not None and _thread.is_alive()
                and getattr(_server, "fileno", lambda: -1)() >= 0):
            return _token
        return None
