"""Native dialog admission and migration; no provider inference or real stores."""
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from hub._services.chat import model_sockets as models
from hub._services.chat import slots_config as slots
from hub._services.chat.chat_runtime import ChatRuntime
from hub._services.chat.host_inference_gate import HostInferenceGate
from hub._services.llm.model_backend import OllamaBackend


_TEST_RESERVE_MODELS = (
    "qwen3.8:27b-mlx", "qwen3.5:4b", "telegram:8b", "whatsapp:8b",
    "signal:8b", "changed:8b",
)


def _reserve_policy():
    from hub._services.chat import local_resource_reserve as reserve

    return {
        "schema": reserve.SCHEMA,
        "enabled": True,
        "memory_reserve_bytes": 512 * 1024**2,
        "disk_reserve_bytes": 128 * 1024**2,
        "wait_seconds": 1,
        "poll_seconds": 1,
        "models": {
            model: {
                "digest": "0" * 64,
                "weight_budget_bytes": 1,
                "kv_headroom_bytes": 128 * 1024**2,
                "overhead_bytes": 128 * 1024**2,
                "num_ctx": 512,
            }
            for model in _TEST_RESERVE_MODELS
        },
    }


def _reserve_receipt(
    state, *, admitted=False, enforced=True, retryable=False,
    model="qwen3.8:27b-mlx",
):
    from hub._services.chat import local_resource_reserve as reserve

    _, policy_version = reserve.read_policy()
    return {
        "schema": reserve.SCHEMA,
        "state": state,
        "admitted": admitted,
        "enforced": enforced,
        "retryable": retryable,
        "policy_version": policy_version,
        "model": model,
    }


@pytest.fixture
def native_caller(tmp_path, monkeypatch):
    from hub._services import skill_source_service
    from hub._services.chat import telegram_chat as control

    path = tmp_path / "slots.json"
    slots.initialize_slots_config(str(path))
    monkeypatch.setattr(slots, "DEFAULT_SLOTS_FILE", str(path))
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setenv("BACH_RUNTIME_DIR", str(runtime_dir))
    from hub._services.chat import local_resource_reserve as reserve
    policy = _reserve_policy()
    reserve.validate_policy(policy)
    raw_policy = json.dumps(policy, sort_keys=True, separators=(",", ":")).encode("utf-8")
    policy_path = Path(runtime_dir) / "local-inference" / "resource-reserve.json"
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_bytes(raw_policy)

    async def ready_probe(_backend, model):
        assert model in policy["models"]
        return _reserve_receipt("ready", admitted=True, enforced=True, model=model)

    monkeypatch.setattr(reserve, "probe", ready_probe)
    monkeypatch.setattr(models.platform, "node", lambda: "test-host")
    monkeypatch.setattr(skill_source_service, "check_write_locks", lambda target: None)
    backend = OllamaBackend()
    backend.chat = AsyncMock(return_value="answer")
    runtime = ChatRuntime(backend=backend)
    runtime.require_model_socket_config = True
    monkeypatch.setattr(control, "runtime", runtime)
    monkeypatch.setattr(control, "_orig_get_session", runtime.get_session)
    monkeypatch.setattr(runtime, "get_session", control._patched_get_session)
    monkeypatch.setattr(control, "_get_or_create_backend", lambda *_: backend)
    monkeypatch.setattr(control, "_global_defaults", {})
    monkeypatch.setattr(control, "_WORKER_CONTROLS", {})
    return control, runtime, backend, path


def migrate():
    return models.migrate_model_sockets(
        slots.core_system_agents_snapshot()["configuration_version"])


async def local_call(runtime, backend, chat_id, model):
    token = runtime._compute_turn_context.set((chat_id, "foreground"))
    try:
        return await runtime._chat_with_compute_turn(backend, [], model=model)
    finally:
        runtime._compute_turn_context.reset(token)


def test_migration_includes_connector_targets_and_preserves_original_profiles(native_caller):
    _, _, _, path = native_caller
    config = slots.load_slots_config()
    config["slots"]["buddha_connector"]["providers"] = {
        "telegram": {"backend": "ollama", "model": "telegram:8b", "max_tool_rounds": 18},
        "whatsapp": {"backend": "ollama-cloud", "model": "remote:cloud"},
        "signal": {"backend": "lmstudio", "model": "signal:8b"},
    }
    config["private_extension"] = {"keep": "äöüß"}
    slots.save_slots_config(config)
    before = copy.deepcopy(config)
    migrate()
    after = slots.load_slots_config()
    assert after["slots"] == before["slots"]
    assert after["private_extension"] == before["private_extension"]
    for backend, model in (("ollama", "telegram:8b"), ("lmstudio", "signal:8b")):
        assert models.require_model_binding("buddha_connector", backend, model)
    assert not any(s["model"] == "remote:cloud"
                   for s in models.model_sockets_snapshot()["sockets"])
    assert path.exists()


