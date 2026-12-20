# SPDX-License-Identifier: MIT
"""Automatic default worker_repo_registry binding on task creation."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from hub._services.chat import worker_repo_registry as registry
from hub._services.chat.worker_lease_binding import WorkerLeaseBinding
from hub._services.task_lease import task_content_version


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _create_public_clone(tmp_path: Path, repo_id: str, label: str, commit_ts: int | None = None) -> tuple[str, Path]:
    origin_dir = tmp_path / f"origin-{repo_id.replace('/', '_')}-{label}"
    origin_dir.mkdir(parents=True, exist_ok=True)
    (origin_dir / "README.md").write_bytes(f"{repo_id} {label}\n".encode())
    _git(origin_dir, "init", "-b", "main")
    _git(origin_dir, "config", "core.autocrlf", "false")
    _git(origin_dir, "config", "user.name", "Fixture")
    _git(origin_dir, "config", "user.email", "fixture@example.invalid")
    _git(origin_dir, "add", "README.md")
    env = os.environ.copy()
    if commit_ts is not None:
        env["GIT_AUTHOR_DATE"] = f"{commit_ts} +0000"
        env["GIT_COMMITTER_DATE"] = f"{commit_ts} +0000"
    subprocess.run(
        ["git", "-C", str(origin_dir), "commit", "-m", f"Commit {label}"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    sha = _git(origin_dir, "rev-parse", "HEAD")
    _git(origin_dir, "remote", "add", "origin", f"https://github.com/{repo_id}")

    source = registry.source_clone_path(repo_id, sha)
    source.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(registry.source_root(), 0o700)
    subprocess.run(
        ["git", "clone", "-c", "core.autocrlf=false", "--no-local", str(origin_dir), str(source)],
        capture_output=True,
        text=True,
        check=True,
    )
    _git(source, "remote", "set-url", "origin", f"https://github.com/{repo_id}")
    return sha, source


@pytest.fixture
def canonical_env(tmp_path, monkeypatch):
    from hub import worker_git
    from hub._services.chat import worker_write_guard

    home = tmp_path.resolve() / "home"
    bach_dir = home / ".bach"
    bach_dir.mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("BACH_RHEINGOLD_DISABLED", "1")
    monkeypatch.delenv("BACH_DEFAULT_TASK_REPOSITORY", raising=False)

    bach_sha, bach_source = _create_public_clone(tmp_path, "ellmos-ai/bach", "v1", commit_ts=1760000100)
    ocean_sha, ocean_source = _create_public_clone(tmp_path, "ellmos-ai/open-ocean", "v1", commit_ts=1760000200)

    monkeypatch.setattr(worker_git, "get_live_repo_root", lambda: tmp_path / "no-live-repo")
    monkeypatch.setattr(worker_write_guard, "_scan_locks", lambda _p, **_kw: {"locks": [], "hook_guards": []})

    reg_path = registry.registry_path()
    reg_path.write_text(
        json.dumps(
            {
                "schema": registry.REGISTRY_SCHEMA,
                "repositories": {
                    "ellmos-ai/bach": {
                        "origin": "https://github.com/ellmos-ai/bach",
                        "default_branch": "main",
                        "visibility": "public",
                    },
                    "ellmos-ai/open-ocean": {
                        "origin": "https://github.com/ellmos-ai/open-ocean",
                        "default_branch": "main",
                        "visibility": "public",
                    },
                },
                "tasks": {},
            }
        ),
        encoding="utf-8",
    )
    if os.name != "nt":
        reg_path.chmod(0o600)

    db_path = bach_dir / "bach.db"
    schema_sql = (Path(__file__).parents[1] / "data" / "schema" / "schema.sql").read_text(encoding="utf-8")
    with sqlite3.connect(db_path) as conn:
        conn.executescript(schema_sql)

    def fetch_task(task_id: int) -> dict:
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            assert row is not None
            return dict(row)

    return SimpleNamespace(
        home=home,
        bach_dir=bach_dir,
        db_path=db_path,
        reg_path=reg_path,
        bach_sha=bach_sha,
        bach_source=bach_source,
        ocean_sha=ocean_sha,
        ocean_source=ocean_source,
        fetch_task=fetch_task,
    )


def _gui_client(canonical_env, monkeypatch):
    from gui import server

    monkeypatch.setattr(server, "BACH_DB", canonical_env.db_path)
    monkeypatch.setattr(server, "USER_DB", canonical_env.db_path)
    monkeypatch.setattr(
        server,
        "validate_token",
        lambda token: {"id": 1, "device_id": "auto-bind-test"} if token == "auto-bind-token" else None,
    )
    return TestClient(server.app, headers={"Authorization": "Bearer auto-bind-token"})


def test_gui_post_tasks_auto_binds_default_repo_and_passes_worker_gate(canonical_env, monkeypatch):
    with _gui_client(canonical_env, monkeypatch) as client:
        resp = client.post(
            "/api/tasks",
            json={"title": "Buddha soll arbeiten", "description": "Standardbindung prüfen", "priority": "P2"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    task_id = body["id"]
    assert body["repository_binding"]["state"] == "enrolled"
    assert body["repository_binding"]["repository"] == "ellmos-ai/bach"
    assert body["repository_binding"]["source_sha"] == canonical_env.bach_sha

    bound = registry.resolve_task_repository(task_id)
    row = canonical_env.fetch_task(task_id)
    assert bound.repository == "ellmos-ai/bach"
    assert bound.source_sha == canonical_env.bach_sha
    assert bound.task_version == task_content_version(row)
    assert WorkerLeaseBinding._repository_rejection_reason(row, {"allowed_repositories": ["ellmos-ai/bach"]}) is None


def test_gui_post_tasks_supports_explicit_repo_and_opt_out_and_rejects_unregistered(canonical_env, monkeypatch):
    with _gui_client(canonical_env, monkeypatch) as client:
        ocean_resp = client.post(
            "/api/tasks",
            json={"title": "Ocean Task", "repository": "ellmos-ai/open-ocean"},
        )
        assert ocean_resp.status_code == 200
        ocean_id = ocean_resp.json()["id"]
        assert registry.resolve_task_repository(ocean_id).repository == "ellmos-ai/open-ocean"

        opt_out_resp = client.post(
            "/api/tasks",
            json={"title": "Ungebundener Task", "bind_repository": False},
        )
        assert opt_out_resp.status_code == 200
        opt_out_id = opt_out_resp.json()["id"]
        assert opt_out_resp.json()["repository_binding"]["state"] == "skipped"
        with pytest.raises(registry.RepositoryBindingError):
            registry.resolve_task_repository(opt_out_id)

        bad_resp = client.post(
            "/api/tasks",
            json={"title": "Ungültiges Repo", "repository": "ellmos-ai/does-not-exist"},
        )
        assert bad_resp.status_code == 422
        assert bad_resp.json()["detail"]["code"] == "repository_not_registered"

    with sqlite3.connect(canonical_env.db_path) as conn:
        titles = [r[0] for r in conn.execute("SELECT title FROM tasks").fetchall()]
    assert "Ungültiges Repo" not in titles


def test_headless_post_tasks_auto_binds_and_rejects_unregistered(canonical_env, monkeypatch):
    from gui.api import headless

    monkeypatch.setattr(headless, "BACH_DB", str(canonical_env.db_path))
    headless.app.dependency_overrides[headless.verify_auth] = lambda: True
    try:
        with TestClient(headless.app) as client:
            resp = client.post("/api/v1/tasks", json={"title": "Headless Task", "priority": "P2"})
            assert resp.status_code == 201
            body = resp.json()
            assert body["repository_binding"]["state"] == "enrolled"
            assert registry.resolve_task_repository(body["id"]).repository == "ellmos-ai/bach"

            bad = client.post(
                "/api/v1/tasks",
                json={"title": "Unbekanntes Repo", "repository": "evil/private-repo"},
            )
            assert bad.status_code == 422
    finally:
        headless.app.dependency_overrides.pop(headless.verify_auth, None)


def test_chat_tool_task_manage_add_auto_binds_default_repo(canonical_env, monkeypatch):
    from hub._services.chat import bach_tools

    monkeypatch.setattr(bach_tools, "RUNTIME_BACH_DB", canonical_env.db_path)
    output = bach_tools.exec_tool(
        "task_manage",
        {"action": "add", "title": "Chat-Task für Buddha", "priority": "P2"},
        "safe",
    )
    assert "Task #" in output
    assert "[Repo: ellmos-ai/bach]" in output
    with sqlite3.connect(canonical_env.db_path) as conn:
        tid = conn.execute("SELECT id FROM tasks WHERE title='Chat-Task für Buddha'").fetchone()[0]
    bound = registry.resolve_task_repository(tid)
    assert bound.repository == "ellmos-ai/bach"
    assert bound.source_sha == canonical_env.bach_sha
    assert WorkerLeaseBinding._repository_rejection_reason(
        canonical_env.fetch_task(tid), {"allowed_repositories": ["ellmos-ai/bach"]}
    ) is None

    denied = bach_tools.exec_tool(
        "task_manage",
        {"action": "add", "title": "Darf nicht angelegt werden", "repository": "unknown/repo"},
        "safe",
    )
    assert isinstance(denied, bach_tools.ToolErrorText)
    assert getattr(denied, "_code", None) == "invalid_task_arguments"
    assert "nicht kanonisch registriert" in str(denied)


def test_cli_task_handler_add_auto_binds_and_supports_flags(canonical_env):
    from hub.task import TaskHandler

    handler = TaskHandler(Path(__file__).parents[1])
    handler.db_path = canonical_env.db_path
    ok, msg = handler._add(["CLI Task Standard", "--priority", "P2"])
    assert ok is True
    assert "(Repo: ellmos-ai/bach)" in msg

    ok2, msg2 = handler._add(["CLI Task Ocean", "--repository", "ellmos-ai/open-ocean"])
    assert ok2 is True
    assert "(Repo: ellmos-ai/open-ocean)" in msg2

    ok3, _ = handler._add(["CLI Task Ohne Bindung", "--no-repo-bind"])
    assert ok3 is True

    ok4, _ = handler._add(["CLI Task Ungültig", "--repository", "not/registered"])
    assert ok4 is False

    with sqlite3.connect(canonical_env.db_path) as conn:
        rows = dict(conn.execute("SELECT title, id FROM tasks").fetchall())
    assert registry.resolve_task_repository(rows["CLI Task Standard"]).repository == "ellmos-ai/bach"
    assert registry.resolve_task_repository(rows["CLI Task Ocean"]).repository == "ellmos-ai/open-ocean"
    with pytest.raises(registry.RepositoryBindingError):
        registry.resolve_task_repository(rows["CLI Task Ohne Bindung"])
    assert "CLI Task Ungültig" not in rows


def test_auto_enroll_picks_newest_clean_clone_and_skips_dirty_clone(canonical_env, tmp_path):
    newer_sha, _newer_source = _create_public_clone(tmp_path, "ellmos-ai/bach", "v2", commit_ts=1760000500)
    dirty_sha, dirty_source = _create_public_clone(tmp_path, "ellmos-ai/bach", "v3-dirty", commit_ts=1760000900)
    (dirty_source / "UNTRACKED.txt").write_text("tampered\n", encoding="utf-8")

    with sqlite3.connect(canonical_env.db_path) as conn:
        cur = conn.execute("INSERT INTO tasks (title, status, priority) VALUES ('Neuester sauberer Clone', 'pending', 'P2')")
        tid = cur.lastrowid
        conn.commit()

    receipt = registry.auto_enroll_created_task(tid, db_path=canonical_env.db_path)
    assert receipt["state"] == "enrolled"
    assert receipt["source_sha"] == newer_sha
    assert receipt["source_sha"] != dirty_sha
    assert registry.resolve_task_repository(tid).source_sha == newer_sha


def test_non_canonical_db_and_missing_registry_never_touch_host_registry(canonical_env, tmp_path):
    before = canonical_env.reg_path.read_bytes()
    other_db = tmp_path / "temp_test.db"
    other_db.write_bytes(canonical_env.db_path.read_bytes())

    skipped_other = registry.try_auto_enroll_created_task(1, db_path=other_db)
    assert skipped_other["state"] == "skipped"
    assert skipped_other["reason_code"] == "non_canonical_db"
    assert canonical_env.reg_path.read_bytes() == before

    skipped_mem = registry.try_auto_enroll_created_task(1, db_path="")
    assert skipped_mem["state"] == "skipped"
    assert skipped_mem["reason_code"] == "non_canonical_db"
    assert canonical_env.reg_path.read_bytes() == before

    canonical_env.reg_path.unlink()
    skipped_absent = registry.try_auto_enroll_created_task(1, db_path=canonical_env.db_path)
    assert skipped_absent["state"] == "skipped"
    assert skipped_absent["reason_code"] == "registry_absent"


def test_lock_fence_failure_fails_closed_without_breaking_task_creation(canonical_env, monkeypatch):
    from hub._services.chat import worker_write_guard

    def locked(_path, **_kw):
        raise RuntimeError("active lock")

    monkeypatch.setattr(worker_write_guard, "_scan_locks", locked)
    before = canonical_env.reg_path.read_bytes()

    with _gui_client(canonical_env, monkeypatch) as client:
        resp = client.post("/api/tasks", json={"title": "Task während Lock"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["repository_binding"]["state"] == "unavailable"
    assert body["repository_binding"]["reason_code"] == "registry_fence_unavailable"
    assert canonical_env.reg_path.read_bytes() == before


def _blocked_origin_with_resolver(canonical_env, repository):
    from hub import task_audit

    with sqlite3.connect(canonical_env.db_path) as conn:
        origin = conn.execute(
            "INSERT INTO tasks (title, status, priority) VALUES ('Ursprung', 'pending', 'P2')").lastrowid
        conn.commit()
    assert registry.auto_enroll_created_task(origin, repository=repository)["state"] == "enrolled"
    with sqlite3.connect(canonical_env.db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT * FROM tasks WHERE id=?", (origin,)).fetchone())
        resolver = task_audit._ensure_block_resolver(
            conn, origin, row, reason="test block", changed_by="test", now="2026-11-28T10:00:00+00:00")
        conn.commit()
    assert resolver is not None
    return origin, resolver


def test_resolver_task_inherits_origin_repository(canonical_env):
    _origin, resolver = _blocked_origin_with_resolver(canonical_env, "ellmos-ai/open-ocean")
    with pytest.raises(registry.RepositoryBindingError):
        registry.resolve_task_repository(resolver)

    receipt = registry.enroll_resolver_task_repository(resolver)
    assert receipt["state"] == "enrolled"
    bound = registry.resolve_task_repository(resolver)
    assert bound.repository == "ellmos-ai/open-ocean"
    assert bound.source_sha == canonical_env.ocean_sha
    assert WorkerLeaseBinding._repository_rejection_reason(
        canonical_env.fetch_task(resolver), {"allowed_repositories": []}) is None


def test_resolver_sweep_binds_pending_resolvers_once(canonical_env):
    _origin, resolver = _blocked_origin_with_resolver(canonical_env, "ellmos-ai/bach")
    first = registry.enroll_pending_resolver_tasks(limit=3)
    assert first["enrolled"] == [resolver]
    assert registry.resolve_task_repository(resolver).repository == "ellmos-ai/bach"
    second = registry.enroll_pending_resolver_tasks(limit=3)
    assert second == {"enrolled": [], "skipped": {}}


def test_spoofed_resolver_without_native_receipt_is_not_bound(canonical_env):
    with sqlite3.connect(canonical_env.db_path) as conn:
        origin = conn.execute(
            "INSERT INTO tasks (title, status, priority) VALUES ('Ursprung', 'pending', 'P2')").lastrowid
        conn.commit()
    registry.auto_enroll_created_task(origin, repository="ellmos-ai/open-ocean")
    with sqlite3.connect(canonical_env.db_path) as conn:
        spoof = conn.execute(
            "INSERT INTO tasks (title, status, priority, created_by, source) "
            "VALUES ('Gefälscht', 'pending', 'P2', 'auto-resolver', ?)", (f"resolver:task:{origin}",)).lastrowid
        conn.commit()
    before = canonical_env.reg_path.read_bytes()
    with pytest.raises(registry.RepositoryBindingError) as exc:
        registry.enroll_resolver_task_repository(spoof)
    assert exc.value.reason_code == "resolver_provenance_unavailable"
    assert registry.enroll_pending_resolver_tasks()["skipped"] == {spoof: "resolver_provenance_unavailable"}
    assert canonical_env.reg_path.read_bytes() == before


def test_resolver_of_unbound_origin_stays_unbound(canonical_env):
    from hub import task_audit

    with sqlite3.connect(canonical_env.db_path) as conn:
        conn.row_factory = sqlite3.Row
        origin = conn.execute(
            "INSERT INTO tasks (title, status, priority) VALUES ('Ohne Repo', 'pending', 'P2')").lastrowid
        row = dict(conn.execute("SELECT * FROM tasks WHERE id=?", (origin,)).fetchone())
        resolver = task_audit._ensure_block_resolver(
            conn, origin, row, reason="x", changed_by="test", now="2026-11-28T10:00:00+00:00")
        conn.commit()
    with pytest.raises(registry.RepositoryBindingError) as exc:
        registry.enroll_resolver_task_repository(resolver)
    assert exc.value.reason_code == "parent_binding_missing"


def test_heal_hook_skips_borrowed_connections_and_throttles(canonical_env, monkeypatch):
    from hub._services.chat import worker_lease_binding as wlb

    calls = []
    monkeypatch.setattr(registry, "enroll_pending_resolver_tasks", lambda **kw: calls.append(kw) or {})
    monkeypatch.setattr(wlb, "_resolver_heal_last", [0.0])
    borrowed = SimpleNamespace(mode="local", _conn=object(), _db_path=None)
    assert wlb._heal_resolver_repository_bindings(borrowed, monotonic=lambda: 1000.0) is None
    assert calls == []

    monkeypatch.setattr(registry, "_canonical_review_client", lambda _c: (None, None))
    canonical = SimpleNamespace(mode="local")
    wlb._heal_resolver_repository_bindings(canonical, monotonic=lambda: 1000.0)
    wlb._heal_resolver_repository_bindings(canonical, monotonic=lambda: 1050.0)
    assert calls == [{"limit": wlb._RESOLVER_HEAL_LIMIT}]
    wlb._heal_resolver_repository_bindings(canonical, monotonic=lambda: 1200.0)
    assert len(calls) == 2


def _unbound_origin_resolver(canonical_env, origin_status="pending"):
    from hub import task_audit

    with sqlite3.connect(canonical_env.db_path) as conn:
        conn.row_factory = sqlite3.Row
        origin = conn.execute(
            "INSERT INTO tasks (title, status, priority) VALUES ('Ohne Repo', ?, 'P2')",
            (origin_status,)).lastrowid
        row = dict(conn.execute("SELECT * FROM tasks WHERE id=?", (origin,)).fetchone())
        resolver = task_audit._ensure_block_resolver(
            conn, origin, row, reason="x", changed_by="test", now="2026-11-28T10:00:00+00:00")
        conn.commit()
    return resolver


def test_resolver_sweep_limit_bounds_attempts_not_successes(canonical_env, monkeypatch):
    monkeypatch.setattr(registry, "_resolver_sweep_failures", {})
    unbindable = [_unbound_origin_resolver(canonical_env) for _ in range(4)]
    attempted = []
    real = registry.enroll_resolver_task_repository
    monkeypatch.setattr(registry, "enroll_resolver_task_repository",
                        lambda tid, **kw: attempted.append(tid) or real(tid, **kw))

    first = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: 1000.0)
    assert attempted == unbindable[:3]
    assert first["skipped"] == {tid: "parent_binding_missing" for tid in unbindable[:3]}

    # Failed resolvers rest; the next sweep reaches the remaining one instead of
    # re-trying the same three (no starvation, constant work per sweep).
    attempted.clear()
    second = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: 1100.0)
    assert attempted == unbindable[3:]
    assert second["skipped"] == {unbindable[3]: "parent_binding_missing"}

    attempted.clear()
    assert registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: 1200.0) == {
        "enrolled": [], "skipped": {}}
    assert attempted == []

    # After the cooldown they are retried again.
    later = 1000.0 + registry._RESOLVER_RETRY_COOLDOWN_SECONDS
    registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: later)
    assert attempted == unbindable[:3]


def test_resolver_sweep_binds_good_resolver_behind_unbindable_ones(canonical_env, monkeypatch):
    monkeypatch.setattr(registry, "_resolver_sweep_failures", {})
    unbindable = [_unbound_origin_resolver(canonical_env) for _ in range(3)]
    _origin, good = _blocked_origin_with_resolver(canonical_env, "ellmos-ai/bach")

    first = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: 1000.0)
    assert first["enrolled"] == []
    assert set(first["skipped"]) == set(unbindable)

    second = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: 1120.0)
    assert second["enrolled"] == [good]
    assert registry.resolve_task_repository(good).repository == "ellmos-ai/bach"


def test_resolver_cooldown_unrelated_change_preserves_limit_one_fairness(canonical_env, monkeypatch):
    monkeypatch.setattr(registry, "_resolver_sweep_failures", {})
    monkeypatch.setattr(registry, "_resolver_sweep_log_sigs", {})
    first, second = [_unbound_origin_resolver(canonical_env) for _ in range(2)]

    def sweep(now):
        return registry.enroll_pending_resolver_tasks(limit=1, monotonic=lambda: now)

    start = 1000.0
    assert sweep(start)["skipped"] == {first: "parent_binding_missing"}
    valid = json.loads(canonical_env.reg_path.read_text(encoding="utf-8"))
    valid["tasks"]["999"] = {"repository": "ellmos-ai/open-ocean", "source_sha": canonical_env.ocean_sha}
    canonical_env.reg_path.write_text("{", encoding="utf-8")
    assert sweep(start + 0.5) == {"enrolled": [], "skipped": {}}
    canonical_env.reg_path.write_text(json.dumps(valid), encoding="utf-8")
    assert sweep(start + 1)["skipped"] == {second: "parent_binding_missing"}
    assert sweep(start + 2) == {"enrolled": [], "skipped": {}}
    assert sweep(start + registry._RESOLVER_RETRY_COOLDOWN_SECONDS)["skipped"] == {
        first: "parent_binding_missing"}


def test_resolver_cooldown_wakes_on_parent_status_and_binding(canonical_env, monkeypatch):
    monkeypatch.setattr(registry, "_resolver_sweep_failures", {})
    resolver = _unbound_origin_resolver(canonical_env, origin_status="blocked")

    def sweep(now):
        return registry.enroll_pending_resolver_tasks(limit=1, monotonic=lambda: now)

    assert sweep(1000)["skipped"] == {resolver: "parent_binding_missing"}
    assert sweep(1001) == {"enrolled": [], "skipped": {}}
    with sqlite3.connect(canonical_env.db_path) as conn:
        origin = registry._resolver_origin(conn, resolver)
        conn.execute("UPDATE tasks SET status='pending' WHERE id=?", (origin,))
    assert sweep(1002)["skipped"] == {resolver: "parent_binding_missing"}

    valid = json.loads(canonical_env.reg_path.read_text(encoding="utf-8"))
    valid["tasks"][str(origin)] = {"repository": "ellmos-ai/bach", "source_sha": canonical_env.bach_sha}
    canonical_env.reg_path.write_text(json.dumps(valid), encoding="utf-8")
    assert sweep(1003)["enrolled"] == [resolver]


def test_resolver_cooldown_cleanup_only_current_database(canonical_env, monkeypatch):
    failures = {}
    monkeypatch.setattr(registry, "_resolver_sweep_failures", failures)
    closed, bound = [_unbound_origin_resolver(canonical_env) for _ in range(2)]
    assert registry.enroll_pending_resolver_tasks(limit=2, monotonic=lambda: 1000)["skipped"] == {
        closed: "parent_binding_missing", bound: "parent_binding_missing"}
    current = str(canonical_env.db_path)
    other = (str(canonical_env.db_path.with_name("other.db")), closed)
    prior = failures[(current, closed)]
    failures[other] = prior

    with sqlite3.connect(canonical_env.db_path) as conn:
        conn.execute("UPDATE tasks SET status='done' WHERE id=?", (closed,))
    valid = json.loads(canonical_env.reg_path.read_text(encoding="utf-8"))
    valid["tasks"][str(bound)] = {"repository": "ellmos-ai/bach", "source_sha": canonical_env.bach_sha}
    canonical_env.reg_path.write_text(json.dumps(valid), encoding="utf-8")

    assert registry.enroll_pending_resolver_tasks(limit=2, monotonic=lambda: 1001) == {
        "enrolled": [], "skipped": {}}
    assert failures == {other: prior}


def _operator_enrollment_client(monkeypatch):
    from hub._services import task_lease_client

    monkeypatch.setattr(task_lease_client, "get_lead_config", lambda: {"mode": "isolated", "lead_url": None})
    return task_lease_client.TaskLeaseClient()


def _mock_public_source_verifier(canonical_env, monkeypatch, *, overrides=None):
    from hub import worker_git

    repository = "ellmos-ai/open-ocean"
    source_sha = canonical_env.ocean_sha
    source = registry.source_clone_path(repository, source_sha)
    proof = {
        "schema": "bach.task-public-source.v2",
        "source_ref": "refs/heads/main",
        "repository": repository,
        "source_sha": source_sha,
        "origin": "https://github.com/ellmos-ai/open-ocean",
        "visibility": "public",
        "private": False,
        "metadata_verified": True,
        "ref_verified": True,
    }
    proof.update(overrides or {})
    monkeypatch.setattr(worker_git, "_safe_source_clone_path", lambda _binding: source)
    monkeypatch.setattr(worker_git, "_validate_pinned_source_clone",
                        lambda *_args, **_kwargs: dict(proof))
    return repository, source_sha


def _enroll_test_task(canonical_env, client, task_id, repository, source_sha):
    row = canonical_env.fetch_task(task_id)
    return registry.enroll_task_repository(
        client,
        task_id,
        repository=repository,
        task_version=task_content_version(row),
        source_sha=source_sha,
        expected_registry_sha256=hashlib.sha256(canonical_env.reg_path.read_bytes()).hexdigest(),
        operator="operator:first-bind-test",
    )


def _insert_pending_task(canonical_env, title, *, status="pending"):
    with sqlite3.connect(canonical_env.db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO tasks (title, status, priority) VALUES (?, ?, 'P2')", (title, status))
        conn.commit()
        return int(cursor.lastrowid)


def test_explicit_first_enrollment_rejects_live_lease_without_registry_write(canonical_env, monkeypatch):
    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    task_id = _insert_pending_task(canonical_env, "synthetic active-lease first-bind case")
    client = _operator_enrollment_client(monkeypatch)
    task_version = task_content_version(canonical_env.fetch_task(task_id))
    acquired = client.acquire(
        task_id,
        worker_id="synthetic-first-bind-worker@ASUS-GEI",
        host="ASUS-GEI",
        request_id="first-bind-active-lease-test-001",
        task_version=task_version,
    )
    assert acquired.task_id == task_id
    before = canonical_env.reg_path.read_bytes()

    with pytest.raises(registry.RepositoryBindingError, match="ausstehend|Claim"):
        _enroll_test_task(canonical_env, client, task_id, repository, source_sha)

    assert canonical_env.reg_path.read_bytes() == before
    assert canonical_env.fetch_task(task_id)["status"] == "in_progress"
    with pytest.raises(registry.RepositoryBindingError):
        registry.resolve_task_repository(task_id)


@pytest.mark.parametrize("status", ["pending", "open"])
def test_explicit_first_enrollment_requires_verified_pin_and_preserves_worker_allowlist(
        canonical_env, monkeypatch, status):
    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    task_id = _insert_pending_task(canonical_env, f"synthetic {status} first-bind case", status=status)
    client = _operator_enrollment_client(monkeypatch)
    result = _enroll_test_task(canonical_env, client, task_id, repository, source_sha)

    assert result["task_id"] == task_id
    assert registry.resolve_task_repository(task_id).repository == repository
    row = canonical_env.fetch_task(task_id)
    assert WorkerLeaseBinding._repository_rejection_reason(
        row, {"allowed_repositories": [repository]}) is None
    assert WorkerLeaseBinding._repository_rejection_reason(
        row, {"allowed_repositories": ["ellmos-ai/bach"]}) == "repository_not_allowed"
    if status == "open":
        before_rebind = canonical_env.reg_path.read_bytes()
        with pytest.raises(registry.RepositoryBindingError, match="Pending-Status"):
            registry.enroll_task_repository(
                client,
                task_id,
                repository=repository,
                task_version=task_content_version(row),
                source_sha=source_sha,
                expected_registry_sha256=hashlib.sha256(before_rebind).hexdigest(),
                operator="operator:first-bind-rebind-test",
                rebind_existing=True,
            )
        assert canonical_env.reg_path.read_bytes() == before_rebind


def test_explicit_first_enrollment_rejects_unverified_source_proof(canonical_env, monkeypatch):
    repository, source_sha = _mock_public_source_verifier(
        canonical_env, monkeypatch, overrides={"visibility": "private", "private": True})
    task_id = _insert_pending_task(canonical_env, "synthetic unverified source proof case")
    client = _operator_enrollment_client(monkeypatch)
    before = canonical_env.reg_path.read_bytes()

    with pytest.raises(registry.RepositoryBindingError, match="Source-Owner"):
        _enroll_test_task(canonical_env, client, task_id, repository, source_sha)

    assert canonical_env.reg_path.read_bytes() == before
    with pytest.raises(registry.RepositoryBindingError):
        registry.resolve_task_repository(task_id)


def test_lease_acquired_during_external_source_check_wins_before_first_bind(canonical_env, monkeypatch):
    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    from hub import worker_git

    source_entered = threading.Event()
    allow_source_return = threading.Event()

    def blocked_source_check(*_args, **_kwargs):
        source_entered.set()
        if not allow_source_return.wait(timeout=10):
            raise RuntimeError("synthetic source-check barrier timed out")
        return {
            "schema": "bach.task-public-source.v2",
            "source_ref": "refs/heads/main",
            "repository": repository,
            "source_sha": source_sha,
            "origin": "https://github.com/ellmos-ai/open-ocean",
            "visibility": "public",
            "private": False,
            "metadata_verified": True,
            "ref_verified": True,
        }

    monkeypatch.setattr(worker_git, "_validate_pinned_source_clone", blocked_source_check)
    task_id = _insert_pending_task(canonical_env, "synthetic source-check lease race")
    enrolling_client = _operator_enrollment_client(monkeypatch)
    lease_client = _operator_enrollment_client(monkeypatch)
    before = canonical_env.reg_path.read_bytes()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_enroll_test_task, canonical_env, enrolling_client,
                             task_id, repository, source_sha)
        assert source_entered.wait(timeout=5), "enrollment did not reach pre-transaction source validation"
        lease = lease_client.acquire(
            task_id,
            worker_id="synthetic-racing-worker@ASUS-GEI",
            host="ASUS-GEI",
            request_id="first-bind-race-lease-test-001",
            task_version=task_content_version(canonical_env.fetch_task(task_id)),
        )
        assert lease.task_id == task_id
        allow_source_return.set()
        with pytest.raises(registry.RepositoryBindingError, match="ausstehend|Claim"):
            future.result(timeout=10)

    assert canonical_env.reg_path.read_bytes() == before
    assert canonical_env.fetch_task(task_id)["status"] == "in_progress"
    with pytest.raises(registry.RepositoryBindingError):
        registry.resolve_task_repository(task_id)


def test_taskdb_writer_contention_fails_before_registry_publish(canonical_env, monkeypatch):
    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    task_id = _insert_pending_task(canonical_env, "synthetic TaskDB contention case")
    client = _operator_enrollment_client(monkeypatch)
    before = canonical_env.reg_path.read_bytes()
    marker = canonical_env.reg_path.with_name(canonical_env.reg_path.name + ".operator-lock")
    real_connect = sqlite3.connect

    def short_wait_connect(database, *args, **kwargs):
        if "mode=rw" in str(database) and kwargs.get("isolation_level") is None:
            kwargs["timeout"] = 0.01
        return real_connect(database, *args, **kwargs)

    blocker = sqlite3.connect(canonical_env.db_path, isolation_level=None)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(registry.sqlite3, "connect", short_wait_connect)
        with pytest.raises(registry.RepositoryBindingError) as exc:
            _enroll_test_task(canonical_env, client, task_id, repository, source_sha)
        assert exc.value.reason_code == "taskdb_busy"
    finally:
        blocker.rollback()
        blocker.close()

    assert canonical_env.reg_path.read_bytes() == before
    assert not marker.exists()
    assert not list(canonical_env.reg_path.parent.glob(".repo-enrollment-*"))
    with pytest.raises(registry.RepositoryBindingError):
        registry.resolve_task_repository(task_id)


def test_explicit_enrollment_replace_failure_before_publish_is_unambiguous(canonical_env, monkeypatch):
    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    task_id = _insert_pending_task(canonical_env, "synthetic pre-publication replace failure")
    client = _operator_enrollment_client(monkeypatch)
    before_registry = canonical_env.reg_path.read_bytes()
    before_task = canonical_env.fetch_task(task_id)

    def fail_before_replace(_source, _target):
        raise OSError("synthetic replace failure before publication")

    monkeypatch.setattr(registry.os, "replace", fail_before_replace)
    with pytest.raises(registry.RepositoryBindingError) as raised:
        _enroll_test_task(canonical_env, client, task_id, repository, source_sha)

    assert raised.value.reason_code == "registry_publish_failed"
    assert canonical_env.reg_path.read_bytes() == before_registry
    assert canonical_env.fetch_task(task_id) == before_task
    assert not canonical_env.reg_path.with_name(canonical_env.reg_path.name + ".operator-lock").exists()
    assert not list(canonical_env.reg_path.parent.glob(".repo-enrollment-*"))
    with pytest.raises(registry.RepositoryBindingError):
        registry.resolve_task_repository(task_id)


@pytest.mark.skipif(os.name == "nt", reason="Directory fsync is unavailable on Windows")
def test_explicit_enrollment_fsync_failure_returns_only_after_fresh_registry_and_task_readback(
        canonical_env, monkeypatch):
    from hub._services import worker_policy_settings

    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    task_id = _insert_pending_task(canonical_env, "synthetic post-publication fsync failure")
    client = _operator_enrollment_client(monkeypatch)
    initial_task = canonical_env.fetch_task(task_id)
    published = {"value": False}
    observed = {"registry": False, "task": False}
    real_replace = registry.os.replace
    real_fsync = registry.os.fsync
    real_load = registry.load_registry
    real_read_task_policy = worker_policy_settings.read_task_policy

    def mark_replace(source, target):
        real_replace(source, target)
        published["value"] = True

    def fail_directory_fsync(descriptor):
        if published["value"] and stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError("synthetic directory fsync failure")
        return real_fsync(descriptor)

    def observe_registry(*args, **kwargs):
        result = real_load(*args, **kwargs)
        if published["value"]:
            observed["registry"] = True
        return result

    def observe_task_policy(task_id, db_path=None, *, conn=None):
        result = real_read_task_policy(task_id, db_path=db_path, conn=conn)
        if published["value"]:
            assert conn is not None
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            observed["task"] = True
        return result

    monkeypatch.setattr(registry.os, "replace", mark_replace)
    monkeypatch.setattr(registry.os, "fsync", fail_directory_fsync)
    monkeypatch.setattr(registry, "load_registry", observe_registry)
    monkeypatch.setattr(worker_policy_settings, "read_task_policy", observe_task_policy)

    result = _enroll_test_task(canonical_env, client, task_id, repository, source_sha)

    assert observed == {"registry": True, "task": True}
    assert result["publication_state"] == "verified_durability_unconfirmed"
    assert result["directory_fsync"] == "unconfirmed"
    assert result["registry_readback_verified"] is True
    assert result["task_readback_verified"] is True
    assert result["registry_sha256"] == hashlib.sha256(canonical_env.reg_path.read_bytes()).hexdigest()
    record = registry.load_registry()["tasks"][str(task_id)]
    assert record["repository"] == repository
    assert record["source_sha"] == source_sha
    assert registry.resolve_task_repository(task_id).task_version == task_content_version(initial_task)
    assert canonical_env.fetch_task(task_id) == initial_task


def test_explicit_enrollment_readback_failure_after_replace_is_reported_as_unconfirmed(
        canonical_env, monkeypatch):
    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    task_id = _insert_pending_task(canonical_env, "synthetic post-publication readback failure")
    client = _operator_enrollment_client(monkeypatch)
    before_registry = canonical_env.reg_path.read_bytes()
    before_task = canonical_env.fetch_task(task_id)
    published = {"value": False}
    real_replace = registry.os.replace
    real_resolve = registry.resolve_task_repository

    def mark_replace(source, target):
        real_replace(source, target)
        published["value"] = True

    def fail_fresh_registry_readback(task_id, *, path=None):
        if published["value"]:
            raise registry.RepositoryBindingError("synthetic readback fault")
        return real_resolve(task_id, path=path)

    monkeypatch.setattr(registry.os, "replace", mark_replace)
    monkeypatch.setattr(registry, "resolve_task_repository", fail_fresh_registry_readback)

    with pytest.raises(registry.RepositoryBindingError) as raised:
        _enroll_test_task(canonical_env, client, task_id, repository, source_sha)

    assert raised.value.reason_code == "registry_published_unconfirmed"
    assert "ersetzt" in str(raised.value)
    assert canonical_env.reg_path.read_bytes() != before_registry
    assert real_resolve(task_id).repository == repository
    published_record = registry.load_registry()["tasks"][str(task_id)]
    assert published_record["source_sha"] == source_sha
    assert canonical_env.fetch_task(task_id) == before_task


def test_explicit_enrollment_marker_disappearing_after_replace_does_not_mask_readback(
        canonical_env, monkeypatch):
    repository, source_sha = _mock_public_source_verifier(canonical_env, monkeypatch)
    task_id = _insert_pending_task(canonical_env, "synthetic operator marker disappearance")
    client = _operator_enrollment_client(monkeypatch)
    marker = canonical_env.reg_path.with_name(canonical_env.reg_path.name + ".operator-lock")
    published = {"value": False}
    marker_descriptor = {}
    real_replace = registry.os.replace
    real_open = registry.os.open

    def replace_and_remove_own_marker(source, target):
        real_replace(source, target)
        published["value"] = True
        marker.unlink()

    def capture_own_marker_descriptor(path, flags, mode=0o777):
        descriptor = real_open(path, flags, mode)
        if Path(path) == marker:
            marker_descriptor["value"] = descriptor
        return descriptor

    monkeypatch.setattr(registry.os, "replace", replace_and_remove_own_marker)
    monkeypatch.setattr(registry.os, "open", capture_own_marker_descriptor)

    result = _enroll_test_task(canonical_env, client, task_id, repository, source_sha)

    assert published["value"] is True
    assert result["registry_readback_verified"] is True
    assert result["task_readback_verified"] is True
    assert not marker.exists()
    with pytest.raises(OSError):
        os.fstat(marker_descriptor["value"])
    assert registry.resolve_task_repository(task_id).repository == repository


def test_blocked_origin_parent_binding_missing_is_permanently_deferred_and_silent(
        canonical_env, monkeypatch, caplog):
    import logging

    from hub import task_audit

    monkeypatch.setattr(registry, "_resolver_sweep_failures", {})
    with sqlite3.connect(canonical_env.db_path) as conn:
        conn.row_factory = sqlite3.Row
        origin = conn.execute(
            "INSERT INTO tasks (title, status, priority) VALUES ('Blockierter Ursprung', 'blocked', 'P2')"
        ).lastrowid
        row = dict(conn.execute("SELECT * FROM tasks WHERE id=?", (origin,)).fetchone())
        resolver = task_audit._ensure_block_resolver(
            conn, origin, row, reason="blocked", changed_by="test", now="2026-12-08T06:00:00+00:00"
        )
        conn.commit()
    assert resolver is not None

    attempted = []
    real = registry.enroll_resolver_task_repository
    monkeypatch.setattr(registry, "enroll_resolver_task_repository",
                        lambda tid, **kw: attempted.append(tid) or real(tid, **kw))

    with caplog.at_level(logging.INFO, logger=registry._log.name):
        first = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: 1000.0)
    assert first["skipped"] == {resolver: "parent_binding_missing"}
    assert attempted == [resolver]
    assert "parent_binding_missing" not in caplog.text

    # Even well past the 30-min cooldown, a blocked unbound origin stays deferred.
    attempted.clear()
    caplog.clear()
    later = 1000.0 + 10.0 * registry._RESOLVER_RETRY_COOLDOWN_SECONDS
    with caplog.at_level(logging.INFO, logger=registry._log.name):
        second = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: later)
    assert second == {"enrolled": [], "skipped": {}}
    assert attempted == []
    assert caplog.text == ""

    # Binding the origin in the registry invalidates the deferral immediately.
    data = json.loads(canonical_env.reg_path.read_text(encoding="utf-8"))
    data["tasks"][str(origin)] = {"repository": "ellmos-ai/bach", "source_sha": canonical_env.bach_sha}
    canonical_env.reg_path.write_text(json.dumps(data), encoding="utf-8")

    third = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: later + 1.0)
    assert third["enrolled"] == [resolver]
    assert registry.resolve_task_repository(resolver).repository == "ellmos-ai/bach"


def test_repeated_active_parent_binding_missing_throttles_info_logging(
        canonical_env, monkeypatch, caplog):
    import logging

    monkeypatch.setattr(registry, "_resolver_sweep_failures", {})
    resolver = _unbound_origin_resolver(canonical_env)

    with caplog.at_level(logging.INFO, logger=registry._log.name):
        first = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: 1000.0)
    assert first["skipped"] == {resolver: "parent_binding_missing"}
    assert caplog.text.count("resolver_enrollment_sweep") == 1

    caplog.clear()
    valid = json.loads(canonical_env.reg_path.read_text(encoding="utf-8"))
    valid["tasks"]["999"] = {"repository": "ellmos-ai/open-ocean", "source_sha": canonical_env.ocean_sha}
    canonical_env.reg_path.write_text(json.dumps(valid), encoding="utf-8")
    later = 1000.0 + registry._RESOLVER_RETRY_COOLDOWN_SECONDS
    with caplog.at_level(logging.INFO, logger=registry._log.name):
        second = registry.enroll_pending_resolver_tasks(limit=3, monotonic=lambda: later)
    assert second["skipped"] == {resolver: "parent_binding_missing"}
    assert "resolver_enrollment_sweep" not in caplog.text
