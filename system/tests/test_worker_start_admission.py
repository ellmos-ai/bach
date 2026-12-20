"""Observe actual native admission/worker lifetime without live inference."""
import importlib
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest
from system.tests.test_task_lease_client import mem_db
from system.tests.test_worker_lease_supervision import binding as leased_binding

from hub._services.chat.chat_runtime import ChatSession
from hub._services.chat.slots_config import initialize_slots_config, add_worker, get_worker_slot, update_slot


@pytest.mark.parametrize("backend, tools, code_capability, custom_prompt", [
    ("ollama", ["task_manage"], False, None),
    ("ollama-cloud", ["task_manage"], False, None),
    ("ollama", ["task_manage", "start_task_worktree"], True, None),
    ("ollama", ["task_manage"], False, "RESUME_THIS_RUN_ONLY"),
])
def test_explicit_once_scope_precedes_model_dispatch(
    admission, leased_binding, monkeypatch, backend, tools, code_capability, custom_prompt,
):
    from hub import worker_git
    from hub._services.chat import worker_write_guard

    control, worker = admission
    update_slot(worker["id"], {"task_id": leased_binding.task_id,
        "allowed_tools": tools, "allow_tools": True, "task_prompt": "STORED_DEFAULT_ASSIGNMENT"})
    session = ChatSession()
    session.custom_system_prompt = "System instruction: STORED_DEFAULT_ASSIGNMENT"
    original_system_prompt = session.custom_system_prompt
    monkeypatch.setattr(control.runtime, "get_session", lambda *_args: session)
    observed = []
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *_args: leased_binding)
    monkeypatch.setattr(control, "begin_assignment", lambda **kwargs: kwargs)
    monkeypatch.setattr(control, "finish_assignment", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(control.runtime, "session_store", object())
    monkeypatch.setattr(control.runtime, "clear_session", lambda *_args, **_kwargs: None)
    def start(task_id, **kwargs):
        observed.append(("start", task_id, kwargs))
        return object()
    def scope(binding, **_kwargs):
        task_id = binding.task_id
        observed.append(("scope", task_id))
        return {"availability": "available", "task_id": task_id,
            "branch": f"refs/heads/bach-task/{task_id}",
            "source_pin": {"verified_public_main": "pinned"} if code_capability else None}
    async def process(prompt, *_args, **_kwargs):
        observed.append(("model", prompt, session.custom_system_prompt))
        return "Teilstand ohne Ergebnisabgabe"
    monkeypatch.setattr(worker_git, "start_task_worktree", start)
    monkeypatch.setattr(worker_write_guard, "snapshot_task_start_scope", scope)
    monkeypatch.setattr(control.runtime, "process", process)
    monkeypatch.setattr(control, "_snapshot_chat_backend",
        lambda *_args, **_kwargs: (object(), backend))

    response, code = control.start_worker_execution(worker["id"],
        start_request_id="7" * 32, custom_prompt=custom_prompt)
    assert code in {200, 202} and response["execution"]["worker_thread_started"] is True
    run = control._WORKER_EXECUTIONS[worker["id"]]
    run.thread.join(5)
    assert not run.thread.is_alive()
    # The run ends without submission: one reminder turn in the same lease (T-20261205-605772858).
    assert [item[0] for item in observed] == ["start", "scope", "model", "model"]
    assert observed[3][1].startswith(control._DELIVERY_NUDGE_PROMPT)
    assert observed[0][1] == leased_binding.task_id
    assert observed[0][2]["base_branch"] == "main"
    assert observed[0][2]["worker_task_binding"] is leased_binding
    assert observed[0][2]["require_task_binding"] is True
    assert observed[0][2]["task_code_capability"] is code_capability
    assert leased_binding._client.task_result_snapshot(leased_binding.task_id)["result"] is None
    _, model_prompt, system_prompt = observed[2]
    if custom_prompt:
        assert custom_prompt in model_prompt
        assert custom_prompt not in system_prompt
        assert "STORED_DEFAULT_ASSIGNMENT" not in system_prompt
        assert system_prompt
    else:
        assert system_prompt == original_system_prompt
    assert session.custom_system_prompt == original_system_prompt
    assert get_worker_slot(worker["id"])["task_prompt"] == "STORED_DEFAULT_ASSIGNMENT"


@pytest.mark.parametrize("failure", ["start", "scope"])
def test_explicit_once_scope_failure_stops_before_model(
    admission, leased_binding, monkeypatch, failure,
):
    from hub import worker_git
    from hub._services.chat import worker_write_guard

    control, worker = admission
    update_slot(worker["id"], {"task_id": leased_binding.task_id,
        "allowed_tools": ["task_manage"], "allow_tools": True})
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *_args: leased_binding)
    monkeypatch.setattr(control, "begin_assignment", lambda **kwargs: kwargs)
    monkeypatch.setattr(control, "finish_assignment", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(control.runtime, "session_store", object())
    monkeypatch.setattr(control.runtime, "clear_session", lambda *_args, **_kwargs: None)
    def start(*_args, **_kwargs):
        if failure == "start":
            raise RuntimeError("private path and token must stay hidden")
        return object()
    monkeypatch.setattr(worker_git, "start_task_worktree", start)
    monkeypatch.setattr(worker_write_guard, "snapshot_task_start_scope",
        lambda *_args, **_kwargs: {"availability": "unavailable", "reason": "registration_unavailable"})
    async def forbidden(*_args, **_kwargs):
        pytest.fail("No model dispatch after missing task scope")
    monkeypatch.setattr(control.runtime, "process", forbidden)

    response, code = control.start_worker_execution(worker["id"],
        start_request_id="8" * 32)
    assert code in {200, 202} and response["execution"]["worker_thread_started"] is True
    run = control._WORKER_EXECUTIONS[worker["id"]]
    run.thread.join(5)
    assert not run.thread.is_alive()
    assert leased_binding._client.task_result_snapshot(leased_binding.task_id)["result"] is None
    assert not leased_binding.reviewed_task_ids and not leased_binding.completed_task_ids


def test_implicit_once_tools_keep_existing_start_path(
    leased_binding, monkeypatch,
):
    from hub import worker_git
    from hub._services.chat import telegram_chat as control
    monkeypatch.setattr(worker_git, "start_task_worktree",
        lambda *_args, **_kwargs: pytest.fail("Codefähiger Lauf braucht seinen eigenen Source-Guard"))
    control._prepare_bound_task_scope(leased_binding,
        {"type": "once", "allowed_tools": None})


@pytest.mark.parametrize("worker_type", ["once", "continuous", "persistent"])
def test_bound_task_scope_precedes_model_for_every_worker_type(
    leased_binding, monkeypatch, worker_type,
):
    # BACH #2215: a continuous text worker without a task tree left its
    # simple_task result in review forever (scope_not_recorded).
    from hub import worker_git
    from hub._services.chat import telegram_chat as control
    from hub._services.chat import worker_write_guard
    started = []
    monkeypatch.setattr(worker_git, "start_task_worktree",
        lambda task_id, **kwargs: started.append((task_id, kwargs["task_code_capability"])))
    monkeypatch.setattr(worker_write_guard, "snapshot_task_start_scope", lambda binding, **_kwargs: {
        "availability": "available", "task_id": binding.task_id,
        "branch": f"refs/heads/bach-task/{binding.task_id}", "source_pin": None})
    control._prepare_bound_task_scope(leased_binding,
        {"type": worker_type, "allowed_tools": ["task_manage"]})
    assert started == [(leased_binding.task_id, False)]


def test_result_only_preflight_offers_bound_submission_schema_without_worktree(
    mem_db, monkeypatch, tmp_path,
):
    from hub import worker_git
    from hub._services.chat import telegram_chat as control, worker_repo_registry
    from hub._services.chat.chat_runtime import ChatRuntime
    from hub._services.chat.worker_lease_binding import WorkerLeaseBinding
    from hub._services.llm.model_backend import OllamaBackend
    from hub._services.task_lease_client import TaskLeaseClient

    home = tmp_path.resolve() / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("BACH_TASK_LEASE_CREATOR_WINDOW", "0")
    registry = worker_repo_registry.registry_path()
    registry.parent.mkdir(parents=True, mode=0o700)
    registry.write_text('{"schema":"bach.worker-repo-registry.v1","repositories":{},"tasks":{}}', encoding="utf-8")
    registry.chmod(0o600)
    monkeypatch.setattr(worker_git, "start_task_worktree",
        lambda *_args, **_kwargs: pytest.fail("Result-only task must not create a Git worktree"))
    profile = {"id": "document-worker", "type": "once", "allowed_tools": ["task_manage"]}
    task_id = mem_db.execute("INSERT INTO tasks (title, status) VALUES (?, ?)",
                             ("Draft a document", "pending")).lastrowid
    mem_db.commit()
    client = TaskLeaseClient(conn=mem_db)

    def acquire_next(worker):
        return WorkerLeaseBinding.acquire_next(
            client, worker, worker_id=f"{worker['id']}@local", host="local",
            generation="document-run", is_current=lambda: True, stop_event=threading.Event(),
        )

    assert acquire_next(profile) is None
    mem_db.execute("UPDATE tasks SET assigned_slot = ?, assigned_to = ? WHERE id = ?",
                   (profile["id"], "user", task_id))
    mem_db.commit()
    assert acquire_next({**profile, "id": "other-worker"}) is None
    snapshot = client.task_snapshot(task_id)
    assert WorkerLeaseBinding._repository_rejection_reason(
        {**snapshot, "github_pr_review_required": True}, profile
    ) == "repository_unverified"

    binding = acquire_next(profile)
    assert binding is not None and binding.task_id == task_id
    backend = OllamaBackend()
    runtime = ChatRuntime(backend)
    session = ChatSession()
    session.worker_task_binding = binding
    session.allowed_tools = {"task_manage"}
    session.allow_tools = True
    session.mode = "safe"

    def schema(*, completion_reserve=False):
        tools = runtime._bound_worker_tools_for_request(
            session, backend, enabled=True, completion_reserve=completion_reserve)
        assert [tool["function"]["name"] for tool in tools] == ["task_manage"]
        return tools[0]["function"]["parameters"]

    try:
        original = schema()
        assert original["required"] == ["action"]
        assert "update" in original["properties"]["action"]["enum"]
        control._prepare_bound_task_scope(binding, profile)
        offered = schema()
        submit_fields = ["action", "task_id", "result", "complete"]
        assert offered["properties"]["task_id"] == {"type": "integer", "enum": [task_id]}
        assert offered["properties"]["complete"]["type"] == "boolean"
        assert "default" not in offered["properties"]["complete"]
        assert offered["properties"]["result"]["minLength"] == 1
        assert offered["properties"]["result"]["pattern"] == r"\S"
        assert offered["additionalProperties"] is False
        by_action = {option["properties"]["action"]["enum"][0]: option for option in offered["oneOf"]}
        assert set(by_action) == {"submit_result", "detail", "list"}
        assert by_action["submit_result"]["required"] == submit_fields
        assert by_action["detail"]["required"] == ["task_id"]
        assert by_action["list"].get("required") is None

        reserve = schema(completion_reserve=True)
        assert reserve["properties"]["action"]["enum"] == ["submit_result"]
        assert reserve["required"] == submit_fields
        assert "oneOf" not in reserve

        session.allowed_tools = set()
        assert runtime._bound_worker_tools_for_request(session, backend, enabled=True) == []
        session.allowed_tools = {"task_manage"}
        session.worker_task_binding = None
        assert schema() == original
    finally:
        binding.return_lease()
    session.worker_task_binding = binding
    assert runtime._bound_worker_tools_for_request(session, backend, enabled=True) == []


def test_a11_cas_pinned_task_reaches_native_claim_with_own_worker_without_inference(
    admission, tmp_path, monkeypatch,
):
    """The explicit worker start claims only its CAS-pinned synthetic task."""
    import sqlite3
    import socket
    from hub._services.chat import slots_config as slots
    from hub._services.chat.worker_lease_binding import WorkerLeaseBinding
    from hub._services.task_lease_client import TaskLeaseClient
    from system.tests.test_task_lease_client import _init_db
    from hub._services.chat.worker_queue_preflight import QueuePreflight

    control, worker = admission
    db_path = tmp_path / "a11-task-lease.db"
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _init_db(conn)
    task_id = 2311
    conn.execute("""INSERT INTO tasks
        (id, title, status, assigned_to, assigned_slot, category, priority)
        VALUES (?, ?, 'pending', 'user', ?, 'INBOX', 'P1')""",
        (task_id, "A11 synthetic continuation", worker["id"]))
    conn.commit()
    client = TaskLeaseClient(conn=conn)

    before = slots.worker_configuration_snapshot(worker["id"])
    after = slots.change_worker_configuration(worker["id"], before["configuration_version"],
                                               {"task_id": task_id})
    assert after["configuration"]["task_id"] == task_id
    assert after["configuration_version"] != before["configuration_version"]
    monkeypatch.setattr(control, "_native_task_client", lambda: client)

    def acquire(current, profile, physical_worker_id):
        host = socket.gethostname()
        def is_current():
            return (control._WORKER_CONTROLS.get(current.worker_id) is current
                    and not current.done_event.is_set())
        return WorkerLeaseBinding.acquire_next(
            client, profile, worker_id=f"{physical_worker_id}@{host}", host=host,
            generation=current.generation, is_current=is_current, stop_event=current.stop_event,
        )

    monkeypatch.setattr(control, "_acquire_worker_task", acquire)
    monkeypatch.setattr(control, "_preflight_worker_queue",
                        lambda *_args, **_kwargs: QueuePreflight(eligible=True, state="eligible"))
    monkeypatch.setattr(control, "_prepare_bound_task_scope", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(control, "begin_assignment", lambda **kwargs: kwargs)
    monkeypatch.setattr(control, "finish_assignment", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(control.runtime, "session_store", object())
    monkeypatch.setattr(control.runtime, "clear_session", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(control, "_snapshot_chat_backend", lambda *_args, **_kwargs: (object(), "synthetic-local"))
    claimed = []

    async def no_inference(*_args, **_kwargs):
        current = control._WORKER_CONTROLS[worker["id"]]
        binding = current.task_binding
        assert binding is not None
        binding.assert_active()
        claimed.append((binding.task_id, binding._ack.fence))
        current.stop_event.set()
        return "No provider or model was invoked."

    monkeypatch.setattr(control.runtime, "process", no_inference)
    try:
        for request_id in ("a" * 32, "b" * 32):
            response, status = control.start_worker_execution(worker["id"], start_request_id=request_id)
            assert status in {200, 202}
            assert response["execution"]["worker_thread_started"] is True
            execution = control._WORKER_EXECUTIONS[worker["id"]]
            execution.thread.join(5)
            assert not execution.thread.is_alive()
            assert len(claimed) == (1 if request_id[0] == "a" else 2)
            assert client.read(task_id).leased is False
            assert client.task_result_snapshot(task_id)["result"] is None
        assert claimed == [(task_id, 1), (task_id, 2)]
        assert client.read(task_id).leased is False
        assert client.task_result_snapshot(task_id)["result"] is None
    finally:
        conn.close()


def test_scope_failure_logs_the_failed_check_without_leaking_details(
    leased_binding, monkeypatch, caplog,
):
    from hub import worker_git
    from hub._services.chat import telegram_chat as control

    def refuse(*_args, **_kwargs):
        raise RuntimeError("Task-Branch existiert bereits, ist aber nicht an diesen Worktree gebunden")
    monkeypatch.setattr(worker_git, "start_task_worktree", refuse)
    with caplog.at_level("WARNING", logger="bach.telegram_chat"):
        with pytest.raises(RuntimeError, match="nicht bestätigt"):
            control._prepare_bound_task_scope(leased_binding,
                {"type": "continuous", "allowed_tools": ["task_manage"]})
    assert "Task-Branch existiert bereits" in caplog.text

    def leak(*_args, **_kwargs):
        raise OSError("/Users/geheim/pfad")
    monkeypatch.setattr(worker_git, "start_task_worktree", leak)
    caplog.clear()
    with caplog.at_level("WARNING", logger="bach.telegram_chat"):
        with pytest.raises(RuntimeError):
            control._prepare_bound_task_scope(leased_binding,
                {"type": "continuous", "allowed_tools": ["task_manage"]})
    assert "OSError" in caplog.text and "geheim" not in caplog.text


@pytest.mark.parametrize("payload", [
    "pathlib_path", "reason_prefix", "multiple_args", "object_arg", "subclass", "empty",
])
def test_scope_failure_redacts_unknown_runtime_errors(
    request, monkeypatch, caplog, payload,
):
    from hub import worker_git
    from hub._services.chat import telegram_chat as control

    class PrivateRuntimeError(RuntimeError):
        pass

    class PrivatePayload:
        def __str__(self):
            pytest.fail("A diagnostic must not stringify an unknown exception payload")

    binding = request.getfixturevalue("leased_binding")
    marker = "REVIEW_PRIVATE_CANARY"
    errors = {
        "pathlib_path": RuntimeError(f"Symlink loop from 'C:/private/{marker}'"),
        "reason_prefix": RuntimeError(f"scope_unavailable {marker}"),
        "multiple_args": RuntimeError("scope_unavailable", marker),
        "object_arg": RuntimeError(PrivatePayload()),
        "subclass": PrivateRuntimeError(marker),
        "empty": RuntimeError(),
    }
    error = errors[payload]

    def refuse(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(worker_git, "start_task_worktree", refuse)
    with caplog.at_level("WARNING", logger="bach.telegram_chat"):
        with pytest.raises(RuntimeError, match="Task-Arbeitsbaum vor Modellstart nicht bestätigt"):
            control._prepare_bound_task_scope(binding,
                {"type": "continuous", "allowed_tools": ["task_manage"]})
    assert marker not in caplog.text
    assert "scope_unavailable" not in caplog.text
    assert type(error).__name__ in caplog.text


@pytest.mark.parametrize("failure", [False, True])
def test_continuous_scope_precedes_model_in_worker_loop(
    admission, leased_binding, monkeypatch, failure,
):
    from hub import worker_git
    from hub._services.chat import worker_write_guard

    control, _once_worker = admission
    worker = add_worker({"name": "Admission continuous", "type": "continuous"})
    update_slot(worker["id"], {"allowed_tools": ["task_manage"], "allow_tools": True})
    observed = []
    worker_controls = []
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *_args: leased_binding)
    monkeypatch.setattr(control, "begin_assignment", lambda **kwargs: kwargs)
    def finish(*_args, **kwargs):
        if kwargs.get("result") != "task_returned":
            return  # the role assignment closing on task acquisition
        observed.append(("finish", kwargs["result"], kwargs.get("reason")))
        worker_controls.append(control._WORKER_CONTROLS[worker["id"]])
        worker_controls[-1].stop_event.set()
    monkeypatch.setattr(control, "finish_assignment", finish)
    monkeypatch.setattr(control.runtime, "session_store", object())
    monkeypatch.setattr(control.runtime, "clear_session", lambda *_args, **_kwargs: None)
    def start(task_id, **kwargs):
        observed.append(("start", task_id, kwargs["task_code_capability"]))
        if failure:
            # e.g. an orphaned bach-task/<id> branch without its tree
            raise RuntimeError("Task-Branch existiert bereits")
    monkeypatch.setattr(worker_git, "start_task_worktree", start)
    monkeypatch.setattr(worker_write_guard, "snapshot_task_start_scope", lambda binding, **_kwargs: {
        "availability": "available", "task_id": binding.task_id,
        "branch": f"refs/heads/bach-task/{binding.task_id}", "source_pin": None})
    async def process(*_args, **_kwargs):
        observed.append(("model",))
        control._WORKER_CONTROLS[worker["id"]].stop_event.set()
        return "Teilstand ohne Ergebnisabgabe"
    monkeypatch.setattr(control.runtime, "process", process)
    monkeypatch.setattr(control, "_snapshot_chat_backend",
        lambda *_args, **_kwargs: (object(), "ollama-cloud"))

    response, code = control.start_worker_execution(worker["id"],
        start_request_id="9" * 32)
    assert code in {200, 202} and response["execution"]["worker_thread_started"] is True
    run = control._WORKER_EXECUTIONS[worker["id"]]
    run.thread.join(5)
    assert not run.thread.is_alive()
    assert observed[0] == ("start", leased_binding.task_id, False)
    assert leased_binding._client.task_result_snapshot(leased_binding.task_id)["result"] is None
    if not failure:
        assert observed[1] == ("model",)
        return
    # The background worker returns the task and stays available instead of erroring.
    assert observed[1:] == [("finish", "task_returned", "task_scope_unavailable")]
    assert leased_binding.closed
    actual = worker_controls[0]
    assert leased_binding.task_id not in actual.deferred_task_versions
    assert leased_binding.task_id in actual.scope_preparation_deferrals.combined(actual.deferred_task_versions)
    assert worker_controls[0].start_error != "runtime_error"


def test_scope_return_defers_the_same_task_version(mem_db):
    # The scope-failure path stores the snapshot version before return_lease;
    # the release must not change that version, or the worker would churn.
    from system.tests.test_task_lease_client import _insert_task
    from system.tests.test_task_lease_client_review import T0
    from hub._services.task_lease_client import TaskLeaseClient
    from hub._services.chat.worker_lease_binding import WorkerLeaseBinding
    first = _insert_task(mem_db, "Orphaned branch")
    second = _insert_task(mem_db, "Next")
    mem_db.execute("UPDATE tasks SET assigned_to='BACH'")
    mem_db.execute("UPDATE tasks SET priority='P1' WHERE id=?", (first,))
    mem_db.commit()
    client = TaskLeaseClient(conn=mem_db)
    args = dict(worker_id="physical-worker@HOST", host="HOST", generation="current",
                is_current=lambda: True, stop_event=threading.Event(), clock=lambda: T0)
    bound = WorkerLeaseBinding.acquire_next(client, {"id": "slot"}, **args)
    assert bound.task_id == first
    deferred = {first: bound.task_snapshot()["task_version"]}
    assert bound.return_lease() is True
    assert client.task_snapshot(first)["task_version"] == deferred[first]
    next_task = WorkerLeaseBinding.acquire_next(client, {"id": "slot"}, deferred_versions=deferred, **args)
    assert next_task.task_id == second


def test_unknown_worker_type_keeps_existing_start_path(leased_binding, monkeypatch):
    from hub import worker_git
    from hub._services.chat import telegram_chat as control
    monkeypatch.setattr(worker_git, "start_task_worktree",
        lambda *_args, **_kwargs: pytest.fail("Unbekannter Workertyp darf keinen Arbeitsbaum anlegen"))
    control._prepare_bound_task_scope(leased_binding,
        {"type": "chat", "allowed_tools": ["task_manage"]})


@pytest.mark.parametrize("reason", ["disabled", "missing", "unreadable"])
def test_pre_reservation_denial_has_correlated_no_admission_proof(admission, monkeypatch, reason):
    control, worker = admission
    def slot(_ident):
        if reason == "unreadable": raise ValueError("No config")
        return None if reason == "missing" else {**worker, "enabled": False}
    monkeypatch.setattr(control, "_execution_worker_slot", slot)
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: pytest.fail("No denied admission"))
    result, code = control.start_worker_execution(worker["id"], start_request_id="6" * 32,
        expected_service_instance=control._WORKER_SERVICE_INSTANCE)
    assert code in {403, 404, 503}
    assert result["admission"] == {"admitted": False, "worker_id": worker["id"],
        "start_request_id": "6" * 32, "service_instance": control._WORKER_SERVICE_INSTANCE}
    assert not control._WORKER_EXECUTIONS


@pytest.fixture
def admission(tmp_path, monkeypatch):
    control = importlib.import_module("hub._services.chat.telegram_chat")
    path = str(tmp_path / "slots.json")
    initialize_slots_config(path)
    from hub._services.chat import slots_config
    monkeypatch.setattr(slots_config, "DEFAULT_SLOTS_FILE", path)
    worker = add_worker({"name": "Admission", "type": "once"}, path)
    monkeypatch.setattr(control, "_WORKER_CONTROLS", {})
    monkeypatch.setattr(control, "_ACTIVE_WORKER_THREADS", {})
    monkeypatch.setattr(control, "_WORKER_EXECUTIONS", {}, raising=False)
    monkeypatch.setattr(control, "get_worker_slot", lambda ident: get_worker_slot(ident, path))
    monkeypatch.setattr(control, "update_slot", lambda ident, changes: update_slot(ident, changes, path))
    monkeypatch.setattr(control, "record_activity", lambda *args, **kw: None)
    monkeypatch.setattr(control, "_snapshot_chat_backend", lambda *args, **kw: (object(), "test-model"))
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *args: None)
    monkeypatch.setattr(control.runtime, "get_session", lambda ident: ChatSession())
    async def forbidden(*args, **kw): pytest.fail("No inference without actual Task Acquire")
    monkeypatch.setattr(control.runtime, "process", forbidden)
    return control, worker


def test_agent_manager_starts_dynamic_worker_through_actual_controller(admission, tmp_path, monkeypatch):
    import sqlite3
    from hub._services.agent_manage_service import AgentManager
    from hub._services.chat import slots_config
    control, worker = admission
    update_slot(worker["id"], {"mode": "safe", "allowed_tools": ["read_file"]})
    database = tmp_path / "canonical.db"
    with sqlite3.connect(database) as conn: conn.execute("CREATE TABLE fixture (id INTEGER)")
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)
    manager = AgentManager(db_path=database, execution_receipt=control.worker_execution_receipt,
        start_worker=control.start_worker_execution, local_provider=lambda slot: True, guard=lambda path: None)
    result = manager({"action": "start_local", "slot_id": worker["id"],
        "configuration_version": slots_config.core_system_agents_snapshot()["configuration_version"]},
        mode="safe", allowed_tools={"read_file"})
    assert result["execution"]["worker_thread_started"] is True
    execution = control._WORKER_EXECUTIONS[worker["id"]]
    execution.thread.join(3)
    receipt = control.worker_execution_receipt(worker["id"], result["execution"]["start_request_id"])
    assert receipt["terminal"] is True and receipt["completed_task_ids"] == []


def test_pending_role_admission_is_visible_and_serialized(admission, monkeypatch):
    control, worker = admission
    entered, release = threading.Event(), threading.Event()
    assignments, endings, results = [], [], []
    def begin(**kw):
        assignments.append(kw)
        entered.set()
        assert release.wait(10)
        return kw
    monkeypatch.setattr(control, "begin_assignment", begin)
    monkeypatch.setattr(control, "finish_assignment", lambda assignment, **kw: endings.append(kw))
    def start():
        try: results.append(control.start_worker_execution(worker["id"], start_request_id="a" * 32))
        except Exception as exc: results.append(exc)
    caller = threading.Thread(target=start)
    caller.start()
    try:
        assert entered.wait(2), results
        pending = control.worker_execution_receipt(worker["id"], "a" * 32)
        assert pending["state"] == "starting" and pending["terminal"] is False
        assert pending["worker_thread_started"] is False
        duplicate, code = control.start_worker_execution(worker["id"], start_request_id="b" * 32)
        assert code == 409 and duplicate["status"] == "starting"
        assert len(assignments) == 1
        same, code = control.start_worker_execution(worker["id"], start_request_id="a" * 32)
        assert code == 202 and same["execution"]["start_request_id"] == "a" * 32
        assert len(assignments) == 1
    finally:
        release.set()
        caller.join(3)
    assert not caller.is_alive() and results[0][1] == 200
    ctrl = control._WORKER_EXECUTIONS[worker["id"]]
    ctrl.thread.join(3)
    assert not ctrl.thread.is_alive()
    terminal = control.worker_execution_receipt(worker["id"], "a" * 32)
    assert terminal["state"] == "terminal" and terminal["terminal"] is True
    assert terminal["worker_thread_started"] is True
    assert terminal["completed_task_ids"] == []
    replay, code = control.start_worker_execution(worker["id"], start_request_id="a" * 32)
    assert code == 200 and replay["execution"]["terminal"] is True and len(assignments) == 1
    assert len(endings) == 1


def test_stop_during_role_admission_prevents_worker_launch(admission, monkeypatch):
    control, worker = admission
    entered, release = threading.Event(), threading.Event()
    results, endings, acquisitions = [], [], []
    def begin(**kw):
        entered.set()
        assert release.wait(10)
        return kw
    monkeypatch.setattr(control, "begin_assignment", begin)
    monkeypatch.setattr(control, "finish_assignment", lambda assignment, **kw: endings.append(kw))
    monkeypatch.setattr(control, "_WORKER_STOP_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *args: acquisitions.append(args))
    caller = threading.Thread(target=lambda: results.append(
        control.start_worker_execution(worker["id"], start_request_id="c" * 32)))
    caller.start()
    try:
        assert entered.wait(2)
        confirmed, updated, receipt, code = control._request_worker_revocation(
            worker["id"], worker, requested_status="paused")
        assert not confirmed and code == 409 and receipt["confirmed"] is False
    finally:
        release.set()
        caller.join(3)
    assert not caller.is_alive() and results[0][1] == 409
    terminal = control.worker_execution_receipt(worker["id"], "c" * 32)
    assert terminal["terminal"] is True and terminal["worker_thread_started"] is False
    assert terminal["worker_status"] == "paused"
    assert acquisitions == [] and endings[0]["status"] == "interrupted"


def test_unknown_thread_launch_cannot_be_retried(admission, monkeypatch):
    control, worker = admission
    starts = []
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: starts.append(kw) or kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: pytest.fail("Unknown physical launch"))
    class UnconfirmedThread:
        def __init__(self, **kw): pass
        def start(self): raise OSError("unconfirmed test launch")
        def is_alive(self): return False
    monkeypatch.setattr(control.threading, "Thread", UnconfirmedThread)
    result, code = control.start_worker_execution(worker["id"], start_request_id="d" * 32)
    assert code == 503 and "error" in result
    observed = control.worker_execution_receipt(worker["id"], "d" * 32)
    assert observed["state"] == "unconfirmed" and observed["terminal"] is False
    assert observed["worker_thread_started"] is None
    result, code = control.start_worker_execution(worker["id"], start_request_id="e" * 32)
    assert code == 409 and len(starts) == 1


def test_known_admission_denial_is_terminal_and_correlated(admission, monkeypatch):
    control, worker = admission
    calls = []
    def denied(**kw):
        calls.append(kw)
        raise ValueError("synthetic incomplete role")
    monkeypatch.setattr(control, "begin_assignment", denied)
    result, code = control.start_worker_execution(worker["id"], start_request_id="f" * 32)
    assert code == 400
    observed = control.worker_execution_receipt(worker["id"], "f" * 32)
    assert observed["terminal"] is True and observed["worker_thread_started"] is False
    with pytest.raises(ValueError):
        control.worker_execution_receipt(worker["id"], "0" * 32)
    result, code = control.start_worker_execution(worker["id"], start_request_id="f" * 32)
    assert code == 200 and len(calls) == 1


def test_worker_body_receipt_does_not_replace_actual_thread_termination(admission, monkeypatch):
    control, worker = admission
    real_thread = threading.Thread
    tail_entered, tail_release = threading.Event(), threading.Event()
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)
    def factory(target, **kw):
        def body():
            target()
            tail_entered.set()
            assert tail_release.wait(10)
        return real_thread(target=body, **kw)
    monkeypatch.setattr(control.threading, "Thread", factory)
    result, code = control.start_worker_execution(worker["id"], start_request_id="1" * 32)
    ctrl = control._WORKER_EXECUTIONS[worker["id"]]
    try:
        assert code == 200 and tail_entered.wait(2)
        assert ctrl.done_event.is_set() and ctrl.thread.is_alive()
        observed = control.worker_execution_receipt(worker["id"], "1" * 32)
        assert observed["state"] == "finishing" and observed["terminal"] is False
        owner, physical = control._active_worker_control(worker["id"])
        assert owner is ctrl and physical is ctrl.thread
        result, code = control.start_worker_execution(worker["id"], start_request_id="2" * 32)
        assert code == 409
    finally:
        tail_release.set()
        ctrl.thread.join(3)
    assert not ctrl.thread.is_alive()
    assert control.worker_execution_receipt(worker["id"], "1" * 32)["terminal"] is True


