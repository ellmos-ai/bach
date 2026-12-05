# BACH Adapter: resource_reserve_settings (local model resource reserve setup, A11)
# SPDX-License-Identifier: MIT
"""Local operator settings for the existing Ollama admission policy."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import os
from pathlib import Path

import httpx

from hub._services.chat import local_resource_reserve as reserve
from hub._services.chat.local_provider_config import local_backend_configs
from hub._services.llm.model_backend import create_backend

HOST_FIELDS = ("memory_reserve_bytes", "disk_reserve_bytes", "wait_seconds", "poll_seconds")
MODEL_FIELDS = ("weight_budget_bytes", "kv_headroom_bytes", "overhead_bytes")
SETTINGS_FIELDS = frozenset((*HOST_FIELDS, *MODEL_FIELDS, "enabled"))
WRITE_FIELDS = SETTINGS_FIELDS | {"model", "expected_revision", "expected_digest", "expected_num_ctx"}


class ReserveSettingsConflict(RuntimeError):
    """The preview is no longer applicable to the installed model or policy."""


class ReserveSettingsUnavailable(RuntimeError):
    """The current policy is invalid or independently saved data cannot be verified."""


def _settings_view(model, policy, revision, observation, num_ctx):
    model_budget = policy["models"].get(model, {}) if policy else {}
    return {
        "ok": True,
        "model": model,
        "revision": revision,
        "digest": observation["digest"],
        "weight_floor_bytes": observation["weight_floor_bytes"],
        "num_ctx": num_ctx,
        "budget_num_ctx": model_budget.get("num_ctx"),
        "enabled": policy["enabled"] if policy else False,
        **{field: policy.get(field) if policy else None for field in HOST_FIELDS},
        **{field: model_budget.get(field) for field in MODEL_FIELDS},
    }


def _read_settings():
    try:
        return reserve.read_policy()
    except (OSError, ValueError, TypeError) as exc:
        raise ReserveSettingsUnavailable("Die vorhandene Ressourcenreserve ist nicht lesbar oder ungültig.") from exc


def _settings_path() -> Path:
    try:
        path = reserve.policy_path()
    except (OSError, ValueError) as exc:
        raise ReserveSettingsUnavailable("Der private lokale Speicherort konnte nicht bestätigt werden.") from exc

    installed = os.environ.get("BACH_OCEAN_INSTALL_WORKSPACE")
    if installed:
        from hub._services import catalog_projection

        binding = catalog_projection._ocean_receipt_workspace(
            catalog_projection.CatalogConfig(ocean_install_workspace=Path(installed)), [],
        )
        if binding is not None:
            workspace, transaction = binding
            owns_bach = any(
                item.get("ref") == "module:bach"
                and item.get("kind") == "module"
                and item.get("status") == "resolved"
                for item in transaction["components"] if isinstance(item, dict)
            )
            if owns_bach and path == workspace / "state/runtime/local-inference/resource-reserve.json":
                return path
        raise ReserveSettingsUnavailable("Die Ressourcenreserve gehört keiner bestätigten Ocean-Installation.")
    return path


def _settings(model, observation, num_ctx, payload):
    path = _settings_path()
    if payload is None:
        policy, revision = _read_settings()
        return _settings_view(model, policy, revision, observation, num_ctx)

    with reserve.reserve_settings_lock(path):
        policy, revision = _read_settings()
        before = _settings_view(model, policy, revision, observation, num_ctx)
        if (
            payload["expected_revision"] != revision
            or payload["expected_digest"] != before["digest"]
            or payload["expected_num_ctx"] != before["num_ctx"]
        ):
            raise ReserveSettingsConflict("Modell oder Einstellungen haben sich geändert. Bitte neu laden.")

        updated = copy.deepcopy(policy) if policy else {"schema": reserve.SCHEMA, "models": {}}
        updated.update({field: payload[field] for field in ("enabled", *HOST_FIELDS)})
        updated["models"][model] = {
            "digest": before["digest"],
            "num_ctx": before["num_ctx"],
            **{field: payload[field] for field in MODEL_FIELDS},
        }
        try:
            data = reserve.encode_policy(updated)
        except ValueError as exc:
            raise ValueError("Die angegebenen Werte ergeben kein gültiges Ressourcenbudget.") from exc
        if payload["weight_budget_bytes"] < before["weight_floor_bytes"]:
            raise ValueError("Das Gewichtsbudget unterschreitet die von Ollama angegebene Modellgröße.")
        if _read_settings()[1] != revision:
            raise ReserveSettingsConflict("Die Ressourcenreserve hat sich geändert. Bitte neu laden.")

        reserve.write_atomic(path, data)
        observed, current_revision = _read_settings()
        if observed != updated or current_revision != hashlib.sha256(data).hexdigest():
            raise ReserveSettingsUnavailable("Die gespeicherte Ressourcenreserve konnte nicht bestätigt werden.")
        return _settings_view(model, observed, current_revision, observation, num_ctx)


async def model_resource_settings(model, *, payload: dict | None = None):
    if (not isinstance(model, str) or not reserve._MODEL.fullmatch(model)
            or model.lower().endswith(":cloud")):
        raise ValueError("Ungültiger lokaler Modellname.")
    if payload is not None and (
        set(payload) != WRITE_FIELDS
        or type(payload["expected_num_ctx"]) is not int
        or not isinstance(payload["expected_digest"], str)
        or not reserve._DIGEST.fullmatch(payload["expected_digest"])
        or payload["expected_revision"] is not None and (
            not isinstance(payload["expected_revision"], str)
            or not reserve._DIGEST.fullmatch(payload["expected_revision"])
        )
    ):
        raise ValueError("Ungültige Einstellungen oder Versionsangaben.")

    # Construct only the Ollama preset the native controller uses. The provider
    # URL is host configuration, and observe_ollama rejects non-loopback URLs.
    # An OllamaBackend constructor does not connect or start inference.
    try:
        control_only = os.environ.get("BACH_CONTROL_ONLY", "").strip().lower() in {"1", "true", "yes", "on"}
        preset = local_backend_configs({} if control_only else None)["ollama"]
        backend = create_backend({**preset, "default_model": model})
        observation = await reserve.observe_ollama(backend, model)
    except (httpx.HTTPError, TimeoutError, ValueError, OSError, TypeError) as exc:
        raise ReserveSettingsUnavailable("Die lokalen Ollama-Metadaten konnten nicht bestätigt werden.") from exc
    if observation["external"]:
        raise ValueError("Für dieses Modell ist keine lokale Ressourcenreserve verfügbar.")
    return await asyncio.to_thread(_settings, model, observation, backend.num_ctx, payload)
