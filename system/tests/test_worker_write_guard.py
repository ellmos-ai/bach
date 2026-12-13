from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hub._services.chat import chat_runtime, worker_write_guard as guard
from hub._services.chat.bach_tools import exec_tool
from system.tests.test_worker_tool_bridge import bridge

_REAL_FRESH_LOCKS = guard._fresh_locks
# open_authorized_task_file fails closed on hosts without symlink-free open (Windows).
_NOFOLLOW_OPEN = (all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY"))
                  and os.open in os.supports_dir_fd)


def _require_symlinks(tmp_path):
    probe = tmp_path / "symlink-probe"
    try:
        probe.symlink_to(tmp_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")
    probe.unlink()


def _sandbox_result(**fields):
    """A typed SandboxResult; an abort carries the owner's cleanup attestation.

    run_bound_check accepts only typed results and, for a timeout or memory abort,
    only a confirmed cleanup of the owned POSIX process group (f9b0b1d63b0).
    """
    from core import sandbox
    if fields.get("timed_out") or fields.get("memory_exceeded"):
        fields = {"cleanup_required": True, "cleanup_confirmed": True,
                  "cleanup_scope": "owned_posix_process_group", **fields}
    return sandbox.SandboxResult(**fields)


class FakeClient:
    def __init__(self, view=None):
        self.view = view or {
            "own": True,
            "leased": True,
            "fence": 4,
            "status": "in_progress",
            "task_version": "v" * 64,
        }
        self.calls = []

    def read(self, task_id, *, lease_id=None, now=None):
        self.calls.append((task_id, lease_id, now))
        return SimpleNamespace(**self.view)  # the pytest run owner reads attributes


class FakeBinding:
    task_id = 41
    # Identity the per-invocation pytest run owner pins on POSIX (f9b0b1d63b0).
    _generation = "generation-41"

    def __init__(self, client=None):
        self._client = client or FakeClient()
        self._now = object()
        self._ack = SimpleNamespace(fence=4)
        self._snapshot = {"task_version": "v" * 64}

    def assert_active(self):
        return None

    def _ref(self):
        return {"lease_id": "lease-41", "fence": 4, "task_version": "v" * 64, "now": self._now}


def _authorization_fixture(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    root = tmp_path / "worktrees"
    target = root / "task-41"
    repo.mkdir()
    target.mkdir(parents=True)
    monkeypatch.setattr(guard, "_paths", lambda *a, **k: (repo, root))
    monkeypatch.setattr(guard, "_registered_tree", lambda *a, **k: target)
    monkeypatch.setattr(guard, "_fresh_locks", lambda *a, **k: None)
    return repo, root, target


def test_authorization_binds_current_native_lease_and_task_path(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    binding = FakeBinding()
    worktree, paths = guard.authorize_mutation(binding, paths=("system/file.py",))
    assert worktree == target
    assert paths == (target / "system/file.py",)
    assert binding._client.calls == [(41, "lease-41", binding._now)] * 2


@pytest.mark.parametrize("field,value", [
    ("own", False),
    ("leased", False),
    ("fence", 3),
    ("status", "review"),
    ("task_version", "stale"),
])
def test_authorization_rejects_stale_or_foreign_lease(tmp_path, monkeypatch, field, value):
    _authorization_fixture(tmp_path, monkeypatch)
    view = {
        "own": True,
        "leased": True,
        "fence": 4,
        "status": "in_progress",
        "task_version": "v" * 64,
    }
    view[field] = value
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.authorize_mutation(FakeBinding(FakeClient(view)), paths=("file.py",))


def test_authorization_rejects_foreign_task_and_escaped_path(tmp_path, monkeypatch):
    _authorization_fixture(tmp_path, monkeypatch)
    binding = FakeBinding()
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.authorize_mutation(binding, task_id=42, paths=("file.py",))
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.authorize_mutation(binding, paths=("../outside.txt",))


def test_authorization_rejects_symlinked_write_path(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = target / "escape"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.authorize_mutation(FakeBinding(), paths=(link / "file.txt",))


@pytest.mark.parametrize("mode", ["safe", "full"])
def test_unbound_copy_and_move_stay_inside_code_derived_bach_root(tmp_path, monkeypatch, mode, caplog):
    from hub import bach_paths

    trusted_root = tmp_path / "bach"
    user_dir = trusted_root / "user"
    user_dir.mkdir(parents=True)
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)
    caplog.set_level("INFO", logger="bach.chat")

    copy_source = user_dir / "copy-source.txt"
    copy_source.write_text("copy", encoding="utf-8")
    copy_destination = user_dir / "copy-destination.txt"
    copied = exec_tool("copy_file", {
        "source": str(copy_source), "destination": str(copy_destination)
    }, mode=mode)
    assert "Kopiert:" in copied
    assert copy_destination.read_text(encoding="utf-8") == "copy"
    assert str(copy_source) not in caplog.text
    assert str(copy_destination) not in caplog.text

    copy_tree_source = user_dir / "copy-tree-source"
    copy_tree_source.mkdir()
    (copy_tree_source / "nested.txt").write_text("tree", encoding="utf-8")
    copy_tree_destination = user_dir / "copy-tree-destination"
    tree_result = exec_tool("copy_file", {
        "source": str(copy_tree_source), "destination": str(copy_tree_destination)
    }, mode=mode)
    assert "Kopiert:" in tree_result
    assert (copy_tree_destination / "nested.txt").read_text(encoding="utf-8") == "tree"

    external = tmp_path / "outside"
    external.mkdir()
    external_source = external / "source.txt"
    external_source.write_text("outside", encoding="utf-8")
    denied_source = exec_tool("copy_file", {
        "source": str(external_source), "destination": str(user_dir / "denied-source.txt")
    }, mode=mode)
    assert "BACH-Root" in denied_source
    assert not (user_dir / "denied-source.txt").exists()

    external_tree = external / "tree"
    external_tree.mkdir()
    (external_tree / "outside.txt").write_text("outside tree", encoding="utf-8")
    denied_tree = exec_tool("copy_file", {
        "source": str(external_tree), "destination": str(user_dir / "denied-tree")
    }, mode=mode)
    assert "BACH-Root" in denied_tree
    assert not (user_dir / "denied-tree").exists()

    denied_destination = exec_tool("copy_file", {
        "source": str(copy_source), "destination": str(external / "denied-destination.txt")
    }, mode=mode)
    assert "BACH-Root" in denied_destination
    assert not (external / "denied-destination.txt").exists()

    move_source = user_dir / "move-source.txt"
    move_source.write_text("move", encoding="utf-8")
    move_destination = user_dir / "move-destination.txt"
    moved = exec_tool("move_file", {
        "source": str(move_source), "destination": str(move_destination)
    }, mode=mode)
    assert "Verschoben:" in moved
    assert move_destination.read_text(encoding="utf-8") == "move"
    assert str(move_source) not in caplog.text
    assert str(move_destination) not in caplog.text
    assert not move_source.exists()

    external_move_source = external / "move-source.txt"
    external_move_source.write_text("external move", encoding="utf-8")
    denied_move_source = exec_tool("move_file", {
        "source": str(external_move_source), "destination": str(user_dir / "denied-move.txt")
    }, mode=mode)
    assert "BACH-Root" in denied_move_source
    assert external_move_source.read_text(encoding="utf-8") == "external move"

    outside_move_destination = external / "move-destination.txt"
    last_move_source = user_dir / "last-move-source.txt"
    last_move_source.write_text("retained", encoding="utf-8")
    denied_move_destination = exec_tool("move_file", {
        "source": str(last_move_source), "destination": str(outside_move_destination)
    }, mode=mode)
    assert "BACH-Root" in denied_move_destination
    assert last_move_source.read_text(encoding="utf-8") == "retained"
    assert not outside_move_destination.exists()


def test_unbound_path_result_is_exact_checked_normcase_expression(tmp_path, monkeypatch):
    import os
    from hub import bach_paths
    from hub._services.chat import bach_tools

    trusted_root = tmp_path / "BachRoot"
    user_dir = trusted_root / "user"
    user_dir.mkdir(parents=True)
    source = user_dir / "MixedCase-Existing.txt"
    source.write_text("existing", encoding="utf-8")
    destination = user_dir / "MixedCase-New.txt"
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)

    checked_source, checked_destination = bach_tools._authorized_file_mutation_paths(
        str(source), str(destination)
    )
    expected_source = Path(os.path.normcase(os.path.realpath(source)))
    expected_destination = Path(os.path.normcase(os.path.realpath(destination)))
    assert checked_source == expected_source
    assert checked_destination == expected_destination
    assert checked_source.read_text(encoding="utf-8") == "existing"
    assert not checked_destination.exists()

    if os.name == "nt":
        differently_cased_source = Path(str(source).swapcase())
        assert differently_cased_source.exists()
        case_checked_source, _ = bach_tools._authorized_file_mutation_paths(
            str(differently_cased_source), str(destination)
        )
        assert case_checked_source == checked_source
        assert case_checked_source.read_text(encoding="utf-8") == "existing"


def test_unbound_path_result_still_rejects_symlink_alias(tmp_path, monkeypatch):
    from hub import bach_paths
    from hub._services.chat import bach_tools

    trusted_root = tmp_path / "BachRoot"
    user_dir = trusted_root / "user"
    user_dir.mkdir(parents=True)
    source = user_dir / "Existing.txt"
    source.write_text("existing", encoding="utf-8")
    alias = user_dir / "SourceAlias.txt"
    try:
        alias.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)

    with pytest.raises(ValueError, match="Ungebundene Dateioperation blockiert"):
        bach_tools._authorized_file_mutation_paths(str(alias), str(user_dir / "destination.txt"))


def test_unbound_copy_rejects_symlinked_source_and_destination_ancestors(tmp_path, monkeypatch):
    from hub import bach_paths

    trusted_root = tmp_path / "bach"
    user_dir = trusted_root / "user"
    user_dir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    external_file = outside / "secret.pem"
    external_file.write_text("not copied", encoding="utf-8")
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)

    inside_file = user_dir / "inside.txt"
    inside_file.write_text("inside", encoding="utf-8")
    source_link = user_dir / "source-link.txt"
    try:
        source_link.symlink_to(external_file)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")
    result = exec_tool("copy_file", {
        "source": str(source_link), "destination": str(user_dir / "source-copy.txt")
    }, mode="full")
    assert "BACH-Root" in result
    assert not (user_dir / "source-copy.txt").exists()

    destination_link = user_dir / "destination-link"
    try:
        destination_link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")
    result = exec_tool("copy_file", {
        "source": str(inside_file), "destination": str(destination_link / "copied.txt")
    }, mode="full")
    assert "BACH-Root" in result
    assert not (outside / "copied.txt").exists()