def test_start_service_instance_and_request_types_are_checked_before_role(admission, monkeypatch):
    control, worker = admission
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: pytest.fail("Uncorrelated admission"))
    result, code = control.start_worker_execution(worker["id"], start_request_id="3" * 32,
        expected_service_instance="0" * 32)
    assert code == 409 and result["error_code"] == "service_instance_conflict"
    for malformed in (True, "", "z" * 32, "a" * 33):
        assert control.start_worker_execution(worker["id"], start_request_id=malformed)[1] == 400
    assert control._WORKER_EXECUTIONS == {}


def test_execution_readback_requires_auth_and_exact_request(admission, monkeypatch):
    control, worker = admission
    handler = control.ControlHandler.__new__(control.ControlHandler)
    handler.path = "/api/workers/execution?id=" + worker["id"]
    responses = []
    monkeypatch.setattr(handler, "_json", lambda body, code=200: responses.append((body, code)))
    monkeypatch.setattr(handler, "_allow_control_request", lambda: False)
    handler.do_GET()
    assert responses == []
    monkeypatch.setattr(handler, "_allow_control_request", lambda: True)
    handler.do_GET()
    assert responses[-1][1] == 200 and responses[-1][0]["execution"]["state"] == "idle"
    assert responses[-1][0]["execution"]["service_instance"] == control._WORKER_SERVICE_INSTANCE
    handler.path += "&start_request_id=" + "4" * 32
    handler.do_GET()
    assert responses[-1][1] == 409