@pytest.mark.parametrize("override", [
    {"id": "buddha_chat"}, {"enabled": True}, {"allowed_tools": ["execute_command"]},
    {"max_tool_rounds": True}, {"max_tool_rounds": 1001},
    {"backend": "unknown-provider"}, {"model": None}, [],
])
def test_invalid_connector_overlay_denies_projection_without_write(native_caller, override):
    _, _, _, path = native_caller
    config = slots.load_slots_config()
    config["slots"]["buddha_connector"]["providers"]["telegram"] = override
    slots.save_slots_config(config)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="Connector"):
        models.model_sockets_snapshot()
    assert path.read_bytes() == before


@pytest.mark.parametrize("chat_id,provider", [
    ("12345", "telegram"), ("-100123", "telegram"), ("tg:123", "telegram"),
    ("telegram:123", "telegram"), ("telegram", "telegram"),
    ("wa:123", "whatsapp"), ("whatsapp:123", "whatsapp"),
    ("whatsapp", "whatsapp"), ("signal:123", "signal"), ("signal", "signal"),
])
def test_native_connector_routing_uses_effective_provider_and_binding(native_caller, chat_id, provider):
    control, runtime, backend, _ = native_caller
    config = slots.load_slots_config()
    config["slots"]["buddha_connector"]["providers"][provider] = {
        "backend": "ollama", "model": provider + ":8b", "max_tool_rounds": 21}
    slots.save_slots_config(config)
    migrate()
    selected, model = control._snapshot_chat_backend(chat_id)
    session = runtime.get_session(chat_id)
    session.messages = [{"role": "user", "content": "bestehender Auftrag"}]
    assert selected is backend and model == provider + ":8b"
    assert session.system_slot_id == "buddha_connector"
    assert ChatRuntime._worker_backend_gate(session, backend, model) is None
    assert asyncio.run(local_call(runtime, backend, chat_id, model)) == "answer"
    backend.chat.assert_awaited_once()
    assert not HostInferenceGate().status()["active"]


@pytest.mark.parametrize("chat_id", ["telegram-unverified", "whatsapp-unverified", "tg:", "signal:"])
def test_unknown_connector_prefix_does_not_gain_a_profile(native_caller, chat_id):
    control, _, _, _ = native_caller
    with pytest.raises(control.WorkerBindingError, match="nicht eindeutig"):
        control._snapshot_chat_backend(chat_id)


def test_restored_connector_gets_guard_without_losing_messages(native_caller):
    control, runtime, backend, _ = native_caller
    migrate()
    session = control._orig_get_session("12345")
    messages = [{"role": "user", "content": "älterer Dialog"}]
    session.messages = messages
    control._snapshot_chat_backend("12345")
    assert session.messages is messages
    assert session.system_slot_id == "buddha_connector"
    assert asyncio.run(local_call(runtime, backend, "12345", session.model)) == "answer"


def test_generic_api_dialog_keeps_backend_model_and_context_but_gets_model_identity(native_caller):
    control, runtime, backend, _ = native_caller
    migrate()
    session = control._orig_get_session("api-delegate")
    messages = [{"role": "user", "content": "mein Auftrag"}]
    session.messages = messages
    session.model = "qwen3.8:27b-mlx"
    selected, model = control._snapshot_chat_backend("api-delegate")
    assert selected is backend and model == session.model
    assert session.messages is messages and session.system_slot_id == "buddha_chat"
    assert asyncio.run(local_call(runtime, backend, "api-delegate", model)) == "answer"


def test_provider_change_while_waiting_blocks_dispatch_without_resetting_context(native_caller):
    control, runtime, backend, _ = native_caller
    migrate()
    _, model = control._snapshot_chat_backend("12345")
    session = runtime.get_session("12345")
    messages = [{"role": "user", "content": "laufender Auftrag"}]
    session.messages = messages

    async def run():
        async with HostInferenceGate().turn("other", "foreground"):
            pending = asyncio.create_task(local_call(runtime, backend, "12345", model))
            await asyncio.sleep(.05)
            config = slots.load_slots_config()
            config["slots"]["buddha_connector"]["providers"]["telegram"]["model"] = "new:8b"
            slots.save_slots_config(config)
            with pytest.raises(RuntimeError, match="[Kk]onfiguration"):
                await asyncio.wait_for(pending, 2)
        backend.chat.assert_not_awaited()
    asyncio.run(run())
    assert session.messages is messages