def test_unbound_move_rejects_symlinked_source_and_destination_ancestors(tmp_path, monkeypatch):
    from hub import bach_paths

    trusted_root = tmp_path / "bach"
    user_dir = trusted_root / "user"
    user_dir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_source = outside / "source.txt"
    outside_source.write_text("outside", encoding="utf-8")
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)

    source_link = user_dir / "source-link.txt"
    try:
        source_link.symlink_to(outside_source)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")
    result = exec_tool("move_file", {
        "source": str(source_link), "destination": str(user_dir / "moved-source.txt")
    }, mode="full")
    assert "BACH-Root" in result
    assert source_link.is_symlink()
    assert outside_source.read_text(encoding="utf-8") == "outside"

    destination_link = user_dir / "destination-link"
    try:
        destination_link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")
    inside_source = user_dir / "inside.txt"
    inside_source.write_text("inside", encoding="utf-8")
    result = exec_tool("move_file", {
        "source": str(inside_source),
        "destination": str(destination_link / "moved.txt"),
    }, mode="full")
    assert "BACH-Root" in result
    assert inside_source.read_text(encoding="utf-8") == "inside"
    assert not (outside / "moved.txt").exists()


def test_unbound_copy_rechecks_ancestor_before_copy_sink(tmp_path, monkeypatch):
    _require_symlinks(tmp_path)
    from hub import bach_paths
    from hub._services.chat import bach_tools
    import shutil

    trusted_root = tmp_path / "bach"
    user_dir = trusted_root / "user"
    destination_parent = user_dir / "destination-parent"
    destination_parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    source = user_dir / "source.txt"
    source.write_text("inside", encoding="utf-8")
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)

    original_authorize = bach_tools._authorized_file_mutation_paths
    calls = 0

    def swap_ancestor_after_first_check(raw_source, raw_destination, binding=None):
        nonlocal calls
        calls += 1
        checked = original_authorize(raw_source, raw_destination, binding)
        if calls == 1:
            destination_parent.rmdir()
            destination_parent.symlink_to(outside, target_is_directory=True)
        return checked

    monkeypatch.setattr(
        bach_tools, "_authorized_file_mutation_paths", swap_ancestor_after_first_check)
    monkeypatch.setattr(shutil, "copy2", lambda *a, **k: pytest.fail("copy sink must not run"))
    result = exec_tool("copy_file", {
        "source": str(source),
        "destination": str(destination_parent / "escape.txt"),
    }, mode="full")
    assert calls == 2
    assert "BACH-Root" in result
    assert not (outside / "escape.txt").exists()