def test_missing_cleanup_after_thread_exit_is_unconfirmed(admission, monkeypatch):
    control, worker = admission
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)
    result, code = control.start_worker_execution(worker["id"], start_request_id="5" * 32)
    ctrl = control._WORKER_EXECUTIONS[worker["id"]]
    ctrl.thread.join(3)
    assert not ctrl.thread.is_alive()
    ctrl.done_event.clear()  # Simulate missing proof of the complete cleanup.
    observed = control.worker_execution_receipt(worker["id"], "5" * 32)
    assert observed["state"] == "unconfirmed" and observed["terminal"] is False


def _system_fixture_worker():
    from hub._services.chat import slots_config as slots
    result = slots.materialize_system_blueprint(811, 1,
        {"worker_type": "once", "model": "owned-local", "mode": "safe"},
        slots.core_system_agents_snapshot()["configuration_version"])
    return slots.get_system_slot(result["slot_id"])


@pytest.mark.parametrize("mutation", ["delete", "materialize"])
@pytest.mark.parametrize("versioned_start", [False, True])
def test_admission_invalidates_idle_mutation_before_worker_status_write(
        admission, monkeypatch, mutation, versioned_start):
    from hub._services.chat import slots_config as slots
    control, _ = admission
    worker = _system_fixture_worker()
    before = slots.core_system_agents_snapshot()["configuration_version"]
    entered, release = threading.Event(), threading.Event()
    results = []

    def begin(**kw):
        entered.set()
        assert release.wait(10)
        return kw

    monkeypatch.setattr(control, "begin_assignment", begin)
    monkeypatch.setattr(control, "finish_assignment", lambda *a, **kw: None)
    caller = threading.Thread(target=lambda: results.append(control.start_worker_execution(
        worker["id"], start_request_id="7" * 32,
        expected_configuration_version=before if versioned_start else None)))
    caller.start()
    try:
        assert entered.wait(3), results
        assert slots.get_system_slot(worker["id"])["status"] == "idle"
        assert slots.core_system_agents_snapshot()["configuration_version"] != before
        observed = control._system_slots_snapshot()
        current = next(a for a in observed["agents"] if a["id"] == worker["id"])
        assert current["execution"]["state"] == "starting"
        assert current["execution"]["terminal"] is False
        with pytest.raises(RuntimeError, match="configuration_version_conflict"):
            if mutation == "delete":
                slots.delete_system_slot(worker["id"], before)
            else:
                slots.materialize_system_blueprint(811, 2, {"worker_type": "once"}, before)
        assert slots.get_system_slot(worker["id"])["blueprint_version"] == 1
    finally:
        release.set()
        caller.join(3)
        execution = control._WORKER_EXECUTIONS.get(worker["id"])
        if execution and hasattr(execution.thread, "join"):
            execution.thread.join(3)
    assert not caller.is_alive() and results[0][1] == 200