def test_telegram_handler_admits_restored_caller_before_processing(native_caller, monkeypatch):
    control, runtime, _, _ = native_caller
    migrate()
    session = control._orig_get_session("-100123")
    session.messages = [{"role": "user", "content": "alter Auftrag"}]
    observed = []
    async def process(*args, **kwargs):
        observed.append(session.system_slot_id)
        return "answer"
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(control, "_owner_check", lambda update: True)
    monkeypatch.setattr(control, "_compute_lock_enabled", lambda *args: False)
    monkeypatch.setattr(control, "_keep_typing", AsyncMock())
    monkeypatch.setattr(control, "_pending_actions", {})
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=-100123),
        message=SimpleNamespace(text="Neuer Auftrag", reply_text=AsyncMock()),
    )
    asyncio.run(control.handle_message(update, object()))
    assert observed == ["buddha_connector"]


def test_telegram_owner_check_precedes_caller_binding(native_caller, monkeypatch):
    control, runtime, _, _ = native_caller
    process = AsyncMock()
    admission = AsyncMock()
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(control, "_snapshot_chat_backend", admission)
    monkeypatch.setattr(control, "_owner_check", lambda update: False)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    asyncio.run(control.handle_message(update, object()))
    admission.assert_not_called()
    process.assert_not_awaited()


@pytest.mark.parametrize("denial", ["disabled", "override", "backend"])
def test_connector_admission_errors_do_not_reopen_global_backend(native_caller, monkeypatch, denial):
    control, runtime, _, _ = native_caller
    config = slots.load_slots_config()
    connector = config["slots"]["buddha_connector"]
    if denial == "disabled":
        connector["enabled"] = False
    elif denial == "override":
        connector["providers"]["telegram"] = {"id": "buddha_chat"}
    else:
        def unavailable(*args):
            raise RuntimeError("backend unavailable")
        monkeypatch.setattr(control, "_get_or_create_backend", unavailable)
    slots.save_slots_config(config)
    with pytest.raises((ValueError, RuntimeError, control.WorkerBindingError)):
        control._snapshot_chat_backend("12345")
    session = runtime.get_session("12345")
    assert session.allow_tools is False


@pytest.mark.parametrize("denial", ["disabled", "override", "backend"])
def test_telegram_denial_precedes_compute_pause_and_process(native_caller, monkeypatch, denial):
    control, runtime, _, _ = native_caller
    config = slots.load_slots_config()
    connector = config["slots"]["buddha_connector"]
    if denial == "disabled":
        connector["enabled"] = False
    elif denial == "override":
        connector["providers"]["telegram"] = {"id": "buddha_chat"}
    else:
        def unavailable(*args):
            raise RuntimeError("backend unavailable")
        monkeypatch.setattr(control, "_get_or_create_backend", unavailable)
    slots.save_slots_config(config)
    process = AsyncMock()
    pauses = []
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(control, "_owner_check", lambda update: True)
    monkeypatch.setattr(control, "_compute_lock_enabled", lambda *args: True)
    monkeypatch.setattr(control, "check_compute_active", lambda **kwargs: (True, {}))
    monkeypatch.setattr(control, "get_fackel_preference", lambda: "ollama")
    monkeypatch.setattr(control, "pause_compute_jobs", lambda status: pauses.append(status))
    monkeypatch.setattr(control, "_pending_actions", {})
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=12345),
        message=SimpleNamespace(text="Auftrag", reply_text=AsyncMock()),
    )
    asyncio.run(control.handle_message(update, object()))
    process.assert_not_awaited()
    assert not pauses
    assert "Chat-Zuordnung nicht verfügbar" in update.message.reply_text.call_args.args[0]


def test_confirmed_compute_pause_validates_caller_before_pausing_jobs(native_caller, monkeypatch):
    import time
    control, _, _, _ = native_caller
    pauses = []
    monkeypatch.setattr(control, "_pending_actions", {
        "12345": {"status": {}, "text": "mein Auftrag", "timestamp": time.time()}})
    monkeypatch.setattr(control, "pause_compute_jobs", lambda status: pauses.append(status))
    def deny(chat_id):
        raise control.WorkerBindingError("Zuordnung fehlt")
    monkeypatch.setattr(control, "_snapshot_chat_backend", deny)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    assert asyncio.run(control._handle_pending_action("12345", "JA", update))
    assert not pauses
    assert "12345" in control._pending_actions


