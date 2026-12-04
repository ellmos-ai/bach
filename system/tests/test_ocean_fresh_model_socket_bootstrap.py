"""Ocean-only model socket defaults for a newly-created isolated slots file."""
from __future__ import annotations

import json
import platform
import uuid
from pathlib import Path

import pytest


def _install_workspace(root: Path) -> Path:
    workspace = root / "ocean-workspace"
    workspace.mkdir()
    (workspace / "modules" / "bach").mkdir(parents=True)
    (workspace / "data").mkdir()
    receipt = {
        "schema": "ellmos.open-ocean-install-state.v1",
        "recorded_at": "2026-12-04T00:00:00Z",
        "workspace": str(workspace.resolve()),
        "binding": {
            "schema": "ellmos.open-ocean-install-binding.v1",
            "generation_id": str(uuid.uuid4()),
            "host_id": platform.node(),
            "host_id_source": "os_hostname",
        },
        "plan": {"transaction": {"components": [
            {"ref": "module:bach", "kind": "module", "status": "resolved",
             "detail": {"binding": {"placement_id": "bach", "commit": "a" * 40}}},
        ]}},
    }
    (workspace / "ocean.install.json").write_text(
        json.dumps(receipt), encoding="utf-8",
    )
    return workspace


def test_fresh_ocean_slots_create_registry_and_dynamic_worker_binding(tmp_path, monkeypatch):
    from hub._services.chat import model_sockets, slots_config

    workspace = _install_workspace(tmp_path)
    target = workspace / "data" / "slots_config.json"
    monkeypatch.setenv("BACH_CONTROL_ONLY", "1")
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(workspace))

    assert slots_config.initialize_system_slots(str(target)) is True
    fresh = slots_config.load_slots_config(str(target), strict=True)
    assert fresh["version"] == 4
    assert fresh["model_sockets"]["schema"] == model_sockets.SCHEMA
    assert fresh["model_sockets"]["host_id"] == platform.node()

    slots_config.add_worker({
        "id": "synthetic-ocean-worker",
        "name": "Synthetic Ocean Worker",
        "backend": "ollama",
        # A configured existing local offer is intentionally required. Provisioning
        # must not invent an offer merely because a worker requested a new model.
        "model": slots_config.DEFAULT_CORE_SLOTS["buddha_chat"]["model"],
        "rights": "read",
        "allow_tools": False,
        "include_system_prompt": False,
        "skill_refs": [],
    }, str(target))
    binding = model_sockets.require_model_binding(
        "synthetic-ocean-worker", "ollama",
        slots_config.DEFAULT_CORE_SLOTS["buddha_chat"]["model"], path=str(target),
    )
    assert binding["priority"] == "background"
    state = model_sockets.model_sockets_snapshot(str(target))
    socket = next(item for item in state["sockets"] if item["id"] == binding["socket_id"])
    assert socket["host_id"] == platform.node()
    assert any(slot["agent_id"] == "synthetic-ocean-worker" for slot in socket["slots"])


def test_existing_legacy_file_is_not_implicitly_migrated(tmp_path, monkeypatch):
    from hub._services.chat import slots_config

    workspace = _install_workspace(tmp_path)
    target = workspace / "data" / "slots_config.json"
    slots_config.initialize_slots_config(str(target))
    before = target.read_bytes()
    monkeypatch.setenv("BACH_CONTROL_ONLY", "1")
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(workspace))

    assert slots_config.initialize_system_slots(str(target)) is False
    assert target.read_bytes() == before
    assert "model_sockets" not in json.loads(before.decode("utf-8"))


@pytest.mark.parametrize("bad_receipt", ["missing", "wrong_component"])
def test_unverified_ocean_install_does_not_create_slots_file(tmp_path, monkeypatch, bad_receipt):
    from hub._services.chat import slots_config

    workspace = _install_workspace(tmp_path)
    target = workspace / "data" / "slots_config.json"
    receipt_path = workspace / "ocean.install.json"
    if bad_receipt == "missing":
        receipt_path.unlink()
    else:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["plan"]["transaction"]["components"][0]["ref"] = "module:other"
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setenv("BACH_CONTROL_ONLY", "1")
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(workspace))

    with pytest.raises(RuntimeError, match="ocean_.*_unverified"):
        slots_config.initialize_system_slots(str(target))
    assert not target.exists()