def test_snapshot_waits_for_revision_and_ram_admission_publication(admission, monkeypatch):
    from hub._services.chat import slots_config as slots
    control, _ = admission
    worker = _system_fixture_worker()
    original = slots.worker_admission_transaction
    written, release, attempted, observed = (threading.Event() for _ in range(4))
    results, snapshots = [], []

    @contextmanager
    def transaction(*a, **kw):
        with original(*a, **kw) as advance:
            def held_advance():
                advance()
                written.set()
                assert release.wait(10)
            yield held_advance

    monkeypatch.setattr(slots, "worker_admission_transaction", transaction)
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: (_ for _ in ()).throw(ValueError("fixture denial")))

    def snapshot():
        attempted.set()
        snapshots.append(control._system_slots_snapshot())
        observed.set()

    caller = threading.Thread(target=lambda: results.append(control.start_worker_execution(
        worker["id"], start_request_id="8" * 32)))
    reader = threading.Thread(target=snapshot)
    caller.start()
    try:
        assert written.wait(3)
        reader.start()
        assert attempted.wait(3)
        assert not observed.wait(.05)
    finally:
        release.set()
        caller.join(3)
        if reader.ident is not None:
            reader.join(3)
    assert not caller.is_alive() and not reader.is_alive()
    assert results[0][1] == 400
    instance = next(a for a in snapshots[0]["agents"] if a["id"] == worker["id"])
    assert instance["execution"]["start_request_id"] == "8" * 32
    assert instance["execution"]["state"] in {"starting", "terminal"}


def test_revision_write_failure_prevents_any_ram_admission(admission, monkeypatch):
    from hub._services.chat import slots_config as slots
    control, worker = admission
    monkeypatch.setattr(slots, "save_slots_config", lambda *a, **kw: (_ for _ in ()).throw(OSError("fixture write denied")))
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: pytest.fail("No admission without durable revision"))
    result, code = control.start_worker_execution(worker["id"], start_request_id="9" * 32)
    assert code == 503 and result["admission"]["admitted"] is False
    assert not control._WORKER_CONTROLS and not control._WORKER_EXECUTIONS
    assert not control._ACTIVE_WORKER_THREADS


def test_denied_admission_does_not_restore_old_token_and_replay_does_not_revise(admission, monkeypatch):
    from hub._services.chat import slots_config as slots
    control, worker = admission
    before = slots.core_system_agents_snapshot()["configuration_version"]
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: (_ for _ in ()).throw(ValueError("fixture denial")))
    assert control.start_worker_execution(worker["id"], start_request_id="a" * 32)[1] == 400
    after = slots.core_system_agents_snapshot()["configuration_version"]
    assert before != after
    assert control.start_worker_execution(worker["id"], start_request_id="a" * 32)[1] == 200
    assert slots.core_system_agents_snapshot()["configuration_version"] == after
    assert control.start_worker_execution(worker["id"], start_request_id="b" * 32)[1] == 400
    assert slots.core_system_agents_snapshot()["configuration_version"] != after


def test_system_snapshot_keeps_receipt_until_physical_cleanup_tail_ends(admission, monkeypatch):
    control, _ = admission
    worker = _system_fixture_worker()
    retained = control._WorkerControl(worker["id"], start_request_id="c" * 32)
    class Tail:
        alive = True
        def is_alive(self):
            return self.alive
    retained.thread = Tail()
    retained.worker_thread_started = True
    retained.done_event.set()
    control._WORKER_EXECUTIONS[worker["id"]] = retained
    assert worker["id"] not in control._WORKER_CONTROLS
    current = next(a for a in control._system_slots_snapshot()["agents"] if a["id"] == worker["id"])
    assert current["execution"]["state"] == "finishing" and current["execution"]["terminal"] is False
    retained.thread.alive = False
    current = next(a for a in control._system_slots_snapshot()["agents"] if a["id"] == worker["id"])
    assert current["execution"]["terminal"] is True
    never_started = next(a for a in control._system_slots_snapshot()["agents"] if a["id"] == "buddha_chat")
    assert never_started["execution"] is None


def test_admission_lock_blocks_a_separate_process_until_ram_publication_boundary(admission):
    from hub._services.chat import slots_config as slots
    _system_fixture_worker()
    before = slots.core_system_agents_snapshot()["configuration_version"]
    script = """import sys
from hub._services.chat import slots_config as slots
print('ready', flush=True)
try:
    slots.delete_system_slot('system-blueprint-811', sys.argv[2], path=sys.argv[1])
except RuntimeError as exc:
    assert str(exc) == 'configuration_version_conflict'
    print('conflict', flush=True)
else:
    raise AssertionError('Obsolete admission token accepted')
"""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": str(Path(slots.__file__).resolve().parents[3])}
    child = None
    ready = threading.Event()
    reader = None
    try:
        with slots.worker_admission_transaction() as advance:
            advance()
            child = subprocess.Popen([sys.executable, "-c", script, slots.DEFAULT_SLOTS_FILE, before],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            def read_ready():
                if child.stdout.readline().strip() == "ready":
                    ready.set()
            reader = threading.Thread(target=read_ready, daemon=True)
            reader.start()
            assert ready.wait(5)
            reader.join(1)
            with pytest.raises(subprocess.TimeoutExpired):
                child.wait(timeout=.05)
        stdout, stderr = child.communicate(timeout=5)
        assert child.returncode == 0, stderr
        assert stdout.strip() == "conflict"
        assert slots.get_system_slot("system-blueprint-811")
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.communicate(timeout=5)
        if reader is not None:
            reader.join(1)


@pytest.fixture
def startup(admission, monkeypatch):
    from hub._services.chat import slots_config as slots
    from hub import rheingold
    from hub._services import agent_manage_service
    control, _worker = admission
    monkeypatch.setattr(rheingold, "get_lead_config", lambda: {"mode": "lead"})
    monkeypatch.setattr(agent_manage_service, "verified_local_agent_model", lambda *_: True)
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *_a, **_kw: None)
    from hub._services.chat.worker_queue_preflight import QueuePreflight
    monkeypatch.setattr(control, "_preflight_worker_queue",
                        lambda *_: QueuePreflight(eligible=True, state="eligible"))
    slots.update_slot("buddha_always_on", {"backend": "ollama", "status": "idle"})
    yield control, slots
    for execution in tuple(control._WORKER_EXECUTIONS.values()):
        execution.stop_event.set()
        if execution.thread:
            execution.thread.join(3)
            assert not execution.thread.is_alive()


def test_startup_resumes_one_physical_always_on_and_preserves_empty_queue(startup, monkeypatch):
    control, slots = startup
    first_queue_poll = threading.Event()

    def observe_empty_queue(*_args):
        # This real worker boundary follows publication of its running state.
        # Thread.start() alone does not promise that publication has completed.
        first_queue_poll.set()
        return None

    monkeypatch.setattr(control, "_acquire_worker_task", observe_empty_queue)
    stop = threading.Event()
    first = control._resume_always_on_at_startup(stop)
    assert first["state"] == "admitted" and first["retry"] is False
    assert first_queue_poll.wait(5), "Worker did not reach its first actual queue poll"
    execution = control._WORKER_EXECUTIONS["buddha_always_on"]
    assert execution.worker_thread_started is True and execution.thread.is_alive()
    generation = execution.generation
    again = control._resume_always_on_at_startup(stop)
    assert again["state"] == "existing_admission" and again["retry"] is False
    assert control._WORKER_EXECUTIONS["buddha_always_on"].generation == generation
    assert execution.thread.is_alive() and execution.task_binding is None
    assert slots.get_always_on_execution_slot()["status"] == "running"