def test_disabled_model_binding_denies_confirmed_pause_and_keeps_pending(native_caller, monkeypatch):
    import time

    control, _, backend, _ = native_caller
    view = migrate()
    models.bind_model_agent(view["configuration_version"], "buddha_connector",
                            view["sockets"][0]["id"], {"enabled": False})
    pauses = []
    monkeypatch.setattr(control, "_pending_actions", {
        "12345": {"status": {}, "text": "mein Auftrag", "timestamp": time.time()}})
    monkeypatch.setattr(control, "pause_compute_jobs", lambda status: pauses.append(status))
    update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    assert asyncio.run(control._handle_pending_action("12345", "JA", update))
    assert not pauses and "12345" in control._pending_actions
    assert "model_socket_binding_unavailable" in update.message.reply_text.call_args.args[0]
    backend.chat.assert_not_awaited()


@pytest.mark.parametrize("state", ["waiting_memory_reserve", "waiting_disk_reserve"])
def test_known_local_reserve_wait_checks_binding_without_taking_torch(native_caller, monkeypatch, state):
    from hub._services.chat import local_resource_reserve as reserve

    control, _, backend, _ = native_caller
    migrate()
    receipt = _reserve_receipt(state, admitted=False, enforced=True, retryable=True)
    monkeypatch.setattr(reserve, "probe", AsyncMock(return_value=receipt))
    assert asyncio.run(control._admit_chat_for_compute("12345")) == (backend, "qwen3.8:27b-mlx", True)
    assert not HostInferenceGate().status()["active"]
    backend.chat.assert_not_awaited()


@pytest.mark.parametrize("state", ["unknown_model_observation", "unknown_resources"])
def test_unknown_target_receipt_denies_compute_pause(native_caller, monkeypatch, state):
    from hub._services.chat import local_resource_reserve as reserve

    control, _, backend, _ = native_caller
    migrate()
    receipt = _reserve_receipt(state, admitted=False, enforced=True, retryable=True)
    monkeypatch.setattr(reserve, "probe", AsyncMock(return_value=receipt))
    with pytest.raises(reserve.LocalReserveError, match=state):
        asyncio.run(control._admit_chat_for_compute("12345"))
    backend.chat.assert_not_awaited()


def test_metadata_cloud_alias_requires_no_local_model_binding_or_torch(native_caller, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve

    control, _, backend, _ = native_caller
    # No migration: an actual metadata-confirmed external target needs no slot.
    monkeypatch.setattr(reserve, "probe", AsyncMock(return_value=_reserve_receipt(
        "external_target", admitted=True, enforced=False, retryable=False, model="qwen3.8:27b-mlx")))
    assert asyncio.run(control._admit_chat_for_compute("12345")) == (backend, "qwen3.8:27b-mlx", False)
    assert not HostInferenceGate().status()["active"]
    backend.chat.assert_not_awaited()


def test_empty_dialog_does_not_rebind_profile_during_metadata_probe(native_caller, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve

    control, runtime, backend, _ = native_caller
    migrate()
    async def change_profile(*args):
        config = slots.load_slots_config()
        config["slots"]["buddha_connector"]["providers"]["telegram"]["model"] = "changed:8b"
        slots.save_slots_config(config)
        return _reserve_receipt(
            "ready", admitted=True, enforced=True, retryable=False, model="telegram:8b")
    monkeypatch.setattr(reserve, "probe", change_profile)
    with pytest.raises(RuntimeError, match="[Kk]onfiguration"):
        asyncio.run(control._admit_chat_for_compute("12345"))
    assert runtime.sessions["12345"].model == "qwen3.8:27b-mlx"
    backend.chat.assert_not_awaited()


@pytest.mark.parametrize("model", ["remote-alias", "remote:cloud"])
@pytest.mark.parametrize("broker_enabled", [False, True])
def test_native_cloud_handler_ignores_local_compute_without_pausing_jobs(
        native_caller, monkeypatch, model, broker_enabled):
    from hub._services.chat import local_resource_reserve as reserve
    from hub._services.chat import resource_host_client as broker

    control, runtime, backend, _ = native_caller
    config = slots.load_slots_config()
    config["slots"]["buddha_connector"]["providers"]["telegram"]["model"] = model
    config["slots"]["buddha_connector"]["allow_tools"] = False
    slots.save_slots_config(config)
    # No local registry; the selected target is genuinely external.
    monkeypatch.setattr(reserve, "probe", AsyncMock(return_value=_reserve_receipt(
        "external_target", admitted=True, enforced=False, retryable=False, model=model)))
    backend.chat = AsyncMock(return_value={"content": "cloud answer"})
    runtime.compute_gate = control._compute_lock_blocks
    monkeypatch.setattr(runtime, "_memory_hook", lambda: None)
    monkeypatch.setattr(control, "HAS_COMPUTE_LOCK", True)
    monkeypatch.setattr(control, "CONFIG", {**control.CONFIG, "compute_lock": {"enabled": True}})
    monkeypatch.setattr(control, "check_compute_active", lambda **kwargs: (True, {}))
    monkeypatch.setattr(control, "get_fackel_preference", lambda: "compute")
    monkeypatch.setattr(control, "_owner_check", lambda update: True)
    monkeypatch.setattr(control, "_keep_typing", AsyncMock())
    monkeypatch.setattr(control, "_pending_actions", {})
    def forbidden(*args, **kwargs):
        pytest.fail("An external model must not change local compute jobs or inference flags")
    if broker_enabled:
        monkeypatch.setenv("BACH_RESOURCE_BROKER_CONFIG", "/fixture/unneeded-resource-host.json")
    else:
        monkeypatch.delenv("BACH_RESOURCE_BROKER_CONFIG", raising=False)
    monkeypatch.setattr(broker, "load_verified", forbidden)
    monkeypatch.setattr(control, "pause_compute_jobs", forbidden)
    monkeypatch.setattr(control, "write_session_flag", forbidden)
    monkeypatch.setattr(control, "set_inferenz_active", forbidden)
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=12345),
        message=SimpleNamespace(text="Auftrag", reply_text=AsyncMock()),
    )
    asyncio.run(control.handle_message(update, object()))
    backend.chat.assert_awaited_once()
    assert not HostInferenceGate().status()["active"]
    assert not control._pending_actions
    assert "cloud answer" in update.message.reply_text.call_args.args[0]