def test_unbound_move_rechecks_ancestor_before_move_sink(tmp_path, monkeypatch):
    _require_symlinks(tmp_path)
    from hub import bach_paths
    from hub._services.chat import bach_tools
    import shutil

    trusted_root = tmp_path / "bach"
    user_dir = trusted_root / "user"
    destination_parent = user_dir / "destination-parent"
    destination_parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    source = user_dir / "source.txt"
    source.write_text("inside", encoding="utf-8")
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)

    original_authorize = bach_tools._authorized_file_mutation_paths
    calls = 0

    def swap_ancestor_after_first_check(raw_source, raw_destination, binding=None):
        nonlocal calls
        calls += 1
        checked = original_authorize(raw_source, raw_destination, binding)
        if calls == 1:
            destination_parent.rmdir()
            destination_parent.symlink_to(outside, target_is_directory=True)
        return checked

    monkeypatch.setattr(
        bach_tools, "_authorized_file_mutation_paths", swap_ancestor_after_first_check)
    monkeypatch.setattr(shutil, "move", lambda *a, **k: pytest.fail("move sink must not run"))
    result = exec_tool("move_file", {
        "source": str(source),
        "destination": str(destination_parent / "escape.txt"),
    }, mode="full")
    assert calls == 2
    assert "BACH-Root" in result
    assert source.read_text(encoding="utf-8") == "inside"
    assert not (outside / "escape.txt").exists()