def test_buddha_start_warms_model_before_first_queue_claim(startup, monkeypatch):
    control, _slots = startup
    observed = []
    claim_seen = threading.Event()

    async def warmup(backend, model, *, slot_reader, stop_event):
        observed.append(("warmup", backend, model, slot_reader()["id"], stop_event.is_set()))
        return {"state": "loaded"}

    def claim(*_args):
        observed.append(("claim",))
        control._WORKER_CONTROLS["buddha_always_on"].stop_event.set()
        claim_seen.set()
        return None

    from hub._services.chat.worker_queue_preflight import QueuePreflight
    def preflight(*_args):
        observed.append(("preflight",))
        return QueuePreflight(eligible=True, state="eligible")
    monkeypatch.setattr(control, "_preflight_worker_queue", preflight)
    monkeypatch.setattr(control.runtime, "warm_buddha_ollama_model", warmup)
    monkeypatch.setattr(control, "_acquire_worker_task", claim)
    result = control._resume_always_on_at_startup(threading.Event())
    assert result["state"] == "admitted" and result["retry"] is False
    assert claim_seen.wait(5), "Buddha did not reach its first queue claim"
    execution = control._WORKER_EXECUTIONS["buddha_always_on"]
    execution.thread.join(3)
    assert not execution.thread.is_alive()
    assert [item[0] for item in observed] == ["preflight", "warmup", "claim"]
    assert observed[1][3] == "buddha_always_on" and observed[1][4] is False


@pytest.mark.parametrize("changes", [
    {"enabled": False}, {"status": "paused", "auto_paused": False},
    {"status": "stopping"}, {"status": "completed"}, {"status": "expired"},
    {"backend": "openrouter"}, {"backend": "ollama-cloud"},
    {"backend": "ollama", "model": "glm-5.3:cloud"},
])
def test_startup_preserves_manual_stop_and_never_starts_cloud(startup, changes):
    control, slots = startup
    slots.update_slot("buddha_always_on", changes)
    result = control._resume_always_on_at_startup(threading.Event())
    assert result["retry"] is False
    assert not control._WORKER_EXECUTIONS
    assert not control._ACTIVE_WORKER_THREADS


def test_startup_leaves_followers_and_isolated_hosts_idle(startup, monkeypatch):
    control, _slots = startup
    from hub import rheingold
    for mode in ("worker", "isolated", "invalid"):
        monkeypatch.setattr(rheingold, "get_lead_config", lambda: {"mode": mode})
        assert control._resume_always_on_at_startup(threading.Event())["state"] == "not_lead"
    assert not control._WORKER_EXECUTIONS


def test_startup_waits_for_verified_local_model_without_inference(startup, monkeypatch):
    control, _slots = startup
    from hub._services import agent_manage_service
    monkeypatch.setattr(agent_manage_service, "verified_local_agent_model", lambda *_: False)
    result = control._resume_always_on_at_startup(threading.Event())
    assert result == {"state": "waiting_local_model", "retry": True}
    assert not control._WORKER_EXECUTIONS


def test_startup_provider_check_cannot_authorize_changed_cloud_policy(startup, monkeypatch):
    control, slots = startup
    from hub._services import agent_manage_service
    def change_provider(*_):
        slots.update_slot("buddha_always_on", {"backend": "openrouter", "model": "openrouter/free"})
        return True
    monkeypatch.setattr(agent_manage_service, "verified_local_agent_model", change_provider)
    result = control._resume_always_on_at_startup(threading.Event())
    assert result["state"] == "configuration_changed" and result["retry"] is True
    assert not control._WORKER_EXECUTIONS


def test_startup_shutdown_during_provider_probe_prevents_admission(startup, monkeypatch):
    control, _slots = startup
    from hub._services import agent_manage_service
    stop = threading.Event()
    def shutdown(*_):
        stop.set()
        return True
    monkeypatch.setattr(agent_manage_service, "verified_local_agent_model", shutdown)
    result = control._resume_always_on_at_startup(stop)
    assert result == {"state": "shutdown", "retry": False}
    assert not control._WORKER_EXECUTIONS


def test_manual_always_on_stop_persists_pause_across_new_controller(startup):
    control, slots = startup
    slot = slots.get_always_on_execution_slot()
    confirmed, _, receipt, code = control._request_worker_revocation("buddha_always_on", slot)
    assert confirmed and code == 200 and receipt["final_status"] == "paused"
    assert slots.get_always_on_execution_slot()["status"] == "paused"
    assert control._resume_always_on_at_startup(threading.Event())["retry"] is False
    assert not control._WORKER_EXECUTIONS


def test_startup_hook_runs_after_http_bind_and_closes_its_monitor(startup, monkeypatch):
    control, _slots = startup
    monkeypatch.setattr(control, "CONTROL_PORT", 0)
    monkeypatch.setattr(control, "_control_bind_host", lambda: "127.0.0.1")
    server = control.start_control_api()
    assert server is not None and server.server_port > 0
    try:
        server.always_on_startup_thread.join(3)
        assert not server.always_on_startup_thread.is_alive()
        execution = control._WORKER_EXECUTIONS["buddha_always_on"]
        assert execution.thread.is_alive() and execution.worker_thread_started
        assert control.worker_execution_receipt("buddha_always_on")["service_instance"] == control._WORKER_SERVICE_INSTANCE
    finally:
        server.shutdown()
        server.server_close()
    assert server.always_on_startup_stop.is_set()


def test_startup_bind_failure_never_starts_any_worker(startup, monkeypatch):
    control, _slots = startup
    def occupied(*_):
        raise OSError("Port occupied")
    monkeypatch.setattr(control, "QuietHTTPServer", occupied)
    assert control.start_control_api() is None
    assert not control._WORKER_EXECUTIONS


def test_shutdown_closes_startup_monitor_waiting_for_local_model(startup, monkeypatch):
    control, _slots = startup
    from hub._services import agent_manage_service
    entered = threading.Event()
    def unavailable(*_):
        entered.set()
        return False
    monkeypatch.setattr(agent_manage_service, "verified_local_agent_model", unavailable)
    server = control.QuietHTTPServer(("127.0.0.1", 0), control.ControlHandler)
    control._start_always_on_startup_monitor(server)
    try:
        assert entered.wait(3)
        assert server.always_on_startup_thread.is_alive()
        assert not control._WORKER_EXECUTIONS
    finally:
        server.server_close()
    assert server.always_on_startup_stop.is_set()
    assert not server.always_on_startup_thread.is_alive()


def test_concurrent_startup_attempts_publish_only_one_physical_generation(startup, monkeypatch):
    control, _slots = startup
    entered, release = threading.Event(), threading.Event()
    def begin(**kw):
        entered.set()
        assert release.wait(5)
        return kw
    monkeypatch.setattr(control, "begin_assignment", begin)
    first = []
    caller = threading.Thread(target=lambda: first.append(control._resume_always_on_at_startup(threading.Event())))
    caller.start()
    try:
        assert entered.wait(3)
        generation = control._WORKER_EXECUTIONS["buddha_always_on"].generation
        second = control._resume_always_on_at_startup(threading.Event())
        assert second["state"] == "existing_admission" and not second["retry"]
        assert control._WORKER_EXECUTIONS["buddha_always_on"].generation == generation
    finally:
        release.set()
        caller.join(3)
    assert not caller.is_alive()
    assert first[0]["state"] == "admitted"
    assert control._WORKER_EXECUTIONS["buddha_always_on"].thread.is_alive()


def test_startup_uncertain_physical_launch_is_never_retried_as_cas(startup, monkeypatch):
    control, _slots = startup
    monkeypatch.setattr(control, "_start_worker_execution", lambda *_a, **_kw: (
        {"error": "Worker-Start nicht bestätigt", "execution": {"terminal": False}}, 503))
    result = control._resume_always_on_at_startup(threading.Event())
    assert result["state"] == "admission_unconfirmed" and not result["retry"]


def test_startup_read_only_policy_snapshot_preserves_original_bytes(startup):
    _control, slots = startup
    path = Path(slots.DEFAULT_SLOTS_FILE)
    before = path.read_bytes()
    expected_version = slots.core_system_agents_snapshot()["configuration_version"]
    policy = slots.always_on_startup_snapshot()
    assert policy["configuration_version"] == expected_version
    assert policy["slot"]["id"] == "buddha_always_on"
    assert path.read_bytes() == before


def test_startup_policy_and_version_use_only_one_file_image(startup, monkeypatch):
    _control, slots = startup
    import json
    path = Path(slots.DEFAULT_SLOTS_FILE)
    raw = path.read_bytes()
    changed = json.loads(raw.decode("utf-8"))
    changed["slots"]["buddha_always_on"]["backend"] = "openrouter"
    changed["slots"]["buddha_always_on"]["model"] = "openrouter/free"
    calls = []
    original = Path.read_bytes
    def racing_read(target):
        if target == path:
            calls.append(target)
            return raw if len(calls) == 1 else json.dumps(changed).encode("utf-8")
        return original(target)
    expected_version = slots.core_system_agents_snapshot()["configuration_version"]
    monkeypatch.setattr(Path, "read_bytes", racing_read)
    policy = slots.always_on_startup_snapshot()
    assert calls == [path]
    assert policy["configuration_version"] == expected_version
    assert policy["slot"]["backend"] == "ollama"


@pytest.mark.parametrize("elapsed", [False, True])
def test_startup_respects_automatic_pause_deadline(startup, elapsed):
    from datetime import datetime, timedelta, timezone
    control, slots = startup
    started = datetime.now(timezone.utc) - timedelta(minutes=31 if elapsed else 1)
    slots.update_slot("buddha_always_on", {"status": "paused", "auto_paused": True,
        "pause_started_at": started.isoformat(), "pause_minutes": 30})
    result = control._resume_always_on_at_startup(threading.Event())
    if elapsed:
        assert result["state"] == "admitted"
        assert control._WORKER_EXECUTIONS["buddha_always_on"].thread.is_alive()
    else:
        assert result == {"state": "waiting_cooldown", "retry": True}
        assert not control._WORKER_EXECUTIONS


def test_shutdown_event_is_checked_inside_native_reservation(startup):
    control, _slots = startup
    stop = threading.Event()
    stop.set()
    response, code = control._start_worker_execution("buddha_always_on", _startup_stop_event=stop)
    assert code == 409 and response["admission"]["admitted"] is False
    assert response["error_code"] == "startup_shutdown"
    assert not control._WORKER_EXECUTIONS


def test_shutdown_during_assignment_prevents_own_physical_generation(startup, monkeypatch):
    control, _slots = startup
    entered, release, stop = threading.Event(), threading.Event(), threading.Event()
    def begin(**kw):
        entered.set()
        assert release.wait(5)
        return kw
    monkeypatch.setattr(control, "begin_assignment", begin)
    results = []
    caller = threading.Thread(target=lambda: results.append(control._resume_always_on_at_startup(stop)))
    caller.start()
    try:
        assert entered.wait(3)
        execution = control._WORKER_EXECUTIONS["buddha_always_on"]
        assert not execution.stop_event.is_set()
        stop.set()
        assert execution.stop_event.is_set()
        release.set()
        caller.join(3)
        assert not caller.is_alive()
        assert execution.worker_thread_started is False
        assert execution.done_event.is_set()
        assert results[0]["state"] == "denied"
        assert results[0]["execution"]["terminal"] is True
    finally:
        stop.set()
        release.set()
        caller.join(3)


def test_policy_conflict_after_assignment_never_reports_activity(startup, monkeypatch):
    control, slots = startup
    def begin(**kw):
        slots.update_slot("buddha_always_on", {"model": "different-model"})
        return kw
    monkeypatch.setattr(control, "begin_assignment", begin)
    result = control._resume_always_on_at_startup(threading.Event())
    assert result["state"] == "denied" and result["retry"] is False
    assert result["execution"]["worker_thread_started"] is False
    assert result["execution"]["terminal"] is True