def test_core_profile_rebind_dispatches_only_the_atomically_bound_local_target(native_caller):
    _control, runtime, backend, _ = native_caller
    current = migrate()
    current = models.configure_model_socket(
        current["configuration_version"], {"backend": "ollama", "model": "changed:8b"}
    )
    slots.change_core_system_agent(
        "buddha_chat", current["configuration_version"],
        {"backend": "ollama", "model": "changed:8b", "model_fallbacks": []},
    )

    proof = models.require_model_binding("buddha_chat", "ollama", "changed:8b")
    assert proof["agent_id"] == "buddha_chat"
    assert slots.get_system_slot("buddha_chat")["model"] == "changed:8b"
    assert asyncio.run(local_call(runtime, backend, "buddha_chat", "changed:8b")) == "answer"
    backend.chat.assert_awaited_once()
    assert not HostInferenceGate().status()["active"]


@pytest.mark.parametrize("confirmed_partial", [False, True])
@pytest.mark.parametrize("entrypoint", ["automatic", "confirmation"])
def test_unconfirmed_compute_pause_never_dispatches_chat(
        native_caller, monkeypatch, confirmed_partial, entrypoint):
    from hub import compute_lock
    import time

    control, runtime, backend, _ = native_caller
    owned = compute_lock._PausedJobs(
        [101] if confirmed_partial else [],
        [{"pid": 101, "create_time": 100.0, "pause_id": "a" * 32}] if confirmed_partial else [])
    refusal = compute_lock.ComputePauseError("pause_signal_unconfirmed", owned)
    pauses, recoveries = [], []
    def failed_pause(status):
        pauses.append(status)
        raise refusal
    def recover(**kwargs):
        recoveries.append(kwargs)
        return []
    process = AsyncMock()
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(control, "_admit_chat_for_compute",
                        AsyncMock(return_value=(backend, "selected-model", True)))
    monkeypatch.setattr(control, "_owner_check", lambda _update: True)
    monkeypatch.setattr(control, "_compute_lock_enabled", lambda *_args: True)
    monkeypatch.setattr(control, "check_compute_active", lambda **_kwargs: (
        True, {"active_compute_jobs": [{"pid": 101}]}))
    monkeypatch.setattr(control, "get_fackel_preference", lambda: "ollama")
    monkeypatch.setattr(control, "pause_compute_jobs", failed_pause)
    monkeypatch.setattr(control, "recover_paused_jobs", recover)
    monkeypatch.setattr(control, "has_pending_compute_pauses", lambda: confirmed_partial)
    monkeypatch.setattr(control, "_pending_actions", {})
    monkeypatch.setattr(control, "write_session_flag",
                        lambda *_args, **_kwargs: pytest.fail("failed pause cannot start an inference session"))
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=12345),
        message=SimpleNamespace(text="Auftrag", reply_text=AsyncMock()))
    if entrypoint == "confirmation":
        control._pending_actions["12345"] = {
            "status": {"active_compute_jobs": [{"pid": 101}]},
            "text": "Auftrag", "timestamp": time.time()}
        assert asyncio.run(control._handle_pending_action("12345", "JA", update))
    else:
        asyncio.run(control.handle_message(update, object()))
    assert len(pauses) == 1
    process.assert_not_awaited()
    assert "Anfrage wurde nicht gestartet" in update.message.reply_text.call_args.args[0]
    if confirmed_partial:
        assert len(recoveries) == 1 and recoveries[0]["paused_pids"] is owned
        assert recoveries[0]["ollama_url"] == backend.base_url
    else:
        assert recoveries == []