def test_bound_copy_stays_in_registered_task_worktree(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    source = target / "source.txt"
    destination = target / "copy.txt"
    source.write_text("task-bound", encoding="utf-8")

    result = exec_tool("copy_file", {
        "source": str(source), "destination": str(destination)
    }, mode="safe", worker_task_binding=FakeBinding(), allowed_tools={"copy_file"})

    assert "Kopiert:" in result
    assert destination.read_text(encoding="utf-8") == "task-bound"


def test_copy_and_move_refusals_before_the_sink_are_not_applied(tmp_path, monkeypatch):
    """A refused path is not an unknown effect.

    worker_tool_bridge quarantines a bound run on effect_state "unknown" and
    releases its lease as blocked; write/edit/mkdir already answer not_applied.
    """
    from hub import bach_paths

    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    (target / "a.txt").write_text("a", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    for name in ("copy_file", "move_file"):
        for args, reason in [
            ({"source": "a.txt", "destination": str(outside / "b.txt")}, "write_path_denied"),
            ({"source": "missing.txt", "destination": "b.txt"}, "invalid_arguments"),
            ({"source": "a.txt", "destination": "new/sub/b.txt"}, "invalid_arguments"),
        ]:
            result = exec_tool(name, args, mode="full", worker_task_binding=FakeBinding(),
                               allowed_tools={name})
            assert getattr(result, "_effect_state", None) == "not_applied", (name, args, str(result))
            assert result._reason == reason
    assert sorted(p.name for p in target.iterdir()) == ["a.txt"]
    assert list(outside.iterdir()) == []

    trusted_root = tmp_path / "bach"
    (trusted_root / "user").mkdir(parents=True)
    source = trusted_root / "user" / "a.txt"
    source.write_text("a", encoding="utf-8")
    monkeypatch.setattr(bach_paths, "BACH_ROOT", trusted_root)
    for name in ("copy_file", "move_file"):
        result = exec_tool(name, {"source": str(source), "destination": str(outside / "b.txt")},
                           mode="full")
        assert getattr(result, "_effect_state", None) == "not_applied" and "BACH-Root" in result
    assert source.exists() and list(outside.iterdir()) == []


def test_bound_safe_mode_relative_paths_mean_the_task_tree(tmp_path, monkeypatch):
    """The worker host runs in BACH_SYSTEM_DIR (launchd: cd ~/services/bach/system).

    is_safe_write_path resolved a bound worker's relative path against that cwd and
    refused it as a BACH system file in safe mode (like the live guard before #927).
    """
    from hub._services.chat import bach_tools

    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    host_system = tmp_path / "live" / "system"
    host_system.mkdir(parents=True)
    monkeypatch.setattr(bach_tools, "BACH_SYSTEM_DIR", str(host_system.resolve()))
    monkeypatch.chdir(host_system)
    (target / "a.txt").write_text("a", encoding="utf-8")

    def bound(name, args):
        return exec_tool(name, args, mode="safe", worker_task_binding=FakeBinding(),
                         allowed_tools={name})

    assert "Ordner erstellt:" in bound("create_directory", {"path": "pkg"})
    assert "Kopiert:" in bound("copy_file", {"source": "a.txt", "destination": "pkg/b.txt"})
    assert "Verschoben:" in bound("move_file", {"source": "pkg/b.txt", "destination": "pkg/c.txt"})
    assert "Bearbeitet:" in bound("edit_file", {"path": "pkg/c.txt", "old_text": "a", "new_text": "c"})
    assert (target / "pkg" / "c.txt").read_text(encoding="utf-8") == "c"
    # The system folder itself stays closed: absolute for the bound worker, relative unbound.
    assert "Ordner erstellt:" not in bound("create_directory", {"path": str(host_system / "evil")})
    assert "Ordner erstellt:" not in exec_tool("create_directory", {"path": "evil"}, mode="safe")
    assert list(host_system.iterdir()) == []


def test_unknown_lock_status_blocks_mutation(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    def unknown(*args, **kwargs):
        raise guard.WorkerWriteGuardError("unknown lock")
    monkeypatch.setattr(guard, "_fresh_locks", unknown)
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.authorize_mutation(FakeBinding(), paths=(target / "file.txt",))


def test_git_registration_requires_exact_task_branch(tmp_path):
    repo = tmp_path / "repo"
    root = tmp_path / "worktrees"
    target = root / "task-41"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    (repo / "README.md").write_text("test", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)
    root.mkdir()
    subprocess.run(["git", "worktree", "add", str(target), "-b", "bach-task/41", "main"],
                   cwd=repo, check=True, capture_output=True)
    assert guard._registered_tree(repo, root, 41) == target
    subprocess.run(["git", "checkout", "--detach"], cwd=target, check=True, capture_output=True)
    with pytest.raises(guard.WorkerWriteGuardError):
        guard._registered_tree(repo, root, 41)


def test_bound_check_uses_checked_cwd_and_rejects_mutating_commands(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    calls = []
    results = iter([
        _sandbox_result(returncode=0, stdout="ok", stderr=""),
        _sandbox_result(returncode=7, stdout="", stderr="check failed"),
        _sandbox_result(returncode=-9, stdout="partial", stderr="", timed_out=True),
    ])
    def isolated(argv, *, limits, cwd, shell, env=None):
        calls.append((argv, limits, cwd, shell))
        return next(results)
    monkeypatch.setattr(sandbox, "run_isolated", isolated)
    success = guard.run_bound_check(FakeBinding(), "python -m pytest -q", target)
    assert "Prüfung erfolgreich" in success and "Exitcode 0" in success and "ok" in success
    assert calls[0][2] == str(target) and calls[0][3] is False
    assert calls[0][1].timeout_sec == 60 and calls[0][1].memory_mb is None
    failure = guard.run_bound_check(FakeBinding(), "python -m pytest -q", target)
    assert "Prüfung fehlgeschlagen" in failure and "Exitcode 7" in failure and "check failed" in failure
    timeout = guard.run_bound_check(FakeBinding(), "python -m pytest -q", target)
    assert "Timeout nach 60s" in timeout and "Exitcode -9" in timeout
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.run_bound_check(FakeBinding(), "python -c print(1)", target)
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.run_bound_check(FakeBinding(), "git push origin main", target)
    assert len(calls) == 3


def test_bound_check_returns_typed_result_and_preserves_timeout_memory(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    expected = [
        _sandbox_result(returncode=0, stdout="ok", stderr=""),
        _sandbox_result(returncode=-9, stdout="partial", stderr="", timed_out=True),
        _sandbox_result(returncode=-9, stdout="partial", stderr="", memory_exceeded=True),
    ]
    results = iter(expected)
    monkeypatch.setattr(sandbox, "run_isolated", lambda *a, **k: next(results))
    actual = [guard.run_bound_check(FakeBinding(), "python -m pytest -q", target, return_result=True)
              for _ in expected]
    assert all(type(item) is sandbox.SandboxResult for item in actual)
    assert [item.returncode for item in actual] == [0, -9, -9]
    assert [item.timed_out for item in actual] == [False, True, False]
    assert [item.memory_exceeded for item in actual] == [False, False, True]


def test_bound_check_fails_closed_on_unknown_return_result_shape(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    monkeypatch.setattr(sandbox, "run_isolated", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="looks successful", stderr="", timed_out=False, memory_exceeded=False))
    with pytest.raises(guard.WorkerWriteGuardError, match="nicht typisiert"):
        guard.run_bound_check(FakeBinding(), "python -m pytest -q", target, return_result=True)


def test_bound_check_rejects_external_compileall_ruff_pytest_and_cache_targets_before_spawn(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    from hub import safe_exec
    external = tmp_path.parent / "outside-task-tree"
    commands = [
        f"python -m compileall {external}",
        f"ruff check --fix {external}",
        f"ruff check --output-file={external / 'report.txt'} .",
        f"ruff check --cache-dir={external / 'ruff-cache'} .",
        f"python -m pytest --basetemp={external} .",
        f"python -m pytest {external / 'test_outside.py'}",
        f"python -m pytest -o cache_dir={external / 'pytest-cache'} .",
        f"python -m pytest --junitxml={external / 'results.xml'} .",
        f"python -m pytest --cov-report=html:{external / 'coverage-html'} .",
    ]
    monkeypatch.setattr(safe_exec, "resolve_executable", lambda command, allowed: ["resolved-check"])
    monkeypatch.setattr(sandbox, "run_isolated", lambda *a, **k: pytest.fail("must reject before process start"))
    for command in commands:
        with pytest.raises(guard.WorkerWriteGuardError):
            guard.run_bound_check(FakeBinding(), command, target)


def test_bound_check_keeps_compileall_bytecode_inside_task_tree(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    calls = []
    def isolated(argv, *, limits, cwd, shell, env=None):
        calls.append((argv, cwd, shell, env))
        return _sandbox_result(returncode=0, stdout="ok", stderr="")
    monkeypatch.setattr(sandbox, "run_isolated", isolated)
    result = guard.run_bound_check(FakeBinding(), "python -m compileall -q .", target)
    assert "Prüfung erfolgreich" in result and len(calls) == 1
    assert calls[0][1] == str(target) and calls[0][2] is False
    assert calls[0][3]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert calls[0][3]["PYTHONPYCACHEPREFIX"] == str(target / ".cache" / ".worker-check" / "python-pycache")
    assert calls[0][3]["BACH_DB"] == str(target / ".cache" / ".worker-check" / "worker-check.sqlite3")


def test_bound_check_runs_pytest_with_task_local_inputs_outputs_and_environment(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    from hub import safe_exec
    external_db = tmp_path / "external-bach.db"
    monkeypatch.setenv("BACH_DB", str(external_db))
    (target / "test_smoke.py").write_text("def test_smoke():\n    assert True\n", encoding="utf-8")
    calls = []
    authorized_paths = []
    original_authorize = guard.authorize_mutation
    def recording_authorize(*args, **kwargs):
        result = original_authorize(*args, **kwargs)
        authorized_paths.extend(result[1])
        return result
    def isolated(argv, *, limits, cwd, shell, env=None):
        calls.append((argv, cwd, shell, env))
        return _sandbox_result(returncode=0, stdout="1 passed", stderr="")
    monkeypatch.setattr(safe_exec, "resolve_executable", lambda command, allowed: ["resolved-python", *safe_exec.tokenize(command)[1:]])
    monkeypatch.setattr(sandbox, "run_isolated", isolated)
    monkeypatch.setattr(guard, "authorize_mutation", recording_authorize)
    result = guard.run_bound_check(FakeBinding(), "python -m pytest -q -- test_smoke.py", target)
    assert "Prüfung erfolgreich" in result and len(calls) == 1
    argv, cwd, shell, env = calls[0]
    assert argv[0] == "resolved-python" and argv[1:3] == ["-m", "pytest"]
    assert str(target / "test_smoke.py") in argv
    # POSIX gives each invocation its own run-<uuid> below pytest-temp (f9b0b1d63b0).
    basetemp = Path(argv[argv.index("--basetemp") + 1])
    pytest_temp = target / ".cache" / ".worker-check" / "pytest-temp"
    assert basetemp == pytest_temp or (basetemp.parent == pytest_temp and basetemp.name.startswith("run-"))
    assert "cache_dir=" + str(target / ".cache" / ".worker-check" / "pytest-cache") in argv
    assert "addopts=" in argv
    assert "testpaths=" + str(target) in argv and "confcutdir=" + str(target) in argv
    assert argv.index("--") > argv.index("cache_dir=" + str(target / ".cache" / ".worker-check" / "pytest-cache"))
    assert cwd == str(target) and shell is False
    assert env["BACH_DB"] == str(target / ".cache" / ".worker-check" / "worker-check.sqlite3")
    assert env["PYTHONPYCACHEPREFIX"] == str(target / ".cache" / ".worker-check" / "python-pycache")
    assert env["PYTEST_ADDOPTS"] == "" and env["PYTEST_PLUGINS"] == ""
    assert env["RUFF_CACHE_DIR"] == str(target / ".cache" / ".worker-check" / "ruff-cache")
    authorized = set(authorized_paths)
    for relative in ("home", "tmp", "xdg-cache", "python-pycache", "ruff-cache", "mypy-cache",
                     "pyright-cache", "npm-cache", "pip-cache", "uv-cache", "pre-commit-cache",
                     ".coverage", "pytest-debug-temp", "worker-check.sqlite3", "npmrc", "npm-globalrc",
                     "local-app-data", "app-data", "pytest-temp", "pytest-cache"):
        assert target / ".cache" / ".worker-check" / relative in authorized
    assert external_db not in authorized


def test_bound_check_materializes_parent_before_real_pytest_tmp_path(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    from hub import safe_exec

    if os.name == "nt" and not sandbox.HAS_PSUTIL:
        pytest.skip("Prozessbaum-Isolation unter Windows erfordert psutil")

    (target / "test_tmp_path.py").write_text(
        "def test_real_tmp_path_writes_file(tmp_path):\n"
        "    output = tmp_path / 'probe.txt'\n"
        "    output.write_text('ok', encoding='utf-8')\n"
        "    assert output.read_text(encoding='utf-8') == 'ok'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(Path(pytest.__file__).resolve().parents[1]))
    monkeypatch.setattr(safe_exec, "resolve_executable",
                        lambda *_args, **_kwargs: [sys.executable])
    result = guard.run_bound_check(
        FakeBinding(), "python -m pytest -q -- test_tmp_path.py", target,
        timeout=90, return_result=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    state = target / ".cache" / ".worker-check"
    assert (state / "home").is_dir()
    assert (state / "tmp").is_dir()
    assert (state / "pytest-temp").is_dir()
    assert (state / "pytest-cache").is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Native Windows directory handles required")
def test_windows_task_directory_rejects_junction_before_outside_creation(tmp_path):
    import _winapi

    root = tmp_path / "task"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    link = root / "junction"
    _winapi.CreateJunction(str(outside), str(link))
    try:
        with pytest.raises(guard.WorkerWriteGuardError):
            guard._create_task_directory_windows(root, link / "must-not-exist")
        assert list(outside.iterdir()) == []
    finally:
        os.rmdir(link)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows directory handles required")
def test_windows_task_directory_holds_parent_against_rename(tmp_path, monkeypatch):
    import ctypes

    root = tmp_path / "task"
    parent = root / "cache"
    parent.mkdir(parents=True)
    parked = root / "parked"
    real_loader = ctypes.WinDLL
    native = real_loader("ntdll")
    real_create = native.NtCreateFile
    observations = []

    class CreateWithRenameAttempt:
        @property
        def argtypes(self):
            return real_create.argtypes

        @argtypes.setter
        def argtypes(self, value):
            real_create.argtypes = value

        @property
        def restype(self):
            return real_create.restype

        @restype.setter
        def restype(self, value):
            real_create.restype = value

        def __call__(self, *args):
            component = args[2]._obj.ObjectName.contents.Buffer
            if component == "leaf":
                with pytest.raises(PermissionError):
                    parent.rename(parked)
                observations.append(component)
            return real_create(*args)

    proxy = SimpleNamespace(NtCreateFile=CreateWithRenameAttempt())
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **kwargs:
                        proxy if name == "ntdll" else real_loader(name, **kwargs))
    guard._create_task_directory_windows(root, parent / "leaf")
    assert observations == ["leaf"]
    assert (parent / "leaf").is_dir() and not parked.exists()
    # Every handle is closed on return, including ancestor handles.
    parent.rename(parked)
    parked.rename(parent)


def test_bound_check_returns_structured_timeout_result(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    from hub import safe_exec
    response = _sandbox_result(returncode=-9, stdout="partial", stderr="", timed_out=True)
    monkeypatch.setattr(safe_exec, "resolve_executable", lambda command, allowed: ["resolved-python"])
    monkeypatch.setattr(sandbox, "run_isolated", lambda *a, **k: response)
    result = guard.run_bound_check(
        FakeBinding(), "python -m pytest -q -- test_generated.py", target, timeout=60, return_result=True)
    assert type(result) is sandbox.SandboxResult and result is response
    assert result.returncode == -9 and result.timed_out is True and result.memory_exceeded is False
    # Without the owner's cleanup attestation an abort stays fail-closed.
    unattested = sandbox.SandboxResult(returncode=-9, stdout="partial", stderr="", timed_out=True)
    monkeypatch.setattr(sandbox, "run_isolated", lambda *a, **k: unattested)
    with pytest.raises(guard.WorkerWriteGuardError, match="Nachherbereinigung"):
        guard.run_bound_check(
            FakeBinding(), "python -m pytest -q -- test_generated.py", target, timeout=60, return_result=True)

def test_windows_check_fails_closed_without_process_tree_cleanup(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    from core import sandbox
    monkeypatch.setattr(guard.os, "name", "nt")
    monkeypatch.setattr(sandbox, "HAS_PSUTIL", False)
    monkeypatch.setattr(sandbox, "run_isolated", lambda *a, **k: pytest.fail("must not spawn"))
    with pytest.raises(guard.WorkerWriteGuardError, match="Prozessbaum"):
        guard.run_bound_check(FakeBinding(), "python -m pytest -q", target)



def test_write_grants_are_explicit_and_recycle_is_never_task_scoped():
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.require_write_grant("write_file", None)
    guard.require_write_grant("write_file", {"write_file"})
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.block_bound_recycle(FakeBinding())


def test_lock_scanner_malformed_output_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "_scanner_path", lambda: tmp_path / "scanner.py")
    monkeypatch.setattr(guard, "_RUN", lambda *a, **k: SimpleNamespace(returncode=0, stdout="not-json"))
    with pytest.raises(guard.WorkerWriteGuardError):
        guard._scan_locks(tmp_path)



def test_start_authorization_reads_lease_and_checks_locks(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    root = tmp_path / "worktrees"
    repo.mkdir()
    root.mkdir()
    binding = FakeBinding()
    calls = []
    monkeypatch.setattr(guard, "_paths", lambda *a, **k: (repo, root))
    monkeypatch.setattr(guard, "_fresh_locks", lambda *a, **k: calls.append("scan"))
    target = guard.authorize_start(binding, 41)
    assert target == root / "task-41"
    assert calls == ["scan"]
    assert binding._client.calls


def test_lock_scanner_rejects_foreign_locks_and_unknown_twin(tmp_path, monkeypatch):
    scanner = tmp_path / "scanner.py"
    monkeypatch.setattr(guard, "_scanner_path", lambda: scanner)
    payload = {"checked": str(tmp_path.resolve()), "twin_status": "ok",
               "locks": [{"path": str(tmp_path / "LOCK.foreign.txt"), "scope": "foreign"}]}
    monkeypatch.setattr(
        guard, "_RUN",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout=json.dumps(payload)),
    )
    with pytest.raises(guard.WorkerWriteGuardError):
        guard._scan_locks(tmp_path)
    payload["locks"] = []
    payload["twin_status"] = "unknown"
    monkeypatch.setattr(
        guard, "_RUN",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(payload)),
    )
    with pytest.raises(guard.WorkerWriteGuardError):
        guard._scan_locks(tmp_path, main_repo=True)


def test_bound_runtime_forwards_explicit_grant_without_agent_controller():
    grants = {"write_file"}
    binding = FakeBinding()
    session = SimpleNamespace(
        worker_task_binding=binding,
        require_task_binding=True,
        allowed_tools=grants,
    )

    kwargs = chat_runtime._tool_dispatch_kwargs(session, agent_operations=None)

    assert kwargs == {
        "worker_task_binding": binding,
        "require_task_binding": True,
        "allowed_tools": grants,
    }
    assert kwargs["allowed_tools"] is grants
    assert "agent_operations" not in kwargs


def test_bound_runtime_missing_grant_stays_fail_closed(tmp_path):
    binding = FakeBinding()
    session = SimpleNamespace(worker_task_binding=binding, require_task_binding=True)
    kwargs = chat_runtime._tool_dispatch_kwargs(session, agent_operations=None)
    target = tmp_path / "must-not-exist.txt"

    result = exec_tool(
        "write_file", {"path": str(target), "content": "blocked"}, "full", **kwargs
    )

    assert "BLOCKIERT" in result
    assert not target.exists()


def test_bound_runtime_revoked_binding_stays_blocked(tmp_path):
    class RevokedBinding(FakeBinding):
        def assert_active(self):
            raise RuntimeError("revoked")

    binding = RevokedBinding()
    grants = {"write_file"}
    session = SimpleNamespace(
        worker_task_binding=binding,
        require_task_binding=True,
        allowed_tools=grants,
    )
    kwargs = chat_runtime._tool_dispatch_kwargs(session, agent_operations=None)
    target = tmp_path / "revoked-must-not-exist.txt"

    result = exec_tool(
        "write_file", {"path": str(target), "content": "blocked"}, "full", **kwargs
    )

    assert "BLOCKIERT" in result
    assert not target.exists()


def test_unbound_required_session_does_not_forward_session_grants():
    grants = {"write_file"}
    session = SimpleNamespace(
        worker_task_binding=None,
        require_task_binding=True,
        allowed_tools=grants,
    )

    kwargs = chat_runtime._tool_dispatch_kwargs(session, agent_operations=None)

    assert kwargs == {
        "worker_task_binding": None,
        "require_task_binding": True,
    }



def test_nested_lock_blocks_write_when_destination_parent_is_missing(tmp_path, monkeypatch):
    _, _, target = _authorization_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(guard, "_fresh_locks", _REAL_FRESH_LOCKS)
    nested_parent = target / "docs" / "sub"
    nested_parent.mkdir(parents=True)
    lock_file = nested_parent / "LOCK.foreign.txt"
    lock_file.write_text("foreign owner", encoding="utf-8")
    scanned = []
    def scan(path, *, main_repo=False, creation_anchor=None, task_scoped_root=None):
        path = Path(creation_anchor or path)  # creation mode scans from the nearest existing folder
        scanned.append(path)
        if path == nested_parent and lock_file.exists():
            raise guard.WorkerWriteGuardError("nested lock")
        return {}
    monkeypatch.setattr(guard, "_scan_locks", scan)
    with pytest.raises(guard.WorkerWriteGuardError, match="nested lock"):
        guard.authorize_mutation(FakeBinding(), paths=(nested_parent / "not-created" / "new.py",))
    assert nested_parent in scanned
    assert not (nested_parent / "not-created").exists()


def test_start_scans_nearest_existing_ancestor_when_worktrees_root_is_missing(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    ancestor = tmp_path / "worktree-parent"
    ancestor.mkdir()
    root = ancestor / "not-created" / "worktrees"
    lock_file = ancestor / "LOCK.foreign.txt"
    lock_file.write_text("foreign owner", encoding="utf-8")
    monkeypatch.setattr(guard, "_paths", lambda *a, **k: (repo, root))
    monkeypatch.setattr(guard, "_fresh_locks", _REAL_FRESH_LOCKS)
    scanned = []
    def scan(path, *, main_repo=False, creation_anchor=None, task_scoped_root=None):
        path = Path(creation_anchor or path)  # creation mode scans from the nearest existing folder
        scanned.append(path)
        if path == ancestor and lock_file.exists():
            raise guard.WorkerWriteGuardError("ancestor lock")
        return {}
    monkeypatch.setattr(guard, "_scan_locks", scan)
    with pytest.raises(guard.WorkerWriteGuardError, match="ancestor lock"):
        guard.authorize_start(FakeBinding(), 41)
    assert ancestor in scanned
    assert not root.exists()


def test_chat_runtime_caller_forwards_session_grant_without_agent_operations(bridge, monkeypatch):
    from hub._services.chat import chat_runtime as runtime_module
    calls = []
    class Backend:
        def __init__(self):
            self.round = 0
        def get_default_model(self):
            return "isolated-model"
        async def chat(self, messages, **kwargs):
            self.round += 1
            if self.round == 1:
                tool_calls = [{"function": {"name": "get_datetime", "arguments": {}}}]
                return {"content": "", "tool_calls": tool_calls,
                        "raw_message": {"role": "assistant", "content": "", "tool_calls": tool_calls}}
            return {"content": "finished", "tool_calls": [],
                    "raw_message": {"role": "assistant", "content": "finished"}}
        def tool_response_message(self, content, tool_call_id=""):
            return {"role": "tool", "content": content}
    runtime = runtime_module.ChatRuntime(Backend())
    runtime.max_tool_rounds = 3
    runtime.hook_every = 999
    session = runtime.get_session("bound-grant-dispatch")
    session.worker_task_binding = bridge.binding
    session.require_task_binding = True
    session.allowed_tools = {"get_datetime"}
    assert runtime.agent_operations is None
    monkeypatch.setattr(runtime_module, "exec_tool",
                        lambda *a, **kw: calls.append((a, kw)) or "tool result")
    answer = asyncio.run(runtime.process("Prüfe den gebundenen Toolaufruf", "bound-grant-dispatch",
                                         work_priority="background"))
    assert str(answer) == "finished"
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == "get_datetime"
    assert kwargs["allowed_tools"] is session.allowed_tools
    assert kwargs["worker_task_binding"] is bridge.binding
    assert kwargs["require_task_binding"] is True
    assert "agent_operations" not in kwargs

def test_bound_safe_shell_without_worktree_or_cwd_uses_restricted_runner(monkeypatch):
    from hub._services.chat import bach_tools

    binding = FakeBinding()
    calls = []
    def restricted(command, *, allowed):
        calls.append((command, allowed))
        return "read-only result"
    monkeypatch.setattr(bach_tools, "run_shell_restricted", restricted)

    result = exec_tool(
        "safe_shell", {"command": "uname -a"}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"safe_shell"},
    )

    assert result == "read-only result"
    assert calls == [("uname -a", bach_tools.SAFE_BASES)]
    assert binding._client.calls == [(41, "lease-41", binding._now)]


@pytest.mark.parametrize("command", [
    "echo synthetic > /tmp/synthetic-output",
    "find . -exec echo synthetic",
    "sysctl -w synthetic=1",
    "git push origin main",
    "cat ~/.ssh/synthetic-credential",
])
def test_bound_safe_shell_still_blocks_writes_and_secret_paths(monkeypatch, command):
    from hub._services.chat import bach_tools

    binding = FakeBinding()
    monkeypatch.setattr(
        bach_tools, "run_shell_restricted",
        lambda *args, **kwargs: pytest.fail("blocked command reached runner"),
    )
    result = exec_tool(
        "safe_shell", {"command": command}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"safe_shell"},
    )
    assert "blockiert" in result.lower() or "nicht erlaubt" in result.lower()
    assert "synthetic-credential" not in result

def _public_reader_tree(tmp_path, monkeypatch, task_id=41):
    repo = tmp_path / "repo"
    worktrees = tmp_path / "worktrees"
    repo.mkdir()
    worktrees.mkdir()
    _run_git(["init", "-b", "main"], repo)
    _run_git(["config", "user.name", "Reader Test"], repo)
    _run_git(["config", "user.email", "reader@example.invalid"], repo)
    (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (repo / "README.md").write_text("public base\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "base.py").write_text("base code\n", encoding="utf-8")
    (repo / "tracked.ignored").write_text("must not read\n", encoding="utf-8")
    _run_git(["add", ".gitignore", "README.md", "src/base.py"], repo)
    _run_git(["add", "-f", "tracked.ignored"], repo)
    _run_git(["commit", "-m", "public base"], repo)
    _run_git(["remote", "add", "origin", "https://github.com/ellmos-ai/bach.git"], repo)
    sha = _run_git(["rev-parse", "HEAD"], repo, text=True).stdout.strip()
    target = worktrees / f"task-{task_id}"
    _run_git(["worktree", "add", str(target), "-b", f"bach-task/{task_id}", sha], repo)
    from hub import worker_git
    worker_git._store_public_source_registration(repo, target, task_id, {
        "schema": worker_git._PUBLIC_SOURCE_SCHEMA, "task_id": "",
        "repository": "ellmos-ai/bach", "origin": "https://github.com/ellmos-ai/bach",
        "source_ref": "refs/heads/main", "source_sha": sha, "visibility": "public",
        "private": False, "metadata_verified": True, "ref_verified": True,
        "verified_at": worker_git._utc_now(),
    })
    (target / "src" / "new.ignored").write_text("ignored secret marker\n", encoding="utf-8")
    (target / "src" / "new.py").write_text("needle new task source\n", encoding="utf-8")
    (target / "src" / "base.py").write_text("needle modified by task\n", encoding="utf-8")
    (target / "src" / "secret.pem").write_text("needle secret\n", encoding="utf-8")
    private = tmp_path / "outside-private.txt"
    private.write_text("needle private target\n", encoding="utf-8")
    try:
        (target / "src" / "link.py").symlink_to(private)
    except (OSError, NotImplementedError):
        pass
    monkeypatch.setattr(guard, "_paths", lambda *a, **k: (repo, worktrees))
    monkeypatch.setattr(guard, "_fresh_locks", lambda *a, **k: None)
    return repo, worktrees, target, private


def _run_git(argv, cwd, *, text=False):
    import subprocess
    return subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True,
                          text=text, timeout=10)


def test_task_reader_scope_includes_new_files_but_excludes_ignored_secret_and_symlink(
        tmp_path, monkeypatch):
    _repo, _worktrees, target, private = _public_reader_tree(tmp_path, monkeypatch)
    binding = FakeBinding()
    scope = guard.authorize_task_read(
        binding, ".", secret_check=lambda path: path.name == "secret.pem",
    )
    relative = {path.relative_to(target).as_posix() for path in scope.files}
    assert "README.md" in relative and "src/new.py" in relative
    assert "src/new.ignored" not in relative and "tracked.ignored" not in relative
    assert "src/secret.pem" not in relative and "src/link.py" not in relative
    assert scope.provenance["README.md"] == "public_base"
    assert scope.provenance["src/base.py"] == "task_artifact"
    assert scope.provenance["src/new.py"] == "task_artifact"
    assert scope.provenance[".gitignore"] == "public_base"
    with pytest.raises(guard.WorkerWriteGuardError):
        guard.authorize_task_read(binding, str(private), secret_check=lambda _path: False)


@pytest.mark.skipif(not _NOFOLLOW_OPEN, reason="symlink-free open needs O_NOFOLLOW and dir_fd")
def test_task_reader_uses_current_scope_and_symlink_free_open(tmp_path, monkeypatch):
    _repo, _worktrees, target, private = _public_reader_tree(tmp_path, monkeypatch)
    binding = FakeBinding()
    result = exec_tool(
        "read_file", {"path": str(target / "src" / "new.py")}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"read_file", "start_task_worktree"},
    )
    assert "needle new task source" in result
    denied_secret = exec_tool(
        "read_file", {"path": str(target / "src" / "secret.pem")}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"read_file", "start_task_worktree"},
    )
    assert "BLOCKIERT" in denied_secret and "needle secret" not in denied_secret
    denied_link = exec_tool(
        "read_file", {"path": str(target / "src" / "link.py")}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"read_file", "start_task_worktree"},
    )
    assert "BLOCKIERT" in denied_link and "needle private target" not in denied_link
    denied = exec_tool(
        "read_file", {"path": str(private)}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"read_file", "start_task_worktree"},
    )
    assert "BLOCKIERT" in denied and "needle private target" not in denied
    listing = exec_tool(
        "list_directory", {"path": str(target / "src")}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"list_directory", "start_task_worktree"},
    )
    assert "base.py" in listing and "new.py" in listing
    assert "new.ignored" not in listing and "secret.pem" not in listing and "link.py" not in listing
    listing = exec_tool(
        "list_directory", {"path": str(target)}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"list_directory", "start_task_worktree"},
    )
    assert "README.md" in listing and "src" in listing
    assert "new.py" not in listing and "tracked.ignored" not in listing
    search = exec_tool(
        "search_text", {"path": str(target), "pattern": "needle", "recursive": True}, "safe",
        worker_task_binding=binding, require_task_binding=True,
        allowed_tools={"search_text", "start_task_worktree"},
    )
    assert "base.py" in search and "new.py" in search
    assert "ignored" not in search and "secret.pem" not in search and "link.py" not in search



@pytest.mark.skipif(not _NOFOLLOW_OPEN, reason="symlink-free open needs O_NOFOLLOW and dir_fd")
def test_authorized_task_file_closes_stream_on_normal_and_exceptional_exit(tmp_path, monkeypatch):
    import os

    _repo, _worktrees, target, _private = _public_reader_tree(tmp_path, monkeypatch)
    binding = FakeBinding()
    scope = guard.authorize_task_read(
        binding, ".", secret_check=lambda path: path.name == "secret.pem",
    )
    source = target / "src" / "new.py"

    with guard.open_authorized_task_file(scope, source) as normal_stream:
        normal_fd = normal_stream.fileno()
        assert normal_stream.read() == b"needle new task source\n"
    assert normal_stream.closed
    with pytest.raises(OSError):
        os.fstat(normal_fd)

    class SentinelConsumerError(Exception):
        pass

    sentinel = SentinelConsumerError("synthetic consumer exit")
    with pytest.raises(SentinelConsumerError) as caught, guard.open_authorized_task_file(scope, source) as exceptional_stream:
        exceptional_fd = exceptional_stream.fileno()
        raise sentinel
    assert caught.value is sentinel
    assert exceptional_stream.closed
    with pytest.raises(OSError):
        os.fstat(exceptional_fd)


def test_task_reader_rejects_hardlinks_and_changed_base_registration(tmp_path, monkeypatch):
    import os

    repo, _worktrees, target, private = _public_reader_tree(tmp_path, monkeypatch)
    binding = FakeBinding()
    hardlink = target / "linked.txt"
    try:
        os.link(private, hardlink)
    except OSError:
        pytest.skip("Hardlinks are unavailable")
    scope = guard.authorize_task_read(binding, ".", secret_check=lambda _path: False)
    assert hardlink not in scope.files
    from hub import worker_git
    _run_git(["checkout", "main"], repo)
    (repo / "moved-main.txt").write_text("main moved\n", encoding="utf-8")
    _run_git(["add", "moved-main.txt"], repo)
    _run_git(["commit", "-m", "advance main"], repo)
    record = worker_git.read_task_public_source_registration(repo, target, 41)
    assert record["source_sha"] != _run_git(["rev-parse", "main"], repo, text=True).stdout.strip()
    _run_git(["add", "src/base.py", "src/new.py"], target)
    _run_git(["commit", "-m", "task implementation"], target)
    assert worker_git.read_task_public_source_registration(repo, target, 41)["source_sha"] == record["source_sha"]
    assert guard.authorize_task_read(binding, ".", secret_check=lambda _path: False).root == target


def _mock_lock_scanner(tmp_path, monkeypatch):
    """Deterministic lock_scan.py stand-in: reports links and LOCK*.txt below the target.

    CI hosts have no canonical scanner, and a developer's own scanner walks real twins.
    """
    scanner = tmp_path / "mock_lock_scanner.py"
    scanner.write_text(
        "import sys, json, stat\n"
        "from pathlib import Path\n"
        "def _is_dir_redirect(p):\n"
        "    try:\n"
        "        st = p.lstat()\n"
        "    except OSError: return False\n"
        "    if stat.S_ISLNK(st.st_mode): return True\n"
        "    tag = getattr(st, 'st_reparse_tag', None)\n"
        "    return tag is not None and bool(tag & 0x20000000)\n"
        "target = Path(sys.argv[2]).resolve(strict=False)\n"
        "has_links = any(p.is_symlink() or _is_dir_redirect(p) for p in target.rglob('*'))\n"
        "locks = [{'path': str(p)} for p in target.rglob('LOCK*.txt')]\n"
        "payload = {'checked': str(target), 'locks': locks, 'hook_guards': [], 'twin_status': 'not-applicable', 'descendants_complete': not has_links, 'twins_checked': []}\n"
        "print(json.dumps(payload))\n"
        "sys.exit(0 if not (has_links or locks) else 1)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BACH_LOCK_SCAN", str(scanner))


def test_cleanup_pytest_current_links_removes_nested_symlinks(tmp_path, monkeypatch):
    _mock_lock_scanner(tmp_path, monkeypatch)

    worktree = tmp_path / "worktree"
    worktree.mkdir()
    nested_dir = worktree / ".cache" / ".worker-check" / "pytest-temp" / "run-test" / "nested_dir"
    nested_dir.mkdir(parents=True)
    target_dir = tmp_path / "target_dir"
    target_dir.mkdir()
    link = nested_dir / "symlink_dir"
    try:
        link.symlink_to(target_dir)
    except OSError:
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(target_dir), str(link))
        else:
            raise

    assert link.exists()
    assert link.is_symlink() or guard._is_directory_redirect(link)

    with pytest.raises(guard.WorkerWriteGuardError, match="Sperrscan ist unvollständig"):
        guard._scan_locks(worktree)

    guard._cleanup_pytest_current_links(worktree)

    assert not link.exists()
    assert not link.is_symlink()
    assert not guard._is_directory_redirect(link)

    payload = guard._scan_locks(worktree)
    assert payload.get("descendants_complete") is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX per-invocation run-<uuid> basetemp cleanup")
def test_bound_check_removes_owned_pytest_run_tree_and_fixture_locks(bridge, tmp_path, monkeypatch):
    from hub import safe_exec

    repo = tmp_path / "repo"
    root = tmp_path / "worktrees"
    target = root / f"task-{bridge.binding.task_id}"
    repo.mkdir()
    target.mkdir(parents=True)
    monkeypatch.setattr(guard, "_paths", lambda *a, **k: (repo, root))
    monkeypatch.setattr(guard, "_registered_tree", lambda *a, **k: target)
    monkeypatch.setattr(guard, "_fresh_locks", lambda *a, **k: None)
    _mock_lock_scanner(tmp_path, monkeypatch)

    (target / "test_lock_fixture.py").write_text(
        "import os\n"
        "def test_creates_lock_and_readonly_dir(tmp_path):\n"
        "    (tmp_path / 'LOCK.txt').write_text('fixture lock', encoding='utf-8')\n"
        "    ro = tmp_path / 'ro_dir'\n"
        "    ro.mkdir()\n"
        "    f = ro / 'LOCK.user.test.txt'\n"
        "    f.write_text('nested lock', encoding='utf-8')\n"
        "    os.chmod(f, 0o400)\n"
        "    os.chmod(ro, 0o500)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(Path(pytest.__file__).resolve().parents[1]))
    monkeypatch.setattr(safe_exec, "resolve_executable", lambda *_a, **_kw: [sys.executable])
    result = guard.run_bound_check(
        bridge.binding, "python -m pytest -q -- test_lock_fixture.py", target,
        timeout=90, return_result=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    pytest_temp = target / ".cache" / ".worker-check" / "pytest-temp"
    assert pytest_temp.is_dir()
    assert list(pytest_temp.iterdir()) == []
    scan = guard._scan_locks(target)
    assert scan["locks"] == []
    assert scan["descendants_complete"] is True