def test_server_close_signals_only_its_own_boot_generation(startup, monkeypatch):
    control, _slots = startup
    server = control.QuietHTTPServer(("127.0.0.1", 0), control.ControlHandler)
    control._start_always_on_startup_monitor(server)
    server.always_on_startup_thread.join(3)
    own = control._WORKER_EXECUTIONS["buddha_always_on"]
    foreign = control._WorkerControl("different-explicit-worker")
    control._WORKER_EXECUTIONS[foreign.worker_id] = foreign
    try:
        assert own.worker_thread_started and own.thread.is_alive()
        server.server_close()
        own.thread.join(3)
        assert own.stop_event.is_set() and not own.thread.is_alive()
        assert not foreign.stop_event.is_set()
    finally:
        control._WORKER_EXECUTIONS.pop(foreign.worker_id)


@pytest.fixture
def real_acquire_before_fixture():
    return importlib.import_module("hub._services.chat.telegram_chat")._acquire_worker_task


@pytest.fixture
def recovery(real_acquire_before_fixture, startup, monkeypatch, mem_db):
    from hub._services.task_lease_client import TaskLeaseClient
    from hub._services import task_lease_client as client_module
    control, slots = startup
    monkeypatch.setattr(client_module, "get_lead_config", lambda: {"mode": "isolated"})
    monkeypatch.setenv("BACH_TASK_LEASE_CREATOR_WINDOW", "600")
    client = TaskLeaseClient(conn=mem_db)
    mem_db.execute("ALTER TABLE tasks ADD COLUMN created_at TEXT")
    from hub._services import skill_source_service
    def fixture_lock_guard(target):
        assert Path(target) == Path(slots.DEFAULT_SLOTS_FILE)
        if list(Path(target).parent.glob("LOCK*.txt")):
            raise PermissionError("Fixture write lock")
    monkeypatch.setattr(skill_source_service, "check_write_locks", fixture_lock_guard)
    monkeypatch.setattr(control, "_native_task_client", lambda: client)
    slots.update_slot("buddha_always_on", {"task_id": 42, "status": "running"})
    execution = control._WorkerControl("buddha_always_on", startup_recovery=True)
    execution.slot_policy_reader = control._execution_slot_reader(slots.get_always_on_execution_slot())
    control._WORKER_CONTROLS[execution.worker_id] = execution
    control._WORKER_EXECUTIONS[execution.worker_id] = execution
    return control, slots, client, execution, real_acquire_before_fixture, mem_db


def test_crash_recovery_releases_held_pin_and_claims_next_task(recovery):
    control, slots, client, execution, acquire, db = recovery
    db.execute("INSERT INTO tasks(id,title,status,category,priority) VALUES(42,'Crash recovery','pending','INBOX','P1')")
    db.execute("INSERT INTO tasks(id,title,status,category,priority) VALUES(43,'Next claim','pending','INBOX','P1')")
    db.commit()
    old = client.acquire(42, worker_id="old-process@fixture", host="fixture")
    fresh = acquire(execution, slots.get_always_on_execution_slot(), "new-process")
    try:
        assert fresh.task_id == 43
        assert fresh._ack.fence > 0
        fresh.assert_active()
        cleared = slots.get_always_on_execution_slot()
        assert cleared["task_id"] is None
        assert "Task #42 abgelehnt (fremde Lease)" in cleared["current_activity"]
        assert control._control_execution_receipt(execution)["completed_task_ids"] == []
        held = db.execute("SELECT status,claim_fence FROM tasks WHERE id=42").fetchone()
        assert held["status"] == "in_progress" and held["claim_fence"] == old.fence
    finally:
        if fresh is not None:
            fresh.return_lease()
    assert db.execute("SELECT claim_fence FROM tasks WHERE id=42").fetchone()[0] == old.fence
    client.release(42, lease_id=old.lease_id, fence=old.fence, outcome="return", task_version=old.task_version)


def test_crash_recovery_preserves_real_creator_priority_window(recovery):
    from datetime import datetime, timezone
    control, slots, _client, execution, acquire, db = recovery
    db.execute("INSERT INTO tasks(id,title,status,created_by,created_at,category,priority) VALUES(42,'Creator priority','pending','external-user',?,'INBOX','P1')",
               (datetime.now(timezone.utc).isoformat(),))
    db.commit()
    assert acquire(execution, slots.get_always_on_execution_slot(), "new-process") is None
    row = db.execute("SELECT status,claim_fence FROM tasks WHERE id=42").fetchone()
    assert row["status"] == "pending" and row["claim_fence"] == 0
    assert control._control_execution_receipt(execution)["completed_task_ids"] == []


@pytest.mark.parametrize("status", ["done", "blocked", "cancelled", "completed"])
def test_crash_recovery_clears_only_canonically_terminal_old_task_pointer(recovery, status):
    control, slots, _client, execution, acquire, db = recovery
    db.execute("INSERT INTO tasks(id,title,status) VALUES(42,'Previous task',?)", (status,))
    db.commit()
    assert acquire(execution, slots.get_always_on_execution_slot(), "new-process") is None
    assert slots.get_always_on_execution_slot()["task_id"] is None
    assert db.execute("SELECT status FROM tasks WHERE id=42").fetchone()[0] == status
    assert control._control_execution_receipt(execution)["completed_task_ids"] == []


def test_terminal_recovery_does_not_clear_intervening_new_task_pointer(recovery, monkeypatch):
    control, slots, client, execution, acquire, db = recovery
    db.execute("INSERT INTO tasks(id,title,status) VALUES(42,'Previous task','done')")
    db.commit()
    original = client.task_snapshot
    def intervening(task_id):
        snapshot = original(task_id)
        slots.update_slot("buddha_always_on", {"task_id": 43})
        return snapshot
    monkeypatch.setattr(client, "task_snapshot", intervening)
    assert acquire(execution, slots.get_always_on_execution_slot(), "new-process") is None
    assert slots.get_always_on_execution_slot()["task_id"] == 43
    assert control._control_execution_receipt(execution)["completed_task_ids"] == []


def test_terminal_recovery_write_lock_preserves_task_pointer_and_task_state(recovery):
    control, slots, _client, execution, acquire, db = recovery
    db.execute("INSERT INTO tasks(id,title,status) VALUES(42,'Previous task','done')")
    db.commit()
    path = Path(slots.DEFAULT_SLOTS_FILE)
    before = path.read_bytes()
    lock = path.parent / "LOCK.txt"
    lock.write_text("Fixture lock\n", encoding="utf-8")
    try:
        with pytest.raises(PermissionError):
            acquire(execution, slots.get_always_on_execution_slot(), "new-process")
        assert path.read_bytes() == before
        assert db.execute("SELECT status FROM tasks WHERE id=42").fetchone()[0] == "done"
        assert control._control_execution_receipt(execution)["completed_task_ids"] == []
    finally:
        lock.unlink()


@pytest.mark.parametrize("stamp", ["", "invalid", None])
def test_startup_unverifiable_automatic_pause_does_not_start(startup, stamp):
    control, slots = startup
    slots.update_slot("buddha_always_on", {"status": "paused", "auto_paused": True,
        "pause_started_at": stamp, "pause_minutes": 30})
    result = control._resume_always_on_at_startup(threading.Event())
    assert result == {"state": "invalid_cooldown", "retry": False}
    assert not control._WORKER_EXECUTIONS


def test_stale_system_configuration_version_is_http_409_before_admission(
    admission, monkeypatch
):
    from hub._services.chat import slots_config as slots

    control, _ = admission
    worker = _system_fixture_worker()
    current = slots.core_system_agents_snapshot()["configuration_version"]
    stale = "0" * 64 if current != "0" * 64 else "f" * 64
    monkeypatch.setattr(
        control,
        "begin_assignment",
        lambda **_kwargs: pytest.fail("Stale configuration must be rejected before admission"),
    )

    result, code = control.start_worker_execution(
        worker["id"],
        start_request_id="9" * 32,
        expected_configuration_version=stale,
    )

    assert code == 409
    assert result["error_code"] == "configuration_version_conflict"
    assert result["admission"]["admitted"] is False
    assert result["admission"]["start_request_id"] == "9" * 32
    assert control._WORKER_EXECUTIONS == {}
    assert slots.get_system_slot(worker["id"])["status"] == "idle"


def test_other_slot_admission_errors_remain_redacted_http_503(admission, monkeypatch):
    import json

    control, worker = admission

    def unavailable(_worker_id):
        raise RuntimeError("secret_path=/private/token")

    monkeypatch.setattr(control, "_execution_worker_slot", unavailable)
    monkeypatch.setattr(
        control,
        "begin_assignment",
        lambda **_kwargs: pytest.fail("Unavailable slot must not be admitted"),
    )

    result, code = control.start_worker_execution(
        worker["id"], start_request_id="8" * 32
    )

    assert code == 503
    assert result["error_code"] == "worker_slot_unavailable"
    assert result["admission"]["admitted"] is False
    assert "secret_path" not in json.dumps(result)
    assert control._WORKER_EXECUTIONS == {}