@pytest.mark.parametrize("confirmed_partial", [False, True])
def test_cli_worker_returns_task_without_model_call_when_compute_pause_is_unconfirmed(
        native_caller, tmp_path, monkeypatch, confirmed_partial):
    from contextlib import nullcontext
    from hub import compute_lock
    from hub._services import agents_heart, fackel
    from hub._services.chat import task_runner, worker

    control, runtime, backend, _ = native_caller
    owned = compute_lock._PausedJobs(
        [101] if confirmed_partial else [],
        [{"pid": 101, "create_time": 100.0, "pause_id": "a" * 32}] if confirmed_partial else [])
    refusal = compute_lock.ComputePauseError("pause_signal_unconfirmed", owned)
    commands, recoveries, finished = [], [], []
    process = AsyncMock()
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(runtime, "get_session",
                        lambda _chat: SimpleNamespace(model="test:model", backend=backend))
    monkeypatch.setattr(control, "legacy_worker_binding", lambda _chat: nullcontext())
    monkeypatch.setattr(control, "_global_defaults", {})
    monkeypatch.setattr(slots, "get_slot", lambda _slot: {"enabled": True})
    monkeypatch.setattr(slots, "is_slot_paused", lambda _slot: False)
    monkeypatch.setattr(task_runner, "offene_tasks",
                        lambda *_args, **_kwargs: [{"id": 7, "title": "Synthetic compute-pause admission"}])
    monkeypatch.setattr(task_runner, "markiere_erledigt",
                        lambda *_args: pytest.fail("failed pause cannot complete work"))
    monkeypatch.setattr(fackel, "passt", lambda **_kwargs: True)
    monkeypatch.setattr(compute_lock, "check_compute_active",
                        lambda: (True, {"active_compute_jobs": [{"pid": 101}]}))
    monkeypatch.setattr(compute_lock, "get_fackel_preference", lambda: "ollama")
    def failed_pause(_status):
        raise refusal
    monkeypatch.setattr(compute_lock, "pause_compute_jobs", failed_pause)
    monkeypatch.setattr(compute_lock, "recover_paused_jobs",
                        lambda **kwargs: recoveries.append(kwargs) or [])
    monkeypatch.setattr(compute_lock, "resume_compute_jobs",
                        lambda *_args: pytest.fail("a failed partial pause cannot enter unconditional finally resume"))
    monkeypatch.setattr(agents_heart, "begin_assignment", lambda **_kwargs: object())
    monkeypatch.setattr(agents_heart, "finish_assignment",
                        lambda *_args, **kwargs: finished.append(kwargs))
    def command(argv, **_kwargs):
        commands.append(argv)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(worker.subprocess, "run", command)
    monkeypatch.setattr(worker, "state_schreiben", lambda *_args: True)
    monkeypatch.setattr(worker.sys, "path", list(worker.sys.path))
    monkeypatch.chdir(tmp_path)
    assert worker.main(["--category", "synthetic", "--workdir", str(tmp_path / "work"),
                        "--model", "test:model", "--db", str(tmp_path / "unused.db"),
                        "--einmal"]) == 1
    process.assert_not_awaited()
    assert [argv[3] for argv in commands] == ["claim", "release"]
    assert finished[-1]["status"] == "error"
    assert finished[-1]["reason"] == "ComputePauseError"
    if confirmed_partial:
        assert len(recoveries) == 1 and recoveries[0]["paused_pids"] is owned
    else:
        assert recoveries == []


