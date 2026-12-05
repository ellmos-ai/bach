# SPDX-License-Identifier: MIT
"""`bach task archive` / `purge-cancelled`: the help text must describe what the code does.

Each statement in system/docs/help/tasks.txt is pinned against a real (temporary) task DB.
"""

import sqlite3
from pathlib import Path

import pytest

HELP = Path(__file__).parents[1] / "docs" / "help" / "tasks.txt"


@pytest.fixture
def handler(tmp_path, monkeypatch):
    from core.hooks import hooks
    from hub.task import TaskHandler

    from system import bach_api

    db = tmp_path / "isolated-task.db"
    schema = Path(__file__).parents[1] / "data/schema/schema.sql"
    with sqlite3.connect(db) as conn:
        conn.executescript(schema.read_text(encoding="utf-8"))
        # runtime migrations add the legacy claim columns to a real bach.db
        conn.execute("ALTER TABLE tasks ADD COLUMN claimed_by TEXT")
        conn.execute("ALTER TABLE tasks ADD COLUMN claimed_at TEXT")
    monkeypatch.setenv("BACH_RHEINGOLD_DISABLED", "1")
    monkeypatch.setattr(bach_api, "_resolve_db_path", lambda: db)
    monkeypatch.setattr(hooks, "emit", lambda *_args, **_kwargs: None)
    task_handler = TaskHandler(tmp_path)
    task_handler.db_path = db
    return task_handler


def _insert(handler, title, status, created_by=None, claimed_by=None, description=None):
    with sqlite3.connect(handler.db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO tasks(title, status, created_by, claimed_by, claimed_at, description) "
            "VALUES(?,?,?,?,?,?)",
            (title, status, created_by, claimed_by, "2026-12-01 10:00:00" if claimed_by else None, description),
        )
        conn.execute(
            "INSERT INTO task_history(task_id, action, field_changed, old_value, new_value, changed_by, changed_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (cursor.lastrowid, "created", "status", None, status, "test", "2026-12-01 10:00:00"),
        )
        return cursor.lastrowid


def _row(handler, task_id):
    with sqlite3.connect(handler.db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None


def _history_count(handler, task_id):
    with sqlite3.connect(handler.db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM task_history WHERE task_id=?", (task_id,)).fetchone()[0]


def test_archive_requires_reason_or_note_and_reports_usage(handler):
    task = _insert(handler, "needs reason", "done")
    for args in ([str(task)], [str(task), "--reason"]):
        ok, text = handler.handle("archive", args)
        assert ok is False and text.startswith("Usage: bach task archive")
        assert _row(handler, task)["status"] == "done"
    ok, _ = handler.handle("archive", [str(task), "--note", "via note"])
    assert ok is True and _row(handler, task)["status"] == "archived"


def test_archive_sets_status_appends_reason_clears_claim_and_warns_on_unknown_ids(handler):
    first = _insert(handler, "one", "in_progress", claimed_by="worker-x", description="old text")
    second = _insert(handler, "two", "done")
    ok, text = handler.handle("archive", [str(first), str(second), "99999", "--reason", "obsolete"])
    assert ok is True
    assert f"[OK] Task {first} archiviert (obsolete)" in text
    assert f"[OK] Task {second} archiviert (obsolete)" in text
    assert "[WARN] Task 99999" in text
    one = _row(handler, first)
    assert one["status"] == "archived"
    assert one["description"] == "old text\n\n[ARCHIVED] obsolete"
    assert one["claimed_by"] is None and one["claimed_at"] is None
    assert _row(handler, second)["description"] == "[ARCHIVED] obsolete"


def test_purge_cancelled_default_deletes_worker_tasks_with_history_and_archives_the_rest(handler):
    worker = _insert(handler, "worker junk", "cancelled", created_by="worker-7")
    manual = _insert(handler, "manual", "cancelled", created_by="lukas")
    anonymous = _insert(handler, "no author", "cancelled", created_by=None)
    done = _insert(handler, "kept", "done", created_by="worker-7")
    ok, text = handler.handle("purge-cancelled", [])
    assert ok is True and "1 geloescht, 2 archiviert" in text
    assert _row(handler, worker) is None and _history_count(handler, worker) == 0
    assert _row(handler, manual)["status"] == "archived"
    assert _row(handler, anonymous)["status"] == "archived"
    assert _history_count(handler, manual) == 2  # created + archive entry, history is kept
    assert _row(handler, done)["status"] == "done"  # only cancelled tasks are touched


def test_purge_cancelled_all_deletes_every_cancelled_task_including_manual_ones(handler):
    worker = _insert(handler, "worker junk", "cancelled", created_by="worker-7")
    manual = _insert(handler, "manual", "cancelled", created_by="lukas")
    pending = _insert(handler, "open", "pending", created_by="lukas")
    ok, text = handler.handle("purge-cancelled", ["--all"])
    assert ok is True and "2 geloescht, 0 archiviert" in text
    assert _row(handler, worker) is None and _row(handler, manual) is None
    assert _row(handler, pending)["status"] == "pending"


@pytest.mark.parametrize("operation,args", [("purge-cancelled", ["--all"]), ("archive", ["1", "--reason", "x"])])
def test_dry_run_changes_nothing_and_shows_no_preview(handler, operation, args):
    task = _insert(handler, "manual", "cancelled", created_by="lukas")
    ok, text = handler.handle(operation, [*args, "--dry-run"])
    assert ok is True and text == "[DRY-RUN] Keine Task-Änderung"
    assert _row(handler, task)["status"] == "cancelled"


def test_help_text_states_the_verified_behaviour():
    text = HELP.read_text(encoding="utf-8")
    flat = " ".join(text.split())
    for needle in (
        "Pflicht: --reason TEXT oder --note TEXT",
        "[ARCHIVED]",
        "claimed_by/claimed_at",
        "purge-cancelled [--all]",
        "ohne Rückfrage",
        "ENDGÜLTIG gelöscht",
        "auch manuell angelegte",
        "--all: ALLE cancelled-Tasks werden endgültig gelöscht",
        "zeigt aber auch keine Vorschau",
    ):
        assert needle in flat, needle


def test_archive_refuses_a_task_with_a_live_lease_capability(handler):
    """Documented limit: a lease (claim_id) must be released before the status can change."""
    with sqlite3.connect(handler.db_path) as conn:
        conn.execute("ALTER TABLE tasks ADD COLUMN claim_id TEXT")
        conn.execute("ALTER TABLE tasks ADD COLUMN claim_expires_at TEXT")
    task = _insert(handler, "leased", "in_progress", claimed_by="worker-x")
    with sqlite3.connect(handler.db_path) as conn:
        conn.execute("UPDATE tasks SET claim_id='lease-1' WHERE id=?", (task,))
    from hub.task_audit import LeaseRequired

    with pytest.raises(LeaseRequired):
        handler.handle("archive", [str(task), "--reason", "x"])
    assert _row(handler, task)["status"] == "in_progress"