@pytest.mark.parametrize("code_capability, has_pin, failure", [
    (False, False, None),
    (True, True, None),
    (False, True, None),
    (False, True, "invalid_pin"),
    (True, False, "missing_pin"),
    (True, True, "released_lease"),
])
def test_bound_task_scope_resumes_dirty_registered_tree_without_accepting_it(
    leased_binding, monkeypatch, tmp_path, code_capability, has_pin, failure,
):
    from hub import worker_git
    from hub._services.chat import telegram_chat as control
    from hub._services.chat import worker_write_guard

    repo = tmp_path / "repo"
    worktrees = tmp_path / "worktrees"
    git_home = tmp_path / "git-home"
    repo.mkdir()
    git_home.mkdir()
    monkeypatch.setenv("HOME", str(git_home))
    monkeypatch.setenv("USERPROFILE", str(git_home))
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "BACH Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "bach-test@example.com"], cwd=repo, check=True)
    source_root = Path(worker_write_guard.__file__).resolve().parents[4]
    (repo / ".gitignore").write_text(
        (source_root / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/ellmos-ai/bach"],
                   cwd=repo, check=True)

    worktrees.mkdir()
    task_id = leased_binding.task_id
    task_root = worktrees / f"task-{task_id}"
    subprocess.run(["git", "worktree", "add", str(task_root), "-b",
                    f"bach-task/{task_id}", "main"], cwd=repo, check=True, capture_output=True)
    if has_pin:
        source_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True,
            text=True, encoding="utf-8").stdout.strip()
        worker_git._store_public_source_registration(repo, task_root, task_id, {
            "schema": "bach.task-public-source.v1",
            "repository": "ellmos-ai/bach",
            "origin": "https://github.com/ellmos-ai/bach",
            "source_ref": "refs/heads/main",
            "source_sha": source_sha,
            "visibility": "public",
            "private": False,
            "metadata_verified": True,
            "ref_verified": True,
            "verified_at": worker_git._utc_now(),
        })

    (task_root / "README.md").write_text("saved partial work\n", encoding="utf-8")
    (task_root / "partial.py").write_text("PARTIAL = True\n", encoding="utf-8")
    check_temp = task_root / ".cache" / ".worker-check" / "pytest-temp"
    check_temp.mkdir(parents=True)
    (check_temp / "marker").write_text("runtime cache", encoding="utf-8")

    monkeypatch.setattr(worker_git, "get_live_repo_root", lambda: repo)
    monkeypatch.setattr(worker_git, "get_worktrees_dir", lambda: worktrees)
    monkeypatch.setattr(worker_write_guard, "_fresh_locks", lambda *_args, **_kwargs: None)
    original_scope_git = worker_write_guard._scope_git
    def scope_git_without_host_filters(argv, cwd, **kwargs):
        if (argv[:2] == ["config", "--get-regexp"] and len(argv) > 2
                and argv[2] == r"^filter\..*\.(process|clean|smudge)$"):
            return 1, b""
        return original_scope_git(argv, cwd, **kwargs)
    monkeypatch.setattr(worker_write_guard, "_scope_git", scope_git_without_host_filters)
    final_snapshot = worker_write_guard.snapshot_task_scope
    monkeypatch.setattr(worker_write_guard, "snapshot_task_scope",
                        lambda *_args, **_kwargs: pytest.fail(
                            "Clean completion evidence must not gate worker startup"))
    if failure == "invalid_pin":
        subprocess.run(["git", "config", "--local",
                        worker_git._public_source_config_key(task_id), "{}"],
                       cwd=task_root, check=True)
    elif failure == "released_lease":
        assert leased_binding.return_lease() is True
    start_scope = worker_write_guard.snapshot_task_start_scope(
        leased_binding, task_root=task_root, source_pin_required=code_capability,
        repo_root=repo, worktrees_dir=worktrees)
    if failure:
        assert start_scope["availability"] == "unavailable", start_scope
        if failure in {"invalid_pin", "missing_pin"}:
            with pytest.raises(RuntimeError, match="Task-Arbeitsbaum vor Modellstart nicht bestätigt"):
                control._prepare_bound_task_scope(leased_binding,
                    {"type": "continuous", "allowed_tools": ["write_file"] if code_capability else ["task_manage"]})
        assert (task_root / "README.md").read_text(encoding="utf-8") == "saved partial work\n"
        assert (task_root / "partial.py").read_text(encoding="utf-8") == "PARTIAL = True\n"
        return
    assert start_scope["availability"] == "available", start_scope

    allowed_tools = ["write_file"] if code_capability else ["task_manage"]
    control._prepare_bound_task_scope(leased_binding,
        {"type": "continuous", "allowed_tools": allowed_tools})

    status = subprocess.run(["git", "status", "--porcelain=v1", "--untracked-files=all"],
                            cwd=task_root, check=True, capture_output=True,
                            text=True, encoding="utf-8").stdout
    assert "README.md" in status and "partial.py" in status
    assert ".cache" not in status

    monkeypatch.setattr(worker_write_guard, "snapshot_task_scope", final_snapshot)
    result_scope = final_snapshot(task_id, repo_root=repo, worktrees_dir=worktrees)
    assert result_scope["availability"] == "unavailable"
    assert result_scope["reason"] == "git_dirty"


def _marked_continuous_worker(slots, **changes):
    """A continuous worker that was running when the service ended (#2633)."""
    worker = add_worker({"name": "Restart resume", "type": "continuous"})
    update_slot(worker["id"], {"enabled": True, "status": "running", **changes})
    slots.reconcile_workers(active_worker_ids=set())
    assert get_worker_slot(worker["id"])[slots.RESUME_AFTER_RESTART_FIELD] is True
    return worker["id"]


def _join_resume_threads(worker_id):
    for thread in threading.enumerate():
        if thread.name == f"worker-resume-{worker_id}":
            thread.join(3)
            assert not thread.is_alive()


def test_restart_resumes_a_worker_that_was_running(startup, caplog):
    control, slots = startup
    caplog.set_level("INFO", logger="bach.telegram_chat")
    worker_id = _marked_continuous_worker(slots)
    assert control._resume_workers_after_restart(threading.Event()) == [
        {"worker_id": worker_id, "state": "admitted"}]
    execution = control._WORKER_EXECUTIONS[worker_id]
    assert execution.thread.is_alive()
    assert get_worker_slot(worker_id)[slots.RESUME_AFTER_RESTART_FIELD] is False
    assert control._resume_workers_after_restart(threading.Event()) == []  # resumed exactly once
    execution.stop_event.set()
    execution.thread.join(3)
    assert f"worker_resumed worker_id={worker_id} reason=after_restart" in caplog.text
    assert f"worker_stopped worker_id={worker_id} reason=stop_requested" in caplog.text


def test_restart_keeps_a_deliberate_stop_and_the_credit_pause(startup, caplog):
    from datetime import datetime, timedelta, timezone
    control, slots = startup
    caplog.set_level("INFO", logger="bach.telegram_chat")
    quota = {"provider": "ollama", "kind": "quota_exceeded", "quota_exceeded": True, "status_code": 429}
    now = datetime.now(timezone.utc)
    stopped = _marked_continuous_worker(slots)
    confirmed, _updated, _receipt, status = control._request_worker_revocation(
        stopped, get_worker_slot(stopped))
    assert confirmed and status == 200
    assert get_worker_slot(stopped)[slots.RESUME_AFTER_RESTART_FIELD] is False
    paused = _marked_continuous_worker(slots, backend_error=quota,
        **{slots.NO_CREDIT_RECHECK_FIELD: (now + timedelta(hours=1)).isoformat()})
    due = _marked_continuous_worker(slots, backend_error=quota,
        **{slots.NO_CREDIT_RECHECK_FIELD: (now - timedelta(minutes=1)).isoformat()})
    stop = threading.Event()
    outcomes = {item["worker_id"]: item for item in control._resume_workers_after_restart(stop)}
    assert stopped not in outcomes and stopped not in control._WORKER_EXECUTIONS
    assert outcomes[paused]["state"] == "deferred" and paused not in control._WORKER_EXECUTIONS
    assert outcomes[due]["state"] == "admitted" and due in control._WORKER_EXECUTIONS
    assert get_worker_slot(due).get(slots.NO_CREDIT_RECHECK_FIELD) is None
    stop.set()  # a service shutdown ends the pause wait without any start
    _join_resume_threads(paused)
    assert paused not in control._WORKER_EXECUTIONS
    assert get_worker_slot(paused)[slots.RESUME_AFTER_RESTART_FIELD] is True  # next restart again
    assert f"worker_stop_requested worker_id={stopped} reason=revocation" in caplog.text
    assert f"worker_resume_deferred worker_id={paused} reason=no_credit_pause" in caplog.text


def test_startup_monitor_runs_the_restart_resume(startup, monkeypatch):
    control, _slots = startup
    called = threading.Event()
    monkeypatch.setattr(control, "_resume_persistent_cloud_workers_at_startup", lambda _stop: {"profiles": []})
    monkeypatch.setattr(control, "_resume_workers_after_restart", lambda _stop: called.set() or [])
    monkeypatch.setattr(control, "_resume_always_on_at_startup", lambda _stop: {"state": "test", "retry": False})
    server = control.QuietHTTPServer(("127.0.0.1", 0), control.ControlHandler)
    try:
        control._start_always_on_startup_monitor(server)
        server.always_on_startup_thread.join(3)
        assert called.is_set() and server.worker_restart_resume_result == []
    finally:
        server.server_close()


@pytest.mark.parametrize("state", ["waiting", "unavailable"])
def test_buddha_idle_preflight_never_warms_or_claims_without_work(startup, monkeypatch, state):
    from hub._services.chat.worker_queue_preflight import QueuePreflight
    control, _slots = startup
    observed = threading.Event()
    calls = []

    def preflight(*_args):
        calls.append("preflight")
        observed.set()
        return QueuePreflight(scan_complete=state == "waiting", state=state)

    async def forbidden_warmup(*_args, **_kwargs):
        calls.append("warmup")
        raise AssertionError("Empty queue must not warm a model")

    monkeypatch.setattr(control, "_preflight_worker_queue", preflight)
    monkeypatch.setattr(control.runtime, "warm_buddha_ollama_model", forbidden_warmup)
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *_: calls.append("claim"))
    result = control._resume_always_on_at_startup(threading.Event())
    assert result["state"] == "admitted"
    assert observed.wait(5)
    execution = control._WORKER_EXECUTIONS["buddha_always_on"]
    execution.stop_event.set()
    execution.thread.join(3)
    assert not execution.thread.is_alive()
    assert calls == ["preflight"]


def test_fixed_terminal_pin_reaches_native_recovery_without_warmup(
        real_acquire_before_fixture, startup, mem_db, tmp_path, monkeypatch):
    import sqlite3
    from hub._services.task_lease_client import TaskLeaseClient
    from hub._services import skill_source_service
    control, slots = startup
    mem_db.execute("INSERT INTO tasks(id,title,status) VALUES(42,'Prior terminal task','done')")
    mem_db.commit()
    database = tmp_path / "recovery.db"
    with sqlite3.connect(database) as copied:
        mem_db.backup(copied)
    client = TaskLeaseClient(db_path=database)
    monkeypatch.setattr(control, "_native_task_client", lambda: client)
    monkeypatch.setattr(skill_source_service, "check_write_locks",
                        lambda target: None if Path(target) == Path(slots.DEFAULT_SLOTS_FILE)
                        else (_ for _ in ()).throw(AssertionError("Unexpected write path")))
    slots.update_slot("buddha_always_on", {"task_id": 42, "status": "idle"})
    observed = []
    settled = threading.Event()

    def actual_recovery(execution, slot, physical_id):
        observed.append("native_acquire")
        answer = real_acquire_before_fixture(execution, slot, physical_id)
        execution.stop_event.set()
        settled.set()
        return answer

    async def forbidden_warmup(*_args, **_kwargs):
        observed.append("warmup")
        raise AssertionError("Fixed recovery owns its native route")

    monkeypatch.setattr(control, "_preflight_worker_queue",
                        lambda *_: observed.append("preflight"))
    monkeypatch.setattr(control.runtime, "warm_buddha_ollama_model", forbidden_warmup)
    monkeypatch.setattr(control, "_acquire_worker_task", actual_recovery)
    result = control._resume_always_on_at_startup(threading.Event())
    assert result["state"] == "admitted"
    assert settled.wait(5)
    execution = control._WORKER_EXECUTIONS["buddha_always_on"]
    execution.thread.join(3)
    assert not execution.thread.is_alive()
    assert observed == ["native_acquire"]
    assert slots.get_always_on_execution_slot()["task_id"] is None
    assert client.task_snapshot(42)["status"] == "done"
    assert client.read(42).leased is False