@pytest.mark.parametrize("resumed", [[], [101]])
def test_startup_recovery_keeps_pending_pauses_visible(native_caller, monkeypatch, capsys, resumed):
    control, _, _, _ = native_caller
    monkeypatch.setattr(control, "recover_paused_jobs", lambda: resumed)
    monkeypatch.setattr(control, "has_pending_compute_pauses", lambda: True)
    control._recover_compute_at_startup()
    output = capsys.readouterr().out
    assert "Recovery ausstehend" in output
    assert "kein Crash-Recovery" not in output


def test_telegram_handle_message_warms_cold_connector_model_before_process(native_caller, monkeypatch):
    from hub import compute_lock
    from hub._services.chat import buddha_cold_start as cold, local_resource_reserve as reserve

    control, runtime, backend, _ = native_caller
    config = slots.load_slots_config()
    config["slots"]["buddha_connector"].pop("enabled", None)
    slots.save_slots_config(config)
    migrate()

    resident = {"value": False}
    events = []

    async def cold_aware_probe(_backend, model):
        if resident["value"]:
            return _reserve_receipt("ready", admitted=True, enforced=True, model=model)
        return _reserve_receipt("waiting_memory_reserve", admitted=False, retryable=True, model=model)

    async def fake_cold_probe(_backend, model, *, chat_id, slot_reader):
        slot = slot_reader()
        assert slot["id"] == "buddha_connector"
        assert chat_id == "595767047"
        events.append("probe_cold")
        return {
            "state": "ready",
            "admitted": True,
            "capacity_basis": "cold_start_monitored",
            "cold_start": {"enabled": True, "max_load_seconds": 30},
            "model": model,
        }

    async def fake_warm(_backend, model, *, chat_id, slot_reader, deadline=None, **_kwargs):
        assert slot_reader()["id"] == "buddha_connector"
        assert chat_id == "595767047"
        assert deadline is not None
        events.append("warm")
        resident["value"] = True
        return {"state": "loaded", "_deadline": deadline}

    async def fake_process(prompt, chat_id, **_kwargs):
        assert resident["value"] is True
        assert prompt == "Hi bist du erreichbar Buddha ?"
        assert chat_id == "595767047"
        events.append("process")
        return "Ja, bin da."

    monkeypatch.setattr(reserve, "probe", cold_aware_probe)
    monkeypatch.setattr(runtime, "probe_chat_cold_start", fake_cold_probe, raising=False)
    monkeypatch.setattr(runtime, "warm_chat_ollama_model", fake_warm, raising=False)
    monkeypatch.setattr(runtime, "process", fake_process)
    monkeypatch.setattr(compute_lock, "get_fackel_preference", lambda **_kw: "ollama")
    monkeypatch.setattr(cold, "_COOLDOWN", {"until": 0.0})
    monkeypatch.setattr(control, "_owner_check", lambda _update: True)
    monkeypatch.setattr(control, "_compute_lock_enabled", lambda *_args: False)
    monkeypatch.setattr(control, "_keep_typing", AsyncMock())
    monkeypatch.setattr(control, "_pending_actions", {})

    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=595767047),
        message=SimpleNamespace(text="Hi bist du erreichbar Buddha ?", reply_text=AsyncMock()),
    )
    asyncio.run(control.handle_message(update, object()))

    assert events == ["probe_cold", "warm", "process"]
    update.message.reply_text.assert_awaited_once_with("Ja, bin da.")


def test_telegram_handle_message_fails_fast_when_cold_start_unavailable(native_caller, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve

    control, runtime, _backend, _ = native_caller
    migrate()

    async def blocked_probe(_backend, model):
        return _reserve_receipt("waiting_memory_reserve", admitted=False, retryable=True, model=model)

    process = AsyncMock()
    warm = AsyncMock(side_effect=AssertionError("warmup must not run when cold start is denied"))
    monkeypatch.setattr(reserve, "probe", blocked_probe)
    monkeypatch.setattr(runtime, "probe_chat_cold_start", AsyncMock(return_value={
        "state": "waiting_memory_reserve", "admitted": False}), raising=False)
    monkeypatch.setattr(runtime, "warm_chat_ollama_model", warm, raising=False)
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(control, "_owner_check", lambda _update: True)
    monkeypatch.setattr(control, "_compute_lock_enabled", lambda *_args: False)
    monkeypatch.setattr(control, "_keep_typing", AsyncMock())
    monkeypatch.setattr(control, "_pending_actions", {})

    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=595767047),
        message=SimpleNamespace(text="Hi Buddha", reply_text=AsyncMock()),
    )
    asyncio.run(control.handle_message(update, object()))

    process.assert_not_awaited()
    warm.assert_not_called()
    assert "Speicherreserve" in update.message.reply_text.await_args.args[0]


