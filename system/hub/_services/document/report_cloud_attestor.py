# BACH Adapter: report cloud-route attestor (privacy gate)
# SPDX-License-Identifier: MIT
"""Cloud-route attestor for report providers (privacy gate, fail closed).

`BachModelRoutePort(..., cloud_attestor=...)` marks a route as a cloud route only when the
attestor says so. This module is that attestor, shared by every report provider:

- v1 backends: ``claude-api`` (Anthropic) and ``openai``. OpenRouter is deliberately absent
  (its free router can fall back to the router id, so ``fallback_disabled`` cannot be proven).
  ``ollama`` ``:cloud`` aliases are deliberately absent too: Ollama's own ``/api/show`` marks
  no remote model for them (measured), so "cloud" would rest on a naming convention only.
- The attestor never reads or returns credentials (it only checks that one is present) and never
  changes a backend. It checks the concrete class (no subclass such as LM Studio / Hermes /
  OpenRouter that derives from the OpenAI client, no instance-level ``chat`` override), an exact
  model id (no alias, whitespace or case tricks), and the endpoint (https, exact provider host,
  port 443, no user info, no query/fragment, no IP literal, no loopback).
- ``route_id`` is a digest over backend, exact model and normalized endpoint: any change of one
  of them yields a different route id, so a pinned run cannot silently move to another endpoint.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit

# backend identifier -> (exact public host, allowed base path prefix)
_CLOUD_BACKENDS: dict[str, tuple[str, str]] = {
    "claude-api": ("api.anthropic.com", "/v1"),
    "openai": ("api.openai.com", "/v1"),
}
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
_ALIAS_MODELS = frozenset({"auto", "default", "local-model", "router", "openrouter/auto", "openrouter/free"})


def _reason(code: str) -> dict[str, Any]:
    return {"verified": False, "cloud_route": False, "fallback_disabled": True, "reason_code": code,
            "route_id": "cloud_" + hashlib.sha256(code.encode("utf-8")).hexdigest()[:32]}


def _model_problem(model: Any) -> str | None:
    if not isinstance(model, str) or not model or model != model.strip():
        return "model_not_exact"
    if _MODEL_ID.fullmatch(model) is None:
        return "model_not_exact"
    lowered = model.lower()
    if lowered in _ALIAS_MODELS or lowered.endswith((":free", "/free", "-latest-router")):
        return "model_is_alias"
    return None


def _endpoint(base_url: Any, host: str, path_prefix: str) -> tuple[str, str] | None:
    """Return the normalized (host, path) when the base URL is exactly the provider endpoint."""
    if not isinstance(base_url, str) or not base_url or base_url != base_url.strip() or "?" in base_url or "#" in base_url:
        return None
    try:
        parts = urlsplit(base_url)
        port = parts.port
        hostname = parts.hostname
    except ValueError:
        return None
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or "@" in parts.netloc or hostname is None
            or port not in (None, 443)):
        return None
    try:
        ipaddress.ip_address(hostname.strip("[]"))
        return None  # IP literal (including loopback and mapped addresses)
    except ValueError:
        pass
    if hostname != host:
        return None
    path = parts.path.rstrip("/")
    if path not in ("", path_prefix):
        return None
    return hostname, path or path_prefix


def attest_cloud_route(backend: Any, model: Any) -> dict[str, Any]:
    """Synchronous attestation; see the module docstring for what is checked."""
    from hub._services.llm.model_backend import AnthropicBackend, OpenAIBackend, backend_identifier

    problem = _model_problem(model)
    if problem:
        return _reason(problem)
    try:
        identifier = backend_identifier(backend)
    except Exception:
        return _reason("backend_unknown")
    spec = _CLOUD_BACKENDS.get(identifier)
    expected_type = {"claude-api": AnthropicBackend, "openai": OpenAIBackend}.get(identifier)
    if spec is None or expected_type is None or type(backend) is not expected_type:
        return _reason("backend_not_supported")
    # An instance-level override of chat() could redirect or fan out the call (fallback).
    if "chat" in vars(backend) or getattr(type(backend), "chat", None) is not expected_type.chat:
        return _reason("backend_chat_overridden")
    key = getattr(backend, "api_key", "")
    if not isinstance(key, str) or not key.strip():
        return _reason("credential_missing")  # existence only, the value is never read further
    endpoint = _endpoint(getattr(backend, "base_url", None), *spec)
    if endpoint is None:
        return _reason("endpoint_not_allowed")
    material = "\0".join(("bach.report-cloud-route.v1", identifier, model, endpoint[0], endpoint[1]))
    return {"verified": True, "cloud_route": True, "fallback_disabled": True,
            "route_id": "cloud_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]}


async def cloud_attestor(backend: Any, model: Any) -> dict[str, Any]:
    """Attestor in the shape BachModelRoutePort expects (awaitable, no blocking work)."""
    return attest_cloud_route(backend, model)


def _load_key(backend_id: str) -> str:
    """The existing BACH credential lookup (environment variable, else ``~/.credentials/<name>_api_key``, else
    ``<dir>/<anthropic|openai>/api_key`` for each directory in ``BACH_API_KEY_DIRS``, which a host sets and which has no default)."""
    from hub._services.chat.telegram_chat import _load_api_key

    return _load_api_key(backend_id)


def cloud_model_dependency(backend_id: Any, model: Any, *, api_key: str = "") -> dict[str, Any] | None:
    """Build the ``cloud_model`` host dependency, or None when the route cannot be attested now.

    ``backend_id`` and ``model`` come from the operator's private configuration; there is no default.
    The key comes from ``api_key`` or from BACH's existing credential lookup (``_load_api_key``:
    ``ANTHROPIC_API_KEY`` / ``OPENAI_API_KEY``, else the owner-only file ``~/.credentials/anthropic_api_key``
    / ``~/.credentials/openai_api_key``). No new storage location is introduced and the key is never logged.
    """
    from hub._services.llm.model_backend import create_backend

    if not isinstance(backend_id, str) or backend_id not in _CLOUD_BACKENDS or _model_problem(model) is not None:
        return None
    try:
        key = api_key or _load_key(backend_id)
        if not isinstance(key, str) or not key.strip():
            return None
        backend = create_backend({"type": backend_id, "default_model": model, "api_key": key})
    except Exception:
        return None
    if attest_cloud_route(backend, model).get("verified") is not True:
        return None
    return {"backend": backend, "model": model, "cloud_attestor": cloud_attestor}