@pytest.mark.parametrize("state, refused", [
    ("waiting_memory_reserve", True), ("budget_exceeds_host", True),
    ("ready", False), ("unknown_resources", False),
])
def test_local_model_start_refuses_unfit_reserve_up_front(admission, monkeypatch, state, refused):
    """T-20261205-614547325: no lease, 600-s wait and resolver task for a model that cannot fit."""
    from hub._services.chat import local_resource_reserve
    control, worker = admission
    update_slot(worker["id"], {"backend": "ollama", "model": "inkling-2-mini"})
    monkeypatch.setattr(local_resource_reserve, "read_policy", lambda: ({"enabled": True}, "v" * 64))
    monkeypatch.setattr(control, "_snapshot_chat_backend", lambda *_a, **_kw: (object(), "inkling-2-mini"))
    monkeypatch.setattr(control.ChatRuntime, "_uses_local_compute", staticmethod(lambda _backend: True))
    async def probe(_backend, model, **_kw):
        return {"state": state, "admitted": state == "ready", "retryable": state != "budget_exceeds_host",
                "model": model, "memory_required_bytes": 23_700_000_000,
                "memory_available_bytes": 16_500_000_000, "memory_total_bytes": 34_359_738_368}
    monkeypatch.setattr(local_resource_reserve, "probe", probe)
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)

    result, code = control.start_worker_execution(worker["id"], start_request_id="c" * 32)
    if refused:
        assert code == 409 and result["error_code"] == "local_reserve_" + state
        assert result["admission"]["admitted"] is False and worker["id"] not in control._WORKER_EXECUTIONS
        assert "inkling-2-mini" in result["error"]
        if state == "waiting_memory_reserve":
            assert "23.7 GB" in result["error"] and "16.5 GB" in result["error"]
    else:
        assert result.get("error_code", "").startswith("local_reserve_") is False
        assert worker["id"] in control._WORKER_EXECUTIONS


def test_cloud_model_start_skips_local_reserve(admission, monkeypatch):
    from hub._services.chat import local_resource_reserve
    control, worker = admission
    update_slot(worker["id"], {"backend": "ollama", "model": "glm-5.3:cloud"})
    monkeypatch.setattr(local_resource_reserve, "read_policy", lambda: pytest.fail("cloud model needs no reserve"))
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)
    control.start_worker_execution(worker["id"], start_request_id="d" * 32)
    assert worker["id"] in control._WORKER_EXECUTIONS


@pytest.mark.parametrize("receipt", [None, {"state": ["waiting_memory_reserve"], "admitted": False}, "ready"])
def test_local_start_admission_fails_open_on_malformed_receipt(admission, monkeypatch, receipt):
    """#869 F2: a malformed probe result never aborts the start; the runtime gate decides."""
    from hub._services.chat import local_resource_reserve
    control, worker = admission
    update_slot(worker["id"], {"backend": "ollama", "model": "inkling-2-mini"})
    monkeypatch.setattr(local_resource_reserve, "read_policy", lambda: ({"enabled": True}, "v" * 64))
    monkeypatch.setattr(control.ChatRuntime, "_uses_local_compute", staticmethod(lambda _backend: True))
    async def probe(*_args, **_kw):
        return receipt
    monkeypatch.setattr(local_resource_reserve, "probe", probe)
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)
    assert control._local_start_capacity_refusal(worker["id"], "e" * 32) is None
    control.start_worker_execution(worker["id"], start_request_id="e" * 32)
    assert worker["id"] in control._WORKER_EXECUTIONS


def test_local_start_admission_fails_open_on_unresolvable_worker(admission, monkeypatch):
    """#869 F1: slot resolution errors stay with the existing admission answer."""
    control, worker = admission
    def broken(_ident):
        raise ValueError("synthetic missing worker registry")
    monkeypatch.setattr(control, "get_worker_slot", broken)
    assert control._local_start_capacity_refusal(worker["id"], "f" * 32) is None


@pytest.mark.parametrize("partial_return", [False, True])
def test_once_run_without_submission_gets_exactly_one_reminder(
    admission, leased_binding, monkeypatch, partial_return, tmp_path,
):
    """T-20261205-605772858: one reminder turn in the same lease; a partial return (closed binding) gets none."""
    from hub import worker_git
    from hub._services.chat import worker_write_guard
    from hub._services.docs.maintenance_dispatch import DocumentationDispatcher

    control, worker = admission
    dispatcher = DocumentationDispatcher(tmp_path, tmp_path / "state.json", None, None, None)
    description = dispatcher._analysis_description("workers", "a" * 40, ["system/docs/help/workers.txt"])
    leased_binding.execute_task_manage({
        "action": "update", "task_id": leased_binding.task_id,
        "description": description, "result_max_chars": 2000,
    })
    update_slot(worker["id"], {"task_id": leased_binding.task_id, "allowed_tools": ["task_manage"], "allow_tools": True})
    session = ChatSession()
    prompts = []
    monkeypatch.setattr(control.runtime, "get_session", lambda *_args: session)
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *_args: leased_binding)
    monkeypatch.setattr(control, "begin_assignment", lambda **kwargs: kwargs)
    monkeypatch.setattr(control, "finish_assignment", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(control.runtime, "session_store", object())
    monkeypatch.setattr(control.runtime, "clear_session", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker_git, "start_task_worktree", lambda *_a, **_kw: object())
    monkeypatch.setattr(worker_write_guard, "snapshot_task_start_scope", lambda binding, **_kw: {
        "availability": "available", "task_id": binding.task_id,
        "branch": f"refs/heads/bach-task/{binding.task_id}", "source_pin": None})
    async def process(prompt, *_args, **_kwargs):
        prompts.append(prompt)
        if partial_return:
            leased_binding.return_lease(note="worker_returned_open")
        return "Lauf ohne Ergebnisabgabe"
    monkeypatch.setattr(control.runtime, "process", process)

    code = control.start_worker_execution(worker["id"], start_request_id="8" * 32)[1]
    assert code in {200, 202}
    run = control._WORKER_EXECUTIONS[worker["id"]]
    run.thread.join(5)
    assert not run.thread.is_alive()
    if partial_return:
        assert len(prompts) == 1
    else:
        assert len(prompts) == 2 and prompts[1].startswith(control._DELIVERY_NUDGE_PROMPT)
        assert control._DELIVERY_NUDGE_PROMPT not in prompts[0]
    for prompt in prompts:
        assert "[BACH-DOCS-LOOP-v1]" in prompt
        assert "Plane für result höchstens 2000 Zeichen ein." in prompt
        assert "Obergrenze für vollständige Ergebnisse und Teilstände beträgt 2000 Zeichen." in prompt
        assert "Der Controller ergänzt die bestätigte Laufgeneration automatisch." in prompt


def _cold_reserve(monkeypatch, control, *, cold_admitted, cold_calls):
    from hub._services.chat import local_resource_reserve
    monkeypatch.setattr(local_resource_reserve, "read_policy", lambda: ({"enabled": True}, "v" * 64))
    monkeypatch.setattr(control, "_snapshot_chat_backend", lambda *_a, **_kw: (object(), "qwen3.8:27b-mlx"))
    monkeypatch.setattr(control.ChatRuntime, "_uses_local_compute", staticmethod(lambda _backend: True))

    async def probe(_backend, model, **kw):
        if kw.get("cold_start"):
            cold_calls.append(kw)
            if cold_admitted:
                return {"state": "ready", "admitted": True, "retryable": False, "model": model,
                        "capacity_basis": "cold_start_monitored", "cold_start": {}}
        return {"state": "waiting_memory_reserve", "admitted": False, "retryable": True, "model": model,
                "memory_required_bytes": 21_900_000_000, "memory_available_bytes": 16_100_000_000,
                "memory_total_bytes": 34_359_738_368}
    monkeypatch.setattr(local_resource_reserve, "probe", probe)
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)


@pytest.mark.parametrize("opt_in, cold_admitted, started", [
    (True, True, True),     # marked profile, reviewed gate admits now
    (True, False, False),   # marked, but another model loaded / pressure / cooldown: #869 refusal stays
    (None, True, False),    # unmarked: unchanged, the cold gate is never asked
    (False, True, False),
])
def test_cold_start_opt_in_start_admission(admission, monkeypatch, opt_in, cold_admitted, started):
    """T-20261205-942166132: only an explicitly marked profile may start through the cold-start gate."""
    control, worker = admission
    update_slot(worker["id"], {"backend": "ollama", "model": "qwen3.8:27b-mlx", "cold_start_opt_in": opt_in})
    cold_calls = []
    _cold_reserve(monkeypatch, control, cold_admitted=cold_admitted, cold_calls=cold_calls)
    from hub._services.chat.worker_queue_preflight import QueuePreflight
    monkeypatch.setattr(control, "_preflight_worker_queue", lambda *_: QueuePreflight(eligible=False))
    loads = []
    async def warmup(*_a, **_kw):
        loads.append("warmup")  # an empty queue ends a one-shot worker without a model load
        return {"state": "loaded"}
    monkeypatch.setattr(control.runtime, "warm_worker_ollama_model", warmup)

    result, code = control.start_worker_execution(worker["id"], start_request_id="9" * 32)
    assert cold_calls == ([{"cold_start": True, "exclusive_cold_start": True}] if opt_in is True else [])
    if started:
        assert worker["id"] in control._WORKER_EXECUTIONS
        execution = control._WORKER_EXECUTIONS[worker["id"]]
        execution.thread.join(5)
        assert not execution.thread.is_alive() and loads == []
    else:
        assert code == 409 and result["error_code"] == "local_reserve_waiting_memory_reserve"
        assert worker["id"] not in control._WORKER_EXECUTIONS
        assert ("Kaltstart ist gerade nicht zulässig" in result["error"]) is (opt_in is True)


@pytest.mark.parametrize("opt_in, expected", [
    (True, ["preflight", "warmup", "claim"]),
    (None, ["claim"]),
])
def test_opted_in_task_worker_loads_before_its_task_lease(admission, monkeypatch, opt_in, expected):
    """The marked task worker waits for the supervised load without a lease; others are unchanged."""
    from hub._services.chat import local_resource_reserve
    from hub._services.chat.worker_queue_preflight import QueuePreflight
    control, worker = admission
    update_slot(worker["id"], {"backend": "ollama", "model": "qwen3.8:27b-mlx", "cold_start_opt_in": opt_in})
    monkeypatch.setattr(local_resource_reserve, "read_policy", lambda: (None, None))
    observed = []

    async def warmup(_backend, _model, *, worker_id, slot_reader, stop_event):
        observed.append(("warmup", worker_id, slot_reader().get("cold_start_opt_in"), stop_event.is_set()))
        return {"state": "loaded"}

    async def forbidden(*_a, **_kw):
        pytest.fail("a dynamic worker never uses Buddha's warmup entry")

    def preflight(*_args):
        observed.append(("preflight",))
        return QueuePreflight(eligible=True, state="eligible")

    monkeypatch.setattr(control, "_preflight_worker_queue", preflight)
    monkeypatch.setattr(control.runtime, "warm_worker_ollama_model", warmup)
    monkeypatch.setattr(control.runtime, "warm_buddha_ollama_model", forbidden)
    monkeypatch.setattr(control, "_acquire_worker_task", lambda *_a: observed.append(("claim",)))
    monkeypatch.setattr(control, "begin_assignment", lambda **kw: kw)
    monkeypatch.setattr(control, "finish_assignment", lambda *args, **kw: None)

    control.start_worker_execution(worker["id"], start_request_id="8" * 32)
    execution = control._WORKER_EXECUTIONS[worker["id"]]
    execution.thread.join(5)
    assert not execution.thread.is_alive()
    assert [item[0] for item in observed] == expected
    if opt_in:
        assert observed[1][1:] == (worker["id"], True, False)