def test_telegram_handle_message_resumes_auto_paused_compute_jobs_if_warmup_fails(native_caller, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve

    control, runtime, _backend, _ = native_caller
    migrate()

    async def blocked_probe(_backend, model):
        return _reserve_receipt("waiting_memory_reserve", admitted=False, retryable=True, model=model)

    process = AsyncMock()
    resumed_calls = []
    monkeypatch.setattr(reserve, "probe", blocked_probe)
    monkeypatch.setattr(runtime, "probe_chat_cold_start", AsyncMock(return_value={
        "state": "ready", "admitted": True, "capacity_basis": "cold_start_monitored",
        "cold_start": {"enabled": True, "max_load_seconds": 30}}), raising=False)
    monkeypatch.setattr(runtime, "warm_chat_ollama_model",
                        AsyncMock(return_value={"state": "cold_start_aborted"}), raising=False)
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(control, "_owner_check", lambda _update: True)
    monkeypatch.setattr(control, "_compute_lock_enabled", lambda *_args: True)
    monkeypatch.setattr(control, "check_compute_active", lambda **_kw: (True, {"active_compute_jobs": [{"pid": 101}]}))
    monkeypatch.setattr(control, "get_fackel_preference", lambda: "ollama")
    monkeypatch.setattr(control, "pause_compute_jobs", lambda _status: [101])
    monkeypatch.setattr(control, "resume_compute_jobs", lambda pids: resumed_calls.append(list(pids)) or list(pids))
    monkeypatch.setattr(control, "has_pending_compute_pauses", lambda: False)
    monkeypatch.setattr(control, "write_session_flag", lambda *_a, **_kw: None)
    monkeypatch.setattr(control, "set_inferenz_active", lambda *_a, **_kw: None)
    monkeypatch.setattr(control, "_keep_typing", AsyncMock())
    monkeypatch.setattr(control, "_pending_actions", {})

    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=595767047),
        message=SimpleNamespace(text="Hi Buddha", reply_text=AsyncMock()),
    )
    asyncio.run(control.handle_message(update, object()))

    process.assert_not_awaited()
    assert resumed_calls == [[101]]
    replies = [call.args[0] for call in update.message.reply_text.await_args_list]
    assert any("nicht sicher laden" in msg for msg in replies)
    assert any("Bestätigt fortgesetzt: 1 Compute-Jobs" in msg for msg in replies)


def test_telegram_handle_message_aborts_if_binding_changed_during_warmup(native_caller, monkeypatch):
    from hub._services.chat import local_resource_reserve as reserve

    control, runtime, backend, _ = native_caller
    migrate()

    resident = {"value": False}

    async def probe(_backend, model):
        if resident["value"]:
            return _reserve_receipt("ready", admitted=True, enforced=True, model=model)
        return _reserve_receipt("waiting_memory_reserve", admitted=False, retryable=True, model=model)

    async def warm(_backend, model, **_kwargs):
        resident["value"] = True
        return {"state": "loaded"}

    orig_snapshot = control._snapshot_chat_backend

    def mutated_snapshot(chat_id, **kwargs):
        if kwargs.get("read_only"):
            return backend, "other:model"
        return orig_snapshot(chat_id, **kwargs)

    process = AsyncMock()
    monkeypatch.setattr(reserve, "probe", probe)
    monkeypatch.setattr(runtime, "probe_chat_cold_start", AsyncMock(return_value={
        "state": "ready", "admitted": True, "capacity_basis": "cold_start_monitored",
        "cold_start": {"enabled": True, "max_load_seconds": 30}}), raising=False)
    monkeypatch.setattr(runtime, "warm_chat_ollama_model", warm, raising=False)
    monkeypatch.setattr(control, "_snapshot_chat_backend", mutated_snapshot)
    monkeypatch.setattr(runtime, "process", process)
    monkeypatch.setattr(control, "_owner_check", lambda _update: True)
    monkeypatch.setattr(control, "_compute_lock_enabled", lambda *_args: False)
    monkeypatch.setattr(control, "_keep_typing", AsyncMock())
    monkeypatch.setattr(control, "_pending_actions", {})

    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=595767047),
        message=SimpleNamespace(text="Hi Buddha", reply_text=AsyncMock()),
    )
    asyncio.run(control.handle_message(update, object()))

    process.assert_not_awaited()
    assert "Modellbindung hat sich beim Laden geändert" in update.message.reply_text.await_args.args[0]
